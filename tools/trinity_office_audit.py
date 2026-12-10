"""Read-only targeted file identity review for Trinity and The Office.
Explicit production labels plus provider numbering, or matching episode titles
from two providers. Ambiguous numbering and editions are held, never guessed.
"""
import json,os,sys,re,time,urllib.request,urllib.parse
from pathlib import Path
from collections import Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.preview_year_consolidation import connect,digest,REFS
from tools.identity_audit import TMDB
from series_parse import parse_series
from series_catalog import _strip_custom_promos
from normalize import normalize
TRINITY="91a6068f9370"
TRINITY_OLD="175a8f786bf4"
OFFICE_US="52b9baa5fc35"
OFFICE_US_OLD="847e9dc09f9f"
OFFICE_PLAIN="e6427457497f"
OFFICE_UK="63d010d5496c"
IDS=(TRINITY,TRINITY_OLD,OFFICE_US,OFFICE_US_OLD,OFFICE_PLAIN,OFFICE_UK)
def year(x):return str(x or "")[:4]
def tv(path):
    time.sleep(.6)
    with urllib.request.urlopen(urllib.request.Request("https://api.tvmaze.com/"+path,headers={"User-Agent":"SeriesBot catalogue verification"}),timeout=20) as r:return json.loads(r.read(8*1024*1024))
def production(tm,title,yr,country=None):
    matches={}
    for page in range(1,9):
        r=tm.get("search/tv",{"query":title,"first_air_date_year":yr,"include_adult":"false","language":"en-US","page":page})
        if r.get("total_pages",1)>8:raise RuntimeError("Provider results not exhaustive")
        for x in r.get("results",[]):
            if normalize(x.get("name"))==normalize(title) and year(x.get("first_air_date"))==str(yr) and (not country or country in (x.get("origin_country") or [])):matches[x["id"]]=x
        if page>=r.get("total_pages",1):break
    if len(matches)!=1:raise RuntimeError(f"Nonunique provider production {title} {yr}: {len(matches)}")
    tm_id=next(iter(matches))
    details=tm.get(f"tv/{tm_id}",{"language":"en-US"})
    if details.get("id")!=tm_id or year(details.get("first_air_date"))!=str(yr):raise RuntimeError("Provider identity changed")
    maze=[]
    for r in tv("search/shows?q="+urllib.parse.quote(title)):
        x=r["show"];location=((x.get("network") or x.get("webChannel") or {}).get("country") or {}).get("code")
        if normalize(x.get("name"))==normalize(title) and year(x.get("premiered"))==str(yr) and (not country or country==location):maze.append(x)
    if len(maze)!=1:raise RuntimeError(f"Nonunique TVmaze production {title} {yr}: {len(maze)}")
    tv_id=maze[0]["id"]
    eps={(e["season"],e["number"]):normalize(e.get("name")) for e in tv(f"shows/{tv_id}/episodes") if e.get("season") and e.get("number")}
    bounds={s["season_number"]:s.get("episode_count",0) for s in details.get("seasons",[]) if s.get("season_number",0)>0}
    return {"tmdb":tm_id,"tvmaze":tv_id,"year":yr,"bounds":bounds,"episodes":eps}
def compatible(p,se,eps):
    return all(type(e) is int and 0<e<=p["bounds"].get(se,0) and (se,e) in p["episodes"] for e in eps)
def episode_title(name,p):
    if p.ep_title:return normalize(p.ep_title)
    m=re.search(r"(?i)\bs\d{1,3}[ ._-]*e\d{1,4}\b",name)
    if not m:
        m=re.search(r"(?i)s\d{1,3}e\d{1,4}",name)
    if not m:return ""
    tail=name[m.end():].strip(" ._-")
    tail=re.split(r"(?i)(?:^|[ ._(-])(?:\d{3,4}p|4k|bluray|web[ ._-]?(?:dl|rip)|hdtv|dvdrip|x26[45]|h26[45]|hevc|mkv|mp4)(?:[ ._)-]|$)",tail,maxsplit=1)[0]
    return normalize(tail.strip(" ._-"))
def title_match(tm,prod,se,eps,title):
    if len(eps)!=1 or not title or not compatible(prod,se,eps):return False
    e=eps[0];a=tm.season(prod["tmdb"],se).get(e)
    return bool(a and a[0] and title==a[0]==prod["episodes"][(se,e)])
def main():
    dbs=connect();tm=TMDB(os.environ["TMDB_READ_TOKEN"],300)
    tr=production(tm,"Trinity",2026)
    us=production(tm,"The Office",2005,"US")
    uk=production(tm,"The Office",2001,"GB")
    candidates={TRINITY:tr,OFFICE_US:us,OFFICE_UK:uk}
    shows={};promos=set();manual=set()
    for db in dbs:
        for d in db.series_shows.find({"_id":{"$in":list(IDS)}}):
            if d["_id"] in shows:raise RuntimeError("Repeated physical identity")
            shows[d["_id"]]=d
        cfg=db.settings.find_one({"_id":"main"}) or {}
        promos.update(cfg.get("series_promos") or []);manual.update((cfg.get("manual_title_overrides") or {}).keys())
    if set(shows)!=set(IDS):raise RuntimeError("Local identity set changed")
    if shows[TRINITY]["year"]!=2026 or shows[OFFICE_US]["year"]!=2005:raise RuntimeError("Dated local target changed")
    result=[];counts=Counter();seen=set();total=Counter();refs=Counter()
    for cluster,db in enumerate(dbs):
        for f in db.series_files.find({"sid":{"$in":list(IDS)}},batch_size=300):
            sid=f["sid"];uid=f["_id"];se=f.get("season");eps=f.get("episodes") or []
            total[sid]+=1
            if uid in seen:raise RuntimeError("Repeated file UID")
            seen.add(uid);reason="held";target=None
            name=f.get("name") or "";cap=f.get("caption") or ""
            if sid in manual or shows[sid].get("manual_title") or f.get("adopted") or f.get("manual_title"):reason="protected"
            elif f.get("kind")!="episode" or f.get("absolute") or f.get("special") or f.get("part") or type(se) is not int or se<1 or not eps:reason="nonstandard"
            else:
                p=parse_series(_strip_custom_promos(name,promos));label=normalize(p.show)
                cp=parse_series(_strip_custom_promos(cap,promos)) if cap else None
                labels={"trinity"} if sid in (TRINITY,TRINITY_OLD) else {"the office","the office us","the office uk"}
                if p.kind!="episode" or p.season!=se or list(p.episodes)!=eps or label not in labels:reason="filename_conflict"
                elif cp and cp.kind=="episode" and cp.show and (cp.explicit or cp.uploader) and (normalize(cp.show) not in labels or cp.season!=se or list(cp.episodes)!=eps or (cp.year and p.year and cp.year!=p.year)):reason="caption_conflict"
                else:
                    label_title=episode_title(name,p)
                    if not label_title and cp:label_title=episode_title(cap,cp)
                    if sid in (TRINITY,TRINITY_OLD):
                        if p.year not in (None,2026) or (cp and cp.year not in (None,2026)):reason="year_conflict"
                        elif title_match(tm,tr,se,eps,label_title):reason="verified_episode_title";target=TRINITY
                        elif sid==TRINITY and p.year==2026 and compatible(tr,se,eps):reason="dated_target_verified";target=TRINITY
                        else:reason="unverified_episode_title"
                    else:
                        cap_label=normalize(cp.show) if cp and cp.kind=="episode" else ""
                        evidence={label,cap_label}
                        explicit_us="the office us" in evidence or p.year==2005 or bool(cp and cp.year==2005)
                        explicit_uk="the office uk" in evidence or p.year==2001 or bool(cp and cp.year==2001)
                        if explicit_us and explicit_uk:reason="conflicting_production_labels"
                        elif p.year not in (None,2001,2005) or (cp and cp.year not in (None,2001,2005)):reason="different_production_year"
                        elif explicit_us and compatible(us,se,eps):reason="explicit_us_verified";target=OFFICE_US
                        elif explicit_uk and compatible(uk,se,eps):reason="explicit_uk_verified";target=OFFICE_UK
                        elif explicit_us or explicit_uk:reason="numbering_variant_hold"
                        elif title_match(tm,us,se,eps,label_title) and not title_match(tm,uk,se,eps,label_title):reason="us_episode_title_match";target=OFFICE_US
                        elif title_match(tm,uk,se,eps,label_title) and not title_match(tm,us,se,eps,label_title):reason="uk_episode_title_match";target=OFFICE_UK
                        else:reason="ambiguous_plain_title"
            if target and target in manual:reason="protected_target";target=None
            counts[(sid,reason,target or "")]+=1
            result.append({"uid":uid,"cluster":cluster,"source":sid,"sha256":digest(f),"status":reason,"target":target if target!=sid else None})
        for sid in IDS:
            for c,k in (*REFS,("series_show_aliases","sid")):refs[(sid,c)]+=db[c].count_documents({k:sid})
    for sid in IDS:
        if total[sid]!=shows[sid]["count"]:raise RuntimeError("Live catalogue counts changed")
    summary={"providers":{s:{k:v for k,v in p.items() if k not in ("episodes","bounds")} for s,p in candidates.items()},"files":dict(total),"status":[{"sid":s,"status":reason,"target":t,"files":n} for (s,reason,t),n in counts.items()],"references":{s:{c:n for (ss,c),n in refs.items() if ss==s and n} for s in IDS},"proposed_moves":sum(bool(r["target"]) for r in result),"database_writes":0,"approved":False}
    out=Path("targeted-identity-audit");out.mkdir(exist_ok=True)
    (out/"summary.json").write_text(json.dumps(summary,indent=2))
    (out/"file-plan.json").write_text(json.dumps(result,indent=2))
    print("TARGETED_AUDIT_COMPLETE",json.dumps(summary),flush=True)
if __name__=="__main__":main()
