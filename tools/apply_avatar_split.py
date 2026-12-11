"""Separate reviewed live-action Avatar releases; audit One Piece without guessing."""
import asyncio,os,sys,time,json,re
from pathlib import Path
from collections import Counter
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from series_catalog import SeriesFile,duplicate_key
from tools.apply_final_targeted import apply_batch
from tools.apply_year_consolidation import rows_for
from tools.apply_popular_cohorts import ordinary,slots,title_in_tail,provider_details,valid_caption
from tools.identity_audit import TMDB
from tools.apply_release_pairs import metadata_safe

SOURCE="c812582d69d9";TARGET="ac6851be6b8f"
JID="targeted179:avatar-live-action:01"
NAMED={(-1002019316808,981199+e):(1,e) for e in range(1,9)}
NAMED[(-1002351756007,44059)]=(2,1)
GENERIC={(-1002203619690,m):(1,e) for e,m in enumerate([9561,9563,9568,9571,9573,9574,9575,9576],1)}
SCOPE=NAMED|GENERIC

def key(f):return int(f["channel"]),int(f["message_id"])
def after(f):
    p={"sid":TARGET,"show":"Avatar The Last Airbender","year":2024}
    p["dupe_key"]=duplicate_key(replace(SeriesFile.from_doc(f),**p))
    return p

async def plan(dbs):
    tm=TMDB(os.environ["TMDB_READ_TOKEN"],100)
    p=await asyncio.to_thread(provider_details,tm,82452,2024,"Avatar The Last Airbender")
    anim=await asyncio.to_thread(provider_details,tm,246,2005,"Avatar The Last Airbender")
    seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
    art=json.loads(Path("metadata/backdrops.json").read_text())
    assert seed[TARGET]["tmdb"]==82452 and seed["1b91b9cf07e7"]["tmdb"]==246
    assert metadata_safe(seed,art,SOURCE,TARGET,82452)
    shows={k:[i,d] for i,d in await rows_for(dbs,"series_shows",{"_id":{"$in":[SOURCE,TARGET]}}) for k in [d["_id"]]}
    assert set(shows)=={SOURCE,TARGET}
    assert all(shows[k][1]["title"]=="Avatar The Last Airbender" and not shows[k][1].get("manual_title") for k in shows)
    assert shows[SOURCE][1].get("year") is None and shows[TARGET][1].get("year")==2024
    cfg=[await db.settings.find_one({"_id":"main"}) or {} for db in dbs]
    promos={x for c in cfg for x in (c.get("series_promos") or [])}
    live=await rows_for(dbs,"series_files",{"sid":SOURCE,"message_id":{"$in":[m for c,m in SCOPE]}})
    selected=[(i,f) for i,f in live if key(f) in SCOPE]
    assert len(selected)==17 and {key(f) for _,f in selected}==set(SCOPE)
    dst=[f for _,f in await rows_for(dbs,"series_files",{"sid":TARGET})]
    eps={s:await asyncio.to_thread(tm.season,82452,s) for s in (1,2)}
    old={s:await asyncio.to_thread(tm.season,246,s) for s in (1,2)}
    moves=[]
    for i,f in selected:
        k=key(f);s,e=SCOPE[k]
        assert ordinary(f) and valid_caption(f,promos) and slots(f)==(s,e) and f.get("year") is None
        assert e in eps[s]
        if k in NAMED:
            assert title_in_tail(f,eps[s][e][0])
            assert not (e in old[s] and title_in_tail(f,old[s][e][0]))
        else:
            assert re.fullmatch(r"Avatar\.The\.Last\.Airbender\.S01E\d{2}\.720p\.NF\.WEBRip\.x264-GalaxyT\.mkv",f["name"],re.I)
            # Generic Netflix files are not independently identified by
            # platform alone. Require an exact matching dated release.
            matches=[g for g in dst if slots(g)==(s,e) and g["size"]==f["size"] and str(g["ext"]).lower()==str(f["ext"]).lower()]
            if not matches:
                print("AVATAR_GENERIC_HOLD",k,s,e,flush=True);continue
        moves.append({"cluster":i,"before":f,"after":after(f)})
    assert len(moves)>=9
    return {"_id":JID,"status":"pending","created":time.time(),"shows":shows,"moves":moves}

async def main():
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    try:
        fdb=FederatedDB(*dbs);meta=dbs[1].series_maintenance
        j=await meta.find_one({"_id":JID})
        if not j:
            j=await plan(dbs)
            async with fdb.catalogue_write("avatar.reviewed_journal"):
                await meta.insert_one(j)
                assert await meta.find_one({"_id":JID})==j
        assert 9<=len(j["moves"])<=17
        for m in j["moves"]:
            d=m["before"];assert d["sid"]==SOURCE and key(d) in SCOPE and slots(d)==SCOPE[key(d)] and m["after"]==after(d)
        if j["status"]=="pending":
            await apply_batch(fdb,dbs,j,j["moves"])
            await meta.update_one({"_id":JID},{"$set":{"status":"complete","completed":time.time()}})
        for sid in (SOURCE,TARGET):
            n=sum([await db.series_files.count_documents({"sid":sid}) for db in dbs])
            rows=await rows_for(dbs,"series_shows",{"_id":sid})
            assert len(rows)==1 and rows[0][1]["count"]==n
            print("AVATAR_COUNT",sid,n,flush=True)
        print("AVATAR_COMPLETE",len(j["moves"]),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=="__main__":asyncio.run(main())
