"""Read-only federated parser census. Only aggregate counts leave the database."""
from __future__ import annotations
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import MongoClient
from normalize import normalize
from series_catalog import _parse_series_text
from series_parse import VIDEO_EXTS, SUB_EXTS

def audit(dbs,review=None):
    counts=Counter(); shows=defaultdict(list); titles=defaultdict(set)
    for db in dbs:
        counts["cluster_databases"]+=1
        for d in db.series_shows.find({},{"title":1,"year":1,"count":1,"manual_title":1},batch_size=2000):
            shows[d["_id"]].append(d); titles[normalize(d.get("title"))].add(d["_id"])
            counts["show_documents"]+=1
    counts["distinct_show_ids"]=len(shows)
    counts["duplicate_show_documents"]=counts["show_documents"]-len(shows)
    config=dbs[0].settings.find_one({"_id":"main"},{"custom_promos":1,"parser_rules":1}) or {}
    actual=Counter(); matching=Counter(); candidate=Counter(); target_ids=defaultdict(set)
    for db in dbs:
        counts["starting_file_count"]+=db.series_files.count_documents({})
        for d in db.series_files.find({},{"sid":1,"show":1,"year":1,"season":1,"episodes":1,"kind":1,"name":1,"ext":1,"manual_title":1,"adopted":1,"special":1,"part":1},batch_size=1000):
            counts["files_examined"]+=1
            sid=d.get("sid"); actual[sid]+=1
            if sid not in shows: counts["orphan_files"]+=1
            if d.get("manual_title") or d.get("adopted"): counts["manual_or_adopted"]+=1
            p=_parse_series_text(d.get("name") or "",config.get("custom_promos") or [],rules=config.get("parser_rules"))
            ext=str(d.get("ext") or "").lower()
            if ext not in VIDEO_EXTS|SUB_EXTS: counts["nonmedia_or_unknown_extension"]+=1
            if p.kind not in ("episode","pack") or not p.show:
                counts["unreadable_or_ambiguous"]+=1
            else:
                equal_title=normalize(p.show)==normalize(d.get("show"))
                equal_year=p.year==d.get("year") or p.year is None
                equal_number=(p.season,p.episodes,p.kind)==(d.get("season",0),tuple(d.get("episodes") or ()),d.get("kind"))
                counts["exact_or_year_omitted" if equal_title and equal_year and equal_number else "parser_difference"]+=1
                if not equal_title: counts["title_difference"]+=1
                if not equal_year: counts["explicit_year_difference"]+=1
                if not equal_number: counts["number_or_kind_difference"]+=1
                if equal_title and equal_year and equal_number and ext in VIDEO_EXTS: matching[sid]+=1
                if "parent_required" in p.rule_hits: counts["parent_required"]+=1
                for rule in p.rule_hits:
                    if rule in {"repeated_episode_labels","audited_export_prefix","dp_episode_title","video_dimensions","wwf_dated_export"}:
                        counts["rule_"+rule]+=1
                if not equal_title and equal_number and not d.get("manual_title") and not d.get("adopted") and not d.get("special") and not d.get("part") and ext in VIDEO_EXTS:
                    valid={t for t in titles.get(normalize(p.show),set()) if t!=sid and len(shows[t])==1 and not shows[t][0].get("manual_title") and (not p.year or p.year==shows[t][0].get("year")) and (not d.get("year") or d.get("year")==shows[t][0].get("year"))}
                    if len(valid)==1:
                        candidate[sid]+=1; target_ids[sid].update(valid)
                    elif len(valid)>1: counts["ambiguous_destination"]+=1
            if counts["files_examined"]%25000==0:
                print(f"Examined {counts['files_examined']:,} series files; read only.",flush=True)
        counts["ending_file_count"]+=db.series_files.count_documents({})
    complete={}
    for sid,n in candidate.items():
        dest=target_ids[sid]
        if len(shows.get(sid,[]))==1 and n==actual[sid]==shows[sid][0].get("count") and len(dest)==1 and matching[next(iter(dest))]>=2:
            counts["complete_same_number_candidate_identities"]+=1
            counts["complete_same_number_candidate_files"]+=n
            complete[sid]=next(iter(dest))
        else: counts["candidate_held_files"]+=n
    if review is not None:counts.update(review(dbs,complete,shows,config))
    return dict(sorted(counts.items()))

def main():
    locations=[]
    for uri_key,db_key in [("SERIES_MONGO_URI","SERIES_DB"),("SERIES_MONGO_URI_2","SERIES_DB_2")]:
        uri=os.environ.get(uri_key)
        if uri:
            pair=(uri,os.environ.get(db_key) or os.environ.get("SERIES_DB") or "seriesbot")
            if pair not in locations: locations.append(pair)
    if not locations: raise SystemExit("SERIES_MONGO_URI is not configured")
    if len(locations)!=2: raise SystemExit("Both distinct series databases must be configured for full coverage")
    clients=[]
    try:
        for uri,db in locations: clients.append(MongoClient(uri,serverSelectionTimeoutMS=30000))
        result=audit([client[db] for client,(_,db) in zip(clients,locations)])
    except Exception as exc:
        print("Audit stopped: "+type(exc).__name__,file=sys.stderr)
        raise SystemExit(1)
    finally:
        for client in clients: client.close()
    Path("parser-audit").mkdir(exist_ok=True)
    Path("parser-audit/summary.json").write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps(result,indent=2))
    print("Read-only census; counts are review leads, not approved repairs.")
if __name__=="__main__": main()
