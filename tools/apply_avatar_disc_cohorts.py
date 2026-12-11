"""Repair bounded, independently anchored Avatar disc release batches.
Every cohort is a reviewed upload sequence, not a generic BluRay rule.
"""
import asyncio,json,os,re,sys,time
from pathlib import Path
from collections import Counter
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from series_catalog import SeriesFile,duplicate_key
from tools.apply_final_targeted import apply_batch
from tools.apply_year_consolidation import rows_for
from tools.apply_popular_cohorts import provider_details,valid_caption
from tools.apply_release_pairs import metadata_safe
from tools.identity_audit import TMDB
SOURCE="c812582d69d9";TARGET="1b91b9cf07e7";TITLE="Avatar The Last Airbender"
JID="targeted179:avatar-disc-batches:04"
B=-1002019316808
# Independently reviewed contiguous uploads. Each maps the exact message ID
# to the exact original season and episode set; omitted/malformed records
# remain untouched. Full animated season coverage excludes the remake.
COHORTS=[]
def cohort(label,base,pattern,groups):
    rows={}
    for s,start,episodes in groups:
        for k,e in enumerate(episodes):
            if e is not None:rows[base+start+k]=(s,[e] if isinstance(e,int) else e)
    COHORTS.append((label,pattern,rows))
s2=list(range(1,12))+[None]+list(range(14,19))+[None]
s3=list(range(1,10))+[None,12,13,None,16,17]
cohort("rarbg",896822,r"Avatar\.The\.Last\.Airbender\.S\d{2}E\d{2}\.1080p\.BluRay\.x265-RARBG\.mp4",[(1,0,list(range(1,21))),(2,20,s2),(3,38,s3)])
cohort("bd_dub",929100,r"Avatar_The_Last_Airbender_S\d_\d{2}_480pBDEnglish_Dubbed\.mkv",[(1,0,list(range(1,21))),(2,20,s2),(3,38,s3)])
cohort("hevc",977529,r"Avatar\.The\.Last\.Airbender\.S\d{2}E\d{2}\.1080p\.BluRay\.x265\.HEVC\.6CH-\.mkv",[(1,0,list(range(1,21))),(2,20,list(range(1,21))),(3,40,list(range(1,22)))])
cohort("pahe_720",1024537,r"Avatar\.The\.Last\.Airbender\.S\d{2}E\d{2}(?:E\d{2})?\.720p\.BluRay\.x264-Pahe\.in\.mkv",[(1,0,list(range(1,21))),(3,38,list(range(1,10))+[[10,11],12,13,[14,15],16,17])])
cohort("pahe_720_s2",1024557,r"Avatar_The_Last_Airbender_S\d{2}E\d{2}_720p_BluRay_x264_150MB_Pahe_in\.mkv",[(2,0,s2)])
SCOPE={mid:(label,pattern,slot) for label,pattern,rows in COHORTS for mid,slot in rows.items()}
def after(f):
    p={"sid":TARGET,"show":TITLE,"year":2005}
    p["dupe_key"]=duplicate_key(replace(SeriesFile.from_doc(f),**p))
    return p
def matches(f):
    if int(f["channel"])!=B or f["message_id"] not in SCOPE:return False
    label,pattern,(s,es)=SCOPE[f["message_id"]]
    return f.get("season")==s and f.get("episodes")==es and bool(re.fullmatch(pattern,f["name"],re.I))
async def plan(dbs):
    tm=TMDB(os.environ["TMDB_READ_TOKEN"],100)
    seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
    art=json.loads(Path("metadata/backdrops.json").read_text())
    assert seed[TARGET]["tmdb"]==246 and metadata_safe(seed,art,SOURCE,TARGET,246)
    await asyncio.to_thread(provider_details,tm,246,2005,TITLE)
    await asyncio.to_thread(provider_details,tm,82452,2024,TITLE)
    old={s:await asyncio.to_thread(tm.season,246,s) for s in (1,2,3)}
    new={s:await asyncio.to_thread(tm.season,82452,s) for s in (1,2,3)}
    sr=await rows_for(dbs,"series_shows",{"_id":{"$in":[SOURCE,TARGET]}})
    assert len(sr)==2
    shows={d["_id"]:[i,d] for i,d in sr}
    assert set(shows)=={SOURCE,TARGET}
    assert all((shows[sid][1]["title"],shows[sid][1].get("year"))==(TITLE,y) for sid,y in ((SOURCE,None),(TARGET,2005)))
    cfg=[await db.settings.find_one({"_id":"main"}) or {} for db in dbs]
    promos={x for c in cfg for x in (c.get("series_promos") or [])}
    live=await rows_for(dbs,"series_files",{"sid":SOURCE,"channel":B,"message_id":{"$in":list(SCOPE)}})
    assert len(live)==len({d["message_id"] for _,d in live})
    by={d["message_id"]:(i,d) for i,d in live}
    moves=[];counts=Counter()
    for label,pattern,rows in COHORTS:
        if any(mid not in by for mid in rows):
            counts[label+"_snapshot_hold"]+=len(rows);continue
        selected=[by[mid] for mid in rows]
        if any(not matches(f) or f.get("year") is not None or f.get("kind")!="episode" or any(f.get(k) for k in ("adopted","manual_title","part","absolute","special")) or str(f.get("ext")).lower() not in ("mp4","mkv") or not valid_caption(f,promos) or any(e not in old[f["season"]] for e in f["episodes"]) for _,f in selected):
            counts[label+"_evidence_hold"]+=len(rows);continue
        exclusive=sum(any(e not in new[f["season"]] for e in f["episodes"]) for _,f in selected)
        if exclusive<8 or exclusive*2<len(selected):
            counts[label+"_weak_cohort"]+=len(rows);continue
        for i,f in selected:moves.append({"cluster":i,"before":f,"after":after(f),"cohort":label})
        counts[label]+=len(selected)
    print("AVATAR_DISC_PLAN",json.dumps(dict(counts)),flush=True)
    return {"_id":JID,"status":"pending","created":time.time(),"shows":shows,"moves":moves}
async def main():
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    try:
        fdb=FederatedDB(*dbs);meta=dbs[1].series_maintenance
        j=await meta.find_one({"_id":JID})
        if not j:
            j=await plan(dbs)
            async with fdb.catalogue_write("avatar.disc_cohort_journal"):
                await meta.insert_one(j)
                assert await meta.find_one({"_id":JID})==j
        assert len(j["moves"])<=210
        for m in j["moves"]:
            d=m["before"];assert d["sid"]==SOURCE and matches(d) and m["after"]==after(d) and m["cohort"]==SCOPE[d["message_id"]][0]
        if j["status"]=="pending":
            for i in range(0,len(j["moves"]),20):
                await apply_batch(fdb,dbs,j,j["moves"][i:i+20])
                await asyncio.sleep(3)
            await meta.update_one({"_id":JID},{"$set":{"status":"complete","completed":time.time()}})
        for sid in (SOURCE,TARGET):
            n=sum([await db.series_files.count_documents({"sid":sid}) for db in dbs])
            rows=await rows_for(dbs,"series_shows",{"_id":sid})
            assert len(rows)==1 and rows[0][1]["count"]==n
            print("AVATAR_DISC_COUNT",sid,n,flush=True)
        print("AVATAR_DISC_COMPLETE",json.dumps({"moved":len(j["moves"]),"cohorts":dict(Counter(m["cohort"] for m in j["moves"])),"media_deleted":0}),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=="__main__":asyncio.run(main())
