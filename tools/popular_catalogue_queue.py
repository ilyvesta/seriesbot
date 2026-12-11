"""Demand-weighted repair queue, using live delivery counts and existing graph evidence.

No writes. A popular show's suspected variants are ranked together; related
productions are not assumed identical. Counters are cumulative file deliveries,
not unique viewers or title-specific search events.
"""
import json,sys
from pathlib import Path
from collections import Counter,defaultdict
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.preview_year_consolidation import connect
from tools.catalogue_graph_audit import compact
from series_parse import parse_series
from normalize import normalize

LIKELY={"strong_release_candidate","named_episode_candidate","single_file_release_candidate"}
def main():
    dbs=connect()
    try:
        shows={}
        for db in dbs:
            for d in db.series_shows.find({"count":{"$gt":0}},{"title":1,"year":1,"count":1,"hits":1,"manual_title":1},batch_size=1000):
                if d["_id"] in shows:raise RuntimeError("Duplicate physical ID")
                shows[d["_id"]]=d
        def hits(a):return max(0,int(shows[a].get("hits",0) or 0))
        top=sorted(shows,key=lambda a:(-hits(a),-shows[a]["count"],a))[:100]
        top_set=set(top);seen=set();rows=[];counts=Counter()
        def info(a):
            d=shows[a]
            return {"sid":a,"title":d["title"],"year":d.get("year"),"files":d["count"],"deliveries":hits(a)}
        paths=sorted(Path("graph-input").glob("**/ranked-candidates.json"))
        if len(paths)!=4:raise RuntimeError("Four graph shards required")
        for p in paths:
            for r in json.loads(p.read_text()):
                a,b=r["source"],r["target"];key=tuple(sorted((a,b)))
                if key in seen:raise RuntimeError("Duplicate graph edge")
                seen.add(key)
                if a not in shows or b not in shows:counts["retired_or_changed"]+=1;continue
                status=r["status"]
                if status not in LIKELY and not ({a,b}&top_set):continue
                # Do not prioritize a misleading high-traffic related
                # production as an approved merge.
                rows.append({"left":info(a),"right":info(b),"combined_deliveries":hits(a)+hits(b),
                    "top_100":bool({a,b}&top_set),"evidence_status":status,
                    "matched_episode_slots":r["matched_episode_slots"],"matched_named_slots":r["matched_named_slots"],
                    "matched_release_fingerprints":r["matched_release_fingerprints"],
                    "reasons":r["reasons"],"priority":"verify" if status in LIKELY else "inspect_only"})
                counts[status]+=1
        if len(seen)!=22118:raise RuntimeError("Original audit count changed")
        rows.sort(key=lambda r:(-r["combined_deliveries"],r["priority"]!="verify",-r["matched_episode_slots"],-r["matched_named_slots"],r["left"]["sid"],r["right"]["sid"]))
        # Independently examine the high-demand identities themselves,
        # not just title variants: flag suspicious stored episode numbering,
        # non-video and parser disagreements for subsequent provider review.
        problems=defaultdict(Counter)
        for db in dbs:
            for f in db.series_files.find({"sid":{"$in":top}},{"sid":1,"name":1,"season":1,"episodes":1,"kind":1,"ext":1,"special":1,"absolute":1,"adopted":1,"manual_title":1,"part":1},batch_size=1000):
                a=f["sid"];x=problems[a];x["records_scanned"]+=1
                if f.get("manual_title") or f.get("adopted"):
                    x["manual_protection"]+=1;continue
                if f.get("kind")!="episode":
                    x["pack_or_other_kind"]+=1;continue
                if str(f.get("ext") or "").casefold().lstrip(".") not in ("mkv","mp4","avi","webm","mov","m4v"):
                    x["nonstandard_extension"]+=1
                if f.get("special") or f.get("absolute") or f.get("part") or f.get("season")==0:
                    x["special_or_absolute_numbering"]+=1;continue
                p=parse_series(f.get("name") or "")
                if p.kind!="episode" or (p.season,list(p.episodes))!=(f.get("season"),f.get("episodes") or []):
                    x["parser_numbering_disagreement"]+=1
                if p.show and compact(p.show)!=compact(shows[a]["title"]):
                    x["parsed_title_disagreement"]+=1
        inventory=[{**info(a),"rank":i+1,"flags":dict(problems[a])} for i,a in enumerate(top)]
        out=Path("popular-queue");out.mkdir(exist_ok=True)
        (out/"ranked-pairs.json").write_text(json.dumps(rows,ensure_ascii=False,indent=2))
        (out/"top-100-inventory.json").write_text(json.dumps(inventory,ensure_ascii=False,indent=2))
        for row in rows[:40]:print("POPULAR_PRIORITY",json.dumps(row,ensure_ascii=False),flush=True)
        for row in inventory[:20]:print("POPULAR_INVENTORY",json.dumps(row,ensure_ascii=False),flush=True)
        print("POPULAR_QUEUE_COMPLETE",json.dumps({"live_identities":len(shows),"graph_pairs_considered":len(seen),"ranked_pairs":len(rows),"status_counts":dict(counts),"top_titles_inspected":len(inventory),"file_records_read":sum(x["records_scanned"] for x in problems.values()),"database_writes":0}),flush=True)
    finally:
        for db in dbs:db.client.close()
if __name__=="__main__":main()
