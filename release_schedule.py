"""Bounded TMDB release discovery and catalogue-independent scheduling.

No network requests on the user search path; no title-only identity guesses.
Provider dates are date-only unless corroborated by a time-aware source.
"""
from datetime import date, datetime, timedelta, timezone
import asyncio
import math
import os
import aiohttp

LAGOS=timezone(timedelta(hours=1))
MAX_SHOWS=160
MAX_PAGES=6
MAX_SEASONS=3
LOOKBACK=7
LOOKAHEAD=7
# TMDB TV genre IDs: Action/Adventure, Animation, Comedy, Crime, Drama,
# Family, Kids, Mystery, Sci-Fi/Fantasy, War/Politics, Western.
SCRIPTED={10759,16,35,80,18,10751,10762,9648,10765,10768,37}
UNSCRIPTED={10763,10764,10766,10767}

EXCEPTIONS={"the graham norton show","graham norton show","saturday night live"}
VERIFIED_REALITY={249522}  # Beast Games, exact provider identity
EXCLUDED_GENRES={10766,10767}  # Soap, Talk, even with Drama/Comedy
EXCLUDED_TITLES={"watch what happens live with andy cohen","the daily show",
                 "late night with seth meyers","jimmy kimmel live!","el hormiguero",
                 "the young and the restless","beyond the gates","eastenders",
                 "tomorrow is ours","ici tout commence"}

def competitive_reality(row):
    genres=set(row.get("genre_ids") or [g.get("id") for g in row.get("genres",[]) if isinstance(g,dict)])
    ranks=(row.get("trending") or {}).values()
    return 10764 in genres and (row.get("tmdb",row.get("id")) in VERIFIED_REALITY or any(type(r) is int and 1<=r<=20 for r in ranks))

def relevant(row):
    title=str(row.get("name") or row.get("title") or "").strip().casefold()
    if title in EXCEPTIONS:return True
    if title in EXCLUDED_TITLES:return False
    genres=set(row.get("genre_ids") or [g.get("id") for g in row.get("genres",[]) if isinstance(g,dict)])
    if genres & EXCLUDED_GENRES:return False
    if str(row.get("type") or "").casefold() in {"talk show","soap opera"}:return False
    return competitive_reality(row) or not (genres & UNSCRIPTED and not genres & SCRIPTED)



def local_now(now=None):
    now=now or datetime.now(LAGOS)
    return now.astimezone(LAGOS) if now.tzinfo else now.replace(tzinfo=LAGOS)

def due_cutoff(now=None):
    now=local_now(now)
    deadline=now.replace(hour=13,minute=0,second=0,microsecond=0)
    return deadline.timestamp() if now>=deadline else None

def date_value(value):
    try:return date.fromisoformat(value)
    except (TypeError,ValueError):return None

def popularity(row):
    try:
        p=float(row.get("popularity") or 0)
        return p if math.isfinite(p) and p>=0 else 0.0
    except (TypeError,ValueError):return 0.0

def priority_key(row):
    # Public Digest ordering is literal TMDB popularity descending.
    # Unknown scores follow known ones, with stable deterministic ties.
    return (-popularity(row),str(row.get("title") or "").casefold(),str(row.get("sid") or row.get("tmdb") or ""))

def rank_sids(entries,sids):
    return sorted(dict.fromkeys(s for s in sids if s in entries),key=lambda s:priority_key(entries[s]))

def schedule_status(air_date,available,now=None,grace_hours=24):
    day=date_value(air_date)
    if day is None:return "unknown"
    if available:return "available"
    now=local_now(now)
    # Date-only schedules cannot establish the actual air time. Count the
    # grace period from the END of the provider's listed local calendar day.
    end=datetime.combine(day+timedelta(days=1),datetime.min.time(),LAGOS)
    if day>now.date():return "upcoming"
    if now<end:return "expected_today"
    return "missing" if now>=end+timedelta(hours=max(0,grace_hours)) else "awaiting"

def extract_episodes(tmdb,seasons,start,end):
    rows={}
    for season in seasons:
        for e in season.get("episodes",[]):
            d=date_value(e.get("air_date")); s=e.get("season_number"); n=e.get("episode_number")
            if d is None or not start<=d<=end or type(s) is not int or type(n) is not int or s<1 or n<1:continue
            key=(tmdb,s,n)
            row={"tmdb":tmdb,"season":s,"episode":n,"air_date":d.isoformat()}
            if key in rows and rows[key]!=row:raise ValueError("Conflicting provider episode dates")
            rows[key]=row
    return sorted(rows.values(),key=lambda r:(r["air_date"],r["season"],r["episode"]))

class TMDB:
    def __init__(self,session,token):
        self.session=session; self.token=token
        self.gate=asyncio.Semaphore(4)
        self.calls=0
    async def get(self,path,params=None):
        self.calls+=1
        if self.calls>750:raise RuntimeError("TMDB refresh request budget exceeded")
        async with self.gate:
            for attempt in range(3):
                async with self.session.get("https://api.themoviedb.org/3/"+path,params=params or {},
                    headers={"Authorization":"Bearer "+self.token,"Accept":"application/json"}) as response:
                    if response.status in (429,502,503,504):
                        if attempt==2:raise RuntimeError("TMDB temporarily unavailable")
                        try:delay=min(30,max(1,int(response.headers.get("Retry-After","2"))))
                        except ValueError:delay=2
                    elif response.status!=200:
                        raise RuntimeError("TMDB request failed: HTTP "+str(response.status))
                    else:return await response.json()
                await asyncio.sleep(delay)
        raise RuntimeError("TMDB refresh failed")

def is_anime(row):
    genres=set(row.get("genre_ids") or [g.get("id") for g in row.get("genres",[]) if isinstance(g,dict)])
    return 16 in genres and (row.get("original_language")=="ja" or "JP" in (row.get("origin_country") or [])) and not row.get("adult")


async def discover(api,now=None,pinned=(),anime_only=False):
    today=local_now(now).date(); start=today-timedelta(days=LOOKBACK); end=today+timedelta(days=LOOKAHEAD)
    candidates={}; trends={}; trending_rows={}; premieres={}
    pinned_ids=list(dict.fromkeys(x for x in pinned if type(x) is int and x>0))[:40]
    for window in ("day","week"):
        data=await api.get("trending/tv/"+window)
        for i,r in enumerate(data.get("results",[]),1):
            if type(r.get("id")) is int and not r.get("adult"):
                trends.setdefault(r["id"],{})[window]=i
                if relevant({**r,"trending":trends[r["id"]]}) and (not anime_only or is_anime(r)):trending_rows[r["id"]]=r
    for page in range(1,(3 if anime_only else MAX_PAGES)+1):
        data=await api.get("discover/tv",{"air_date.gte":start.isoformat(),"air_date.lte":end.isoformat(),
                    "sort_by":"popularity.desc","include_adult":"false","timezone":"Africa/Lagos","with_genres":"16" if anime_only else "|".join(map(str,sorted(SCRIPTED))),"page":page,**({"with_origin_country":"JP"} if anime_only else {})})
        for r in data.get("results",[]):
            if type(r.get("id")) is int and r["id"]>0 and not r.get("adult") and relevant(r) and (not anime_only or is_anime(r)):candidates[r["id"]]=r
        if page>=int(data.get("total_pages") or 1):break
    if not anime_only:
        # Separate premiere discovery prevents established long-running titles
        # from crowding new scripted shows out of the dated discovery pages.
        for page in (1,2):
            data=await api.get("discover/tv",{"first_air_date.gte":start.isoformat(),"first_air_date.lte":end.isoformat(),
                 "sort_by":"popularity.desc","include_adult":"false","with_genres":"|".join(map(str,sorted(SCRIPTED))),"page":page})
            for r in data.get("results",[]):
                if type(r.get("id")) is int and r["id"]>0 and not r.get("adult") and relevant(r):premieres[r["id"]]=r
            if page>=int(data.get("total_pages") or 1):break
    # Explicitly tracked productions are checked even outside the discovery pages.
    ids=list(pinned_ids)
    # The exceptions can be absent from scripted discover results.
    for title in (() if anime_only else ("The Graham Norton Show","Saturday Night Live","Beast Games")):
        found=await api.get("search/tv",{"query":title,"include_adult":"false"})
        match=next((r for r in found.get("results",[]) if str(r.get("name","")).casefold()==title.casefold() and type(r.get("id")) is int),None)
        if match and (title!="Beast Games" or match["id"] in VERIFIED_REALITY) and match["id"] not in ids:ids.append(match["id"])
    if anime_only:
        # Prioritize date-constrained discovery rather than older trending anime.
        ids += [r["id"] for r in sorted(candidates.values(),key=lambda r:(-popularity(r),r["id"])) if r["id"] not in ids]
        ids += [tid for tid in sorted(trending_rows,key=lambda tid:(-popularity(trending_rows[tid]),tid)) if tid not in ids]
    else:
        ids += [tid for tid in sorted(trending_rows,key=lambda tid:(min(trends[tid].values()),-popularity(trending_rows[tid]),tid)) if tid not in ids][:30]
        ids += [r["id"] for r in sorted(premieres.values(),key=priority_key) if r["id"] not in ids][:25]
        ids+= [r["id"] for r in sorted(candidates.values(),key=lambda r:(-popularity(r),r["id"])) if r["id"] not in ids]
    ids=ids[:60 if anime_only else MAX_SHOWS]
    async def details(tid):
        d=await api.get("tv/"+str(tid))
        if d.get("id")!=tid or d.get("adult") or not relevant({**d,"trending":trends.get(tid,{})}) or (anime_only and not is_anime(d)):return None
        season_ids=set()
        for k in ("last_episode_to_air","next_episode_to_air"):
            e=d.get(k) or {}; sn=e.get("season_number")
            if type(sn) is int and sn>0:season_ids.add(sn)
        for s in d.get("seasons") or []:
            sn=s.get("season_number"); day=date_value(s.get("air_date"))
            if type(sn) is int and sn>0 and day and start<=day<=end:season_ids.add(sn)
        if not season_ids and type(d.get("number_of_seasons")) is int and d["number_of_seasons"]>0:season_ids.add(d["number_of_seasons"])
        season_ids=set(sorted(season_ids,reverse=True)[:MAX_SEASONS])
        seasons=[]
        for sn in sorted(season_ids):
            seasons.append(await api.get(f"tv/{tid}/season/{sn}"))
        # TMDB sometimes exposes the just-aired/next episode in show details
        # before the season response is complete. Merge only exact numbered dates.
        known=extract_episodes(tid,[{"episodes":[d.get(k) or {} for k in ("last_episode_to_air","next_episode_to_air")]}],start,end)
        episodes=extract_episodes(tid,seasons,start,end)
        byslot={(r["season"],r["episode"]):r for r in episodes}
        for e in known:
            key=(e["season"],e["episode"])
            if key not in byslot:byslot[key]=e
        episodes=sorted(byslot.values(),key=lambda r:(r["air_date"],r["season"],r["episode"]))
        return {"tmdb":tid,"title":str(d.get("name") or "")[:150],"first_air_date":d.get("first_air_date"),
                "popularity":popularity(d),"votes":int(d.get("vote_count") or 0),
                "genre_ids":[g["id"] for g in d.get("genres",[]) if "id" in g],"type":d.get("type"),"trending":trends.get(tid,{}),"episodes":episodes,"pinned":tid in pinned_ids,
                "origin_country":d.get("origin_country") or [],"original_language":d.get("original_language"),"number_of_seasons":d.get("number_of_seasons"),"number_of_episodes":d.get("number_of_episodes")}
    rows=[]
    # Batch task creation too; the per-request semaphore limits concurrency.
    for i in range(0,len(ids),8):
        batch=await asyncio.gather(*(details(t) for t in ids[i:i+8]))
        rows.extend(r for r in batch if r is not None)
    return {"schema":1,"fetched_at":local_now(now).timestamp(),"start":start.isoformat(),"end":end.isoformat(),
            "shows":sorted(rows,key=priority_key),"source":"TMDB","request_count":api.calls}

async def fetch_schedule(now=None,pinned=(),token=None,anime_only=False):
    token=token or os.getenv("TMDB_READ_TOKEN","")
    if not token:raise RuntimeError("TMDB_READ_TOKEN is not configured")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        return await asyncio.wait_for(discover(TMDB(session,token),now,pinned,anime_only=anime_only),timeout=240)

async def catalogue_status(ctx,snapshot,now=None,grace_hours=24):
    """Only an exact verified metadata binding can prove local availability.
    New/unmapped productions are candidates for review, never falsely missing.
    """
    from series_metadata import registry,match
    from series_catalog import VIDEO_EXTS
    from schedule_identity import binding_matches
    seed=registry();extra=snapshot.get("bindings") or {}
    reverse={r["tmdb"]:sid for sid,r in seed.items()}
    for sid,b in extra.items():
        if sid not in seed and b["tmdb"] not in reverse:reverse[b["tmdb"]]=sid
    result=[]
    for show in snapshot.get("shows",[]):
        if not relevant(show):continue
        tid=show["tmdb"];sid=reverse.get(tid)
        episodes=show.get("episodes",[])
        if not episodes:continue
        doc=await ctx.series_catalog.get_show(sid) if sid else None
        verified=bool(doc and ((match(doc) or {}).get("tmdb")==tid or (sid not in seed and binding_matches(doc,extra.get(sid),tid))))
        slots=set()
        if verified:
            for season in sorted({e["season"] for e in episodes}):
                for f in await ctx.series_catalog.show_files(sid,season):
                    if f.kind=="episode" and not f.special and (f.ext or "").casefold() in VIDEO_EXTS:
                        slots.update((season,n) for n in f.episodes)
        for e in episodes:
            status=schedule_status(e["air_date"],(e["season"],e["episode"]) in slots,now,grace_hours)
            if not verified and status in ("missing","awaiting"):status="identity_review"
            result.append({**e,"sid":sid if verified else None,"title":show["title"],"popularity":show["popularity"],"status":status,
                           "active_season":any(s==e["season"] for s,_ in slots)})
    return sorted(result,key=lambda r:(priority_key(r),r["air_date"],r["season"],r["episode"]))

# Briefing curation only: this does not change the catalogue, search or public
# upload Digest ordering. Explicitly tracked productions override the filter.
BRIEFING_EXCLUDED={
    "running man","doraemon","kamen rider","good mythical morning","men on a mission",
    "how do you play","kbs drama special","jeopardy","critical role","wwe main event",
    "de slimste mens ter wereld","wer weiss denn sowas","al fondo hay sitio","a madrasta",
    "aibou tokyo detective duo","chibi maruko chan","soko stuttgart",
}

def briefing_rows(data,rows,now=None):
    from normalize import normalize
    from collections import defaultdict
    by=defaultdict(list)
    for r in rows:by[r["tmdb"]].append(r)
    selected=[]
    day=local_now(now).date()
    # Separate bounded popularity lane for current premieres, even if they
    # have not yet appeared in the top 20 trending or been indexed.
    premieres=[s for s in data.get("shows",[]) if (d:=date_value(s.get("first_air_date"))) and day-timedelta(days=LOOKBACK)<=d<=day+timedelta(days=LOOKAHEAD) and relevant(s) and any(r["season"]==1 and r["episode"]==1 for r in by[s["tmdb"]])]
    popular_premieres={s["tmdb"] for s in sorted(premieres,key=priority_key)[:20]}
    for show in data.get("shows",[]):
        tid=show["tmdb"];items=by[tid]
        if not items or not relevant(show):continue
        pinned=bool(show.get("pinned")) or normalize(show.get("title")) in EXCEPTIONS
        trend=show.get("trending") or {}
        rank=min((rank for rank in trend.values() if type(rank) is int and rank>0),default=999)
        trending=rank<=20
        premiere=tid in popular_premieres
        active=any(r.get("sid") and (r.get("status")=="available" or r.get("active_season")) for r in items)
        genres=set(show.get("genre_ids") or ())
        max_season=max((r["season"] for r in items),default=0)
        max_episode=max((r["episode"] for r in items),default=0)
        dates={r["air_date"] for r in items}
        high_volume=max_episode>200 or (len(dates)>6 and len(items)>8)
        if not pinned:
            if normalize(show.get("title")) in BRIEFING_EXCLUDED:continue
            if genres & UNSCRIPTED and normalize(show.get("title")) not in EXCEPTIONS and not competitive_reality(show):continue
            if high_volume:continue
            if max_season>15 and not (active and trending):continue
            if not (trending or active or premiere):continue
        for item in items:
            r=dict(item)
            st=schedule_status(r["air_date"],r.get("status")=="available",now)
            if not r.get("sid") and st in ("missing","awaiting"):st="identity_review"
            r["status"]=st
            r["premiere"]=premiere
            r["premiere_episode"]=premiere and r["season"]==1 and r["air_date"]==show.get("first_air_date")
            selected.append((not pinned,not premiere,rank,not active,r))
    selected.sort(key=lambda x:(x[:4],priority_key(x[4]),x[4]["air_date"],x[4]["season"],x[4]["episode"]))
    return [r for *_,r in selected]
