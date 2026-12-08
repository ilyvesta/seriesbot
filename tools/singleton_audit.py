#!/usr/bin/env python3
"""Singleton investigation only. No database mutations, no repair or ingestion imports.
Reports exact metadata matches separately from title-only/segment candidates."""
from collections import Counter, defaultdict
from pathlib import Path
import json, os, re, sys, time, urllib.error, urllib.request, urllib.parse
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import MongoClient
from normalize import normalize, core_key
from tools.identity_audit import TMDB
LEAD=re.compile(r"^\s*(?:S(?P<s>\d{1,2})[ ._-]*E(?P<e>\d{1,4})|(?P<sx>\d{1,2})x(?P<ex>\d{1,4})|E(?:P(?:ISODE)?)?[ ._-]*(?P<ea>\d{1,4}))(?=[ ._-]|E\d)",re.I)
TECH=re.compile(r"(?:^|[ ._-])(?:\d{3,4}p|[xh]26[45]|HEVC|WEB(?:[ ._-]?DL|Rip)?|BluRay|HDTV|DVD(?:Rip)?|AAC|DDP|NF|AMZN|10bit|8bit)(?=$|[ ._-])",re.I)
NONMEDIA={"txt","nfo","db","eac3","flac"}
# Independently identified parent candidates; intervals are search hints, not permissions to move any file.
HINTS=[
 (-1002019316808,990798,991270,"The Simpsons"),
 (-1004363838987,381220,381271,"Dino Ranch"),
 (-1004363838987,379096,379134,"Breadwinners"),
 (-1004363838987,378899,378936,"Breadwinners"),
 (-1004363838987,380502,380542,"Kamp Koral: SpongeBob's Under Years"),
 (-1004363838987,384370,384406,"The Casagrandes"),
 (-1004363838987,379060,379087,"Bugs Bunny Builders"),
 (-1004363838987,384029,384076,"Marvel's Spidey and His Amazing Friends"),
 (-1004363838987,384106,384143,"Marvel's Spidey and His Amazing Friends"),
 (-1004363838987,162223,162252,"Lost in Space"),
 (-1002019316808,967276,967299,"Parks and Recreation"),
 (-1002019316808,968363,968386,"Shaun the Sheep"),
]
LOCAL_ALIASES={"Kamp Koral: SpongeBob's Under Years":["Kamp Koral"],"Marvel's Spidey and His Amazing Friends":["Spidey and His Amazing Friends","Marvels Spidey and His Amazing Friends"]}
def key(t): return core_key(normalize(t))
def chunks(rows,n=400):
    for i in range(0,len(rows),n): yield rows[i:i+n]
def leading(d):
    m=LEAD.match(d.get("name",""))
    if not m: return None
    tail=re.sub(r"\.[a-zA-Z0-9]{2,5}$","",d["name"][m.end():]).strip(" ._-")
    # Multiple episode markers or segment parts cannot use single-episode mapping.
    if re.match(r"^(?:E\d|P\d|[-–]\s*\d)",tail,re.I): return None
    tail=TECH.split(tail,maxsplit=1)[0].strip(" ._-")
    tail=re.sub(r"\s*[ ._-]*(?:19|20)\d{2}$","",tail)
    title=normalize(tail)
    if not title: return None
    return int(m["s"] or m["sx"] or 0),int(m["e"] or m["ex"] or m["ea"]),title
def collect_runs(rows):
    out=[]; current=[]
    for d in sorted(rows,key=lambda d:(d.get("channel",0),d.get("message_id",0))):
        p=current[-1] if current else None
        if (p and p["channel"]==d["channel"] and 0<d["message_id"]-p["message_id"]<=3
            and p.get("season")==d.get("season") and len(p.get("episodes",[]))==len(d.get("episodes",[]))==1
            and d["episodes"][0]==p["episodes"][0]+1):
            current.append(d)
        else:
            if len(current)>=3: out.append(current)
            current=[d]
    if len(current)>=3: out.append(current)
    return out
def main():
    uris=[os.environ["SERIES_MONGO_URI"],os.environ["SERIES_MONGO_URI_2"]]
    names=[os.getenv("SERIES_DB") or "seriesbot",os.getenv("SERIES_DB_2") or os.getenv("SERIES_DB") or "seriesbot"]
    clients=[MongoClient(u,serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for u in uris]
    dbs=[c[n] for c,n in zip(clients,names)]
    shows={}
    for db in dbs:
        for d in db.series_shows.find({},{"title":1,"key":1,"year":1,"count":1,"manual_title":1},batch_size=500):
            if d["_id"] in shows: raise RuntimeError("Duplicate show ID in federation")
            shows[d["_id"]]=d
    singles={i for i,d in shows.items() if d.get("count")==1}
    files=defaultdict(list)
    for db in dbs:
        for ids in chunks(sorted(singles)):
            for d in db.series_files.find({"sid":{"$in":ids}},{"sid":1,"show":1,"name":1,"caption":1,"ext":1,"kind":1,"season":1,"episodes":1,"year":1,"special":1,"special_label":1,"part":1,"adopted":1,"manual_title":1,"channel":1,"message_id":1},batch_size=500):
                files[d["sid"]].append(d)
    valid=[v[0] for v in files.values() if len(v)==1]
    counts=Counter(singletons=len(singles),single_file_snapshot=len(valid),snapshot_missing_or_changed=len(singles)-len(valid))
    bykey=defaultdict(list); compact=defaultdict(list)
    for d in shows.values():
        bykey[key(d["title"])].append(d)
        compact[key(d["title"]).replace(" ","")].append(d)
    report=[]; candidate_titles=Counter()
    for d in valid:
        s=shows[d["sid"]]
        parents=[p for p in bykey[key(s["title"])] if p["_id"]!=d["sid"] and p["count"]>1]
        compatible=[p for p in parents if not s.get("year") or not p.get("year") or s["year"]==p["year"]]
        compact_parents=[p for p in compact[key(s["title"]).replace(" ","")] if p["_id"]!=s["_id"] and p["count"]>1 and key(p["title"])!=key(s["title"])]
        if parents: counts["same_title_multi_parent"]+=1
        if len(compatible)==1: counts["unique_compatible_same_title"]+=1
        if compact_parents: counts["compact_title_candidate"]+=1
        if str(d.get("ext","")).lower() in NONMEDIA: counts["nonmedia_extension"]+=1
        if LEAD.match(d.get("name","")): counts["leading_marker"]+=1
        report.append({"sid":d["sid"],"uid":d["_id"],"title":s["title"],"year":s.get("year"),"filename":d["name"],"season":d.get("season"),"episodes":d.get("episodes"),"same_title_candidates":[p["_id"] for p in compatible],"compact_candidates":[p["_id"] for p in compact_parents],"nonmedia_extension":str(d.get("ext","")).lower() in NONMEDIA,"manual_or_adopted":bool(s.get("manual_title") or d.get("manual_title") or d.get("adopted"))})
    runs=collect_runs([d for d in valid if LEAD.match(d.get("name",""))])
    counts["runs"]=len(runs); counts["run_files"]=sum(map(len,runs))
    print("SINGLETON_SNAPSHOT "+json.dumps(dict(counts)),flush=True)
    # Gather neighbors with one bounded query per run per physical database.
    # Nearby parent suggestions are not evidence of the singleton's title.
    run_reports=[]; byuid={d["_id"]:d for d in valid}
    for i,run in enumerate(runs):
        ch=run[0]["channel"]; lo=run[0]["message_id"]; hi=run[-1]["message_id"]
        neighbors=Counter()
        for db in dbs:
            for x in db.series_files.find({"channel":ch,"message_id":{"$gte":lo-12,"$lte":hi+12}},{"sid":1,"show":1,"name":1,"message_id":1}).limit(200):
                p=shows.get(x["sid"])
                if p and p.get("count",0)>1 and not LEAD.match(x.get("name","")):
                    if key(p["title"]) and key(p["title"]) in key(x.get("name","")):
                        neighbors[p["title"]]+=1
        hinted=[t for c,a,b,t in HINTS if ch==c and lo>=a and hi<=b]
        candidates=list(dict.fromkeys(hinted+[t for t,n in neighbors.most_common(4) if n>=2]))
        for t in candidates: candidate_titles[t]+=len(run)
        run_reports.append({"channel":ch,"first":lo,"last":hi,"files":[d["_id"] for d in run],"season":run[0].get("season"),"episodes":[run[0]["episodes"][0],run[-1]["episodes"][-1]],"examples":[d["name"] for d in run[:3]],"candidate_parents":candidates,"neighbor_counts":dict(neighbors)})
        if (i+1)%50==0: print("SINGLETON_RUN_PROGRESS "+str(i+1)+"/"+str(len(runs)),flush=True)
    print("SINGLETON_NEIGHBORS "+json.dumps({"runs_with_candidates":sum(bool(r["candidate_parents"]) for r in run_reports),"files_in_runs_with_candidates":sum(len(r["files"]) for r in run_reports if r["candidate_parents"]),"distinct_candidate_titles":len(candidate_titles),"top":candidate_titles.most_common(15)}),flush=True)
    # Metadata verification is bounded and uses existing TMDB credentials off-host.
    tmdb=TMDB(os.environ["TMDB_READ_TOKEN"],500)
    search_cache={}; details_cache={}; matched=[]; other=[]; errors=Counter(); visited=0
    # Prioritize known candidate parents, then large runs. Explicit season only for repair-grade evidence.
    run_reports.sort(key=lambda r:(not any(t in [h[3] for h in HINTS] for t in r["candidate_parents"]),-len(r["files"])))
    for r in run_reports:
        if not r["candidate_parents"]: continue
        if tmdb.calls>=470: break
        proofs=defaultdict(list); weak=defaultdict(list)
        for t in r["candidate_parents"][:3]:
            try:
                if t not in search_cache: search_cache[t]=tmdb.search(t) or []
                options=search_cache[t]
                for c in options:
                    ident=c["id"]
                    # Season 0 in the catalogue normally means absolute numbering, not TMDB specials.
                    # Only identify parent titles for these records; do not propose season or episode rewrites.
                    if r["season"]>0:
                        seasons=[r["season"]]
                    else:
                        if ident not in details_cache: details_cache[ident]=tmdb.get("tv/"+str(ident),{"language":"en-US"})
                        seasons=[s["season_number"] for s in details_cache[ident].get("seasons",[]) if 1<=s.get("season_number",0)<=8][:8]
                    local=[p for title in [t]+LOCAL_ALIASES.get(t,[]) for p in bykey[key(title)] if not p.get("manual_title")]
                    for s in seasons:
                        episodes=tmdb.season(ident,s)
                        for uid in r["files"]:
                            d=byuid[uid]; parsed=leading(d)
                            if not parsed or d.get("adopted") or d.get("manual_title") or d.get("part") or d.get("special") or d.get("kind")!="episode": continue
                            season,ep,tail=parsed
                            if d.get("episodes")!=[ep] or d.get("season")!=season: continue
                            if len(tail)<5: continue
                            if season>0:
                                official=episodes.get(ep)
                                if official and tail==official[0]:
                                    proofs[(t,ident,s)].append((uid,ep,tail,local,c))
                            else:
                                for en,(official,air) in episodes.items():
                                    if tail==official: weak[(t,ident,s)].append((uid,ep,en,tail))
            except urllib.error.HTTPError as e:
                if e.code in (401,403): raise RuntimeError("TMDB authorization failed") from None
                errors[str(e.code)]+=1
                if e.code==429: break
            except (RuntimeError,urllib.error.URLError,TimeoutError,ValueError,KeyError) as e:
                errors[type(e).__name__]+=1
        for (t,ident,s),rows in proofs.items():
            # A run needs multiple exact independently named episodes, not a single coincidence.
            if len({x[1] for x in rows})<2: continue
            competing={uid for k,v in proofs.items() if k!=(t,ident,s) for uid,*_ in v}
            for uid,ep,tail,local,c in rows:
                if uid in competing: continue
                premiere=str(c.get("first_air_date") or "")[:4]
                viable=[p for p in local if p.get("count",0)>1 and (not p.get("year") or str(p["year"])==premiere)]
                d=byuid[uid]
                if len(viable)==1:
                    matched.append({"uid":uid,"source_sid":d["sid"],"candidate_parent_sid":viable[0]["_id"],"parent":t,"tmdb_id":ident,"season":s,"episode":ep,"title":tail,"run_first":r["first"],"destination_year":viable[0].get("year")})
                else:
                    other.append({"uid":uid,"parent":t,"tmdb_id":ident,"season":s,"episode":ep,"reason":"destination_missing_or_ambiguous"})
        for (t,ident,s),rows in weak.items():
            if len({x[0] for x in rows})>=2:
                r.setdefault("absolute_parent_evidence",[]).append({"title":t,"tmdb_id":ident,"metadata_season":s,"matched_titles":len({x[0] for x in rows}),"same_episode_number":sum(x[1]==x[2] for x in rows)})
        visited+=1
        if visited%10==0: print("SINGLETON_METADATA_PROGRESS "+json.dumps({"runs":visited,"exact_matches":len(matched),"requests":tmdb.calls}),flush=True)
    unique={x["uid"]:x for x in matched}
    ambiguous={uid for uid in unique if len({(x["candidate_parent_sid"],x["season"],x["episode"]) for x in matched if x["uid"]==uid})>1}
    exact=[x for uid,x in unique.items() if uid not in ambiguous]
    result={"snapshot":dict(counts),"run_count":len(runs),"run_candidates":sum(bool(r["candidate_parents"]) for r in run_reports),"metadata_runs_examined":visited,"tmdb_requests":tmdb.calls,"metadata_errors":dict(errors),"exact_episode_candidates":len(exact),"parent_counts":dict(Counter(x["parent"] for x in exact)),"absolute_runs_with_parent_evidence":sum(bool(r.get("absolute_parent_evidence")) for r in run_reports),"absolute_files_in_such_runs":sum(len(r["files"]) for r in run_reports if r.get("absolute_parent_evidence"))}
    Path("singleton-audit").mkdir(exist_ok=True)
    for name,data in [("summary",result),("singletons",report),("runs",run_reports),("exact-episode-candidates",exact),("other-metadata-matches",other)]:
        Path("singleton-audit",name+".json").write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8")
    print("SINGLETON_COMPLETE "+json.dumps(result),flush=True)
if __name__=="__main__": main()
