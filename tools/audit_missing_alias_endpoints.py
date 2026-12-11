"""Resolve remaining alias blockers into evidence classes, never infer redirects.

Use the live alias graph, file counts, metadata, and reference counts; no
user records or private captions in artifacts. Missing terminals remain
disabled unless a later exact, production-verified correction is approved.
"""
import json,sys
from pathlib import Path
from collections import Counter,defaultdict
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.preview_year_consolidation import connect,REFS
from alias_integrity import analyze
def main():
    dbs=connect()
    seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
    art=json.loads(Path("metadata/backdrops.json").read_text())
    try:
        edges=[];byshow=defaultdict(list);files=Counter()
        for i,db in enumerate(dbs):
            edges.extend(dict(d,cluster=i) for d in db.series_show_aliases.find({},{"sid":1,"updated":1}))
            for d in db.series_shows.find({},{"title":1,"year":1,"count":1,"manual_title":1}):
                byshow[d["_id"]].append(d)
            for d in db.series_files.aggregate([{"$group":{"_id":"$sid","n":{"$sum":1}}}],allowDiskUse=True):
                files[d["_id"]]+=d["n"]
        shows={k:v[0] for k,v in byshow.items() if len(v)==1}
        good,bad,_=analyze(edges,shows)
        ix=defaultdict(list)
        for r in edges:ix[r["_id"]].append(r)
        terminals=defaultdict(list)
        for sid,reason in bad.items():
            if reason!="missing terminal identity":continue
            cur=sid;seen=set()
            while cur not in seen and len(ix[cur])==1 and ix[cur][0].get("sid")!=cur:
                seen.add(cur);cur=ix[cur][0].get("sid")
            terminals[cur].append(sid)
        ids=set(terminals)|{x for ss in terminals.values() for x in ss}
        refs=Counter()
        for db in dbs:
            for col,k in REFS:
                if k=="sids":
                    stages=[{"$match":{k:{"$in":list(ids)}}},{"$unwind":"$"+k},{"$match":{k:{"$in":list(ids)}}},{"$group":{"_id":"$"+k,"n":{"$sum":1}}}]
                else:
                    stages=[{"$match":{k:{"$in":list(ids)}}},{"$group":{"_id":"$"+k,"n":{"$sum":1}}}]
                for d in db[col].aggregate(stages,allowDiskUse=True):refs[d["_id"]]+=d["n"]
        settings=[json.dumps(db.settings.find_one({"_id":"main"}) or {},default=str) for db in dbs]
        out=[];classes=Counter()
        for terminal,sources in terminals.items():
            members={terminal,*sources}
            live=[{"sid":s,"title":shows[s]["title"],"year":shows[s].get("year"),"files":files[s]} for s in sources if s in shows]
            meta=[{"sid":s,"tmdb":seed.get(s,art.get(s,{})).get("tmdb")} for s in members if s in seed or s in art]
            refn=sum(refs[s] for s in members)
            setting=any(s in c for s in members for c in settings)
            if terminal in shows or files[terminal]:classification="terminal_changed_or_orphan"
            elif live:classification="live_source_needs_production_review"
            elif meta or refn or setting:classification="historical_reference_hold"
            else:classification="dormant_unresolved"
            classes[classification]+=len(sources)
            out.append({"terminal":terminal,"aliases":len(sources),"sources":sources,"live_sources":live,"metadata_owners":meta,"user_reference_count":refn,"settings_reference":setting,"classification":classification})
        out.sort(key=lambda d:(d["classification"]!="live_source_needs_production_review",-d["aliases"]))
        summary={"aliases":len(edges),"safe":len(good),"unsafe":len(bad),"missing_terminal_aliases":sum(map(len,terminals.values())),"missing_terminals":len(terminals),"classes":dict(classes),"writes":0,"orphan_file_identities":sum(s not in shows for s in files),"count_drift":sum(d.get("count")!=files[s] for s,d in shows.items())}
        p=Path("alias-endpoints");p.mkdir(exist_ok=True)
        (p/"report.json").write_text(json.dumps({"summary":summary,"terminals":out},ensure_ascii=False,indent=2))
        print("ALIAS_ENDPOINT_SUMMARY",json.dumps(summary),flush=True)
        print("ALIAS_LIVE_SOURCE_SAMPLE",json.dumps([x for x in out if x["live_sources"]][:25],ensure_ascii=False),flush=True)
    finally:
        for db in dbs:db.client.close()
if __name__=="__main__":main()
