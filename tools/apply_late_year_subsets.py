"""Apply explicitly dated production subsets from the frozen late-year audit.
Never infer an identity from a bare year, nor retire a partly mixed identity.
"""
import asyncio,json,os,re,sys,time
from pathlib import Path
from collections import Counter,defaultdict
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from series_catalog import SeriesFile,duplicate_key,show_id
from tools.apply_final_targeted import apply_batch
from tools.apply_year_consolidation import rows_for
from tools.apply_popular_cohorts import ordinary,slots,provider_details,valid_caption
from tools.apply_release_pairs import metadata_safe
from tools.identity_audit import TMDB
from normalize import normalize
JID="targeted179:late-year-subsets:01"
# Only reviewed release syntax, with technical metadata immediately after year.
PAT=re.compile(r"^(?P<title>.+?)[ ._-]+S(?P<s>\d{1,2})[ ._-]*E(?P<e>\d{1,4})[ ._-]+(?P<year>19\d{2}|20\d{2})[ ._-]+(?:\d{3,4}p\b|HDTV\b|BluRay\b|WEB(?:[ ._-]|Rip|DL)|\[Intermedia)",re.I)
def key(f):return int(f["channel"]),int(f["message_id"])
def proof(f,r):
    m=PAT.match(f.get("name") or "")
    if not m:return False
    prefix=re.sub(r"^\d{10}[ ._-]+","",m["title"])
    return (normalize(prefix)==normalize(r["title"]) and int(m["year"])==r["year"] and
        slots(f)==(int(m["s"]),int(m["e"])) and list(slots(f))==r["slot"] and f["name"]==r["name"])
def patch(f,r,title):
    p={"sid":r["target_sid"],"show":title,"year":r["year"]}
    p["dupe_key"]=duplicate_key(replace(SeriesFile.from_doc(f),**p))
    return p
def records():
    rows=[r for r in json.loads(Path("audit-input/records.json").read_text()) if r["status"]=="dated_production_candidate"]
    assert len(rows)==229 and len({key(r) for r in rows})==229
    return rows
async def plan(dbs,rows):
    tm=TMDB(os.environ["TMDB_READ_TOKEN"],250)
    seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
    art=json.loads(Path("metadata/backdrops.json").read_text())
    cfg=[await db.settings.find_one({"_id":"main"}) or {} for db in dbs]
    promos={x for c in cfg for x in (c.get("series_promos") or [])}
    manual={x for c in cfg for x in (c.get("manual_title_overrides") or {})}
    groups=defaultdict(list)
    for r in rows:groups[(r["source_sid"],r["target_sid"],r["year"],r["target_tmdb"])].append(r)
    moves=[];shows={};counts=Counter()
    for (a,b,y,tid),rs in groups.items():
        if len(rs)<2 or manual&{a,b} or not metadata_safe(seed,art,a,b,tid):counts["scope_or_metadata_hold"]+=len(rs);continue
        sr=await rows_for(dbs,"series_shows",{"_id":{"$in":[a,b]}})
        if len(sr)!=2 or {d["_id"] for _,d in sr}!={a,b}:counts["show_hold"]+=len(rs);continue
        by={d["_id"]:[i,d] for i,d in sr};src=by[a][1];dst=by[b][1]
        if src.get("year") is not None or dst.get("year")!=y or any(d.get("manual_title") for _,d in sr) or normalize(src["title"])!=normalize(dst["title"]) or show_id(dst["title"],y)!=b:
            counts["identity_hold"]+=len(rs);continue
        if any([await db.series_show_aliases.find_one({"_id":{"$in":[a,b]}}) for db in dbs]):counts["alias_hold"]+=len(rs);continue
        if src.get("count",0)<=len(rs):counts["full_merge_hold"]+=len(rs);continue
        try:await asyncio.to_thread(provider_details,tm,tid,y,dst["title"])
        except Exception as e:
            print("LATE_YEAR_PROVIDER_HOLD",a,b,type(e).__name__,flush=True);counts["provider_hold"]+=len(rs);continue
        live=await rows_for(dbs,"series_files",{"sid":a,"message_id":{"$in":[r["message_id"] for r in rs]}})
        idx=defaultdict(list)
        for i,f in live:idx[key(f)].append((i,f))
        proposed=[];anchor=set()
        for r in rs:
            matches=idx[key(r)]
            if len(matches)!=1:counts["changed"]+=1;continue
            i,f=matches[0]
            if f.get("year") is not None or not ordinary(f) or not proof(f,r) or normalize(f.get("show") or "")!=normalize(dst["title"]) or not valid_caption(f,promos):
                counts["file_hold"]+=1;continue
            s,e=slots(f)
            eps=await asyncio.to_thread(tm.season,tid,s)
            if e not in eps:counts["slot_hold"]+=1;continue
            anchor.add((s,e));proposed.append({"cluster":i,"before":f,"after":patch(f,r,dst["title"])})
        if len(anchor)<2:counts["insufficient_cohort"]+=len(proposed);continue
        shows.update(by);moves.extend(proposed);counts["ready"]+=len(proposed)
        print("LATE_YEAR_READY",a,b,dst["title"],len(proposed),flush=True)
    print("LATE_YEAR_PLAN",json.dumps(dict(counts)),flush=True)
    return {"_id":JID,"status":"pending","created":time.time(),"shows":shows,"moves":moves}
async def main():
    rows=records();reviewed={key(r):r for r in rows}
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    try:
        fdb=FederatedDB(*dbs);meta=dbs[1].series_maintenance
        j=await meta.find_one({"_id":JID})
        if not j:
            j=await plan(dbs,rows)
            async with fdb.catalogue_write("late_year.journal"):
                await meta.insert_one(j)
                assert await meta.find_one({"_id":JID})==j
        assert len(j["moves"])<=229
        for m in j["moves"]:
            d=m["before"];r=reviewed[key(d)]
            assert d["sid"]==r["source_sid"] and proof(d,r) and m["after"]==patch(d,r,j["shows"][r["target_sid"]][1]["title"])
        if j["status"]=="pending":
            for i in range(0,len(j["moves"]),20):
                await apply_batch(fdb,dbs,j,j["moves"][i:i+20]);await asyncio.sleep(3)
            await meta.update_one({"_id":JID},{"$set":{"status":"complete","completed":time.time()}})
        print("LATE_YEAR_COMPLETE",json.dumps({"migrated":len(j["moves"]),"identities":len(j["shows"]),"media_deleted":0}),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=="__main__":asyncio.run(main())
