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
EXCLUDED_GENRES={10766,10767}  # Soap, Talk, even with Drama/Comedy
EXCLUDED_TITLES={"watch what happens live with andy cohen","the daily show",
                 "late night with seth meyers","jimmy kimmel live!","el hormiguero",
                 "the young and the restless","beyond the gates","eastenders",
                 "tomorrow is ours","ici tout commence"}

def relevant(row):
    title=str(row.get("name") or row.get("title") or "").strip().casefold()
    if title in EXCEPTIONS:return True
    if title in EXCLUDED_TITLES:return False
    genres=set(row.get("genre_ids") or [g.get("id") for g in row.get("genres",[]) if isinstance(g,dict)])
    if genres & EXCLUDED_GENRES:return False
    if str(row.get("type") or "").casefold() in {"talk show","soap opera"}:return False
    return not (genres & UNSCRIPTED and not genres & SCRIPTED)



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

async def discover(api,now=None,pinned=()):
    today=local_now(now).date(); start=today-timedelta(days=LOOKBACK); end=today+timedelta(days=LOOKAHEAD)
    candidates={}; trends={}; trending_rows={}
    pinned_ids=list(dict.fromkeys(x for x in pinned if type(x) is int and x>0))[:40]
    for window in ("day","week"):
        data=await api.get("trending/tv/"+window)
        for i,r in enumerate(data.get("results",[]),1):
            if type(r.get("id")) is int and not r.get("adult"):
                trends.setdefault(r["id"],{})[window]=i
                if relevant(r):trending_rows[r["id"]]=r
    for page in range(1,MAX_PAGES+1):
        data=await api.get("discover/tv",{"air_date.gte":start.isoformat(),"air_date.lte":end.isoformat(),
                    "sort_by":"popularity.desc","include_adult":"false","timezone":"Africa/Lagos","with_genres":"|".join(map(str,sorted(SCRIPTED))),"page":page})
        for r in data.get("results",[]):
            if type(r.get("id")) is int and r["id"]>0 and not r.get("adult") and relevant(r):candidates[r["id"]]=r
        if page>=int(data.get("total_pages") or 1):break
    # Explicitly tracked productions are checked even outside the discovery pages.
    ids=list(pinned_ids)
    # The exceptions can be absent from scripted discover results.
    for title in ("The Graham Norton Show","Saturday Night Live"):
        found=await api.get("search/tv",{"query":title,"include_adult":"false"})
        match=next((r for r in found.get("results",[]) if str(r.get("name","")).casefold()==title.casefold() and type(r.get("id")) is int),None)
        if match and match["id"] not in ids:ids.append(match["id"])
    ids += [tid for tid in sorted(trending_rows,key=lambda tid:(min(trends[tid].values()),-popularity(trending_rows[tid]),tid)) if tid not in ids][:30]
    ids+= [r["id"] for r in sorted(candidates.values(),key=lambda r:(-popularity(r),r["id"])) if r["id"] not in ids]
    ids=ids[:MAX_SHOWS]
    async def details(tid):
        d=await api.get("tv/"+str(tid))
        if d.get("id")!=tid or d.get("adult") or not relevant(d):return None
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
        episodes=extract_episodes(tid,seasons,start,end)
        return {"tmdb":tid,"title":str(d.get("name") or "")[:150],"first_air_date":d.get("first_air_date"),
                "popularity":popularity(d),"votes":int(d.get("vote_count") or 0),
                "genre_ids":[g["id"] for g in d.get("genres",[]) if "id" in g],"type":d.get("type"),"trending":trends.get(tid,{}),"episodes":episodes,"pinned":tid in pinned_ids}
    rows=[]
    # Batch task creation too; the per-request semaphore limits concurrency.
    for i in range(0,len(ids),8):
        batch=await asyncio.gather(*(details(t) for t in ids[i:i+8]))
        rows.extend(r for r in batch if r is not None)
    return {"schema":1,"fetched_at":local_now(now).timestamp(),"start":start.isoformat(),"end":end.isoformat(),
            "shows":sorted(rows,key=priority_key),"source":"TMDB","request_count":api.calls}

async def fetch_schedule(now=None,pinned=(),token=None):
    token=token or os.getenv("TMDB_READ_TOKEN","")
    if not token:raise RuntimeError("TMDB_READ_TOKEN is not configured")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        return await asyncio.wait_for(discover(TMDB(session,token),now,pinned),timeout=240)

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
            result.append({**e,"sid":sid if verified else None,"title":show["title"],"popularity":show["popularity"],"status":status})
    return sorted(result,key=lambda r:(priority_key(r),r["air_date"],r["season"],r["episode"]))
