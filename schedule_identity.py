"""Schedule-only identity evidence for productions outside the artwork registry.

Never creates or merges catalogue identities. A new binding requires a unique
live dated canonical identity and a complete, exact provider title/year search.
Yearless or ambiguous rows remain review items.
"""
from collections import defaultdict,Counter
from normalize import normalize
from release_schedule import date_value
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

async def exact_provider(api,show):
    day=date_value(show.get("first_air_date"))
    if not day:return False
    title=show["title"];key=normalize(title);matches=set()
    for page in range(1,MAX_SEARCH_PAGES+1):
        data=await api.get("search/tv",{"query":title,"first_air_date_year":day.year,"include_adult":"false","page":page})
        pages=int(data.get("total_pages") or 1)
        if pages>MAX_SEARCH_PAGES:return False
        for r in data.get("results",[]):
            rd=date_value(r.get("first_air_date"))
            if rd and rd.year==day.year and not r.get("adult") and key in {normalize(r.get("name")),normalize(r.get("original_name"))}:
                if type(r.get("id")) is not int:return False
                matches.add(r["id"])
        if page>=pages:return matches=={show["tmdb"]}
    return False

def binding_matches(doc,binding,tmdb):
    return bool(doc and binding and binding.get("tmdb")==tmdb and doc.get("_id")==binding.get("sid")
                and doc.get("year")==binding.get("year") and normalize(doc.get("title"))==normalize(binding.get("title"))
                and doc.get("year") is not None and doc.get("_id")==show_id(doc["title"],doc["year"]))

async def expand_bindings(cat,shows,seed,api):
    bytitle=defaultdict(list);counts=Counter()
    keys={normalize(s.get("title")) for s in shows if s.get("episodes")}
    async for d in cat.shows.find({"count":{"$gt":0}},{"title":1,"year":1,"count":1},batch_size=500):
        key=normalize(d.get("title"))
        if key in keys:bytitle[key].append(d)
    known={r["tmdb"] for r in seed.values()};bindings={};checked=0
    for show in shows:
        tid=show["tmdb"]
        if tid in known or not show.get("episodes"):continue
        d=candidate(show,bytitle[normalize(show.get("title"))],seed)
        if d is None:
            counts["no_unique_dated_identity"]+=1;continue
        if checked>=MAX_CHECKS:
            counts["budget_hold"]+=1;continue
        checked+=1
        if await cat.resolve_alias(d["_id"])!=d["_id"]:
            counts["alias_hold"]+=1;continue
        if not await exact_provider(api,show):
            counts["provider_ambiguous"]+=1;continue
        sid=d["_id"]
        if sid in bindings:
            raise RuntimeError("Conflicting schedule identity binding")
        bindings[sid]={"sid":sid,"title":d["title"],"year":d["year"],"tmdb":tid,"method":"unique_dated_exact"}
        counts["verified"]+=1
    return bindings,dict(counts)
