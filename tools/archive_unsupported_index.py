"""Reversibly remove unsupported document records from the playable index.

Subtitles, videos, archives and manually adopted records are protected.
Telegram messages/media are never modified. Every removed index document
is preserved verbatim in a private maintenance journal before removal.
"""
import asyncio,json,os,sys,time
from pathlib import Path
from collections import Counter,defaultdict
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from bson import BSON
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from alias_integrity import ACTIVE_KEY
from tools.apply_year_consolidation import rows_for
JID="targeted179:unsupported-index-archive:01"
EXTS=set("txt nfo flac mp3 aac m4a wav ogg opus jpg jpeg png gif pdf epub exe apk".split())
def eligible(d):
    name=str(d.get("name") or "")
    ext=str(d.get("ext") or "").casefold()
    return (ext in EXTS and "." in name and name.rsplit(".",1)[-1].casefold()==ext
            and d.get("kind") in ("episode","pack") and not any(d.get(k) for k in ("manual_title","adopted")))
async def plan(dbs):
    rows=await rows_for(dbs,"series_files",{"ext":{"$in":sorted(EXTS|{x.upper() for x in EXTS})}})
    if len(rows)>500:raise RuntimeError("Unexpected unsupported scope growth")
    by=defaultdict(list);counts=Counter()
    for i,d in rows:
        if eligible(d):by[d["sid"]].append((i,d))
        else:counts["protected_or_extension_mismatch"]+=1
    cfg=[await db.settings.find_one({"_id":"main"},{"manual_title_overrides":1}) or {} for db in dbs]
    manual={k for c in cfg for k in (c.get("manual_title_overrides") or {})}
    shows={};moves=[]
    for sid,fs in by.items():
        sr=await rows_for(dbs,"series_shows",{"_id":sid})
        if len(sr)!=1 or sr[0][1].get("manual_title") or sid in manual:
            counts["identity_protected"]+=len(fs);continue
        count=sum([await db.series_files.count_documents({"sid":sid}) for db in dbs])
        if count!=sr[0][1].get("count") or count<=len(fs):
            counts["empty_identity_or_count_hold"]+=len(fs);continue
        if any([await db.series_show_aliases.find_one({"_id":sid}) for db in dbs]):
            counts["alias_hold"]+=len(fs);continue
        shows[sid]=list(sr[0])
        moves.extend({"cluster":i,"before":d} for i,d in fs)
        counts["ready"]+=len(fs)
    print("UNSUPPORTED_ARCHIVE_PLAN",json.dumps(dict(counts)),flush=True)
    j={"_id":JID,"status":"pending","created":time.time(),"shows":shows,"moves":moves}
    if len(BSON.encode(j))>8000000:raise RuntimeError("Journal bound")
    return j
async def batch(fdb,dbs,j,ms):
    async with fdb.catalogue_write("unsupported.index_archive"):
        if any([await db.series_maintenance.find_one({"_id":ACTIVE_KEY}) for db in dbs]):raise RuntimeError("Alias quarantine active")
        ids={m["before"]["sid"] for m in ms};cfg=[await db.settings.find_one({"_id":"main"},{"manual_title_overrides":1}) or {} for db in dbs]
        assert not any(sid in (c.get("manual_title_overrides") or {}) for sid in ids for c in cfg)
        for sid in ids:
            i,old=j["shows"][sid]
            sr=await rows_for(dbs,"series_shows",{"_id":sid})
            assert len(sr)==1 and sr[0][0]==i and all(sr[0][1].get(k)==old.get(k) for k in ("title","year","manual_title"))
            assert not any([await db.series_show_aliases.find_one({"_id":sid}) for db in dbs])
        pending=[]
        for m in ms:
            d=m["before"];assert eligible(d)
            live=await rows_for(dbs,"series_files",{"_id":d["_id"]})
            if not live:continue
            assert len(live)==1 and live[0][0]==m["cluster"] and live[0][1]==d
            pending.append(m)
        for sid in ids:
            n=sum([await db.series_files.count_documents({"sid":sid}) for db in dbs])
            assert n>sum(m["before"]["sid"]==sid for m in pending)
        for m in pending:
            d=m["before"]
            assert (await dbs[m["cluster"]].series_files.delete_one(d)).deleted_count==1
        for m in ms:
            assert not await rows_for(dbs,"series_files",{"_id":m["before"]["_id"]})
        for sid in ids:
            n=sum([await db.series_files.count_documents({"sid":sid}) for db in dbs])
            i,_=j["shows"][sid]
            assert (await dbs[i].series_shows.update_one({"_id":sid},{"$set":{"count":n}})).matched_count==1
        print("UNSUPPORTED_ARCHIVE_BATCH",len(pending),len(ms),flush=True)
async def main():
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    try:
        fdb=FederatedDB(*dbs);meta=dbs[1].series_maintenance
        j=await meta.find_one({"_id":JID})
        if not j:
            j=await plan(dbs)
            async with fdb.catalogue_write("unsupported.archive_journal"):
                await meta.insert_one(j)
                assert await meta.find_one({"_id":JID})==j
        assert len(j["moves"])<=500 and all(eligible(m["before"]) for m in j["moves"])
        if j["status"]=="pending":
            for i in range(0,len(j["moves"]),20):
                await batch(fdb,dbs,j,j["moves"][i:i+20]);await asyncio.sleep(3)
            await meta.update_one({"_id":JID},{"$set":{"status":"complete","completed":time.time()}})
        print("UNSUPPORTED_ARCHIVE_COMPLETE",json.dumps({"archived_index_records":len(j["moves"]),"identities":len(j["shows"]),"media_deleted":0}),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=="__main__":asyncio.run(main())
