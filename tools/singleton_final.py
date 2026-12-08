#!/usr/bin/env python3
"""Final singleton evidence reconciliation. READ ONLY; outputs review manifests.
Does not install identities, change numbering, delete files, or modify MongoDB.
The output is NOT a runtime repair command or permission to execute one."""
from collections import Counter,defaultdict
from pathlib import Path
import hashlib,json,os,re,sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import MongoClient
from normalize import normalize,core_key
from identity175 import sid
from alias_integrity import analyze
from tools.singleton_stage2 import eligible, key, ALIASES, VIDEO, Metadata
from tools.singleton_audit import chunks
from tools.identity_audit import episode_evidence
from series_parse import parse_series

EXTRA={"Taz-Mania":["TazMania"],"Bank Under Siege":["Bank Under Siege A K A Asalto al Banco Central"],
       "Dalziel & Pascoe":["DalzielPascoe","Dalziel and Pascoe"],
       "Bunsen Is a Beast":["Bunsen Is a Beast!"]}
def read(folder,name):return json.loads(Path(folder,name+".json").read_text(encoding="utf-8"))
def dump(path,value):Path("singleton-final",path+".json").write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str),encoding="utf-8")
def fingerprint(doc):
    return hashlib.sha256(json.dumps(doc,sort_keys=True,ensure_ascii=False,default=str,separators=(",",":")).encode()).hexdigest()
def main():
    dbs=[MongoClient(os.environ["SERIES_MONGO_URI"],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000)[os.getenv("SERIES_DB") or "seriesbot"],
         MongoClient(os.environ["SERIES_MONGO_URI_2"],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000)[os.getenv("SERIES_DB_2") or os.getenv("SERIES_DB") or "seriesbot"]]
    original={r["uid"]:r for r in read("prior","singletons")}
    prior={r["uid"]:r for r in read("stage2","retained-stage1")}
    runs={r["uid"]:r for r in read("stage2","run-evidence")}
    titles={r["uid"]:r for r in read("stage2","same-title-evidence") if r["status"].startswith("strong")}
    strong={u for u,r in runs.items() if r["status"].startswith("strong")}
    union=set(prior)|strong|set(titles)
    nonmedia={r["uid"]:r for r in read("stage2","nonmedia-review")}
    wanted=set(runs)|union|set(nonmedia)
    shows={}; aliases=[]; overrides=set()
    for db in dbs:
        for d in db.series_shows.find({},batch_size=500):
            if d["_id"] in shows:raise RuntimeError("Duplicate live show ID")
            shows[d["_id"]]=d
        aliases.extend(db.series_show_aliases.find({},{"sid":1,"updated":1}))
        if db.series_maintenance.find_one({"_id":"alias174-active"}):raise RuntimeError("Active alias quarantine; audit aborted")
        cfg=db.settings.find_one({"_id":"main"},{"manual_title_overrides":1}) or {}
        overrides.update((cfg.get("manual_title_overrides") or {}).keys())
    redirects,unsafe,_=analyze(aliases,shows)
    bykey=defaultdict(list)
    for d in shows.values():bykey[key(d["title"])].append(d)
    found=defaultdict(list); source_ids={original[u]["sid"] for u in wanted}
    # Count actual children across both clusters, not only stored show counts.
    for db in dbs:
        for batch in chunks(sorted(source_ids)):
            for d in db.series_files.find({"sid":{"$in":batch}},batch_size=400):
                found[d["sid"]].append(d)
    rows={}; held=[]; moves=[]; pending_number=[]; possible_parents=[]; media_review=[]
    def protection(s):
        return s.get("manual_title") or s["_id"] in overrides or s["_id"] in unsafe or redirects.get(s["_id"],s["_id"])!=s["_id"]
    for uid in sorted(wanted):
        old=original[uid]; s=shows.get(old["sid"]); docs=found[old["sid"]]
        if not s or s.get("count")!=1 or len(docs)!=1:
            held.append({"uid":uid,"reason":"source_count_changed"});continue
        d=docs[0]
        if d["_id"]!=uid or d.get("name")!=old["filename"] or d.get("season")!=old["season"] or d.get("episodes")!=old["episodes"] or s["title"]!=old["title"] or s.get("year")!=old.get("year"):
            held.append({"uid":uid,"reason":"source_snapshot_changed"});continue
        if protection(s) or d.get("manual_title") or d.get("adopted"):
            held.append({"uid":uid,"reason":"protected_source_or_alias"});continue
        rows[uid]=d
    print("FINAL_SNAPSHOT "+json.dumps({"original_strong":len(union),"review_population":len(wanted),"stable_unprotected":len(rows),"held":len(held),"unsafe_alias_paths":len(unsafe)}),flush=True)
    # A small extra metadata pass for the five yearless destinations that
    # lacked independent target production evidence, and explicit missing aliases.
    md=Metadata(); md_cache={}; proof_cache={}
    def production_proof(target,parent,year,season):
        k=(target["_id"],parent,year,season)
        if k in proof_cache:return proof_cache[k]
        # An explicit verified premiere year is useful evidence, but never
        # treat a yearless title alone as proof of a particular remake.
        if target.get("year") and str(target["year"])==year:
            proof_cache[k]={"dated_destination":True,"exact_target_episodes":0};return proof_cache[k]
        result=md_cache.get((parent,season))
        if result is None:
            result=md.episodes(parent,"en-US",{season},include_tv=True)
            md_cache[(parent,season)]=result
        options=[m for m in result.values() if m["year"]==year]
        wanted_ep={e[:3] for m in options for e in m["episodes"]}
        proofs=set()
        for db in dbs:
            for d in db.series_files.find({"sid":target["_id"],"season":season,"kind":"episode"},{"name":1,"season":1,"episodes":1},batch_size=150).limit(350):
                e=episode_evidence(d,target["title"],target.get("year"))
                if e in wanted_ep:proofs.add(e)
        proof_cache[k]={"dated_destination":False,"exact_target_episodes":len(proofs)}
        return proof_cache[k]
    def snapshot(uid,target,season,eps,evidence,grade):
        d=rows[uid];s=shows[d["sid"]]
        return {"uid":uid,"source_sid":s["_id"],"source_title":s["title"],"source_year":s.get("year"),
          "before":d,"before_sha256":fingerprint(d),"source_count":1,"target_sid":target["_id"],"target_title":target["title"],
          "target_year":target.get("year"),"target_count_observed":target.get("count"),"target_season":season,
          "target_episodes":eps,"grade":grade,"evidence":evidence}
    def targets_for(parent,year):
        names=[parent]+ALIASES.get(parent,[])+EXTRA.get(parent,[])
        ds={p["_id"]:p for n in names for p in bykey[key(n)] if p.get("count",0)>0 and (not p.get("year") or str(p["year"])==year)}
        return list(ds.values())
    for i,uid in enumerate(sorted(set(rows)&(set(runs)|union))):
        d=rows[uid]
        if not eligible(d):
            held.append({"uid":uid,"reason":"not_regular_single_episode_video"});continue
        r=runs.get(uid); p=prior.get(uid); t=titles.get(uid)
        ev=r["evidence"] if r else []
        parent=ev[0]["parent"] if ev else (p["parent"] if p else t["target_title"])
        evidence={"stage1":p,"stage2":r,"same_title":t}
        if uid in union:
            destinations=set()
            if p:destinations.add(p["candidate_parent_sid"])
            if uid in strong:destinations.update(e["target_sid"] for e in ev if e.get("target_sid"))
            if t:destinations.add(t["target_sid"])
            if len(destinations)!=1:
                held.append({"uid":uid,"reason":"competing_prior_destinations"});continue
            target=shows.get(next(iter(destinations)))
            if not target or target.get("count",0)<2 or protection(target) or target["_id"]==d["sid"]:
                held.append({"uid":uid,"reason":"protected_or_missing_destination"});continue
            if p and (p["season"]!=d["season"] or [p["episode"]]!=d["episodes"] or p["destination_year"]!=target.get("year")):
                held.append({"uid":uid,"reason":"stage1_number_or_destination_changed"});continue
            if uid in strong and any(e.get("target_sid")!=target["_id"] or e.get("target_year")!=target.get("year") for e in ev):
                held.append({"uid":uid,"reason":"stage2_destination_changed"});continue
            # Stage1 alone is strong source evidence, not full target proof.
            # Preserve that distinction; do not inflate the execution-grade count.
            grade="strong_source_and_destination" if uid in strong or t else "strong_source_target_confirmation_pending"
            if grade.endswith("pending") and ev:
                yr=ev[0]["premiere_year"]; proof=production_proof(target,parent,yr,d["season"])
                evidence["additional_target_proof"]=proof
                if proof["dated_destination"] or proof["exact_target_episodes"]>=2:grade="strong_source_and_destination"
            moves.append(snapshot(uid,target,d["season"],d["episodes"],evidence,grade))
            continue
        if not ev:continue
        # Require all available evidence to agree on the production and
        # official numbering before promoting absolute-number cases.
        exact=[e for e in ev if e["match_kind"]=="exact"]
        prod={(key(e["parent"]),e["premiere_year"]) for e in ev}
        nums={(e["season"],e["official_episode"]) for e in ev}
        dual=len({e["provider"] for e in exact})>=2 and len(nums)==1 and len(prod)==1
        if len(prod)!=1:
            held.append({"uid":uid,"reason":"competing_productions"});continue
        yr=ev[0]["premiere_year"]
        candidates=targets_for(parent,yr)
        valid=[p for p in candidates if p.get("count",0)>1 and not protection(p)]
        # A dated target may disambiguate an exact-title yearless duplicate,
        # but only with a precise premiere year and explicit episode evidence.
        dated=[p for p in valid if p.get("year") and str(p["year"])==yr]
        target=valid[0] if len(valid)==1 else dated[0] if len(dated)==1 else None
        if not target:
            proposed_id=sid(parent,int(yr)) if yr.isdigit() else None
            possible_parents.append({"uid":uid,"source_sid":d["sid"],"parent":parent,"year":yr,"dual_number_agreement":dual,
                "candidate_existing_ids":[p["_id"] for p in candidates],"proposed_parent_sid":proposed_id,
                "proposed_id_occupied":proposed_id in shows or proposed_id in unsafe or proposed_id in redirects,
                "evidence":ev})
            continue
        if target["_id"]==d["sid"]:continue
        if d["season"]<=0:
            # No conversion is automatically approved, even for two-provider
            # matches. The existing parent may use segment/absolute numbering.
            number=next(iter(nums)) if dual else None
            pending_number.append(snapshot(uid,target,number[0] if number else None,[number[1]] if number else [],evidence,"dual_provider_numbering_review" if dual else "numbering_disagreement_or_single_provider"))
            continue
        source_exact=bool(exact and all(e["season"]==d["season"] and [e["official_episode"]]==d["episodes"] for e in exact))
        if not source_exact or len(nums)!=1:
            held.append({"uid":uid,"reason":"explicit_numbering_conflict"});continue
        proof=production_proof(target,parent,yr,d["season"])
        evidence["additional_target_proof"]=proof
        grade="strong_source_and_destination" if proof["dated_destination"] or proof["exact_target_episodes"]>=2 else "strong_source_target_confirmation_pending"
        moves.append(snapshot(uid,target,d["season"],d["episodes"],evidence,grade))
        if (i+1)%100==0:print("FINAL_EVIDENCE_PROGRESS "+json.dumps({"processed":i+1,"moves":len(moves),"numbering_review":len(pending_number)}),flush=True)
    for uid in sorted(set(rows)&set(nonmedia)):
        d=rows[uid];e=str(d.get("ext","")).lower()
        if e in {"txt","nfo","db","eac3","flac"} and d["name"].rsplit(".",1)[-1].lower()==e:
            media_review.append({"uid":uid,"source_sid":d["sid"],"before":d,"before_sha256":fingerprint(d),"reason":"non_video_extension_review_only"})
    grouped=defaultdict(list)
    for r in possible_parents:grouped[(r["parent"],r["year"])].append(r)
    reconstruction=[{"parent":p,"year":y,"files":len(v),"dual_number_agreement":sum(x["dual_number_agreement"] for x in v),
                     "existing_identity_candidates":sorted({i for x in v for i in x["candidate_existing_ids"]}),
                     "potential_net_singleton_reduction_if_all_files_reconstructed":len(v) if len(v)>1 else 0}
                    for (p,y),v in grouped.items()]
    grade_counts=Counter(r["grade"] for r in moves)
    stats={"initial_union":len(union),"stable_number_preserving_candidates":len(moves),"grades":dict(grade_counts),
      "new_number_preserving_candidates":sum(r["uid"] not in union for r in moves),"numbering_review":len(pending_number),
      "numbering_dual_agreement":sum(r["grade"]=="dual_provider_numbering_review" for r in pending_number),
      "new_or_ambiguous_parent_review":len(possible_parents),"reconstruction_groups":reconstruction,"nonmedia_review":len(media_review),
      "held":dict(Counter(r["reason"] for r in held)),"tmdb_requests":md.tm.calls,"tvmaze_requests":md.tv_calls,"metadata_errors":dict(md.errors),
      "database_writes":0}
    Path("singleton-final").mkdir(exist_ok=True)
    for name,value in [("summary",stats),("number-preserving-review",moves),("numbering-review",pending_number),("parent-reconstruction-review",possible_parents),("nonmedia-review",media_review),("held",held)]:dump(name,value)
    print("FINAL_COMPLETE "+json.dumps(stats),flush=True)
if __name__=="__main__":main()
