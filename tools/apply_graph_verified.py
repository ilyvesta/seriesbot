"""Apply disjoint independently verified graph pairs, reusing protected journals.

Only a complete four-shard report is accepted. Conflicting graph edges hold;
all live snapshots and references are rechecked by apply_group under reservation.
"""
import asyncio,hashlib,json,os,sys
from pathlib import Path
from collections import Counter,defaultdict
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from tools.apply_protected_years import graph_candidate,apply_group
from tools.apply_release_pairs import metadata_safe

def select(manifests):
    # Do not arbitrate competing production mappings or merge a chain using
    # stale evidence. A shared canonical target may be processed in later waves.
    outgoing=defaultdict(set);incoming=defaultdict(set)
    for m in manifests:
        outgoing[m["source_sid"]].add((m["target_sid"],m["tmdb_id"]))
        incoming[m["target_sid"]].add(m["tmdb_id"])
    sorted_rows=sorted(manifests,key=lambda r:(r["method"]!="all_source_evidence",-r["source_files"],-r["source_anchor_slots"],r["source_sid"],r["target_sid"]))
    used=set();selected=[];held=[]
    for r in sorted_rows:
        a,b=r["source_sid"],r["target_sid"]
        if len(outgoing[a])>1 or len(incoming[b])>1 or b in outgoing or a in incoming:
            held.append((r,"competing_mapping_or_chain"));continue
        if a in used or b in used:
            held.append((r,"shared_identity_next_wave"));continue
        if len(selected)>=60:
            held.append((r,"batch_limit"));continue
        selected.append(r);used|={a,b}
    return selected,held

def read_inputs(root):
    reports=[];manifests=[]
    paths=sorted(Path(root).glob("verified-graph-*/manifests.json"))
    if len(paths)!=4:raise RuntimeError("All four verified shards required")
    for p in paths:
        rows=json.loads(p.with_name("report.json").read_text())
        ms=json.loads(p.read_text())
        expected={frozenset((r["source"],r["target"])) for r in rows if r["status"]=="verified"}
        if len(expected)!=len(ms) or expected!={frozenset((m["source_sid"],m["target_sid"])) for m in ms}:raise RuntimeError("Shard report mismatch")
        reports+=rows;manifests+=ms
    if len(reports)!=289 or len({frozenset((r["source"],r["target"])) for r in reports})!=289:raise RuntimeError("Incomplete graph verification")
    if not all(graph_candidate(r) for r in manifests):raise RuntimeError("Unverified migration manifest")
    return reports,manifests

async def main():
    reports,manifests=read_inputs("graph-verified-input")
    seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
    art=json.loads(Path("metadata/backdrops.json").read_text())
    for r in manifests:
        if not metadata_safe(seed,art,r["source_sid"],r["target_sid"],r["tmdb_id"]):raise RuntimeError("Frozen metadata owner changed")
    selected,held=select(manifests)
    counts=Counter(r["status"] for r in reports)
    print("GRAPH_BATCH_VERIFIED",json.dumps({"reviewed":len(reports),"verification":dict(counts),"verified_pairs":len(manifests),"selected_pairs":len(selected),"selected_files":sum(r["source_files"] for r in selected),"held_pairs":len(held)}),flush=True)
    out=Path("graph-apply-result");out.mkdir(exist_ok=True)
    results=[{"source":r["source_sid"],"target":r["target_sid"],"status":reason,"files":0} for r,reason in held]
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    applied=Counter();files=0
    try:
        fdb=FederatedDB(*dbs)
        for r in selected:
            fp=hashlib.sha256(json.dumps(r,sort_keys=True,separators=(",",":")).encode()).hexdigest()
            status,n=await apply_group(fdb,dbs,r,fp,False)
            a,b=r["source_sid"],r["target_sid"]
            if status in ("applied","already_complete"):
                if any([await db.series_files.count_documents({"sid":a}) for db in dbs]):raise RuntimeError("Source still has files")
                if any([await db.series_shows.find_one({"_id":a},{"_id":1}) for db in dbs]):raise RuntimeError("Source show still present")
                rows=[d for db in dbs if (d:=await db.series_shows.find_one({"_id":b},{"count":1}))]
                actual=sum([await db.series_files.count_documents({"sid":b}) for db in dbs])
                if len(rows)!=1 or rows[0]["count"]!=actual:raise RuntimeError("Target count mismatch")
                files+=n
            applied[status]+=1
            results.append({"source":a,"target":b,"status":status,"files":n,"source_title":r["source_title"],"target_title":r["target_title"]})
            (out/"results.json").write_text(json.dumps(results,ensure_ascii=False,indent=2))
            print("GRAPH_BATCH_RESULT",json.dumps(results[-1],ensure_ascii=False),flush=True)
            await asyncio.sleep(3)
        summary={"verified":len(manifests),"selected":len(selected),"statuses":dict(applied),"held_graph_edges":len(held),"migrated_files":files,"media_deleted":0}
        (out/"summary.json").write_text(json.dumps(summary,indent=2))
        print("GRAPH_BATCH_COMPLETE",json.dumps(summary),flush=True)
    finally:
        (out/"results.json").write_text(json.dumps(results,ensure_ascii=False,indent=2))
        for c in clients:await c.close()
if __name__=="__main__":asyncio.run(main())
