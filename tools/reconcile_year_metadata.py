"""Reconcile metadata only for journal-confirmed completed yearless merges.
No writes to MongoDB. Preserve all untouched rows and image identities.
"""
from pathlib import Path
import json,sys,os
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.preview_year_consolidation import connect
from normalize import normalize
def reconcile(seed,art,groups,completed):
    rows=dict(seed);images=dict(art);changes=[]
    for g in groups:
        a,b=g["source"],g["target"]
        if a not in completed:continue
        ident=g["tmdb"];src=rows.get(a);target=rows.get(b);dst=g["target_show"][1]
        if target and target["tmdb"]!=ident:raise ValueError("Target metadata identity mismatch: "+b)
        if src:
            if src["tmdb"]!=ident or target:raise ValueError("Source metadata identity mismatch: "+a)
            if normalize(src["title"])!=normalize(dst["title"]) or src["premiere_year"]!=dst["year"]:raise ValueError("Source card differs from verified production: "+a)
            rows[b]=dict(src,title=dst["title"],year=dst["year"]);del rows[a]
            if a in images:
                if images[a]["tmdb"]!=ident or b in images:raise ValueError("Artwork identity mismatch: "+a)
                images[b]=images.pop(a)
            changes.append({"source":a,"target":b,"tmdb":ident})
    if len(rows)!=len(seed) or len(images)!=len(art):raise ValueError("Metadata or artwork lost")
    if len({r["tmdb"] for r in rows.values()})!=len(rows):raise ValueError("Duplicate TMDB identity")
    if any(k not in rows or rows[k]["tmdb"]!=v["tmdb"] for k,v in images.items()):raise ValueError("Invalid artwork binding")
    return rows,images,changes
def main():
    from tools.apply_year_consolidation import load_manifest
    fp,groups=load_manifest(Path("preview"));dbs=connect()
    seed=Path("metadata/series-metadata.json");art=Path("metadata/backdrops.json")
    # Validate with the expanded bundle's own loader, not the old 4000-row limit.
    import importlib.util
    spec=importlib.util.spec_from_file_location("expanded_series_metadata",seed.parent/"series_metadata.py")
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    old=module.load(seed);old_art=json.loads(art.read_text())
    if len(old) not in (5000,5003):raise ValueError("Expected complete original or targeted-enriched bundle")
    completed=set()
    for g in groups:
        a,b=g["source"],g["target"]
        j=dbs[1].series_maintenance.find_one({"_id":"yearmerge179:"+a})
        if not j or j.get("status")!="complete" or j.get("manifest")!=fp:continue
        if any(db.series_shows.find_one({"_id":a}) or db.series_files.find_one({"sid":a}) for db in dbs):raise ValueError("Source identity still live")
        alias=[r for db in dbs for r in db.series_show_aliases.find({"_id":a})]
        if len(alias)!=1 or alias[0].get("sid")!=b:raise ValueError("Missing canonical alias")
        targets=[r for db in dbs for r in db.series_shows.find({"_id":b})]
        if len(targets)!=1 or targets[0].get("title")!=g["target_show"][1]["title"] or targets[0].get("year")!=g["target_show"][1]["year"]:raise ValueError("Target changed")
        completed.add(a)
    if Path("protected-review/classifications.json").exists() and Path("audit/candidate-mappings.json").exists():
        from tools.apply_protected_years import registry,PREFIX
        protected_fp,protected_groups=registry()
        for candidate in protected_groups:
            a,b=candidate["source_sid"],candidate["target_sid"]
            j=dbs[1].series_maintenance.find_one({"_id":PREFIX+a},{"source":1,"target":1,"tmdb":1,"manifest":1,"status":1,"target_show":1})
            if not j or j.get("status")!="complete" or j.get("manifest")!=protected_fp:continue
            if j["source"]!=a or j["target"]!=b or j["tmdb"]!=candidate["tmdb_id"]:raise ValueError("Protected journal identity mismatch")
            if any(db.series_shows.find_one({"_id":a}) or db.series_files.find_one({"sid":a}) for db in dbs):raise ValueError("Protected source remains live")
            aliases=[d for db in dbs for d in db.series_show_aliases.find({"_id":a})]
            targets=[d for db in dbs for d in db.series_shows.find({"_id":b})]
            if len(aliases)!=1 or aliases[0].get("sid")!=b or len(targets)!=1 or targets[0].get("title")!=j["target_show"][1]["title"] or targets[0].get("year")!=j["target_show"][1]["year"]:raise ValueError("Protected alias or target mismatch")
            groups.append({"source":a,"target":b,"tmdb":j["tmdb"],"target_show":j["target_show"]})
            completed.add(a)
    rows,images,changes=reconcile(old,old_art,groups,completed)
    # Preserve the complete original seed envelope, not only entries.
    obj=json.loads(seed.read_text());obj["entries"]=rows
    out=Path("metadata-reconciliation");out.mkdir(exist_ok=True)
    (out/"series-metadata.json").write_text(json.dumps(obj,ensure_ascii=False,separators=(",",":"))+"\n")
    (out/"backdrops.json").write_text(json.dumps(images,separators=(",",":"))+"\n")
    summary={"completed_groups":len(completed),"metadata_rekeyed":len(changes),"metadata_records":len(rows),"backdrops":len(images),"changes":changes,"database_writes":0}
    (out/"summary.json").write_text(json.dumps(summary,indent=2))
    print("METADATA_RECONCILIATION",json.dumps({k:v for k,v in summary.items() if k!="changes"}),flush=True)
if __name__=="__main__":main()
