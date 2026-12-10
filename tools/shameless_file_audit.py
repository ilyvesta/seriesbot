"""Read-only file-level audit of the mixed Shameless catalogue identities."""
import json,os,sys,re,hashlib,urllib.request,urllib.parse,time
from collections import Counter
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import MongoClient
from tools.identity_audit import TMDB
from normalize import normalize
from series_parse import parse_series
from series_catalog import _strip_custom_promos
TARGET="a9878dabd97e"
SOURCES=("e8b2f8999b95","df7202768245")
ALL=(*SOURCES,TARGET)
def year(x):return str(x or "")[:4]
def digest(x):return hashlib.sha256(json.dumps(x,sort_keys=True,ensure_ascii=False,default=str,separators=(",",":")).encode()).hexdigest()
def tv(path):
    time.sleep(.6)
    with urllib.request.urlopen(urllib.request.Request("https://api.tvmaze.com/"+path,headers={"User-Agent":"SeriesBot catalogue validation"}),timeout=20) as r:return json.loads(r.read(8*1024*1024))
def main():
    dbs=[MongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000)[os.getenv(n) or os.getenv("SERIES_DB") or "seriesbot"] for k,n in (("SERIES_MONGO_URI","SERIES_DB"),("SERIES_MONGO_URI_2","SERIES_DB_2"))]
    tm=TMDB(os.environ["TMDB_READ_TOKEN"],100)
    def production(premiere,country):
        matches={}
        for page in range(1,9):
            data=tm.get("search/tv",{"query":"Shameless","first_air_date_year":premiere,"language":"en-US","include_adult":"false","page":page})
            if data.get("total_pages",1)>8:raise RuntimeError("Too many year-filtered provider pages")
            for row in data.get("results",[]):
                if normalize(row.get("name"))=="shameless" and year(row.get("first_air_date"))==str(premiere) and country in (row.get("origin_country") or []):matches[row["id"]]=row
            if page>=data.get("total_pages",1):break
        if len(matches)!=1:raise RuntimeError(f"Nonunique {premiere} {country} provider identity: {len(matches)} matches")
        return next(iter(matches.values()))
    us=production(2011,"US");uk=production(2004,"GB")
    candidates=[r["show"] for r in tv("search/shows?q=Shameless") if normalize(r["show"].get("name"))=="shameless"]
    maze=[r for r in candidates if year(r.get("premiered"))=="2011" and ((r.get("network") or {}).get("country") or {}).get("code")=="US"]
    if len(maze)!=1:raise RuntimeError("TVmaze US identity not unique")
    maze=maze[0]
    tv_eps={(e["season"],e["number"]):normalize(e.get("name")) for e in tv(f"shows/{maze['id']}/episodes") if e.get("season") and e.get("number")}
    details=tm.get(f"tv/{us['id']}",{"language":"en-US"})
    if details.get("id")!=us["id"] or year(details.get("first_air_date"))!="2011":raise RuntimeError("TMDB detail mismatch")
    us_seasons={int(s["season_number"]):int(s.get("episode_count",0)) for s in details.get("seasons",[]) if s["season_number"]>0}
    shows={};promos=set();manual=set()
    for db in dbs:
        for d in db.series_shows.find({"_id":{"$in":list(ALL)}}):
            if d["_id"] in shows:raise RuntimeError("Repeated show identity")
            shows[d["_id"]]=d
        cfg=db.settings.find_one({"_id":"main"},{"manual_title_overrides":1,"series_promos":1}) or {}
        promos.update(cfg.get("series_promos") or []);manual.update((cfg.get("manual_title_overrides") or {}).keys())
    if set(shows)!=set(ALL) or shows[TARGET].get("year")!=2011:raise RuntimeError("Local identities changed")
    counts=Counter();per=Counter();result=[];seen=set()
    for cluster,db in enumerate(dbs):
        for f in db.series_files.find({"sid":{"$in":list(ALL)}},batch_size=300):
            sid=f["sid"];per[sid]+=1
            uid=f["_id"];reason="hold";p=None
            if uid in seen:raise RuntimeError("Repeated file UID across clusters")
            seen.add(uid)
            name=f.get("name") or "";cap=f.get("caption") or "";season=f.get("season");eps=f.get("episodes") or []
            if sid in manual or shows[sid].get("manual_title") or f.get("adopted") or f.get("manual_title"):reason="protected"
            elif f.get("kind")!="episode" or f.get("absolute") or f.get("special") or f.get("part") or type(season) is not int or season<1 or not eps:reason="nonstandard"
            elif any(type(e) is not int or e<1 or e>us_seasons.get(season,0) or (season,e) not in tv_eps for e in eps):reason="outside_us_numbering"
            else:
                p=parse_series(_strip_custom_promos(name,promos))
                title=normalize(p.show)
                if p.kind!="episode" or p.season!=season or list(p.episodes)!=eps or p.special or p.part:reason="filename_numbering_conflict"
                elif title not in ("shameless","shameless us"):reason="different_filename_title"
                elif p.year and p.year!=2011:reason="filename_year_conflict"
                else:
                    cp=parse_series(_strip_custom_promos(cap,promos)) if cap else None
                    if cp and cp.kind=="episode" and cp.show and (cp.explicit or cp.uploader) and (normalize(cp.show) not in ("shameless","shameless us") or cp.season!=season or list(cp.episodes)!=eps or (cp.year and cp.year!=2011)):reason="caption_conflict"
                    elif title=="shameless us" or p.year==2011:reason="explicit_us_verified"
                    elif len(eps)==1 and p.ep_title:
                        e=eps[0];name_key=normalize(p.ep_title);a=tm.season(us["id"],season).get(e);b=tm.season(uk["id"],season).get(e)
                        if a and name_key==a[0]==tv_eps[(season,e)] and (not b or b[0]!=name_key):reason="episode_title_verified_us"
                        else:reason="ambiguous_episode_title"
                    else:reason="ambiguous_plain_title"
            counts[(sid,reason)]+=1
            result.append({"uid":uid,"sid":sid,"cluster":cluster,"sha256":digest(f),"status":reason,"target_sid":TARGET if sid!=TARGET and reason in ("explicit_us_verified","episode_title_verified_us") else None})
    for sid in ALL:
        if per[sid]!=shows[sid]["count"]:raise RuntimeError("Catalogue counts changed during audit")
    refs=Counter()
    for db in dbs:
        for c,k in (("series_watchlists","sids"),("series_progress","sid"),("requests","sid"),("series_movies","sid"),("series_show_aliases","sid")):
            for sid in ALL:refs[(sid,c)]+=db[c].count_documents({k:sid})
    summary={"tmdb_us":us["id"],"tmdb_uk":uk["id"],"tvmaze_us":maze["id"],"files":dict(per),"by_status":{sid:{reason:n for (s,reason),n in counts.items() if s==sid} for sid in ALL},"user_references":{sid:{c:n for (s,c),n in refs.items() if s==sid and n} for sid in ALL},"proposed_file_moves":sum(bool(r["target_sid"]) for r in result),"database_writes":0,"approved":False}
    out=Path("shameless-audit");out.mkdir(exist_ok=True)
    (out/"summary.json").write_text(json.dumps(summary,indent=2))
    (out/"file-plan.json").write_text(json.dumps(result,indent=2))
    print("SHAMELESS_AUDIT_COMPLETE",json.dumps(summary),flush=True)
if __name__=="__main__":main()
