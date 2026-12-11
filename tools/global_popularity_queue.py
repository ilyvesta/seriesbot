"""Rank catalogue investigations using global demand AND local delivery counters.

Provider charts are live TMDB lists, not a claim of worldwide streaming views.
Provider IDs, original titles, release years and local metadata bindings are
retained. Title similarities are candidate discovery only; never merge here.
"""
import json,os,sys,datetime,re
from pathlib import Path
from collections import defaultdict,Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.identity_audit import TMDB
from tools.preview_year_consolidation import connect
from tools.catalogue_graph_audit import compact,candidate_pairs
from series_parse import parse_series

# Normalize chart depths so an entry from a smaller chart is not penalized
# simply because that chart has fewer results. Local usage is a separate signal.
CHARTS=[
 ("airing_today","tv/airing_today",{},100,"current",0.90),
 ("on_the_air","tv/on_the_air",{},100,"current",1.00),
 ("trending_week","trending/tv/week",{},100,"current",1.00),
 ("worldwide_popular","tv/popular",{},200,"global",1.00),
 ("most_voted","discover/tv",{"sort_by":"vote_count.desc","vote_count.gte":100},200,"historical",1.00),
 ("top_rated","tv/top_rated",{},200,"historical",0.80),
]
# Recognition across decades, including older series that no longer trend.
for start,end in [(1950,1989),(1990,1999),(2000,2009),(2010,2019),(2020,2026)]:
    CHARTS.append((f"era_{start}_{end}","discover/tv",{"sort_by":"vote_count.desc","vote_count.gte":100,"first_air_date.gte":f"{start}-01-01","first_air_date.lte":f"{end}-12-31"},60,"historical",0.75))

def chart_rows(tm,path,params,limit):
    rows=[];seen=set()
    for page in range(1,(limit+19)//20+1):
        data=tm.get(path,{"language":"en-US",**params,"page":page})
        for p in data.get("results",[]):
            if type(p.get("id")) is int and p.get("name") and p["id"] not in seen:
                rows.append(p);seen.add(p["id"])
        if page>=data.get("total_pages",1):break
    return rows[:limit]

def ranking(tm):
    titles={};chart_report=[]
    for label,path,params,limit,category,weight in CHARTS:
        rows=chart_rows(tm,path,params,limit)
        if not rows:raise RuntimeError("Empty chart: "+label)
        chart_report.append({"chart":label,"count":len(rows),"category":category,"weight":weight})
        for rank,p in enumerate(rows,1):
            t=titles.setdefault(p["id"],{"tmdb":p["id"],"name":p["name"],"original_name":p.get("original_name"),"year":str(p.get("first_air_date") or "")[:4],"origin_country":p.get("origin_country") or [],"vote_count":p.get("vote_count",0),"popularity":p.get("popularity",0),"charts":{},"scores":{}})
            # Chart rank, not raw popularity metric, makes the independent
            # lists comparable. Multiple lists within one category do not
            # multiply the weight of that category.
            value=weight*(1-(rank-1)/max(1,limit))
            t["charts"][label]=rank
            t["scores"][category]=max(t["scores"].get(category,0),value)
    return titles,chart_report

def main():
    tm=TMDB(os.environ["TMDB_READ_TOKEN"],200)
    providers,charts=ranking(tm)
    dbs=connect()
    try:
        seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
        shows={}
        for db in dbs:
            for d in db.series_shows.find({"count":{"$gt":0}},{"title":1,"year":1,"count":1,"hits":1,"manual_title":1},batch_size=1000):
                if d["_id"] in shows:raise RuntimeError("Duplicate physical identity")
                shows[d["_id"]]=d
        def hits(a):return max(0,int(shows[a].get("hits",0) or 0))
        ordered=sorted(shows,key=lambda a:(-hits(a),-shows[a]["count"],a))
        local_rank={a:i+1 for i,a in enumerate(ordered)}
        def local_score(a):
            r=local_rank[a]
            return max(0,1-(r-1)/500) if hits(a)>0 else 0
        index=defaultdict(set)
        owners=defaultdict(set)
        for a,d in shows.items():
            index[compact(d["title"])].add(a)
            if a in seed and type(seed[a].get("tmdb")) is int:owners[seed[a]["tmdb"]].add(a)
        provider_keys=defaultdict(set)
        for tid,p in providers.items():
            for key in {compact(p["name"]),compact(p.get("original_name"))}-{""}:provider_keys[key].add(tid)
        matches=defaultdict(set);seen_providers=defaultdict(set)
        for tid,p in providers.items():
            for key in {compact(p["name"]),compact(p.get("original_name"))}-{""}:
                for a in index[key]:
                    # Even a mismatched release year may be a mislabeled
                    # identity. Do not treat a title match as confirmation.
                    matches[tid].add(a);seen_providers[a].add(tid)
            for a in owners[tid]:
                matches[tid].add(a);seen_providers[a].add(tid)
        # Include newly discovered variants, not only a stale audit snapshot.
        edges,_,wide=candidate_pairs(shows,seed)
        adjacent=defaultdict(list)
        for (a,b),reasons in edges.items():
            adjacent[a].append((b,reasons));adjacent[b].append((a,reasons))
        graph={}
        paths=sorted(Path("graph-input").glob("**/ranked-candidates.json"))
        if len(paths)!=4:raise RuntimeError("Original graph shards required")
        for path in paths:
            for row in json.loads(path.read_text()):
                graph[frozenset((row["source"],row["target"]))]=row
        def info(a):
            d=shows[a]
            return {"sid":a,"title":d["title"],"year":d.get("year"),"files":d["count"],"deliveries":hits(a),"local_rank":local_rank[a],"metadata_tmdb":seed.get(a,{}).get("tmdb"),"manual":bool(d.get("manual_title"))}
        queue=[];unmatched=[];pair_rows={}
        for tid,p in providers.items():
            anchors=matches[tid]
            if not anchors:
                unmatched.append(p);continue
            candidates=set(anchors);links=[]
            for a in anchors:
                for b,why in adjacent[a]:
                    if b in anchors and a>b:continue
                    # Metadata conflicts and alternate productions remain
                    # visible as explicit holds rather than automatic merges.
                    candidates.add(b)
                    ev=graph.get(frozenset((a,b)),{})
                    status=ev.get("status","new_candidate")
                    if any(seed.get(x,{}).get("tmdb") not in (None,tid) for x in (a,b)):status="competing_metadata"
                    if any(shows[x].get("manual_title") for x in (a,b)):status="manual_hold"
                    if shows[a].get("year") and shows[b].get("year") and shows[a]["year"]!=shows[b]["year"] and status not in ("competing_metadata","manual_hold"):status="different_year_review"
                    links.append({"a":a,"b":b,"reasons":sorted(why),"status":status,"matched_release_fingerprints":ev.get("matched_release_fingerprints",0),"matched_named_slots":ev.get("matched_named_slots",0)})
            c=p["scores"]
            # 85% external demand; 15% local. External components are
            # independent and use best normalized rank within each category.
            score=100*(.40*c.get("current",0)+.25*c.get("global",0)+.20*c.get("historical",0)+.15*max(local_score(a) for a in anchors))
            # Keep an independent lane for historically prominent series
            # and one for currently airing/trending shows.
            queue.append({**p,"priority_score":round(score,3),"local_deliveries":sum(hits(a) for a in anchors),"anchors":[info(a) for a in sorted(anchors)],"variants":[info(a) for a in sorted(candidates-anchors)],"links":links,"ambiguous_anchor_ids":[a for a in sorted(anchors) if len(seen_providers[a])>1],"candidate_identity_count":len(candidates)})
        queue.sort(key=lambda p:(-p["priority_score"],-p["local_deliveries"],p["tmdb"]))
        def lane(category,limit):
            return sorted((p for p in queue if p["scores"].get(category,0)>0),key=lambda p:(-p["scores"][category],-p["priority_score"],p["tmdb"]))[:limit]
        lanes={"current":lane("current",100),"historical":lane("historical",100),"global":lane("global",100)}
        chosen={p["tmdb"]:p for p in queue[:100]}
        for lane_rows in lanes.values():
            for p in lane_rows:chosen[p["tmdb"]]=p
        inspect_ids={a["sid"] for p in chosen.values() for a in p["anchors"]}
        # Also include the local top 100, even when absent from every chart.
        inspect_ids.update(ordered[:100])
        flags=defaultdict(Counter)
        ids=sorted(inspect_ids)
        for i in range(0,len(ids),250):
            for db in dbs:
                for f in db.series_files.find({"sid":{"$in":ids[i:i+250]}},{"sid":1,"name":1,"season":1,"episodes":1,"kind":1,"ext":1,"manual_title":1,"adopted":1,"special":1,"absolute":1,"part":1},batch_size=1000):
                    a=f["sid"];z=flags[a];z["scanned"]+=1
                    if f.get("manual_title") or f.get("adopted"):z["protected"]+=1;continue
                    if f.get("kind")!="episode":z["pack_or_other"]+=1;continue
                    if str(f.get("ext") or "").casefold().lstrip(".") not in ("mkv","mp4","avi","webm","mov","m4v"):z["nonvideo_or_other_extension"]+=1
                    if f.get("special") or f.get("absolute") or f.get("part") or f.get("season")==0:z["special_or_absolute"]+=1;continue
                    p=parse_series(f.get("name") or "")
                    if p.kind!="episode" or (p.season,list(p.episodes))!=(f.get("season"),f.get("episodes") or []):z["numbering_disagreement"]+=1
                    if p.show and compact(p.show)!=compact(shows[a]["title"]):z["title_disagreement"]+=1
        for p in queue:
            for a in p["anchors"]:
                a["inventory_flags"]=dict(flags[a["sid"]])
            for l in p["links"]:
                key=frozenset((l["a"],l["b"]))
                row={"provider":p["tmdb"],"provider_title":p["name"],"priority_score":p["priority_score"],"local_deliveries":p["local_deliveries"],"left":info(l["a"]),"right":info(l["b"]),**l}
                prev=pair_rows.get(key)
                if prev is None:pair_rows[key]={**row,"possible_providers":[p["tmdb"]]}
                else:
                    prev["possible_providers"].append(p["tmdb"])
                    if row["priority_score"]>prev["priority_score"]:pair_rows[key]={**row,"possible_providers":prev["possible_providers"]}
        ranked=sorted(pair_rows.values(),key=lambda p:(-p["priority_score"],-p["matched_release_fingerprints"],-p["matched_named_slots"],p["a"],p["b"]))
        out=Path("global-popularity");out.mkdir(exist_ok=True)
        def save(n,o):(out/n).write_text(json.dumps(o,ensure_ascii=False,indent=2))
        save("provider-charts.json",{"retrieved_utc":datetime.datetime.now(datetime.timezone.utc).isoformat(),"charts":charts,"productions":list(providers.values())})
        save("ranked-productions.json",queue)
        save("ranked-pairs.json",ranked)
        save("priority-lanes.json",{k:[{"tmdb":p["tmdb"],"title":p["name"],"score":p["priority_score"],"chart_ranks":p["charts"],"candidate_identity_count":p["candidate_identity_count"]} for p in v] for k,v in lanes.items()})
        save("unmatched-provider-titles.json",unmatched)
        save("local-top100.json",[dict(info(a),inventory_flags=dict(flags[a])) for a in ordered[:100]])
        for k,v in lanes.items():
            print("GLOBAL_LANE",k,json.dumps([{"title":p["name"],"year":p["year"],"tmdb":p["tmdb"],"score":p["priority_score"],"identities":p["candidate_identity_count"],"chart_ranks":p["charts"]} for p in v[:15]],ensure_ascii=False),flush=True)
        for p in [r for r in queue if r["links"]][:25]:
            print("GLOBAL_PRIORITY",json.dumps({"title":p["name"],"tmdb":p["tmdb"],"score":p["priority_score"],"charts":p["charts"],"anchors":p["anchors"],"variants":p["variants"][:12],"links":len(p["links"])},ensure_ascii=False),flush=True)
        summary={"provider_productions":len(providers),"charts":charts,"matched_productions":len(queue),"unmatched_productions":len(unmatched),"candidate_pairs":len(ranked),"inspected_identities":len(inspect_ids),"files_read":sum(z["scanned"] for z in flags.values()),"provider_requests":tm.calls,"database_writes":0,"weights":{"current":.40,"global":.25,"historical":.20,"local":.15},"wide_candidate_buckets":wide}
        save("summary.json",summary)
        print("GLOBAL_POPULARITY_COMPLETE",json.dumps(summary),flush=True)
    finally:
        for db in dbs:db.client.close()
if __name__=="__main__":main()
