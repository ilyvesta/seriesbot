"""Verify the prior graph audit's ranked candidates against live files and TMDB.
Only complete, independently verified identities become frozen migration manifests.
No writes in this program. No raw captions, user records or file contents exported.
"""
import argparse,json,os,re,sys
from pathlib import Path
from collections import Counter,defaultdict
from functools import lru_cache
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.preview_year_consolidation import connect
from tools.catalogue_graph_audit import compact,title_tail,release,stable,EP,TECH
from tools.apply_release_pairs import snapshot,manifest,metadata_safe
from tools.apply_protected_years import graph_candidate
from tools.apply_remaining_verified import compatible_caption
from tools.identity_audit import TMDB
from series_catalog import _strip_custom_promos
from series_parse import parse_series
from normalize import normalize

STATUSES={"strong_release_candidate","named_episode_candidate","single_file_release_candidate"}
def pairs(root):
    out={}
    for f in sorted(Path(root).glob("**/ranked-candidates.json")):
        for r in json.loads(f.read_text()):
            if r["status"] not in STATUSES:continue
            k=tuple(sorted((r["source"],r["target"])))
            if k in out:raise RuntimeError("Duplicate audit pair")
            out[k]=r
    if len(out)!=289:raise RuntimeError("Audit input count changed: "+str(len(out)))
    return list(out.values())

def search_exact(tm,title):
    found={}
    for page in range(1,4):
        r=tm.get("search/tv",{"query":title,"language":"en-US","include_adult":"false","page":page})
        if r.get("total_pages",1)>3:raise ValueError("provider_search_too_broad")
        for x in r.get("results",[]):
            if compact(title) in (compact(x.get("name")),compact(x.get("original_name"))):
                found[x["id"]]=x
        if page>=r.get("total_pages",1):break
    return list(found.values())

def file_proof(f,row,other,year,promos):
    if f.get("sid")!=row["_id"] or f.get("year") not in (None,row.get("year")):return None
    name=f.get("name") or ""
    clean=_strip_custom_promos(name,promos)
    p=parse_series(clean)
    e=tuple(f.get("episodes") or [])
    se=f.get("season")
    if not release(f) or p.kind!="episode" or p.special or p.absolute or p.part:return None
    if compact(p.show) not in {compact(row["title"]),compact(other["title"])}:return None
    if (p.season,tuple(p.episodes))!=(se,e) or (p.year and p.year!=year):return None
    if not compatible_caption(f,p,promos):return None
    m=EP.search(clean)
    if not m:return None
    tail=normalize(clean[m.start():])
    sig=None
    if TECH.search(clean[m.end():]):
        sig=(se,e,int(f["size"]),str(f.get("ext") or "").casefold(),tail,
             str(f.get("resolution") or ""),str(f.get("codec") or ""),str(f.get("source") or ""))
    return (se,e),normalize(title_tail(clean)),sig

def verify_pair(dbs,tm,search,details,seed,art,manual,promos,r):
    a,b=r["source"],r["target"]
    live=snapshot(dbs,a,b)
    if not live:return "snapshot_changed",None
    by,files=live
    if any(k in manual or by[k].get("manual_title") for k in (a,b)):return "manual_hold",None
    for k in (a,b):
        prefix="source" if k==r["source"] else "target"
        if (by[k]["title"],by[k].get("year"),by[k]["count"])!=(r[prefix+"_title"],r[prefix+"_year"],r[prefix+"_count"]):return "audit_identity_changed",None
    known={seed[k]["tmdb"] for k in (a,b) if k in seed}
    if len(known)>1:return "metadata_conflict",None
    # Identify productions with both spellings, including original names.
    # Broad or multiple matching provider productions always hold.
    candidates={}
    for k in (a,b):
        for p in search(by[k]["title"]):candidates[p["id"]]=p
    if known and (set(candidates)-known):return "competing_production",None
    if not known and len(candidates)!=1:return "provider_nonunique",None
    tid=next(iter(known or set(candidates)))
    p=details(tid)
    if p.get("id")!=tid:return "provider_changed",None
    premiere=str(p.get("first_air_date") or "")[:4]
    if not premiere.isdigit():return "provider_year_missing",None
    year=int(premiere)
    if any(by[k].get("year") not in (None,year) for k in (a,b)):return "year_conflict",None
    official={compact(p.get("name")),compact(p.get("original_name"))}-{""}
    if not any(compact(by[k]["title"]) in official for k in (a,b)):return "provider_title_conflict",None
    aliases={compact(x.get("title")) for x in (p.get("alternative_titles") or {}).get("results",[]) if isinstance(x,dict)}|official
    # An affix can identify a real spinoff rather than an uploader. Require
    # an official alias or an explicitly recognized technical/uploader token
    # when the title relationship is not a simple spelling variant.
    def supported_title(x):
        c=compact(x)
        if c in aliases:return True
        for base in official:
            if c.startswith(base):affix=c[len(base):]
            elif c.endswith(base):affix=c[:-len(base)]
            else:continue
            if affix in {"mzone","ngefilm21","copyof","tehparadox","crazy4tvcom","moviesnationorg","tvseriesland","dcempire","lordshiptv","themoviesboss","2chhevcpsa","540p264","720p265","hdrip360p","hdrip480p","hdrip720p","720p"} or re.fullmatch(r"ep?\d{1,3}",affix):
                return True
        return False
    if any(r.startswith("affix_") for r in r["reasons"]) and not any(r in ("compact_title","one_edit") for r in r["reasons"]) and not all(supported_title(by[k]["title"]) for k in (a,b)):
        return "unverified_title_affix",None
    if known:
        target=next(k for k in (a,b) if k in seed)
    else:
        target=max((a,b),key=lambda k:(by[k].get("year")==year,compact(by[k]["title"]) in official,by[k]["count"],k))
    source=b if target==a else a
    a,b=source,target
    if by[a]["count"]>250 or by[b]["count"]>1500:return "batch_size_hold",None
    if not metadata_safe(seed,art,a,b,tid):return "metadata_owner_hold",None
    # Every file on both sides must retain a valid episode slot, agree with
    # its parsed filename and not conflict with an explicit caption.
    bounds={s["season_number"]:s.get("episode_count",0) for s in p.get("seasons",[]) if s.get("season_number",0)>0}
    evidence=defaultdict(list)
    for _,f in files:
        k=f["sid"]
        proof=file_proof(f,by[k],by[b if k==a else a],year,promos)
        if not proof:return "nonstandard_or_conflicting_file",None
        (se,eps),label,sig=proof
        if any(e>bounds.get(se,0) for e in eps):return "provider_slot_outside_bounds",None
        expected=tm.season(tid,se)
        if any(e not in expected for e in eps):return "provider_slot_missing",None
        named=len(eps)==1 and bool(label) and label==expected[eps[0]][0]
        evidence[k].append(((se,eps),named,sig))
    target_anchors={slot for slot,named,sig in evidence[b] if named}
    if len(target_anchors)<2:return "target_named_anchors_insufficient",None
    target_signatures={sig for _,_,sig in evidence[b] if sig}
    source_anchors={slot for slot,named,sig in evidence[a] if named or (sig and sig in target_signatures)}
    covered=sum(bool(named or (sig and sig in target_signatures)) for _,named,sig in evidence[a])
    if len(source_anchors)<min(2,by[a]["count"]):return "source_anchors_insufficient",None
    if covered==by[a]["count"]:
        method="all_source_evidence"
    else:
        # A unique exact provider title for both identities, plus at least
        # two independently named episodes on each side, may establish
        # the rest of a clean, provider-bounded release set.
        if not (len(candidates)==1 and all(compact(by[k]["title"]) in official for k in (a,b)) and len({slot for slot,named,_ in evidence[a] if named})>=2):
            return "source_files_without_independent_evidence",None
        method="unique_production_dual_anchors"
    # Unknown production variants, special/pack/absolute records and
    # mismatched captions never enter this first batch.
    m=manifest(a,b,tid,files,"graph_verified_v1")
    m.update({"source_title":by[a]["title"],"target_title":by[b]["title"],"source_year":by[a].get("year"),"target_year":by[b].get("year"),"target_files":by[b]["count"],"premiere_year":year,"method":method,"source_covered":by[a]["count"],"source_anchor_slots":len(source_anchors),"target_anchor_slots":len(target_anchors),"source_individual_matches":covered})
    if not graph_candidate(m):raise RuntimeError("Invalid generated manifest")
    return "verified",m

def main():
    ap=argparse.ArgumentParser();ap.add_argument("--shard",type=int,required=True);ap.add_argument("--shards",type=int,default=4);ap.add_argument("--input",default="graph-input");args=ap.parse_args()
    assert 0<=args.shard<args.shards
    rows=pairs(args.input);rows=[r for r in rows if stable(r["source"])%args.shards==args.shard]
    rows.sort(key=lambda r:(-r["matched_episode_slots"],-r["matched_named_slots"],-r["matched_release_fingerprints"],r["source"],r["target"]))
    dbs=connect();tm=TMDB(os.environ["TMDB_READ_TOKEN"],2000)
    search=lru_cache(maxsize=512)(lambda title:search_exact(tm,title))
    details=lru_cache(maxsize=256)(lambda tid:tm.get(f"tv/{tid}",{"language":"en-US","append_to_response":"alternative_titles"}))
    try:
        seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
        art=json.loads(Path("metadata/backdrops.json").read_text())
        cfg=[db.settings.find_one({"_id":"main"},{"series_promos":1,"manual_title_overrides":1}) or {} for db in dbs]
        manual={x for c in cfg for x in (c.get("manual_title_overrides") or {})}
        promos={x for c in cfg for x in (c.get("series_promos") or [])}
        report=[];verified=[];counts=Counter()
        print("GRAPH_VERIFY_PLAN",args.shard,len(rows),flush=True)
        for r in rows:
            try:
                status,m=verify_pair(dbs,tm,search,details,seed,art,manual,promos,r)
            except ValueError as e:status=str(e) if str(e) in ("provider_search_too_broad",) else "evidence_value_error";m=None
            except Exception as e:status="provider_or_snapshot_error:"+type(e).__name__;m=None
            counts[status]+=1
            report.append({"source":r["source"],"target":r["target"],"source_title":r["source_title"],"target_title":r["target_title"],"status":status})
            if m:
                verified.append(m)
                print("GRAPH_VERIFIED",json.dumps({k:v for k,v in m.items() if k!="snapshot"},ensure_ascii=False),flush=True)
        out=Path("verified-graph");out.mkdir(exist_ok=True)
        (out/"manifests.json").write_text(json.dumps(verified,ensure_ascii=False,indent=2))
        (out/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2))
        print("GRAPH_VERIFY_COMPLETE",json.dumps({"shard":args.shard,"reviewed":len(rows),"statuses":dict(counts),"verified_files":sum(m["source_files"] for m in verified),"provider_requests":tm.calls,"database_writes":0}),flush=True)
    finally:
        for db in dbs:db.client.close()
if __name__=="__main__":main()
