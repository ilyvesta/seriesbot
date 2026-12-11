"""Read-only full-catalogue consistency audit. Never repairs from a moving snapshot."""
import json,os,sys,time
from collections import Counter,defaultdict
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.preview_year_consolidation import connect
from alias_integrity import analyze,ACTIVE_KEY
from tools.archive_unsupported_index import EXTS
from normalize import normalize,core_key
def main():
    dbs=connect()
    try:
        started=time.time()
        shows=defaultdict(list);counts=Counter();edges=[];physical=Counter()
        for i,db in enumerate(dbs):
            for d in db.series_shows.find({},{"title":1,"year":1,"count":1,"manual_title":1,"hits":1}):
                shows[d["_id"]].append((i,d))
            for d in db.series_files.aggregate([{"$group":{"_id":"$sid","n":{"$sum":1}}}],allowDiskUse=True):
                counts[d["_id"]]+=d["n"]
            edges.extend(dict(d,cluster=i) for d in db.series_show_aliases.find({},{"sid":1,"updated":1}))
            physical["unsupported"]+=db.series_files.count_documents({"ext":{"$in":sorted(EXTS|{x.upper() for x in EXTS})}})
            physical["subtitles"]+=db.series_files.count_documents({"ext":{"$in":["srt","SRT","ass","ASS","ssa","SSA","vtt","VTT","idx","IDX","sub","SUB"]}})
        unique={sid:v[0][1] for sid,v in shows.items() if len(v)==1}
        targets,bad,_=analyze(edges,unique)
        missing=[{"sid":sid,"files":n} for sid,n in counts.items() if sid not in shows]
        drift=[{"sid":sid,"stored":d.get("count"),"observed":counts[sid]} for sid,d in unique.items() if d.get("count")!=counts[sid]]
        duplicate=[{"sid":sid,"shards":[i for i,d in ds]} for sid,ds in shows.items() if len(ds)>1]
        grouped=defaultdict(list)
        for sid,d in unique.items():grouped[core_key(normalize(d.get("title") or ""))].append({"sid":sid,"title":d.get("title"),"year":d.get("year"),"files":counts[sid],"hits":d.get("hits",0)})
        cohorts=[{"key":k,"identities":v} for k,v in grouped.items() if len(v)>1 and k]
        cohorts.sort(key=lambda g:sum(x["hits"] or 0 for x in g["identities"]),reverse=True)
        summary={"shows":len(shows),"files":sum(counts.values()),"aliases":len(edges),"unsafe_aliases":len(bad),"unsafe_alias_reasons":dict(Counter(bad.values())),"orphan_file_identities":len(missing),"count_drift":len(drift),"duplicate_physical_shows":len(duplicate),"same_title_groups":len(cohorts),"unsupported_index_records":physical["unsupported"],"subtitle_records":physical["subtitles"],"writes":0,"moving_snapshot":True}
        result={"summary":summary,"orphan_files":missing,"count_drift":drift,"duplicate_physical_shows":duplicate,"unsafe_aliases":[{"sid":sid,"reason":reason,"edges":[e for e in edges if e["_id"]==sid]} for sid,reason in bad.items()],"same_title_candidates":cohorts,"elapsed_seconds":time.time()-started}
        p=Path("integrity-audit");p.mkdir(exist_ok=True);(p/"report.json").write_text(json.dumps(result,default=str,ensure_ascii=False,indent=2))
        print("INTEGRITY_SUMMARY",json.dumps(summary),flush=True)
        print("INTEGRITY_ALIAS_SAMPLE",json.dumps(result["unsafe_aliases"][:20],default=str),flush=True)
        print("INTEGRITY_TOP_TITLE_CANDIDATES",json.dumps(cohorts[:20],ensure_ascii=False),flush=True)
        print("INTEGRITY_COUNT_DRIFT",json.dumps(drift[:20]),flush=True)
    finally:
        for db in dbs:db.client.close()
if __name__=="__main__":main()
