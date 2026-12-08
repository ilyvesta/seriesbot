#!/usr/bin/env python3
"""Read-only fragmented identity audit, across both physical databases.
All 1–5-file identities are inventoried. Metadata checks are bounded; every
unexamined or ambiguous record remains review-only. No repair authorization."""
from collections import Counter, defaultdict
from pathlib import Path
import os,sys,json,re,hashlib
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import MongoClient
from normalize import normalize,core_key
from alias_integrity import analyze
from tools.singleton_audit import chunks, collect_runs, LEAD
from tools.singleton_stage2 import HINTS, ALIASES, Metadata, eligible, tail
from tools.singleton_final import EXTRA, fingerprint
from tools.identity_audit import episode_evidence
from series_parse import parse_series

def key(t):return core_key(normalize(t))
def read(folder,name):return json.loads(Path(folder,name+".json").read_text(encoding="utf-8"))
def emit(label, obj):print(label+" "+json.dumps(obj,ensure_ascii=False,default=str),flush=True)
def save(name,obj):Path("fragmented-audit",name+".json").write_text(json.dumps(obj,ensure_ascii=False,indent=2,default=str),encoding="utf-8")
NONMEDIA={"txt","nfo","db","eac3","flac"}
STRIP_HEAD=re.compile(r"^(?:ep?\s*\d{1,4}|s\d{1,2}e\d{1,4}|end)\s+",re.I)
STRIP_TAIL=re.compile(r"\s+(?:1080p|720p|480p|540p|x264|x265|hevc|web dl|webrip|fanszz|adrama lovers|brewfiles|end|finale|(?:19|20)\d{2})$",re.I)

def main():
    uris=[os.environ["SERIES_MONGO_URI"],os.environ["SERIES_MONGO_URI_2"]]
    names=[os.getenv("SERIES_DB") or "seriesbot",os.getenv("SERIES_DB_2") or os.getenv("SERIES_DB") or "seriesbot"]
    clients=[MongoClient(u,serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for u in uris]
    dbs=[c[n] for c,n in zip(clients,names)]
    shows={};aliases=[];overrides=set()
    for db in dbs:
        for d in db.series_shows.find({},{"title":1,"year":1,"count":1,"manual_title":1},batch_size=500):
            if d["_id"] in shows:raise RuntimeError("Duplicate show identity")
            shows[d["_id"]]=d
        aliases.extend(db.series_show_aliases.find({},{"sid":1,"updated":1}))
        cfg=db.settings.find_one({"_id":"main"},{"manual_title_overrides":1}) or {}
        overrides.update((cfg.get("manual_title_overrides") or {}).keys())
        if db.series_maintenance.find_one({"_id":"alias174-active"}):raise RuntimeError("Active alias quarantine")
    redirects,unsafe,_=analyze(aliases,shows)
    def protected(s):return bool(s.get("manual_title") or s["_id"] in overrides or s["_id"] in unsafe or redirects.get(s["_id"],s["_id"])!=s["_id"])
    small={i:s for i,s in shows.items() if 1<=s.get("count",0)<=5}
    children=defaultdict(list); uid_seen=set()
    for db in dbs:
        for ids in chunks(sorted(small)):
            for d in db.series_files.find({"sid":{"$in":ids}},batch_size=500):
                if d["_id"] in uid_seen:raise RuntimeError("Duplicate physical file UID")
                uid_seen.add(d["_id"]);children[d["sid"]].append(d)
    stable={s for s,v in children.items() if len(v)==small[s]["count"]}
    rows={d["_id"]:d for s in stable for d in children[s]}
    bykey=defaultdict(list);compact=defaultdict(list)
    for s in shows.values():
        k=key(s["title"]);bykey[k].append(s);compact[k.replace(" ","")].append(s)
    hist=Counter(s["count"] for s in small.values())
    leading=[d for d in rows.values() if LEAD.match(d.get("name",""))]
    runs=collect_runs(leading)
    def sizes(run):return {small[d["sid"]]["count"] for d in run}
    mixed=[r for r in runs if 1 in sizes(r) and any(x>1 for x in sizes(r))]
    emit("FRAGMENT_SNAPSHOT",{"identities":len(small),"stored_files":sum(s["count"] for s in small.values()),"actual_files":len(uid_seen),"stable_identities":len(stable),"unstable":len(small)-len(stable),"size_histogram":dict(hist),"leading_files":len(leading),"leading_non_singleton_files":sum(small[d["sid"]]["count"]>1 for d in leading),"leading_non_singleton_ids":len({d["sid"] for d in leading if small[d["sid"]]["count"]>1}),"runs":len(runs),"run_files":sum(map(len,runs)),"mixed_runs":len(mixed),"mixed_singleton_files":sum(small[d["sid"]]["count"]==1 for r in mixed for d in r),"mixed_other_files":sum(small[d["sid"]]["count"]>1 for r in mixed for d in r)})
    # Each source is inventoried, including all children and possible small
    # parent identities. Title similarities are search seeds, not corrections.
    inventory=[]; categories=Counter(); media=[]; title_tasks=defaultdict(list)
    for sid,s in sorted(small.items()):
        k=key(s["title"]); compat=lambda p:p["_id"]!=sid and (not p.get("year") or not s.get("year") or p["year"]==s["year"])
        same=[p for p in bykey[k] if compat(p)]
        joined=[p for p in compact[k.replace(" ","")] if key(p["title"])!=k and compat(p)]
        clean=STRIP_TAIL.sub("",STRIP_HEAD.sub("",k)).strip()
        stripped=[p for p in bykey[clean] if clean!=k and compat(p)]
        edge={}
        w=k.split()
        for n in range(1,min(4,len(w)-1)):
            for t in [ " ".join(w[n:])," ".join(w[:-n]) ]:
                if len(t)>=7:
                    for p in bykey[t]:
                        if compat(p):edge[p["_id"]]=p
        group="same" if same else "compact" if joined else "stripped" if stripped else "edge" if edge else "none"
        candidates=same or joined or stripped or list(edge.values())
        categories[(s["count"],group)]+=1
        ds=children.get(sid,[])
        for d in ds:
            ext=str(d.get("ext","")).lower()
            if ext in NONMEDIA and d.get("name","").rsplit(".",1)[-1].lower()==ext:
                media.append({"uid":d["_id"],"sid":sid,"size":s["count"],"name":d["name"],"ext":ext,"protected":protected(s) or bool(d.get("adopted") or d.get("manual_title"))})
            # Independent evidence from a title-first filename only. Never
            # strip arbitrary words to make the filename match a parent.
            if sid not in stable or protected(s) or d.get("adopted") or d.get("manual_title") or not eligible(d) or LEAD.match(d.get("name","")):continue
            if group not in ("same","compact","stripped") or len(candidates)>3:continue
            for p in candidates:
                if protected(p):continue
                q=parse_series(d["name"])
                if q.kind!="episode" or key(q.show)!=key(p["title"]) or q.season!=d.get("season") or list(q.episodes)!=d.get("episodes") or not 1<=q.season<=60:continue
                ev=episode_evidence(d,p["title"],p.get("year"))
                if ev: title_tasks[(p["title"],q.season)].append((d,p,ev))
        inventory.append({"sid":sid,"title":s["title"],"year":s.get("year"),"count":s["count"],"stable":sid in stable,"protected":protected(s),"title_candidate_class":group,"candidate_ids":[p["_id"] for p in candidates],"files":[{"uid":d["_id"],"filename":d.get("name"),"season":d.get("season"),"episodes":d.get("episodes"),"kind":d.get("kind"),"part":d.get("part"),"special":d.get("special"),"channel":d.get("channel"),"message_id":d.get("message_id"),"adopted":d.get("adopted"),"manual_title":d.get("manual_title")} for d in ds]})
    Path("fragmented-audit").mkdir(exist_ok=True)
    save("inventory",inventory);save("nonmedia-review",media)
    emit("FRAGMENT_TITLE_COUNTS",{"by_size_and_class":{str(n)+":"+k:v for (n,k),v in categories.items()},"nonmedia_files":len(media),"nonmedia_ids":len({d["sid"] for d in media}),"title_first_metadata_tasks":sum(map(len,title_tasks.values()))})
    # Reuse earlier researched hints and exact match evidence, not arbitrary
    # channel-wide rules. Evidence in one episode is never inherited by another.
    prior=read("stage2","run-evidence")
    prev={r["uid"]:r for r in read("final","number-preserving-review")}
    old_runs=read("prior","runs")
    seeds=defaultdict(set)
    for r in prior:
        for e in r["evidence"]:seeds[r["uid"]].add((e["parent"],"en-US"))
    for r in old_runs:
        for uid in r["files"]:
            for t in r.get("candidate_parents",[])[:3]:seeds[uid].add((t,"en-US"))
    tasks=defaultdict(list); run_report=[]
    for i,run in enumerate(runs):
        ch=run[0]["channel"];lo=run[0]["message_id"];hi=run[-1]["message_id"];season=run[0].get("season",0)
        hints={(t,l) for c,a,b,t,l in HINTS if ch==c and lo>=a and hi<=b}
        for d in run:hints.update(seeds.get(d["_id"],set()))
        neighbors=Counter()
        for db in dbs:
            for d in db.series_files.find({"channel":ch,"message_id":{"$gte":lo-12,"$lte":hi+12}},{"sid":1,"name":1}).limit(200):
                p=shows.get(d["sid"])
                if p and p.get("count",0)>1 and not LEAD.match(d.get("name","")) and len(key(p["title"]))>=4 and key(p["title"]) in key(d.get("name","")):neighbors[p["title"]]+=1
        hints.update((t,"en-US") for t,n in neighbors.most_common(4) if n>=2)
        # Prefer researched intervals; limit low-quality neighborhood seeds.
        ordered=sorted(hints,key=lambda x:(not any(x[0]==t and ch==c and lo>=a and hi<=b for c,a,b,t,l in HINTS),-neighbors[x[0]],x))[:8]
        for t,l in ordered:tasks[(t,l,season)].append((i,run))
        run_report.append({"id":i,"channel":ch,"first":lo,"last":hi,"files":[d["_id"] for d in run],"source_sizes":dict(Counter(small[d["sid"]]["count"] for d in run)),"hints":ordered})
        if (i+1)%50==0:emit("FRAGMENT_NEIGHBOR_PROGRESS",{"runs":i+1,"total":len(runs)})
    save("runs",run_report)
    emit("FRAGMENT_HINTS",{"runs_with_hints":sum(bool(r["hints"]) for r in run_report),"files_in_hinted_runs":sum(len(r["files"]) for r in run_report if r["hints"]),"metadata_groups":len(tasks)})
    md=Metadata(); matches=defaultdict(list); completed_tasks=set(); deferred=[]
    # Prioritize groups with additional non-singleton files and known parents.
    order=sorted(tasks,key=lambda k:(-sum(small[d["sid"]]["count"]>1 for _,r in tasks[k] for d in r),-sum(len(r) for _,r in tasks[k]),k))
    for index,(t,lang,season) in enumerate(order):
        if md.tm.calls>=1650 or md.tv_calls>=450:
            deferred.append((t,lang,season));continue
        opts=md.episodes(t,lang,{season} if 1<=season<=60 else None)
        completed_tasks.add((t,lang,season))
        for (provider,ident),m in opts.items():
            names=[t]+ALIASES.get(t,[])+EXTRA.get(t,[])
            candidates={p["_id"]:p for name in names for p in bykey[key(name)] if not p.get("year") or str(p["year"])==m["year"]}
            for run_id,run in tasks[(t,lang,season)]:
                evidence=[]
                for d in run:
                    if not eligible(d):continue
                    parsed=tail(d)
                    if not parsed:continue
                    se,ep,et=parsed
                    if len(et)<5 or d.get("season")!=se or d.get("episodes")!=[ep]:continue
                    if se==0 and re.match(r"^\s*S0+E",d["name"],re.I):continue
                    for s,e,official,air,raw in m["episodes"]:
                        if se and se!=s:continue
                        kind="exact" if et==official else "segment" if not se and any(et==normalize(x) for x in re.split(r"\s*/\s*|\s+\|\s+",raw)) else None
                        if kind:evidence.append((d,s,e,ep,et,kind))
                if len({x[4] for x in evidence})<2:continue
                for d,s,e,ep,et,kind in evidence:
                    matches[d["_id"]].append({"parent":t,"premiere_year":m["year"],"provider":provider,"provider_id":ident,"season":s,"official_episode":e,"stored_episode":ep,"title":et,"match_kind":kind,"run":run_id,"target_ids":sorted(candidates),"evidence_type":"run"})
        if (index+1)%20==0:emit("FRAGMENT_METADATA_PROGRESS",{"groups":index+1,"total":len(order),"files_matched":len(matches),"tmdb":md.tm.calls,"tvmaze":md.tv_calls})
    title_completed=0
    for (t,season),group in sorted(title_tasks.items(),key=lambda x:(-len(x[1]),x[0])):
        if md.tm.calls>=1750:break
        opts=md.episodes(t,"en-US",{season},include_tv=False)
        title_completed+=len(group)
        for (provider,ident),m in opts.items():
            episodes={e[:3]:e[3] for e in m["episodes"]}
            for d,p,ev in group:
                if ev not in episodes:continue
                if p.get("year") and str(p["year"])!=m["year"]:continue
                y=small[d["sid"]].get("year")
                if y and str(y) not in (m["year"],episodes[ev]):continue
                matches[d["_id"]].append({"parent":t,"premiere_year":m["year"],"provider":provider,"provider_id":ident,"season":ev[0],"official_episode":ev[1],"stored_episode":ev[1],"title":ev[2],"match_kind":"exact","target_ids":[p["_id"]],"evidence_type":"title_first"})
    # One result per UID. All raw evidence is preserved, including competing
    # shows, season schemes and unresolved destinations. No popularity tie-break.
    file_reports=[];by_source=defaultdict(list)
    for uid,ev in sorted(matches.items()):
        d=rows[uid];source=small[d["sid"]]
        prod={(key(e["parent"]),e["premiere_year"]) for e in ev}
        numbers={(e["season"],e["official_episode"]) for e in ev}
        providers={e["provider"] for e in ev if e["match_kind"]=="exact"}
        targets={i for e in ev for i in e["target_ids"] if i!=d["sid"] and not protected(shows[i])}
        exact=any(e["match_kind"]=="exact" and e["season"]==d["season"] and [e["official_episode"]]==d["episodes"] for e in ev)
        if protected(source) or d.get("adopted") or d.get("manual_title"):status="protected_source"
        elif len(prod)!=1:status="competing_productions"
        elif len(numbers)!=1 or not d["season"] or not exact:status="numbering_or_segment_review"
        elif len(targets)!=1:status="missing_or_ambiguous_destination"
        else:status="exact_episode_existing_destination_review"
        r={"uid":uid,"source_sid":d["sid"],"source_size":source["count"],"filename":d["name"],"before_sha256":fingerprint(d),"status":status,"parent_productions":sorted(prod),"numbers":sorted(numbers),"targets":sorted(targets),"two_provider_exact":len(providers)>=2,"prior_number_preserving_candidate":uid in prev,"evidence":ev}
        file_reports.append(r);by_source[d["sid"]].append(r)
    source_reports=[]
    for sid,rs in sorted(by_source.items()):
        productions={tuple(p) for r in rs if len(r["parent_productions"])==1 for p in r["parent_productions"]}
        complete=len(rs)==small[sid]["count"]
        clear=[r for r in rs if r["status"]=="exact_episode_existing_destination_review"]
        target_ids={r["targets"][0] for r in clear}
        source_reports.append({"sid":sid,"title":small[sid]["title"],"count":small[sid]["count"],"files_with_metadata":len(rs),"all_children_matched":complete,"distinct_supported_productions":sorted(productions),"potential_mixed_series_identity":len(productions)>1,"exact_existing_destination_files":len(clear),"exact_existing_destination_ids":sorted(target_ids),"would_leave_singleton_if_only_exact_moved":small[sid]["count"]-len(clear)==1 and bool(clear),"uids":[r["uid"] for r in rs]})
    # A file-level match is not an approved move; destinations need the same
    # production/numbering checks used in singleton_final before applying.
    cnt=Counter((r["source_size"],r["status"]) for r in file_reports)
    summary={"identities":len(small),"files":len(rows),"size_histogram":dict(hist),"runs":len(runs),"run_files":sum(map(len,runs)),"mixed_runs":len(mixed),"metadata_groups_examined":len(completed_tasks),"metadata_groups_deferred":len(deferred),"title_first_checks":title_completed,"title_first_candidate_checks":sum(map(len,title_tasks.values())),"files_with_metadata":len(file_reports),"non_singleton_files_with_metadata":sum(r["source_size"]>1 for r in file_reports),"non_singleton_identities_with_metadata":sum(r["count"]>1 for r in source_reports),"possible_mixed_series_identities":sum(r["potential_mixed_series_identity"] for r in source_reports),"non_singleton_complete_identity_evidence":sum(r["count"]>1 and r["all_children_matched"] for r in source_reports),"exact_existing_destination_review":sum(r["status"]=="exact_episode_existing_destination_review" for r in file_reports),"new_exact_existing_destination_review":sum(r["status"]=="exact_episode_existing_destination_review" and not r["prior_number_preserving_candidate"] for r in file_reports),"non_singleton_exact_existing_destination_review":sum(r["status"]=="exact_episode_existing_destination_review" and r["source_size"]>1 for r in file_reports),"partial_moves_risk_creating_singleton":sum(r["would_leave_singleton_if_only_exact_moved"] for r in source_reports),"statuses_by_size":{str(n)+":"+k:v for (n,k),v in cnt.items()},"nonmedia_files":len(media),"tmdb_requests":md.tm.calls,"tvmaze_requests":md.tv_calls,"metadata_errors":dict(md.errors),"database_writes":0}
    save("file-evidence",file_reports);save("source-evidence",source_reports);save("deferred-groups",deferred);save("summary",summary)
    emit("FRAGMENT_COMPLETE",summary)
if __name__=="__main__":main()
