"""Retire only frozen, isolated stale alias edges from the closeout audit.

No redirects, show/file/user mutations or Telegram operations. Each exact
physical edge is backed up before removal under the shared reservation.
"""
import asyncio, hashlib, json, os, sys, time
from collections import Counter, defaultdict
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from alias_integrity import ACTIVE_KEY, MAX_HOPS, analyze
from identity175 import VERIFIED, sid as canonical_sid
from tools.preview_year_consolidation import REFS

def frozen_candidates(report):
    rows=[r for r in report["candidates"] if r["classification"]=="live_canonical_source_detachment_candidate"]
    if report["summary"]["classes"].get("live_canonical_source_detachment_candidate")!=220 or len(rows)!=220:
        raise ValueError("Unexpected frozen candidate scope")
    seen=set()
    for r in rows:
        s=r["source"]; e=r["edge"]
        if s in seen or r["proposed_target"]!=s or r["incoming"]!=0 or len(e)!=1 or e[0]["_id"]!=s or e[0]["sid"]==s or e[0]["cluster"] not in (0,1):
            raise ValueError("Invalid frozen candidate")
        seen.add(s)
    return rows

def terminal_for(s, edges):
    seen=set()
    for _ in range(MAX_HOPS+1):
        if s in seen:return None
        seen.add(s)
        es=edges.get(s,[])
        if not es:return s
        if len(es)!=1 or not es[0].get("sid"):return None
        t=es[0]["sid"]
        if t==s:return s
        s=t
    return None

async def all_rows(dbs, col, filt, projection=None):
    out=await asyncio.gather(*[db[col].find(filt,projection).to_list(length=None) for db in dbs])
    return [(i,d) for i,ds in enumerate(out) for d in ds]

async def any_row(dbs,col,filt):
    return any(await asyncio.gather(*[db[col].find_one(filt,{"_id":1}) for db in dbs]))

async def one(dbs,meta,r,edges,incoming,settings):
    s=r["source"];e=r["edge"][0];i=e["cluster"]
    jid="alias-closeout179:"+hashlib.sha256(json.dumps(e,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    j=await meta.find_one({"_id":jid})
    live=await all_rows(dbs,"series_show_aliases",{"_id":s})
    if j and j.get("status")=="complete":
        if live:return "completed_edge_reappeared_hold"
        return "already_complete"
    if not live:
        if j and j.get("edge")==e and j.get("original",{}).get("_id")==s and j.get("original",{}).get("sid")==e["sid"] and j.get("original",{}).get("updated")==e["updated"]:
            await meta.update_one({"_id":jid,"status":"pending"},{"$set":{"status":"complete","completed":time.time()}})
            return "recovered_complete"
        return "edge_missing_hold"
    if len(live)!=1 or live[0][0]!=i or any(live[0][1].get(k)!=e.get(k) for k in ("_id","sid","updated")):return "edge_changed_hold"
    old=live[0][1]
    if incoming.get(s) or s in VERIFIED:return "upstream_or_manifest_hold"
    t=terminal_for(s,edges)
    if not t or t==s or await any_row(dbs,"series_shows",{"_id":t}) or await any_row(dbs,"series_files",{"sid":t}):return "terminal_changed_hold"
    shows=await all_rows(dbs,"series_shows",{"_id":s})
    if len(shows)!=1:return "source_changed_hold"
    d=shows[0][1]
    if d.get("manual_title") or d.get("title")!=r["source_title"] or canonical_sid(d["title"],d.get("year"))!=s:return "source_changed_hold"
    n=sum(await asyncio.gather(*[db.series_files.count_documents({"sid":s}) for db in dbs]))
    if n<=0 or n!=d.get("count"):return "count_hold"
    if any(s in cfg for cfg in settings):return "settings_hold"
    if any(await asyncio.gather(*[db[col].find_one({key:s},{"_id":1}) for db in dbs for col,key in REFS])):return "reference_hold"
    if await any_row(dbs,"series_files",{"sid":s,"$or":[{"adopted":True},{"manual_title":True}]}):return "manual_hold"
    if j:
        if j.get("edge")!=e or j.get("original")!=old or j.get("status")!="pending":raise RuntimeError("Journal conflict")
    else:
        j={"_id":jid,"edge":e,"original":old,"cluster":i,"status":"pending","created":time.time(),"source_title":d["title"],"source_year":d.get("year"),"audit_run":48894284820}
        await meta.insert_one(j)
    if await meta.find_one({"_id":jid})!=j:raise RuntimeError("Backup verification failed")
    if (await dbs[i].series_show_aliases.delete_one({"_id":s,"sid":e["sid"],"updated":e["updated"]})).deleted_count!=1:raise RuntimeError("Conditional alias retirement failed")
    if await any_row(dbs,"series_show_aliases",{"_id":s}):raise RuntimeError("Alias retirement verification failed")
    await meta.update_one({"_id":jid,"status":"pending"},{"$set":{"status":"complete","completed":time.time()}})
    return "retired"

async def main():
    rows=frozen_candidates(json.loads(Path("closeout-evidence/report.json").read_text()))
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    fdb=FederatedDB(*dbs);meta=dbs[1].series_maintenance;stats=Counter()
    try:
        for start in range(0,len(rows),10):
            async with fdb.catalogue_write("alias.closeout_retire"):
                if await any_row(dbs,"series_maintenance",{"_id":ACTIVE_KEY}):raise RuntimeError("Alias quarantine active")
                graph=await all_rows(dbs,"series_show_aliases",{},{"sid":1,"updated":1})
                edges=defaultdict(list);incoming=defaultdict(set)
                for _,d in graph:
                    edges[d["_id"]].append(d)
                    if d["_id"]!=d.get("sid"):incoming[d.get("sid")].add(d["_id"])
                settings=[json.dumps(d or {},default=str) for d in await asyncio.gather(*[db.settings.find_one({"_id":"main"}) for db in dbs])]
                for r in rows[start:start+10]:
                    status=await one(dbs,meta,r,edges,incoming,settings)
                    stats[status]+=1
                    if status in ("retired","recovered_complete","already_complete"):edges.pop(r["source"],None)
            print("ALIAS_RETIRE_PROGRESS",min(start+10,len(rows)),json.dumps(dict(stats)),flush=True)
            await asyncio.sleep(2)
        print("ALIAS_RETIRE_COMPLETE",json.dumps({"reviewed":len(rows),"statuses":dict(stats),"files_moved":0,"media_deleted":0,"user_records_modified":0}),flush=True)
    finally:
        for c in clients:await c.close()

if __name__=="__main__":asyncio.run(main())
