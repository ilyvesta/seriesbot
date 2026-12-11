"""Archive document-only phantom identities, preserving complete originals.

No Telegram media operations. No user references, aliases or metadata can be
retired by this maintenance path. Each small journal is resumable.
"""
import asyncio,json,os,sys,time
from collections import Counter
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from bson import BSON
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from tools.archive_unsupported_index import EXTS,eligible
from tools.apply_year_consolidation import rows_for
from tools.apply_protected_years import protected,references
PREFIX="targeted179:unsupported-only:"
async def guard(dbs,sid,seed,art):
    if sid in seed or sid in art:return "metadata_owner"
    why=await protected(dbs,{sid})
    if why:return why
    if await references(dbs,sid):return "user_reference"
    if any([await db.series_show_aliases.find_one({"$or":[{"_id":sid},{"sid":sid}]}) for db in dbs]):return "alias_reference"
    return None
async def apply_one(fdb,dbs,sid,seed,art):
    meta=dbs[1].series_maintenance;jid=PREFIX+sid
    async with fdb.catalogue_write("unsupported.phantom_identity"):
        j=await meta.find_one({"_id":jid})
        if j and j["status"]=="complete":return "already_complete",0
        if why:=await guard(dbs,sid,seed,art):return why,0
        sr=await rows_for(dbs,"series_shows",{"_id":sid})
        fs=await rows_for(dbs,"series_files",{"sid":sid})
        if not j:
            if len(sr)!=1 or sr[0][1].get("manual_title"):return "show_hold",0
            i,old=sr[0]
            if not fs or len(fs)>50 or old.get("count")!=len(fs) or not all(eligible(d) for _,d in fs):return "mixed_or_count_hold",0
            if len({d["_id"] for _,d in fs})!=len(fs):return "physical_duplicate",0
            j={"_id":jid,"status":"pending","created":time.time(),"show":[i,old],"files":[[i,d] for i,d in fs]}
            if len(BSON.encode(j))>2000000:raise RuntimeError("Journal bound")
            await meta.insert_one(j)
            assert await meta.find_one({"_id":jid})==j
        i,old=j["show"]
        assert old["_id"]==sid and not old.get("manual_title") and all(d["sid"]==sid and eligible(d) for _,d in j["files"])
        if sr and (len(sr)!=1 or sr[0][0]!=i or sr[0][1]!=old):return "show_changed",0
        if not sr and fs:return "missing_show",0
        expected={d["_id"]:(k,d) for k,d in j["files"]}
        if any(d["_id"] not in expected or expected[d["_id"]]!=(k,d) for k,d in fs):return "late_or_changed_files",0
        for k,d in fs:
            assert (await dbs[k].series_files.delete_one(d)).deleted_count==1
        assert not await rows_for(dbs,"series_files",{"sid":sid})
        if sr:
            assert (await dbs[i].series_shows.delete_one(old)).deleted_count==1
        assert not await rows_for(dbs,"series_shows",{"_id":sid})
        await meta.update_one({"_id":jid},{"$set":{"status":"complete","completed":time.time()}})
        return "archived",len(j["files"])
async def main():
    seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
    art=json.loads(Path("metadata/backdrops.json").read_text())
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    try:
        fdb=FederatedDB(*dbs);meta=dbs[1].series_maintenance
        rs=await rows_for(dbs,"series_files",{"ext":{"$in":sorted(EXTS|{x.upper() for x in EXTS})}})
        ids={d["sid"] for _,d in rs if eligible(d)}
        ids.update([d["_id"][len(PREFIX):] async for d in meta.find({"_id":{"$regex":"^"+PREFIX},"status":"pending"},{"_id":1})])
        if len(ids)>250:raise RuntimeError("Unexpected scope growth")
        counts=Counter();moved=0
        # Preflight all expensive read checks outside reservations. Recheck
        # inside the reservation before changing each individual identity.
        for sid in sorted(ids):
            old=await meta.find_one({"_id":PREFIX+sid})
            if not old:
                fs=await rows_for(dbs,"series_files",{"sid":sid})
                if not fs or not all(eligible(d) for _,d in fs):
                    counts["mixed_hold"]+=1;continue
                if why:=await guard(dbs,sid,seed,art):
                    counts[why]+=1;continue
            status,n=await apply_one(fdb,dbs,sid,seed,art)
            counts[status]+=1;moved+=n
            print("PHANTOM_RESULT",sid,status,n,flush=True)
            await asyncio.sleep(.5)
        print("PHANTOM_COMPLETE",json.dumps({"statuses":dict(counts),"archived_index_records":moved,"media_deleted":0}),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=="__main__":asyncio.run(main())
