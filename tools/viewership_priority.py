"""Add observed Netflix viewing measures to the global popularity repair queue.

Netflix chart data is platform-specific and censored outside the Top 10.
Reported views are runtime-normalized plays, not distinct people. Never use
these title matches as evidence that two catalogue identities are the same.
"""
import csv,datetime as dt,io,json,sys,urllib.request
from pathlib import Path
from collections import defaultdict
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.catalogue_graph_audit import compact
from tools.preview_year_consolidation import connect

URL="https://www.netflix.com/tudum/top10/data/all-weeks-global.tsv"
WINDOWS=(4,13,52)
def read_feed():
    req=urllib.request.Request(URL,headers={"User-Agent":"Catalogue research/1.0","Accept":"text/tab-separated-values,text/plain,*/*"})
    with urllib.request.urlopen(req,timeout=45) as r:
        raw=r.read(16*1024*1024+1)
    if len(raw)>16*1024*1024:raise RuntimeError("Feed too large")
    return parse_feed(raw.decode("utf-8-sig"))
def parse_feed(raw):
    reader=csv.DictReader(io.StringIO(raw),delimiter="\t")
    required={"week","category","weekly_rank","show_title","season_title","weekly_hours_viewed","weekly_views"}
    if not required.issubset(reader.fieldnames or []):raise RuntimeError("Viewing data schema changed")
    rows=[];seen=set()
    for r in reader:
        if not r["category"].casefold().startswith("tv"):continue
        week=dt.date.fromisoformat(r["week"]);rank=int(r["weekly_rank"])
        if not 1<=rank<=10 or week.weekday()!=6 or not r["show_title"].strip():raise RuntimeError("Unexpected chart record")
        key=(week,r["category"],rank)
        if key in seen:raise RuntimeError("Repeated weekly chart rank")
        seen.add(key)
        def number(k):
            s=(r.get(k) or "").strip().replace(",","")
            if s.casefold() in ("","na","n/a","null","none"):return None
            v=int(s)
            if v<0:raise RuntimeError("Negative viewing value")
            return v
        rows.append({"week":week,"category":r["category"],"rank":rank,"title":r["show_title"].strip(),"season":(r.get("season_title") or "").strip(),"views":number("weekly_views"),"hours":number("weekly_hours_viewed")})
    if not rows:raise RuntimeError("No TV chart records")
    return rows

def summarize(rows,latest):
    # Keep English/non-English charts distinct in provenance; season-level
    # entries are summed only within a title label and never across providers.
    groups=defaultdict(list)
    for r in rows:groups[r["title"]].append(r)
    out=[]
    for title,rs in groups.items():
        item={"title":title,"season_labels":sorted({r["season"] for r in rs if r["season"]}),"categories":sorted({r["category"] for r in rs}),"chart_weeks_total":len({r["week"] for r in rs}),"first_chart_week":min(r["week"] for r in rs).isoformat(),"last_chart_week":max(r["week"] for r in rs).isoformat()}
        for w in WINDOWS:
            active=[r for r in rs if 0<=(latest-r["week"]).days<7*w]
            item[f"chart_weeks_{w}w"]=len({r["week"] for r in active})
            for k in ("views","hours"):
                values=[r[k] for r in active if r[k] is not None]
                item[f"{k}_{w}w"]=sum(values) if values else None
                item[f"{k}_rows_{w}w"]=len(values)
                item[f"{k}_missing_rows_{w}w"]=len(active)-len(values)
        out.append(item)
    return out

def rankings(rows):
    out={}
    for w in WINDOWS:
        for k in ("views","hours"):
            key=f"{k}_{w}w"
            eligible=sorted((r for r in rows if r[key] is not None),key=lambda r:(-r[key],r["title"]))
            for i,r in enumerate(eligible,1):r[key+"_rank"]=i
            out[key]=eligible[:100]
    return out

def main():
    rows=read_feed();latest=max(r["week"] for r in rows);today=dt.datetime.now(dt.timezone.utc).date()
    if latest>today or (today-latest).days>21:raise RuntimeError("Stale or future-dated Netflix data: "+latest.isoformat())
    if len({r["week"] for r in rows})<52:raise RuntimeError("Incomplete historical feed")
    data=summarize(rows,latest);lanes=rankings(data)
    global_path=Path("global-input/ranked-productions.json")
    global_queue=json.loads(global_path.read_text())
    # Preserve the original TMDB and local priority lists; measured views
    # create a distinct priority lane, not a zero penalty for missing figures.
    by_name=defaultdict(set)
    by_id={}
    for r in global_queue:
        by_id[r["tmdb"]]=r
        for name in (r["name"],r.get("original_name")):
            if compact(name):by_name[compact(name)].add(r["tmdb"])
    dbs=connect()
    try:
        local=defaultdict(list)
        for db in dbs:
            for r in db.series_shows.find({"count":{"$gt":0}},{"title":1,"year":1,"count":1,"hits":1},batch_size=1000):
                local[compact(r["title"])].append({"sid":r["_id"],"title":r["title"],"year":r.get("year"),"files":r["count"],"deliveries":r.get("hits",0)})
    finally:
        for db in dbs:db.client.close()
    selected={r["title"]:r for lane in lanes.values() for r in lane}
    for r in selected.values():
        key=compact(r["title"]);ids=sorted(by_name[key])
        r["candidate_tmdb_ids"]=ids
        r["local_title_candidates"]=local[key]
        r["mapping_status"]="title_only_unverified" if len(ids)==1 else "ambiguous_or_unmatched"
        r["global_priority_scores"]=[{"tmdb":i,"score":by_id[i]["priority_score"]} for i in ids]
    out=Path("viewership-priority");out.mkdir(exist_ok=True)
    def save(n,o):(out/n).write_text(json.dumps(o,ensure_ascii=False,indent=2))
    save("viewing-lanes.json",{k:[r["title"] for r in v] for k,v in lanes.items()})
    save("viewing-title-candidates.json",list(selected.values()))
    save("global-priority-retained.json",global_queue)
    summary={"source":URL,"latest_week":latest.isoformat(),"retrieved_utc":dt.datetime.now(dt.timezone.utc).isoformat(),"coverage":"Netflix weekly TV Top 10 only; unranked views unknown","chart_records":len(rows),"missing_views_rows":sum(r["views"] is None for r in rows),"missing_hours_rows":sum(r["hours"] is None for r in rows),"distinct_title_labels":len(data),"selected_title_labels":len(selected),"local_title_matches":sum(bool(r["local_title_candidates"]) for r in selected.values()),"database_writes":0}
    save("summary.json",summary)
    for k,v in lanes.items():
        print("VIEWERSHIP_LANE",k,json.dumps([{"title":r["title"],"value":r[k],"local_candidates":len(r["local_title_candidates"]),"candidate_tmdb_ids":r["candidate_tmdb_ids"]} for r in v[:12]],ensure_ascii=False),flush=True)
    print("VIEWERSHIP_COMPLETE",json.dumps(summary),flush=True)
if __name__=="__main__":main()
