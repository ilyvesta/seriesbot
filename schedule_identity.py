"""Schedule-only identity evidence for productions outside the artwork registry.

Never creates or merges catalogue identities. A new binding requires a unique
live dated canonical identity and a complete, exact provider title/year search.
Yearless identities require complete all-years provider uniqueness and dated,
filename-confirmed local episode evidence. Ambiguous identities remain review items.
"""
from collections import defaultdict,Counter
from normalize import normalize
from release_schedule import date_value,local_now,relevant,priority_key
from datetime import datetime,timezone,timedelta
from series_parse import parse_series
from series_catalog import show_id

MAX_CHECKS=80
MAX_SEARCH_PAGES=3

def candidate(show,docs,seed):
    day=date_value(show.get("first_air_date"))
    key=normalize(show.get("title"))
    if not day or not key:return None
    # Reject yearless competitors, not just duplicate dated rows.
    matches=[d for d in docs if normalize(d.get("title"))==key and d.get("year") in (None,day.year)]
    if len(matches)!=1:return None
    d=matches[0];sid=d.get("_id")
    if d.get("year")!=day.year or sid!=show_id(d["title"],day.year) or sid in seed or not d.get("count"):return None
    return d

def yearless_candidate(show,docs,seed):
    key=normalize(show.get("title"))
    matches=[d for d in docs if normalize(d.get("title"))==key]
    if not key or not date_value(show.get("first_air_date")) or len(matches)!=1:return None
    d=matches[0]
    return d if d.get("year") is None and d.get("_id")==show_id(d["title"]) and d["_id"] not in seed and d.get("count") else None

async def yearless_episode_evidence(cat,doc,show):
    # Bounded by current dated episode slots, and by a small number of files.
    # A matching filename must corroborate the stored title and numbering, and
    # the actual indexing date must agree with the provider release window.
    from series_catalog import VIDEO_EXTS,unsupported_file
    slots={(e["season"],e["episode"]):date_value(e.get("air_date")) for e in show.get("episodes",[])}
    slots={k:v for k,v in slots.items() if v}
    if not slots or doc.get("count",0)>2000:return False
    key=normalize(doc["title"])
    for season in sorted({s for s,_ in slots}):
        for f in await cat.show_files(doc["_id"],season):
            if f.kind!="episode" or f.special or getattr(f,"part",None) is not None or (f.ext or "").lower() not in VIDEO_EXTS or unsupported_file(f.name,f.ext):continue
            p=parse_series(f.name)
            if not p.explicit or p.kind!="episode" or p.special or normalize(p.show)!=key or p.season!=season or set(p.episodes)!=set(f.episodes):continue
            if p.year is not None and p.year!=date_value(show["first_air_date"]).year:continue
            ts=cat.indexed_at_sec(f.indexed_at)
            if not ts:continue
            day=local_now(datetime.fromtimestamp(ts,timezone.utc)).date()
            if any((air:=slots.get((season,n))) and air-timedelta(days=1)<=day<=air+timedelta(days=7) for n in f.episodes):return True
    return False

async def exact_provider(api,show,all_years=False):
    day=date_value(show.get("first_air_date"))
    if not day:return False
    title=show["title"];key=normalize(title);matches=set()
    for page in range(1,MAX_SEARCH_PAGES+1):
        params={"query":title,"include_adult":"false","page":page}
        if not all_years:params["first_air_date_year"]=day.year
        data=await api.get("search/tv",params)
        pages=int(data.get("total_pages") or 1)
        if pages>MAX_SEARCH_PAGES:return False
        for r in data.get("results",[]):
            rd=date_value(r.get("first_air_date"))
            if not r.get("adult") and key in {normalize(r.get("name")),normalize(r.get("original_name"))} and (all_years or rd and rd.year==day.year):
                if type(r.get("id")) is not int:return False
                if all_years and r["id"]==show["tmdb"] and rd!=day:return False
                matches.add(r["id"])
        if page>=pages:return matches=={show["tmdb"]}
    return False

def binding_matches(doc,binding,tmdb):
    if not (doc and binding and binding.get("tmdb")==tmdb and doc.get("_id")==binding.get("sid")
            and doc.get("year")==binding.get("year") and normalize(doc.get("title"))==normalize(binding.get("title"))
            and doc.get("_id")==show_id(doc["title"],doc.get("year"))):return False
    return doc.get("year") is not None or (binding.get("method")=="unique_yearless_episode" and bool(date_value(binding.get("first_air_date"))))

async def expand_bindings(cat,shows,seed,api):
    bytitle=defaultdict(list);counts=Counter()
    keys={normalize(s.get("title")) for s in shows if s.get("episodes")}
    async for d in cat.shows.find({"count":{"$gt":0}},{"title":1,"year":1,"count":1},batch_size=500):
        key=normalize(d.get("title"))
        if key in keys:bytitle[key].append(d)
    known={r["tmdb"] for r in seed.values()};bindings={};checked=0
    popular={s["tmdb"] for s in sorted((s for s in shows if relevant(s) and s.get("episodes")),key=priority_key)[:40]}
    for show in sorted(shows,key=lambda r:(min((r.get("trending") or {}).values(),default=999),priority_key(r))):
        tid=show["tmdb"]
        if tid in known or not show.get("episodes"):continue
        d=candidate(show,bytitle[normalize(show.get("title"))],seed)
        yearless=False
        if d is None and (tid in popular or any(1<=rank<=20 for rank in (show.get("trending") or {}).values() if type(rank) is int)):
            d=yearless_candidate(show,bytitle[normalize(show.get("title"))],seed)
            yearless=d is not None
        if d is None:
            counts["no_unique_identity"]+=1;continue
        if checked>=MAX_CHECKS:
            counts["budget_hold"]+=1;continue
        checked+=1
        if await cat.resolve_alias(d["_id"])!=d["_id"]:
            counts["alias_hold"]+=1;continue
        if yearless and not await yearless_episode_evidence(cat,d,show):
            counts["yearless_evidence_hold"]+=1;continue
        if not await exact_provider(api,show,all_years=yearless):
            counts["provider_ambiguous"]+=1;continue
        sid=d["_id"]
        if sid in bindings:
            raise RuntimeError("Conflicting schedule identity binding")
        bindings[sid]={"sid":sid,"title":d["title"],"year":d.get("year"),"tmdb":tid,"method":"unique_yearless_episode" if yearless else "unique_dated_exact"}
        if yearless:bindings[sid]["first_air_date"]=show["first_air_date"]
        counts["verified"]+=1
    return bindings,dict(counts)
