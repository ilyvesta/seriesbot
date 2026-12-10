#!/usr/bin/env python3
"""Read-only unique-production audit. Exact titles, exhaustive bounded TMDB
search, independent TVmaze check, every stored episode position validated.
No episode-title requirement. No write-ready mapping or mutation."""
from collections import Counter,defaultdict
from pathlib import Path
import os,sys,re,json,time,hashlib,urllib.request,urllib.parse,urllib.error
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import MongoClient
from normalize import normalize,core_key
from tools.identity_audit import TMDB
from alias_integrity import analyze,ACTIVE_KEY
from series_parse import parse_series
from series_catalog import _strip_custom_promos
from tools.singleton_audit import chunks
from identity175 import sid

VIDEO={"mkv","mp4","avi","webm","mov","m4v","mpg","mpeg","wmv","3gp","ts","flv"}
MOVIE=re.compile(r"(?i)(?:^|[\s._-])(?:movie|film|ova|special|deleted[ ._-]scenes|behind[ ._-]the[ ._-]scenes|trailer|bonus)(?:[\s._-]|$)")
def year(v):
    v=str(v or "")[:4];return int(v) if v.isdigit() and 1888<=int(v)<=2100 else None
def key(t):return core_key(normalize(t))
def main():
    dbs=[MongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000)[os.getenv(n) or os.getenv("SERIES_DB") or "seriesbot"] for k,n in (("SERIES_MONGO_URI","SERIES_DB"),("SERIES_MONGO_URI_2","SERIES_DB_2"))]
    shows={};bykey=defaultdict(list);aliases=[];manual=set();promos=set()
    for db in dbs:
        for d in db.series_shows.find({},{"title":1,"year":1,"count":1,"manual_title":1},batch_size=500):
            if d["_id"] in shows:raise RuntimeError("Duplicate identity")
            shows[d["_id"]]=d;bykey[key(d["title"])].append(d)
        aliases.extend(db.series_show_aliases.find({},{"sid":1,"updated":1}))
        if db.series_maintenance.find_one({"_id":ACTIVE_KEY}):raise RuntimeError("Active alias quarantine")
        cfg=db.settings.find_one({"_id":"main"},{"manual_title_overrides":1,"series_promos":1}) or {}
        manual.update((cfg.get("manual_title_overrides") or {}).keys());promos.update(cfg.get("series_promos") or [])
    redirects,bad,_=analyze(aliases,shows)
    groups=[(k,v) for k,v in bykey.items() if len(v)>1 and any(x.get("year") is None for x in v) and any(x.get("year") is not None for x in v)]
    prior=json.loads(Path("prior-audit/candidate-mappings.json").read_text())
    if len(prior)!=320 or any(r.get("status")!="unique_production_candidate" for r in prior):raise RuntimeError("Unexpected original candidate list")
    old={r["key"]:r for r in prior}
    if len(old)!=320:raise RuntimeError("Repeated candidate key")
    bygroup=dict(groups)
    groups=[(k,bygroup.get(k,[])) for k in old]
    groups.sort(key=lambda item:item[0])
    print("YEAR_AUDIT_SNAPSHOT "+json.dumps({"groups":len(groups),"files":sum(d["count"] for k,v in groups for d in v),"singletons":sum(d["count"]==1 for k,v in groups for d in v)}),flush=True)
    tm=TMDB(os.environ["TMDB_READ_TOKEN"],14000);tv_calls=0;errors=Counter();result=[];stats=Counter()
    def tv(path):
        nonlocal tv_calls
        if tv_calls>=5000:raise RuntimeError("TVmaze budget")
        tv_calls+=1;time.sleep(.6)
        with urllib.request.urlopen(urllib.request.Request("https://api.tvmaze.com/"+path,headers={"User-Agent":"SeriesBot catalogue verification"}),timeout=20) as r:raw=r.read(8*1024*1024+1)
        if len(raw)>8*1024*1024:raise RuntimeError("TVmaze response too large")
        return json.loads(raw)
    def tm_search(title):
        exact={}
        for p in range(1,9):
            r=tm.get("search/tv",{"query":title,"language":"en-US","include_adult":"false","page":p})
            total=r.get("total_pages",1)
            if total>8:return None
            for x in r.get("results",[]):
                if normalize(title) in (normalize(x.get("name")),normalize(x.get("original_name"))):exact[x["id"]]=x
            if p>=total:break
        return list(exact.values())
    def evaluate(k,ds):
        row={"key":k,"identities":ds}
        def done(status,**kw):return {**row,"status":status,**kw}
        if len(ds)!=2 or len({d.get("year") for d in ds})!=2:return done("multiple_local_editions")
        a,b=sorted(ds,key=lambda x:x.get("year") or 0)
        prev=old[k]
        if a["_id"]!=prev.get("source_sid") or b["_id"]!=prev.get("target_sid"):return done("identity_changed")
        if a.get("year") is not None or type(b.get("year")) is not int:return done("incompatible_local_year")
        if normalize(a["title"])!=normalize(b["title"]):return done("different_exact_titles")
        if any(d.get("manual_title") or d["_id"] in manual or d["_id"] in bad or redirects.get(d["_id"],d["_id"])!=d["_id"] for d in ds):return done("protected_identity")
        if any(d["_id"]!=sid(d["title"],d.get("year")) for d in ds):return done("noncanonical_sid")
        title=b["title"];y=b["year"]
        ts=tm_search(title)
        if ts is None:return done("external_search_not_exhaustive")
        ids=[{"id":x["id"],"name":x.get("name"),"original_name":x.get("original_name"),"year":year(x.get("first_air_date"))} for x in ts]
        row["tmdb_candidates"]=ids
        if len(ts)!=1:return done("no_tmdb_exact_match" if not ts else "multiple_tmdb_productions")
        m=ts[0]
        if year(m.get("first_air_date"))!=y:return done("premiere_year_conflict")
        if m["id"]!=prev.get("tmdb_id"):return done("external_identity_changed")
        v=tv("search/shows?q="+urllib.parse.quote(title))
        tvm=[x["show"] for x in v if normalize(x["show"].get("name"))==normalize(title)]
        row["tvmaze_candidates"]=[{"id":x["id"],"name":x["name"],"year":year(x.get("premiered"))} for x in tvm]
        if len(tvm)!=1 or year(tvm[0].get("premiered"))!=y:return done("tvmaze_missing_or_ambiguous_or_year_conflict")
        if tvm[0]["id"]!=prev.get("tvmaze_id"):return done("external_identity_changed")
        md=tm.get(f"tv/{m['id']}",{"language":"en-US"})
        if year(md.get("first_air_date"))!=y or normalize(title) not in (normalize(md.get("name")),normalize(md.get("original_name"))):return done("tmdb_details_conflict")
        tm_bounds={s["season_number"]:int(s.get("episode_count") or 0) for s in md.get("seasons",[]) if s["season_number"]>0}
        tve=tv(f"shows/{tvm[0]['id']}/episodes")
        tv_positions={(e["season"],e["number"]) for e in tve if type(e.get("season")) is int and type(e.get("number")) is int and e["season"]>0 and e["number"]>0}
        problems=Counter();n=0;positions={a["_id"]:set(),b["_id"]:set()};examples=[];proof={a["_id"]:[],b["_id"]:[]}
        for d in ds:
            actual=0
            for cluster,db in enumerate(dbs):
                for f in db.series_files.find({"sid":d["_id"]},batch_size=400):
                    n+=1;actual+=1;reason=None
                    se=f.get("season");eps=f.get("episodes") or [];fn=f.get("name") or "";cap=f.get("caption") or ""
                    if f.get("adopted") or f.get("manual_title"):reason="protected_file"
                    elif f.get("kind")!="episode" or f.get("special") or f.get("part") or f.get("absolute") or type(se) is not int or se<1 or not eps:reason="nonstandard_numbering_or_pack"
                    elif str(f.get("ext") or "").lower() not in VIDEO:reason="nonvideo"
                    elif MOVIE.search(fn) or MOVIE.search(cap[:500]):reason="movie_or_special_marker"
                    elif any(type(e) is not int or e<1 or e>tm_bounds.get(se,0) or (se,e) not in tv_positions for e in eps):reason="numbering_outside_provider_agreement"
                    else:
                        # Every raw filename independently names the exact
                        # series and agrees with stored numbering. No requirement
                        # for episode-title words or caption presence.
                        p=parse_series(_strip_custom_promos(fn,promos))
                        if p.kind!="episode" or normalize(p.show)!=normalize(title) or p.season!=se or list(p.episodes)!=eps or p.special or p.part:reason="filename_identity_or_number_conflict"
                        elif p.year and p.year!=y:reason="explicit_filename_year_conflict"
                        if not reason and cap:
                            cp=parse_series(_strip_custom_promos(cap,promos))
                            if cp.kind=="episode" and cp.show and (cp.explicit or cp.uploader):
                                if normalize(cp.show)!=normalize(title) or cp.season!=se or list(cp.episodes)!=eps or (cp.year and cp.year!=y):reason="explicit_caption_conflict"
                    if reason:
                        problems[reason]+=1
                        if len(examples)<5:examples.append({"uid":f["_id"],"filename":fn,"reason":reason})
                    else:
                        positions[d["_id"]].update((se,e) for e in eps)
                        digest=hashlib.sha256(json.dumps(f,sort_keys=True,ensure_ascii=False,default=str,separators=(",",":")).encode()).hexdigest()
                        proof[d["_id"]].append({"uid":f["_id"],"cluster":cluster,"sha256":digest})
            if actual!=d["count"]:problems["count_changed"]+=1
        row.update({"files_examined":n,"positions":{k:len(v) for k,v in positions.items()},"shared_positions":len(positions[a["_id"]]&positions[b["_id"]]),"tmdb_id":m["id"],"tvmaze_id":tvm[0]["id"],"problems":dict(problems),"examples":examples})
        if problems or not all(positions.values()):return done("file_evidence_hold")
        # This is a production-uniqueness candidate, not proof of identity.
        # Prefer dated canonical target, even if source is larger; estimate
        # number of writes and flag user references and inbound aliases.
        user_refs=Counter()
        for db in dbs:
            for c,f in [("series_watchlists","sids"),("series_progress","sid"),("requests","sid"),("series_movies","sid")]:
                for d in ds:
                    nref=db[c].count_documents({f:d["_id"]})
                    if nref:user_refs[c]+=nref
        incoming=sum(r.get("sid")==a["_id"] and r["_id"]!=a["_id"] for r in aliases)
        if any(len({f["uid"] for f in entries})!=len(entries) for entries in proof.values()):return done("duplicate_uid_across_clusters")
        row["snapshot"]=proof
        return done("unique_production_candidate",source_sid=a["_id"],target_sid=b["_id"],source_files=a["count"],singleton_reduction=int(a["count"]==1)+int(b["count"]==1),user_references=dict(user_refs),incoming_aliases=incoming,requires_review=True)
    output=Path("year-revalidation");output.mkdir(exist_ok=True)
    for i,(k,ds) in enumerate(groups):
        if tm.calls>=13900 or tv_calls>=4900:break
        try:r=evaluate(k,ds)
        except (OSError,ValueError,RuntimeError,KeyError,TimeoutError) as exc:
            errors[type(exc).__name__]+=1;r={"key":k,"identities":ds,"status":"lookup_or_validation_error","error_type":type(exc).__name__}
            if isinstance(exc,urllib.error.HTTPError) and exc.code==429:time.sleep(15)
        result.append(r);stats[r["status"]]+=1
        if (i+1)%50==0:
            print("YEAR_AUDIT_PROGRESS "+json.dumps({"processed":i+1,"total":len(groups),"candidates":stats["unique_production_candidate"],"tmdb":tm.calls,"tvmaze":tv_calls,"errors":dict(errors)}),flush=True)
            (output/"checkpoint.json").write_text(json.dumps(result,ensure_ascii=False,default=str))
    candidates=[r for r in result if r["status"]=="unique_production_candidate"]
    summary={"groups":len(groups),"processed":len(result),"unprocessed":len(groups)-len(result),"statuses":dict(stats),"candidate_identities":len(candidates),"files_to_move_if_dated_target":sum(r["source_files"] for r in candidates),"potential_singleton_reduction":sum(r["singleton_reduction"] for r in candidates),"candidates_with_user_references":sum(bool(r["user_references"]) for r in candidates),"candidates_with_incoming_alias":sum(bool(r["incoming_aliases"]) for r in candidates),"tmdb_requests":tm.calls,"tvmaze_requests":tv_calls,"errors":dict(errors),"database_writes":0,"approved":False,"previous_candidates":320,"simple_candidates":sum(not r["user_references"] and not r["incoming_aliases"] for r in candidates),"changed_or_held":len(groups)-len(candidates)}
    for name,data in [("summary",summary),("all-groups",result),("candidate-mappings",candidates)]:
        (output/(name+".json")).write_text(json.dumps(data,ensure_ascii=False,indent=2,default=str))
    print("YEAR_AUDIT_COMPLETE "+json.dumps(summary),flush=True)
if __name__=="__main__":main()
