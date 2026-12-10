"""Inspect the 20 reference-bearing verified identities without changing MongoDB.
Only counts and safe classifications are printed/uploaded; no user identifiers
or raw watchlist/progress/request data leave the database.
"""
import sys,json,hashlib
from pathlib import Path
from collections import Counter,defaultdict
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.preview_year_consolidation import connect,digest,REFS
from alias_integrity import analyze,ACTIVE_KEY
from normalize import normalize
from identity175 import sid
def main():
    dbs=connect()
    prior=json.loads(Path("audit/candidate-mappings.json").read_text())
    groups=[r for r in prior if r["user_references"] or r["incoming_aliases"]]
    if len(groups)!=20:raise RuntimeError("Expected exact 20 protected candidates")
    alias_rows=[d for db in dbs for d in db.series_show_aliases.find({},{"_id":1,"sid":1})]
    by_alias=defaultdict(list)
    for r in alias_rows:by_alias[r["_id"]].append(r)
    all_ids={r["_id"] for r in alias_rows}|{r["sid"] for r in alias_rows}
    show_index={}
    for db in dbs:
        for d in db.series_shows.find({"_id":{"$in":list(all_ids)}},{"title":1,"year":1,"manual_title":1}):
            if d["_id"] in show_index:show_index[d["_id"]]["conflict"]=True
            else:show_index[d["_id"]]=d
    safe,bad,_=analyze(alias_rows,show_index)
    if any(db.series_maintenance.find_one({"_id":ACTIVE_KEY}) for db in dbs):raise RuntimeError("Active alias quarantine")
    settings=[db.settings.find_one({"_id":"main"}) or {} for db in dbs]
    out=[];counts=Counter()
    for r in groups:
        a,b=r["source_sid"],r["target_sid"];ids={a,b}
        row={"source":a,"target":b,"tmdb":r["tmdb_id"],"files":r["source_files"]}
        def hold(reason):row["status"]=reason;out.append(row);counts[reason]+=1
        if any(any(x in json.dumps(cfg,default=str) for x in ids) for cfg in settings):
            hold("settings_reference");continue
        shows=[d for db in dbs for d in db.series_shows.find({"_id":{"$in":list(ids)}})]
        if len(shows)!=2 or {d["_id"] for d in shows}!=ids or any(d.get("manual_title") for d in shows):
            hold("show_changed_or_protected");continue
        by={d["_id"]:d for d in shows};src,dst=by[a],by[b]
        if src.get("year") is not None or type(dst.get("year")) is not int or normalize(src["title"])!=normalize(dst["title"]) or sid(src["title"],None)!=a or sid(dst["title"],dst["year"])!=b:
            hold("identity_changed");continue
        expected={(p["cluster"],p["uid"]):p["sha256"] for pp in r["snapshot"].values() for p in pp}
        live=[(i,d) for i,db in enumerate(dbs) for d in db.series_files.find({"sid":{"$in":list(ids)}},batch_size=300)]
        if len(live)!=len(expected) or len({d["_id"] for _,d in live})!=len(live) or any(expected.get((i,d["_id"]))!=digest(d) for i,d in live) or any(sum(d["sid"]==x for _,d in live)!=by[x]["count"] for x in ids):
            hold("file_snapshot_changed");continue
        outgoing=[x for x in alias_rows if x["_id"] in ids]
        incoming=[x for x in alias_rows if x.get("sid")==a and x["_id"]!=a]
        row["incoming_aliases"]=len(incoming)
        if outgoing or any(x["_id"] in bad or x["_id"] in show_index or len(by_alias[x["_id"]])!=1 for x in incoming):
            hold("unsafe_alias");continue
        source_refs=Counter();target_refs=Counter();progress=[]
        for i,db in enumerate(dbs):
            for c,k in REFS:
                source_refs[c]+=db[c].count_documents({k:a})
                target_refs[c]+=db[c].count_documents({k:b})
            progress.extend((i,d) for d in db.series_progress.find({"sid":a}))
        source_uids=Counter(d["uid"] for _,d in progress)
        conflicts=0
        for uid,n in source_uids.items():
            target_n=sum(db.series_progress.count_documents({"sid":b,"uid":uid}) for db in dbs)
            if n!=1 or target_n:conflicts+=1
        row.update(source_references={k:v for k,v in source_refs.items() if v},target_references={k:v for k,v in target_refs.items() if v},progress_conflicts=conflicts)
        if conflicts:hold("progress_collision_hold")
        elif not any(source_refs.values()) and not incoming:hold("target_only_references_safe")
        elif not any(source_refs.values()):hold("historical_alias_chain_safe")
        else:hold("source_references_need_journal")
    summary={"reviewed":len(groups),"statuses":dict(counts),"potential_files":sum(r["files"] for r in out),"database_writes":0,"user_data_exported":False}
    root=Path("protected-year-review");root.mkdir(exist_ok=True)
    (root/"summary.json").write_text(json.dumps(summary,indent=2))
    (root/"classifications.json").write_text(json.dumps(out,indent=2))
    print("PROTECTED_YEAR_REVIEW",json.dumps(summary),flush=True)
if __name__=="__main__":main()
