"""Prepare a frozen, read-only consolidation plan from the verified audit.
No DB writes; all original documents are captured using BSON Extended JSON.
Only whole, reference-free same-title identities are eligible here.
"""
import os,sys,json,hashlib,re
from collections import Counter
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import MongoClient
from bson import json_util
from series_catalog import SeriesFile,duplicate_key
from dataclasses import replace
from identity175 import sid as canonical_sid
from normalize import normalize
from alias_integrity import ACTIVE_KEY,analyze

def digest(d):
    return hashlib.sha256(json.dumps(d,sort_keys=True,ensure_ascii=False,default=str,separators=(",",":")).encode()).hexdigest()
def connect():
    clients=[MongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    return [c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
REFS=(("series_watchlists","sids"),("series_progress","sid"),("requests","sid"),("series_movies","sid"))
def protected(db,ids):
    cfg=db.settings.find_one({"_id":"main"}) or {}
    if any(x in (cfg.get("manual_title_overrides") or {}) for x in ids):return "manual_override"
    # Other settings may include curated lists, pinned IDs, or custom mappings.
    # Do not automatically rewrite an unknown reference format.
    if any(x in json.dumps(cfg,default=str) for x in ids):return "settings_reference"
    if db.series_maintenance.find_one({"_id":ACTIVE_KEY}):return "alias_quarantine"
    for c,k in REFS:
        if db[c].find_one({k:{"$in":list(ids)}},{"_id":1}):return "user_reference"
    return None
def rows_for(dbs,collection,query):
    return [(i,d) for i,db in enumerate(dbs) for d in db[collection].find(query,batch_size=400)]
def make_group(dbs,r):
    a,b=r["source_sid"],r["target_sid"]
    ids={a,b}
    if a==b or not all(re.fullmatch("[a-f0-9]{12}",x) for x in ids):return None,"invalid_id"
    if r["user_references"] or r["incoming_aliases"]:return None,"audit_reference_hold"
    for db in dbs:
        reason=protected(db,ids)
        if reason:return None,reason
        if db.series_show_aliases.find_one({"$or":[{"_id":{"$in":list(ids)}},{"sid":a}]}):return None,"alias_reference"
    s=rows_for(dbs,"series_shows",{"_id":{"$in":list(ids)}})
    if len(s)!=2 or {d["_id"] for _,d in s}!=ids:return None,"show_changed"
    by={d["_id"]:(i,d) for i,d in s}
    src=by[a][1];dst=by[b][1]
    if src.get("manual_title") or dst.get("manual_title") or src.get("year") is not None or type(dst.get("year")) is not int:return None,"protected_show"
    if normalize(src["title"])!=normalize(dst["title"]) or canonical_sid(src["title"],None)!=a or canonical_sid(dst["title"],dst["year"])!=b:return None,"title_changed"
    if any(d.get("title")!=by[d["_id"]][1]["title"] or d.get("year")!=by[d["_id"]][1].get("year") for d in r["identities"]):return None,"audit_identity_changed"
    proof={(p["cluster"],p["uid"]):p["sha256"] for pp in r["snapshot"].values() for p in pp}
    fs=rows_for(dbs,"series_files",{"sid":{"$in":list(ids)}})
    if len(fs)!=len(proof) or len({d["_id"] for _,d in fs})!=len(fs):return None,"file_set_changed"
    if any(proof.get((i,d["_id"]))!=digest(d) for i,d in fs):return None,"file_snapshot_changed"
    if any(sum(d["sid"]==k for _,d in fs)!=by[k][1].get("count") for k in ids):return None,"count_changed"
    moves=[]
    for i,d in fs:
        if d["sid"]!=a:continue
        rec=replace(SeriesFile.from_doc(d),sid=b,show=dst["title"],year=dst["year"])
        moves.append({"cluster":i,"before":d,"after":{"sid":b,"show":dst["title"],"year":dst["year"],"dupe_key":duplicate_key(rec)}})
    if not moves:return None,"empty_source"
    return {"source":a,"target":b,"tmdb":r["tmdb_id"],"tvmaze":r["tvmaze_id"],"source_show":by[a],"target_show":by[b],"moves":moves,"target_proof":[{"cluster":i,"uid":d["_id"],"sha256":digest(d)} for i,d in fs if d["sid"]==b]},None
def main():
    dbs=connect(); candidates=json.loads(Path("audit/candidate-mappings.json").read_text())
    assert len(candidates)==320 and all(r["status"]=="unique_production_candidate" for r in candidates)
    out=Path("consolidation-preview");out.mkdir(exist_ok=True)
    groups=[];held=Counter();holds=[];ids=set()
    for i,r in enumerate(candidates,1):
        g,why=make_group(dbs,r)
        if g:
            if ids&{g["source"],g["target"]}:raise RuntimeError("Overlapping candidate groups")
            ids.update((g["source"],g["target"]));groups.append(g)
        else:
            held[why]+=1;holds.append({"source":r["source_sid"],"target":r["target_sid"],"reason":why})
        if i%25==0:print("PREVIEW_PROGRESS",i,len(groups),dict(held),flush=True)
    manifest={"schema":1,"audit_run":48641919457,"groups":groups}
    (out/"manifest.json").write_text(json_util.dumps(manifest,json_options=json_util.CANONICAL_JSON_OPTIONS),encoding="utf-8")
    (out/"holds.json").write_text(json.dumps(holds,indent=2))
    summary={"reviewed":len(candidates),"eligible":len(groups),"files":sum(len(g["moves"]) for g in groups),"held":dict(held),"manifest_sha256":hashlib.sha256((out/"manifest.json").read_bytes()).hexdigest(),"database_writes":0}
    (out/"summary.json").write_text(json.dumps(summary,indent=2))
    print("PREVIEW_COMPLETE",json.dumps(summary),flush=True)
if __name__=="__main__":main()
