#!/usr/bin/env python3
"""Consolidate frozen evidence; simulate only. No DB or Telegram writes.
Tiers are independent review proposals, not an executable repair manifest.
Only complete source groups are admitted; no alias/user-reference mutations."""
from collections import Counter,defaultdict
from pathlib import Path
import os,sys,json,re
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import MongoClient
from normalize import normalize,core_key
from identity175 import sid
from alias_integrity import analyze
from tools.singleton_final import fingerprint
from tools.singleton_audit import chunks
from tools.singleton_stage2 import eligible,ALIASES
from tools.singleton_final import EXTRA
from series_catalog import SeriesFile,duplicate_key
from dataclasses import replace

def key(t):return core_key(normalize(t))
def read(folder,name):return json.loads(Path(folder,name+".json").read_text(encoding="utf-8"))
def dump(name,obj):Path("consolidated-review",name+".json").write_text(json.dumps(obj,ensure_ascii=False,indent=2,default=str),encoding="utf-8")
def emit(tag,obj):print(tag+" "+json.dumps(obj,default=str),flush=True)
def metrics(counts):
    return {"identities":sum(n>0 for n in counts.values()),"singletons":sum(n==1 for n in counts.values()),"small_1_to_5":sum(1<=n<=5 for n in counts.values()),"indexed_files":sum(counts.values())}
def simulate(counts,actions):
    after=dict(counts); seen=set(); sources={a["source_sid"] for a in actions}
    for a in actions:
        if a["uid"] in seen:raise ValueError("Repeated UID")
        seen.add(a["uid"]);s=a["source_sid"];t=a.get("target_sid")
        if t==s or t in sources:raise ValueError("Chained or self mapping")
        after[s]-=1
        if after[s]<0:raise ValueError("Negative source count")
        if t:after[t]=after.get(t,0)+1
    if any(after[s]!=0 for s in sources):raise ValueError("Partial source group")
    new_singletons=[s for s,n in after.items() if n==1 and counts.get(s,0)!=1]
    if new_singletons:raise ValueError("New singleton")
    if sum(after.values())!=sum(counts.values())-sum(a["kind"]=="isolate_document" for a in actions):raise ValueError("File conservation failure")
    return {"before":metrics(counts),"after":metrics(after),"actions":len(actions),"retired_sources":len(sources),"new_parents":sum(n>0 and s not in counts for s,n in after.items()),"new_singletons":0,"telegram_deletions":0}
def self_test():
    c={"a":1,"b":2,"c":8}
    def a(u,s,t):return {"uid":u,"source_sid":s,"target_sid":t,"kind":"move"}
    assert simulate(c,[a("1","a","c"),a("2","b","c"),a("3","b","c")])["after"]=={"identities":1,"singletons":0,"small_1_to_5":0,"indexed_files":11}
    assert simulate(c,[a("1","a","new"),a("2","b","new"),a("3","b","new")])["new_parents"]==1
    for bad in ([a("1","b","c")],[a("1","a","c"),a("1","b","c")],[a("1","a","b"),a("2","b","c"),a("3","b","c")],[a("1","a","new")]):
        try:simulate(c,bad)
        except ValueError:pass
        else:raise AssertionError("Unsafe simulation accepted")
def main():
    self_test()
    dbs=[MongoClient(os.environ["SERIES_MONGO_URI"],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000)[os.getenv("SERIES_DB") or "seriesbot"],
         MongoClient(os.environ["SERIES_MONGO_URI_2"],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000)[os.getenv("SERIES_DB_2") or os.getenv("SERIES_DB") or "seriesbot"]]
    inv={r["sid"]:r for r in read("fragment","inventory")}
    exact={r["uid"]:r for r in read("final","number-preserving-review")}
    numbering={r["uid"]:r for r in read("final","numbering-review")}
    recon={r["uid"]:r for r in read("final","parent-reconstruction-review")}
    frag={r["uid"]:r for r in read("fragment","file-evidence")}
    media={r["uid"]:r for r in read("fragment","nonmedia-review")}
    shows={}; counts=Counter(); aliases=[]; overrides=set()
    for db in dbs:
        for d in db.series_shows.find({},batch_size=500):
            if d["_id"] in shows:raise RuntimeError("Duplicate show ID")
            shows[d["_id"]]=d
        for d in db.series_files.aggregate([{"$group":{"_id":"$sid","n":{"$sum":1}}}],allowDiskUse=False):
            counts[d["_id"]]+=d["n"]
        aliases.extend(db.series_show_aliases.find({},{"sid":1,"updated":1}))
        cfg=db.settings.find_one({"_id":"main"},{"manual_title_overrides":1}) or {}
        overrides.update((cfg.get("manual_title_overrides") or {}).keys())
        if db.series_maintenance.find_one({"_id":"alias174-active"}):raise RuntimeError("Active alias quarantine")
    missing=set(counts)-set(shows); empty=set(shows)-set(counts)
    mismatch=[s for s in set(counts)&set(shows) if counts[s]!=shows[s].get("count")]
    emit("CONSOLIDATION_BASELINE",{"counts":metrics(counts),"missing_parents":len(missing),"empty_shows":len(empty),"count_mismatches":len(mismatch)})
    if missing or empty or mismatch:raise RuntimeError("Catalogue count drift; simulation aborted, rerun on stable data")
    redirects,unsafe,_=analyze(aliases,shows)
    incoming={r["sid"] for r in aliases if r.get("sid") and r["_id"]!=r["sid"]}
    alias_ids={r["_id"] for r in aliases}|incoming
    def blocked(s):
        return bool(s.get("manual_title") or s["_id"] in overrides or s["_id"] in unsafe or redirects.get(s["_id"],s["_id"])!=s["_id"])
    requested=set(exact)|set(numbering)|set(recon)|set(frag)|set(media)
    relevant={r["sid"] for r in inv.values() if any(f["uid"] in requested for f in r["files"])}
    live=defaultdict(list); refs=set()
    for db in dbs:
        for batch in chunks(sorted(relevant)):
            for d in db.series_files.find({"sid":{"$in":batch}},batch_size=500):live[d["sid"]].append(d)
            # Hold referenced sources; do not guess how to transfer user state
            # or redirect an ambiguous episode title.
            for col,field in [("series_watchlists","sids"),("series_progress","sid"),("requests","sid"),("series_movies","sid")]:
                for d in db[col].find({field:{"$in":batch}},{field:1}):
                    v=d.get(field,[] if field=="sids" else None)
                    refs.update(x for x in (v if isinstance(v,list) else [v]) if x in relevant)
    before={};held=Counter();held_rows=[]
    def hold(uid,reason):
        held[reason]+=1;held_rows.append({"uid":uid,"reason":reason})
    for s in sorted(relevant):
        old=inv[s]; d=shows.get(s); files=live[s]
        if not d or d.get("title")!=old["title"] or d.get("year")!=old.get("year") or len(files)!=old["count"] or {x["_id"] for x in files}!={x["uid"] for x in old["files"]}:
            for x in old["files"]:hold(x["uid"],"source_changed")
            continue
        if blocked(d) or s in incoming or s in refs:
            for x in files:hold(x["_id"],"source_protection_alias_or_user_reference")
            continue
        for x in files:
            o=next(f for f in old["files"] if f["uid"]==x["_id"])
            if x.get("adopted") or x.get("manual_title") or x.get("name")!=o["filename"] or x.get("season")!=o["season"] or x.get("episodes")!=o["episodes"]:
                hold(x["_id"],"file_changed_or_protected");continue
            before[x["_id"]]=x
    # Evidence of a specific production at an existing destination from the
    # preceding stronger audit. No popularity tie-break or arbitrary title merge.
    established=set()
    for r in exact.values():
        if r["grade"]!="strong_source_and_destination":continue
        ev=r["evidence"]; p=ev.get("stage2"); t=ev.get("same_title")
        if p:
            established.update((r["target_sid"],key(x["parent"]),x["premiere_year"]) for x in p["evidence"] if x.get("premiere_year"))
        if t:
            established.update((r["target_sid"],key(r["target_title"]),x["premiere_year"]) for x in t["matches"] if x.get("premiere_year"))
    def agreement(ev):
        exact=[e for e in ev if e.get("match_kind")=="exact"]
        p={(key(e["parent"]),e["premiere_year"]) for e in ev}
        n={(e["season"],e["official_episode"]) for e in ev}
        return next(iter(p)) if len(p)==1 else None,next(iter(n)) if len(n)==1 else None,len({e["provider"] for e in exact})>=2
    def compatible_fragment(uid,target,season,eps):
        f=frag.get(uid)
        if not f:return True
        return (f["before_sha256"]==fingerprint(before[uid]) and len(f["parent_productions"])==1 and f["numbers"]==[[season,eps[0]]] and (not f["targets"] or target in f["targets"]))
    proposed={}; new_parents={}
    def move(uid,target,season,eps,tier,evidence):
        d=before[uid]
        if uid in proposed or not eligible(d) or not isinstance(season,int) or season<1 or len(eps)!=1 or eps[0]<1:return False
        if target["_id"]==d["sid"]:return False
        # Recalculate duplicate key but do not deduplicate/delete video versions.
        rec=replace(SeriesFile.from_doc(d),sid=target["_id"],show=target["title"],year=target.get("year"),season=season,episodes=tuple(eps),absolute=False if tier in ("numbering","reconstruct") else bool(d.get("absolute")))
        fields={"sid":rec.sid,"show":rec.show,"year":rec.year,"season":rec.season,"episodes":list(rec.episodes),"absolute":rec.absolute,"dupe_key":duplicate_key(rec)}
        proposed[uid]={"uid":uid,"kind":"move","tier":tier,"source_sid":d["sid"],"target_sid":target["_id"],"target_title":target["title"],"target_year":target.get("year"),"before":d,"before_sha256":fingerprint(d),"after_fields":fields,"evidence":evidence}
        return True
    for uid,r in exact.items():
        d=before.get(uid);t=shows.get(r["target_sid"])
        if not d:continue
        if r["grade"]!="strong_source_and_destination":hold(uid,"prior_destination_confirmation_pending");continue
        if fingerprint(d)!=r["before_sha256"] or not t or blocked(t) or t["title"]!=r["target_title"] or t.get("year")!=r["target_year"] or counts[t["_id"]]<2:
            hold(uid,"prior_snapshot_or_target_changed");continue
        if not compatible_fragment(uid,t["_id"],d["season"],d["episodes"]):hold(uid,"expanded_evidence_disagrees");continue
        if d["season"]!=r["target_season"] or d["episodes"]!=r["target_episodes"]:hold(uid,"not_number_preserving");continue
        move(uid,t,d["season"],d["episodes"],"preserve",{"prior":r["evidence"],"expanded":frag.get(uid)})
    for uid,r in frag.items():
        d=before.get(uid)
        if not d or uid in proposed or r["status"]!="exact_episode_existing_destination_review" or fingerprint(d)!=r["before_sha256"]:continue
        if len(r["targets"])!=1:continue
        t=shows.get(r["targets"][0]);prod,nums,dual=agreement(r["evidence"])
        if not t or blocked(t) or counts[t["_id"]]<2 or not prod or nums!=(d["season"],d["episodes"][0]):continue
        # New proposals require previously established target production or
        # dual-provider source agreement plus a dated matching target.
        if (t["_id"],*prod) not in established and not (dual and t.get("year") and str(t["year"])==prod[1]):
            hold(uid,"expanded_destination_production_pending");continue
        if uid in exact and exact[uid]["target_sid"]!=t["_id"]:hold(uid,"prior_destination_conflict");continue
        move(uid,t,d["season"],d["episodes"],"preserve",r)
    # Conditional numbering proposals: two providers, unique title and
    # numbering, existing parent with evidence of the same season scheme.
    # This is not permission to renumber; scheme/segment review stays explicit.
    scheme_cache={}
    def scheme(t,se):
        k=(t["_id"],se)
        if k not in scheme_cache:
            scheme_cache[k]=sum(db.series_files.count_documents({"sid":t["_id"],"kind":"episode","season":se}) for db in dbs)
        return scheme_cache[k]
    for uid,r in numbering.items():
        d=before.get(uid);t=shows.get(r["target_sid"])
        if not d or uid in proposed or fingerprint(d)!=r["before_sha256"] or r["grade"]!="dual_provider_numbering_review" or not t or blocked(t):continue
        ev=(r["evidence"].get("stage2") or {}).get("evidence",[])
        prod,nums,dual=agreement(ev)
        if not prod or not nums or not dual or not compatible_fragment(uid,t["_id"],nums[0],[nums[1]]) or scheme(t,nums[0])<2:continue
        move(uid,t,nums[0],[nums[1]],"numbering",{"prior":r["evidence"],"same_season_destination_files":scheme(t,nums[0]),"review_required":"Confirm segment and season convention; no automatic renumbering"})
    # Conditional new parent reconstruction: exact dual-provider titles,
    # unique season/episode, and no existing normalized or compact title.
    existing_keys={key(s["title"]).replace(" ","") for s in shows.values()}
    for uid,r in recon.items():
        d=before.get(uid)
        if not d or uid in proposed or not r["dual_number_agreement"] or r["candidate_existing_ids"] or r["proposed_id_occupied"]:continue
        ev=r["evidence"];prod,nums,dual=agreement(ev)
        if not prod or not nums or not dual or not prod[1].isdigit() or not 1888<=int(prod[1])<=2100:continue
        t=r["proposed_parent_sid"];p=r["parent"];y=int(prod[1])
        names=[p]+ALIASES.get(p,[])+EXTRA.get(p,[])
        if not t or t!=sid(p,y) or t in shows or t in alias_ids or t in overrides or any(key(n).replace(" ","") in existing_keys for n in names):continue
        f=frag.get(uid)
        if f and (f["before_sha256"]!=fingerprint(d) or f["parent_productions"]!=[list(prod)] or f["numbers"]!=[list(nums)]):continue
        target={"_id":t,"title":p,"year":y}
        if move(uid,target,nums[0],[nums[1]],"reconstruct",{"prior":r,"review_required":"Confirm all episode/segment numbering and parent creation"}):new_parents[t]=target
    # Documents are conditional review, not media deletion. Keep audio,
    # archives, subtitles and unknown extensions out of the cleanup.
    skipkeys={}
    for uid,r in media.items():
        d=before.get(uid)
        if not d or uid in proposed:continue
        ext=str(d.get("ext","")).lower()
        if ext not in {"txt","nfo","db"} or d.get("name")!=r["name"] or d["name"].rsplit(".",1)[-1].lower()!=ext:continue
        skipkeys[uid]=f'{d["channel"]}:{d["message_id"]}'
    existing_skips=set()
    for db in dbs:
        for batch in chunks(sorted(set(skipkeys.values()))):
            existing_skips.update(x["_id"] for x in db.series_skips.find({"_id":{"$in":batch}},{"_id":1}))
    duplicates=Counter(skipkeys.values())
    for uid,k in skipkeys.items():
        if k in existing_skips or duplicates[k]!=1:hold(uid,"skip_reference_conflict");continue
        d=before[uid]
        proposed[uid]={"uid":uid,"source_sid":d["sid"],"target_sid":None,"kind":"isolate_document","tier":"document","before":d,"before_sha256":fingerprint(d),"skip_key":k,"review_required":"Preserve original document reference in skipped catalogue; no Telegram deletion"}
    # Remove incomplete source groups, cross-tier dependencies, chains,
    # and reconstructed parents with fewer than 2 distinct episode positions.
    # Re-run until stable, because holding a parent can affect another group.
    while True:
        reject={};by_source=defaultdict(list);by_target=defaultdict(list)
        for a in proposed.values():
            by_source[a["source_sid"]].append(a)
            if a.get("target_sid"):by_target[a["target_sid"]].append(a)
        for s,aa in by_source.items():
            if len(aa)!=counts[s] or len({a["tier"] for a in aa})!=1:
                reject[s]="incomplete_or_cross_tier_source_group"
            elif s in by_target:reject[s]="chained_source_and_destination"
        for t,aa in by_target.items():
            if t in new_parents and len({(a["after_fields"]["season"],tuple(a["after_fields"]["episodes"])) for a in aa})<2:
                for a in aa:reject[a["source_sid"]]="new_parent_insufficient_distinct_episodes"
        if not reject:break
        for uid,a in list(proposed.items()):
            if a["source_sid"] in reject:hold(uid,reject[a["source_sid"]]);del proposed[uid]
    # For each exact group and cumulative conditional tier: no orphan,
    # negative counts, duplicated UIDs, file loss, or newly created singleton.
    tiers=["preserve","numbering","reconstruct","document"]
    acts=list(proposed.values());scenarios={};cumulative=[]
    for tier in tiers:
        cumulative.extend(a for a in acts if a["tier"]==tier)
        scenarios[tier]=simulate(counts,cumulative)
    summary={"baseline":metrics(counts),"all_candidate_uids":len(requested),"frozen_proposals":len(acts),"tiers":dict(Counter(a["tier"] for a in acts)),"held_reasons":dict(held),"source_user_reference_holds":len(refs),"scenarios":scenarios,"database_writes":0,"production_approved":False,"note":"Only preserve is proposed for implementation review. Other tiers are conditional impact estimates; numbering, reconstruction, document classification require further review. No automatic repair."}
    Path("consolidated-review").mkdir(exist_ok=True)
    for tier in tiers:dump(tier,[a for a in acts if a["tier"]==tier])
    dump("held",held_rows);dump("summary",summary)
    emit("CONSOLIDATION_COMPLETE",summary)
if __name__=="__main__":main()
