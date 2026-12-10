"""Apply only frozen, reference-free yearless groups under the bot's catalogue lock.
The preview artifact contains all original source records. A durable per-group
journal precedes mutation. No media, file documents, or user state are deleted.
Resume the same manifest to recover any interrupted group; never steal a lock.
"""
from pathlib import Path
import os,sys,json,hashlib,asyncio,time,re
from collections import Counter
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from bson import json_util
from pymongo import AsyncMongoClient,UpdateOne
from series_catalog import SeriesFile,duplicate_key
from multidb import FederatedDB
from normalize import normalize
from identity175 import sid as canonical_sid
from alias_integrity import ACTIVE_KEY
from tools.preview_year_consolidation import digest,REFS

def load_manifest(root):
    raw=(root/"manifest.json").read_bytes()
    fp=hashlib.sha256(raw).hexdigest()
    summary=json.loads((root/"summary.json").read_text())
    assert fp==summary["manifest_sha256"] and summary["database_writes"]==0
    plan=json_util.loads(raw.decode())
    assert plan["schema"]==1 and plan["audit_run"]==48641919457
    groups=plan["groups"];seen=set();uids=set()
    assert len(groups)==summary["eligible"] and 0<len(groups)<=300
    assert sum(len(g["moves"]) for g in groups)==summary["files"]
    for g in groups:
        a,b=g["source"],g["target"];src=g["source_show"][1];dst=g["target_show"][1]
        assert a!=b and not seen&{a,b}
        seen.update((a,b))
        assert src["_id"]==a and dst["_id"]==b and src.get("year") is None and type(dst.get("year")) is int
        assert not src.get("manual_title") and not dst.get("manual_title")
        assert normalize(src["title"])==normalize(dst["title"])
        assert canonical_sid(src["title"],None)==a and canonical_sid(dst["title"],dst["year"])==b
        assert src["count"]==len(g["moves"]) and dst["count"]==len(g["target_proof"])
        for r in g["moves"]:
            d=r["before"];after=r["after"]
            assert r["cluster"] in (0,1) and d["_id"] not in uids
            uids.add(d["_id"])
            assert d["sid"]==a and d.get("kind")=="episode" and not any(d.get(k) for k in ("adopted","manual_title","special","part","absolute"))
            rec=replace(SeriesFile.from_doc(d),sid=b,show=dst["title"],year=dst["year"])
            assert after=={"sid":b,"show":dst["title"],"year":dst["year"],"dupe_key":duplicate_key(rec)}
        for p in g["target_proof"]:
            assert p["cluster"] in (0,1) and p["uid"] not in uids
            uids.add(p["uid"])
    return fp,groups

async def rows_for(dbs,col,q):
    return [(i,d) for i,db in enumerate(dbs) async for d in db[col].find(q,batch_size=400)]

async def refs(dbs,ids):
    for db in dbs:
        cfg=await db.settings.find_one({"_id":"main"}) or {}
        if any(x in json.dumps(cfg,default=str) for x in ids):return "settings_reference"
        if await db.series_maintenance.find_one({"_id":ACTIVE_KEY}):return "alias_quarantine"
        for c,k in REFS:
            if await db[c].find_one({k:{"$in":list(ids)}},{"_id":1}):return "user_reference"
    return None

def after_doc(r):return {**r["before"],**r["after"]}

async def guard(dbs,g,journal=None):
    a,b=g["source"],g["target"];ids={a,b}
    reason=await refs(dbs,ids)
    if reason:return reason,None
    edges=await rows_for(dbs,"series_show_aliases",{"$or":[{"_id":{"$in":list(ids)}},{"sid":a}]})
    if edges and (not journal or len(edges)!=1 or edges[0][1].get("_id")!=a or edges[0][1].get("sid")!=b or edges[0][1].get("year_merge")!=journal["_id"]):return "alias_changed",None
    shows=await rows_for(dbs,"series_shows",{"_id":{"$in":list(ids)}})
    by={d["_id"]:(i,d) for i,d in shows}
    if len(shows)!=len(by) or b not in by or (a not in by and not journal):return "show_changed",None
    for key,original in ((a,g["source_show"]),(b,g["target_show"])):
        if key not in by:continue
        i,d=by[key]
        if i!=original[0] or d.get("manual_title") or d.get("title")!=original[1]["title"] or d.get("year")!=original[1].get("year"):return "show_changed",None
        if not journal and d.get("count")!=original[1]["count"]:return "count_changed",None
    live=await rows_for(dbs,"series_files",{"sid":{"$in":list(ids)}})
    current={(i,d["_id"]):d for i,d in live}
    if len(live)!=len(current) or len({d["_id"] for _,d in live})!=len(live) or len(live)!=len(g["moves"])+len(g["target_proof"]):return "file_set_changed",None
    for p in g["target_proof"]:
        d=current.get((p["cluster"],p["uid"]))
        if not d or digest(d)!=p["sha256"]:return "target_file_changed",None
    remaining=[]
    for r in g["moves"]:
        d=current.get((r["cluster"],r["before"]["_id"]))
        if d==r["before"]:remaining.append(r)
        elif not journal or d!=after_doc(r):return "source_file_changed",None
    if a not in by and remaining:return "source_missing",None
    return None,{"shows":by,"remaining":remaining,"edge":bool(edges)}

async def apply_group(fdb,dbs,g,fp):
    a,b=g["source"],g["target"];journal_id="yearmerge179:"+a
    meta=dbs[1].series_maintenance
    async with fdb.catalogue_write("yearmerge179.group"):
        j=await meta.find_one({"_id":journal_id})
        if j and (j.get("manifest")!=fp or j.get("target")!=b):raise RuntimeError("Existing journal belongs to a different manifest")
        if j and j.get("status")=="complete":return "already_complete",len(g["moves"])
        reason,live=await guard(dbs,g,j)
        if reason:
            if j:raise RuntimeError(f"Pending group {a} requires recovery: {reason}")
            return reason,0
        if not j:
            # The immutable artifact stores full file preimages; journal also
            # captures both live show preimages and identifies that exact artifact.
            j={"_id":journal_id,"manifest":fp,"source":a,"target":b,"status":"pending","source_show":live["shows"][a][1],"target_show":live["shows"][b][1],"at":time.time()}
            await meta.insert_one(j)
            if await meta.find_one({"_id":journal_id})!=j:raise RuntimeError("Journal not persisted")
        for cluster,db in enumerate(dbs):
            ops=[UpdateOne({"_id":r["before"]["_id"],"sid":a},{"$set":r["after"]}) for r in live["remaining"] if r["cluster"]==cluster]
            for start in range(0,len(ops),100):
                batch=ops[start:start+100];result=await db.series_files.bulk_write(batch,ordered=True)
                if result.matched_count!=len(batch):raise RuntimeError("Snapshot changed during write")
        reason,after=await guard(dbs,g,j)
        if reason or after["remaining"]:raise RuntimeError(f"Pending group {a}: {reason or 'incomplete move'}; journal retained")
        src_i=g["source_show"][0];dst_i=g["target_show"][0]
        src=dbs[src_i].series_shows;dst=dbs[dst_i].series_shows
        n=sum([await db.series_files.count_documents({"sid":b}) for db in dbs])
        if n!=len(g["moves"])+len(g["target_proof"]):raise RuntimeError("Target count changed")
        # Idempotent source activity transfer; never overwrite existing target hits.
        await dst.update_one({"_id":b,"year_merge_sources":{"$ne":a}},{"$inc":{"hits":int(j["source_show"].get("hits",0))},"$addToSet":{"year_merge_sources":a},"$set":{"count":n}})
        await dst.update_one({"_id":b},{"$set":{"count":n}})
        if not after["edge"]:
            await dbs[1].series_show_aliases.insert_one({"_id":a,"sid":b,"updated":time.time(),"year_merge":journal_id})
        # The alias is now durable; live conflicting source is retired last.
        if await refs(dbs,{a,b}):raise RuntimeError(f"Late reference on {a}; pending journal retained")
        await src.delete_one({"_id":a,"year":None,"manual_title":{"$ne":True}})
        if await src.find_one({"_id":a}):raise RuntimeError("Source retirement failed")
        if any([await db.series_files.count_documents({"sid":a}) for db in dbs]):raise RuntimeError("Source unexpectedly has files")
        verify=await dst.find_one({"_id":b})
        if not verify or verify["count"]!=n or a not in verify.get("year_merge_sources",[]):raise RuntimeError("Target recount not verified")
        await meta.update_one({"_id":journal_id,"manifest":fp},{"$set":{"status":"complete","completed":time.time(),"moved":len(g["moves"])}})
        return "applied",len(g["moves"])

async def main():
    fp,groups=load_manifest(Path("preview"))
    if "--validate-only" in sys.argv:
        print("MANIFEST_VALIDATED",fp,len(groups),sum(len(g["moves"]) for g in groups));return
    # Explicit execution only, with the expected frozen preview fingerprint.
    if os.environ.get("APPROVED_MANIFEST")!=fp:raise RuntimeError("Manifest approval mismatch")
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    fdb=FederatedDB(*dbs);counts=Counter();moved=0;results=[]
    out=Path("year-apply");out.mkdir(exist_ok=True)
    try:
        for i,g in enumerate(groups,1):
            status,n=await apply_group(fdb,dbs,g,fp)
            counts[status]+=1;moved+=n
            results.append({"source":g["source"],"target":g["target"],"tmdb":g["tmdb"],"status":status,"files":n})
            (out/"results.json").write_text(json.dumps(results,indent=2))
            if i%10==0:print("APPLY_PROGRESS",i,len(groups),moved,dict(counts),flush=True)
        print("APPLY_COMPLETE",json.dumps({"manifest":fp,"groups":dict(counts),"files":moved,"file_deletions":0}),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=="__main__":asyncio.run(main())
