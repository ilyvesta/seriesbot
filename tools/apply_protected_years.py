"""Consolidate only reviewed reference-bearing whole identities.
The original revalidation snapshots and protected classifications are required.
All file and user-reference preimages remain in private MongoDB journals.
By default collisions stop the group. Three specifically audited collisions
retain canonical progress and archive both preimages before retiring source rows.
"""
from __future__ import annotations
import os,sys,json,hashlib,time,asyncio
from pathlib import Path
from collections import Counter,defaultdict
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from bson import BSON
from pymongo import AsyncMongoClient,UpdateOne
from multidb import FederatedDB
from series_catalog import SeriesFile,duplicate_key
from normalize import normalize
from identity175 import sid as canonical_sid
from alias_integrity import analyze,ACTIVE_KEY
from tools.preview_year_consolidation import digest,REFS
from tools.apply_year_consolidation import rows_for,after_doc

ALLOWED={"source_references_need_journal","target_only_references_safe","historical_alias_chain_safe"}
PREFIX="protectedyear179:"
SPACING_GROUPS={
    frozenset(("fe273c0d25d3","d8b8b9159f68")):13905,
    frozenset(("f8ce17eb5de9","8f6fa7d8ddcd")):13943,
    frozenset(("46ba8865b2e6","171a57b7c179")):61381,
    frozenset(("59bd1d8ec271","e70d66c48f43")):293155,
    frozenset(("78731c15e1ca","4d6c3a448b4a")):86233,
    frozenset(("343a958c205d","c1209794b4b8")):85385,
}
def spacing_candidate(r):
    return r.get("status")=="verified_spacing_candidate" and SPACING_GROUPS.get(frozenset((r["source_sid"],r["target_sid"])))==r["tmdb_id"]
RELEASE_PAIRS={("d0131aa573fc","68154c439e64"),("efb23dac6117","ec78e11da3aa")}
def release_candidate(r):
    return r.get("status")=="verified_release_pair" and (r["source_sid"],r["target_sid"]) in RELEASE_PAIRS and type(r["tmdb_id"]) is int and r["tmdb_id"]>0

LOKI_BASES={"a5b23f338648":None,"d00bb533731e":2021}
LOKI_PREFIXES={"aab26bd0b450","1220cdabd945","5060d7f54530"}
def loki_candidate(r):
    return r.get("status")=="verified_loki_production" and r.get("tmdb_id")==84958 and r["target_sid"] in LOKI_BASES and r["source_sid"] in (set(LOKI_BASES)|LOKI_PREFIXES) and r["source_sid"]!=r["target_sid"]

# Individually reviewed complete cross-identity release cohorts.
GRAPH_EXACT_RELEASE_PAIRS={
    ("77e2eb5789a0","64ac325e1f76"):(16,2022,197067),
    ("8e7717949a72","8b3e193db333"):(10,2020,98161),
    ("5cb3f37fd6ed","b44fd78b2a43"):(10,2016,64394),
    ("97e9113d8384","1a58aaa7d263"):(10,2020,87689),
    ("53b0dfc569cd","fd119ffb772c"):(18,2020,None),
    ("c2a6688b1e2d","05be8ca7eacc"):(8,2024,118642),
    ("79a9241ed30a","e27f847b03a4"):(6,2019,71915),
    ("c4529c9b6873","042d210a4455"):(34,2016,None),
}
# Explicit high-demand cohorts: (source count, source year, target year,
# provider premiere year, provider ID, maximum target files).
POPULAR_COHORT_PAIRS={
    ("ccc30bae7534","048c610c5f10"):(2,2021,None,2021,125935,1000),
    ("fa64dffaf7aa","70ec68b7cb25"):(26,None,None,2010,15260,1000),
    ("2ec293876412","70ec68b7cb25"):(170,2008,None,2010,15260,1000),
    ("b889197abe2a","bac004a7e815"):(142,None,None,2005,1416,2500),
    ("c2f8e616921e","bac004a7e815"):(36,None,None,2005,1416,2500),
    ("16c53e607433","a54f5d452c4b"):(1,2021,None,2018,76331,1000),
    ("71dc78274387","7825c59268fa"):(2,None,2011,2011,1413,1000),
    ("edc1fb6fcef2","55fabe70e50a"):(1,None,2017,2017,69740,1000),
    ("0f6f7604b6f6","55fabe70e50a"):(1,None,2017,2017,69740,1000),
    ("b390f8a61eef","55fabe70e50a"):(1,None,2017,2017,69740,1000),
    ("07d7fda1191b","55fabe70e50a"):(1,None,2017,2017,69740,1000),
    ("8bc33208d723","55fabe70e50a"):(1,None,2017,2017,69740,1000),
    ("0b5b5aab25f8","55fabe70e50a"):(1,None,2017,2017,69740,1000),
    ("e1cdaa5cab04","55fabe70e50a"):(1,None,2017,2017,69740,1000),
    ("f26f09952874","55fabe70e50a"):(1,None,2017,2017,69740,1000),
    ("fbe6ffd851e3","55fabe70e50a"):(1,None,2017,2017,69740,1000),
    ("05fbf93966f9","55fabe70e50a"):(1,None,2017,2017,69740,1000),
}
POPULAR_EXTRA_PAIRS={
    ("1e80ae8a78f8","b33c5a4a9989"):(6,None,None,2011,1399,1500),
    ("ba0b4345c5d6","bac004a7e815"):(1,None,None,2005,1416,2500),
}
VIEWERSHIP_PAIRS={
    ("02083f4579e0","fdd39b81465c"):(16,None,2026,2026,291507,1500),
    ("ff28fd5efcc4","127421cf6288"):(65,None,2022,2022,131488,1500),
    ("c3ed0ebc2fef","ed3eb25d5754"):(8,2025,None,2024,246246,1500),
}
FINAL_CLASSIC_PAIRS={
    ("fa3b5c593533","57d3672c99bc"):(34,1960,1959,1959,6357,250),
    ("ba42d1081087","57d3672c99bc"):(33,1961,1959,1959,6357,250),
    ("954c1532b152","57d3672c99bc"):(22,1962,1959,1959,6357,250),
    ("fe6f473551dc","57d3672c99bc"):(31,1963,1959,1959,6357,250),
    ("9e15b243050b","57d3672c99bc"):(23,1964,1959,1959,6357,250),
}
def graph_candidate(r):
    # This path accepts only frozen manifests from the independent graph
    # verifier. All file preimages, exact identities and the provider proof
    # are checked again by the ordinary protected merge machinery.
    if r.get("status")!="graph_verified_v1":return False
    a,b=r.get("source_sid"),r.get("target_sid")
    if a==b or not all(isinstance(x,str) and len(x)==12 and all(c in "0123456789abcdef" for c in x) for x in (a,b)):return False
    if type(r.get("tmdb_id")) is not int or r["tmdb_id"]<=0:return False
    popular=r.get("method")=="reviewed_popular_cohort"
    scope=(POPULAR_COHORT_PAIRS|POPULAR_EXTRA_PAIRS|VIEWERSHIP_PAIRS|FINAL_CLASSIC_PAIRS).get((a,b)) if popular else None
    if popular:
        if not scope or (r.get("source_files"),r.get("source_year"),r.get("target_year"),r.get("premiere_year"),r["tmdb_id"])!=scope[:5]:return False
    elif r.get("method")=="reviewed_complete_release_match":
        expected=GRAPH_EXACT_RELEASE_PAIRS.get((a,b))
        if not expected or (r.get("source_files"),r.get("premiere_year"))!=expected[:2] or (expected[2] is not None and r["tmdb_id"]!=expected[2]):return False
        if r.get("source_individual_matches")!=r.get("source_files"):return False
    elif r.get("method") not in ("all_source_evidence","unique_production_dual_anchors"):return False
    n=r.get("source_files")
    if type(n) is not int or not 1<=n<=250:return False
    if type(r.get("target_files")) is not int or not 1<=r["target_files"]<=(scope[5] if popular else 1500):return False
    if not popular and r.get("source_year") is not None and r.get("source_year")!=r.get("premiere_year"):return False
    if r.get("target_year") is not None and r.get("target_year")!=r.get("premiere_year"):return False
    if not r.get("source_title") or not r.get("target_title") or r.get("source_covered")!=n:return False
    if type(r.get("target_anchor_slots")) is not int or r["target_anchor_slots"]<2:return False
    if type(r.get("source_anchor_slots")) is not int or r["source_anchor_slots"]<min(2,n):return False
    return True

def journal_key(r):
    if graph_candidate(r):return "graphmerge179:"+r["source_sid"]
    if loki_candidate(r):return "loki179:"+r["source_sid"]
    if release_candidate(r):return "releasepair179:"+r["source_sid"]
    if r.get("status")=="explicit_office_variants":
        assert (r["source_sid"],r["target_sid"],r["tmdb_id"])==("847e9dc09f9f","52b9baa5fc35",2316)
        return "officevariant179:"+r["source_sid"]
    return ("spacing179:" if spacing_candidate(r) else PREFIX)+r["source_sid"]

DIGEST_PAIRS={("7277b0a4d98d","227d07f81369"),("6721e6965f82","804fc9db678b")}
FINAL_PAIRS={("1e80ae8a78f8","b33c5a4a9989"),("2ec293876412","70ec68b7cb25"),("4e395aebaa92","8a997b3e24bf"),("c72e4f3f357b","c2fdb605f8f0"),("441e59d6fdfb","3bc2bd56ffda")}
TARGET_DIGEST_PAIR=("c72e4f3f357b","c2fdb605f8f0")
POPULAR_TARGET_DIGEST_PAIRS={("c2f8e616921e","bac004a7e815"),("b889197abe2a","bac004a7e815"),("ba0b4345c5d6","bac004a7e815")}
FINAL_DIGEST_PAIRS={TARGET_DIGEST_PAIR,*POPULAR_TARGET_DIGEST_PAIRS,("441e59d6fdfb","3bc2bd56ffda")}
def has_digest(a,b):return (a,b) in DIGEST_PAIRS|FINAL_DIGEST_PAIRS

def digest_rekey(rows,a,b,title,year):
    if not isinstance(rows,list) or any(not isinstance(x,dict) for x in rows):raise ValueError("Invalid digest list")
    if (a,b) in ({TARGET_DIGEST_PAIR}|POPULAR_TARGET_DIGEST_PAIRS) and not any(x.get("sid")==a for x in rows) and sum(x.get("sid")==b for x in rows)==1:
        if any(x.get("sid")==b and (x.get("title")!=title or x.get("year")!=year) for x in rows):raise ValueError("Target digest identity mismatch")
        return rows
    if sum(x.get("sid")==a for x in rows)!=1 or any(x.get("sid")==b for x in rows):raise ValueError("Digest collision")
    return [dict(x,sid=b,title=title,year=year) if x.get("sid")==a else x for x in rows]

def registry():
    raw=Path("audit/candidate-mappings.json").read_bytes()
    candidates=json.loads(raw)
    reviews=json.loads(Path("protected-review/classifications.json").read_text())
    assert len(candidates)==320 and len(reviews)==20
    by={r["source_sid"]:r for r in candidates if r["user_references"] or r["incoming_aliases"]}
    assert len(by)==20 and set(by)=={r["source"] for r in reviews}
    selected=[]
    for v in reviews:
        r=by[v["source"]]
        assert r["target_sid"]==v["target"] and r["tmdb_id"]==v["tmdb"] and r["source_files"]==v["files"]
        if v["status"] in ALLOWED:
            assert not v.get("progress_conflicts") and r["status"]=="unique_production_candidate"
            selected.append(r)
    assert len(selected)==15
    return hashlib.sha256(raw).hexdigest(),selected

def replace_watchlist(sids,a,b):
    return list(dict.fromkeys(b if x==a else x for x in sids))

def plan_refs(source,target,a,b):
    """Return only updates, never insert or delete user rows."""
    out=[];keys=set()
    for c,i,d in source:
        key=(c,i,str(d["_id"]))
        if key in keys:raise ValueError("duplicate physical reference")
        keys.add(key)
        if c=="series_progress":
            if sum(x[0]==c and x[2]["uid"]==d["uid"] for x in source)!=1 or any(x[0]==c and x[2]["uid"]==d["uid"] for x in target):
                raise ValueError("progress collision")
            fields={"sid":b}
        elif c=="series_watchlists":
            if sum(x[0]==c and x[2]["uid"]==d["uid"] for x in source)!=1 or any(x[0]==c and x[2]["uid"]==d["uid"] and (x[1],x[2]["_id"])!=(i,d["_id"]) for x in target):
                raise ValueError("watchlist collision")
            fields={"sids":replace_watchlist(d["sids"],a,b)}
        else:
            # Unexpected reference categories require a separately reviewed plan.
            raise ValueError("unreviewed source reference")
        out.append({"collection":c,"cluster":i,"before":d,"after":fields})
    return out

def loki_base_pair(a,b):
    return a!=b and a in LOKI_BASES and b in LOKI_BASES

def split_conflicts(source,target,a,b):
    """Match exactly one source and one target progress record, both archived."""
    collisions=[];remaining=[]
    for c,i,d in source:
        matches=[(k,j,t) for k,j,t in target if k==c=="series_progress" and t["uid"]==d["uid"]]
        if not matches:remaining.append((c,i,d));continue
        if ((a,b) not in FINAL_PAIRS and not loki_base_pair(a,b)) or len(matches)!=1 or sum(k==c and t["uid"]==d["uid"] for k,_,t in source)!=1:
            raise ValueError("progress collision")
        _,j,t=matches[0]
        if d["sid"]!=a or t["sid"]!=b or (i,d["_id"])==(j,t["_id"]):raise ValueError("Invalid progress identities")
        if any(type(x.get("season")) is not int or type(x.get("episode")) is not int or not isinstance(x.get("updated"),(int,float)) for x in (d,t)):
            raise ValueError("Unexpected progress schema")
        collisions.append({"cluster":i,"before":d,"target_cluster":j,"target_before":t})
    if len(collisions)!=(4 if loki_base_pair(a,b) else 1):raise ValueError("Audited collision count changed")
    return remaining,collisions

async def references(dbs,sid):
    return [(c,i,d) for c,k in REFS for i,db in enumerate(dbs) async for d in db[c].find({k:sid})]

async def protected(dbs,ids,allow_digest=False):
    for db in dbs:
        cfg=await db.settings.find_one({"_id":"main"}) or {}
        if allow_digest:
            cfg={k:v for k,v in cfg.items() if k!="series_digest_shows"}
        if any(x in json.dumps(cfg,default=str) for x in ids):return "settings_reference"
        if await db.series_maintenance.find_one({"_id":ACTIVE_KEY}):return "alias_quarantine"
    return None

async def alias_guard(dbs,a,b,journal=None):
    rows=[d for _,d in await rows_for(dbs,"series_show_aliases",{})]
    if len(rows)>12000:return "alias_graph_bound"
    owned=[r for r in rows if r["_id"]==a and journal and r.get("sid")==b and r.get("year_merge")==journal["_id"]]
    if len(owned)>1:return "duplicate_owned_alias"
    if owned:rows.remove(owned[0])
    if any(r["_id"] in (a,b) for r in rows):return "outgoing_alias"
    ids={r["_id"] for r in rows}|{r["sid"] for r in rows}|{a,b}
    shows={}
    for _,d in await rows_for(dbs,"series_shows",{"_id":{"$in":list(ids)}}):
        if d["_id"] in shows:return "duplicate_alias_identity"
        shows[d["_id"]]=d
    # Reconstruct the pre-retirement source when resuming a journal.
    if a not in shows and journal:shows[a]=journal["source_show"][1]
    safe,bad,_=analyze(rows,shows)
    incoming=[r for r in rows if r.get("sid")==a]
    if any(r["_id"] in bad or r["_id"] in shows or sum(x["_id"]==r["_id"] for x in rows)!=1 for r in incoming):return "unsafe_incoming_alias"
    post={k:v for k,v in shows.items() if k!=a}
    new_rows=rows+[{"_id":a,"sid":b}]
    after,bad_after,_=analyze(new_rows,post)
    if after.get(a)!=b or any(k not in bad and k in bad_after for k in safe):return "unsafe_simulated_alias"
    if any(after.get(k)!=(b if v==a else v) for k,v in safe.items()):return "unexpected_alias_change"
    return None

async def prepare(dbs,r):
    a,b=r["source_sid"],r["target_sid"]
    ids={a,b};allow_digest=has_digest(a,b);why=await protected(dbs,ids,allow_digest)
    if why:return why,None
    shows=await rows_for(dbs,"series_shows",{"_id":{"$in":list(ids)}})
    if len(shows)!=2 or {d["_id"] for _,d in shows}!=ids:return "show_changed",None
    by={d["_id"]:(i,d) for i,d in shows};s,t=by[a][1],by[b][1]
    if s.get("manual_title") or t.get("manual_title") or (s.get("year") is not None and not (loki_candidate(r) or graph_candidate(r))) or canonical_sid(s["title"],s.get("year"))!=a or canonical_sid(t["title"],t.get("year"))!=b:return "identity_changed",None
    if graph_candidate(r):
        if (s["title"],s.get("year"),s["count"],t["title"],t.get("year"),t["count"])!=(r["source_title"],r.get("source_year"),r["source_files"],r["target_title"],r.get("target_year"),r["target_files"]):return "graph_identity_changed",None
    elif loki_candidate(r):
        if t.get("year")!=LOKI_BASES[b] or s.get("year")!=LOKI_BASES.get(a):return "loki_identity_changed",None
    elif spacing_candidate(r):
        if t.get("year") is not None or normalize(s["title"]).replace(" ","")!=normalize(t["title"]).replace(" ",""):return "spacing_identity_changed",None
    elif release_candidate(r):
        if t.get("year") is not None:return "release_identity_changed",None
    elif type(t.get("year")) is not int or normalize(s["title"])!=normalize(t["title"]):return "identity_changed",None
    expected={(p["cluster"],p["uid"]):p["sha256"] for pp in r["snapshot"].values() for p in pp}
    files=await rows_for(dbs,"series_files",{"sid":{"$in":list(ids)}})
    if len(files)!=len(expected) or len({d["_id"] for _,d in files})!=len(files) or any(expected.get((i,d["_id"]))!=digest(d) for i,d in files) or any(sum(d["sid"]==x for _,d in files)!=by[x][1]["count"] for x in ids):return "file_snapshot_changed",None
    why=await alias_guard(dbs,a,b)
    if why:return why,None
    conflicts=[]
    try:
        source,target=await references(dbs,a),await references(dbs,b)
        if (a,b) in FINAL_PAIRS or loki_base_pair(a,b):source,conflicts=split_conflicts(source,target,a,b)
        refplan=plan_refs(source,target,a,b)
    except ValueError as e:return str(e),None
    digest_plan=[]
    if allow_digest:
        for i,db in enumerate(dbs):
            cfg=await db.settings.find_one({"_id":"main"}) or {}
            rows=cfg.get("series_digest_shows") or []
            if not any(x in json.dumps(rows,default=str) for x in ids):continue
            try: after=digest_rekey(rows,a,b,t["title"],t["year"])
            except ValueError as e:return str(e),None
            if any(a in json.dumps(x,default=str) for x in after):return "unreviewed_digest_reference",None
            digest_plan.append({"cluster":i,"before":rows,"after":after})
        if len(digest_plan)!=1:return "digest_location_changed",None
    moves=[];target_proof=[]
    for i,d in files:
        if d["sid"]==a:
            rec=replace(SeriesFile.from_doc(d),sid=b,show=t["title"],year=t["year"])
            moves.append({"cluster":i,"before":d,"after":{"sid":b,"show":t["title"],"year":t["year"],"dupe_key":duplicate_key(rec)}})
        else:target_proof.append({"cluster":i,"uid":d["_id"],"sha256":digest(d)})
    return None,{"source":a,"target":b,"tmdb":r["tmdb_id"],"source_show":list(by[a]),"target_show":list(by[b]),"moves":moves,"target_proof":target_proof,"references":refplan,"digest_plan":digest_plan,"progress_conflicts":conflicts}

async def verify_pending(dbs,j):
    a,b=j["source"],j["target"]
    why=await protected(dbs,{a,b},has_digest(a,b))
    if why:raise RuntimeError("Pending group protected: "+why)
    await verify_digest(dbs,j)
    await verify_conflicts(dbs,j)
    why=await alias_guard(dbs,a,b,j)
    if why:raise RuntimeError("Pending alias guard: "+why)
    rows=await rows_for(dbs,"series_files",{"sid":{"$in":[a,b]}})
    current={(i,d["_id"]):d for i,d in rows}
    if len(rows)!=len(current) or len({d["_id"] for _,d in rows})!=len(rows) or len(rows)!=len(j["moves"])+len(j["target_proof"]):raise RuntimeError("Pending file set changed")
    remaining=[]
    for m in j["moves"]:
        d=current.get((m["cluster"],m["before"]["_id"]))
        if d==m["before"]:remaining.append(m)
        elif d!=after_doc(m):raise RuntimeError("Pending file snapshot conflict")
    for p in j["target_proof"]:
        d=current.get((p["cluster"],p["uid"]))
        if not d or digest(d)!=p["sha256"]:raise RuntimeError("Pending target snapshot conflict")
    shows=await rows_for(dbs,"series_shows",{"_id":{"$in":[a,b]}})
    by={d["_id"]:(i,d) for i,d in shows}
    if len(by)!=len(shows) or b not in by or (remaining and a not in by):raise RuntimeError("Pending show missing")
    for key,pre in ((a,j["source_show"]),(b,j["target_show"])):
        if key not in by:continue
        i,d=by[key]
        if i!=pre[0] or d.get("manual_title") or d.get("title")!=pre[1]["title"] or d.get("year")!=pre[1].get("year"):raise RuntimeError("Pending show changed")
    return remaining

async def verify_digest(dbs,j,complete=False):
    a,b=j["source"],j["target"]
    plans=j.get("digest_plan",[])
    if has_digest(a,b):
        if len(plans)!=1:raise RuntimeError("Missing digest journal")
    elif plans:raise RuntimeError("Unexpected digest journal")
    for i,db in enumerate(dbs):
        cfg=await db.settings.find_one({"_id":"main"}) or {}
        rows=cfg.get("series_digest_shows") or []
        p=next((p for p in plans if p["cluster"]==i),None)
        if not p:
            if a in json.dumps(rows,default=str) or (plans and b in json.dumps(rows,default=str)):raise RuntimeError("Unplanned digest reference")
            continue
        t=j["target_show"][1]
        if p["after"]!=digest_rekey(p["before"],a,b,t["title"],t["year"]):raise RuntimeError("Invalid digest journal")
        if rows!=p["after"] and (complete or rows!=p["before"]):raise RuntimeError("Digest list changed; retain journal")

async def migrate_digest(dbs,j):
    await verify_digest(dbs,j)
    for p in j.get("digest_plan",[]):
        col=dbs[p["cluster"]].settings
        cfg=await col.find_one({"_id":"main"})
        if cfg.get("series_digest_shows")==p["after"]:continue
        result=await col.update_one({"_id":"main","series_digest_shows":p["before"]},{"$set":{"series_digest_shows":p["after"]}})
        if result.matched_count!=1:raise RuntimeError("Digest changed during update")
    await verify_digest(dbs,j,complete=True)

async def migrate_refs(dbs,j):
    a,b=j["source"],j["target"]
    planned={(x["collection"],x["cluster"],str(x["before"]["_id"])) for x in j["references"]}
    planned|={("series_progress",x["cluster"],str(x["before"]["_id"])) for x in j.get("progress_conflicts",[])}
    live=await references(dbs,a)
    if any((c,i,str(d["_id"])) not in planned for c,i,d in live):raise RuntimeError("Late source reference; retained for recovery")
    for r in j["references"]:
        c,i,d=r["collection"],r["cluster"],r["before"]
        col=dbs[i][c];current=await col.find_one({"_id":d["_id"]})
        expected={**d,**r["after"]}
        if current==expected:
            if c=="series_progress":
                found=[x for db in dbs async for x in db.series_progress.find({"sid":b,"uid":d["uid"]})]
                if len(found)!=1 or found[0]!=expected:raise RuntimeError("Late progress collision")
            continue
        if current!=d:raise RuntimeError("User state changed; do not overwrite")
        if c=="series_progress":
            if any([await db.series_progress.find_one({"sid":b,"uid":d["uid"]}) for db in dbs]):raise RuntimeError("Late progress collision")
            filt={"_id":d["_id"],"sid":a,"updated":d.get("updated")}
        else:
            filt={"_id":d["_id"],"sids":d["sids"]}
        result=await col.update_one(filt,{"$set":r["after"]})
        if result.matched_count!=1 or await col.find_one({"_id":d["_id"]})!=expected:raise RuntimeError("Reference migration verification failed")
    await retire_conflicts(dbs,j)
    if await references(dbs,a):raise RuntimeError("Source references remain")

async def verify_conflicts(dbs,j):
    a,b=j["source"],j["target"]
    rows=j.get("progress_conflicts",[])
    if len(rows)!=(4 if loki_base_pair(a,b) else 1 if (a,b) in FINAL_PAIRS else 0):raise RuntimeError("Unexpected collision journal")
    for x in rows:
        d,t=x["before"],x["target_before"]
        i,k=x["cluster"],x["target_cluster"]
        if i not in (0,1) or k not in (0,1) or d["sid"]!=a or t["sid"]!=b or d["uid"]!=t["uid"]:raise RuntimeError("Invalid collision journal")
        src=await rows_for(dbs,"series_progress",{"sid":a,"uid":d["uid"]})
        dst=await rows_for(dbs,"series_progress",{"sid":b,"uid":d["uid"]})
        if src and src!=[(i,d)]:raise RuntimeError("Source progress changed")
        if len(dst)!=1 or dst[0][0]!=k or dst[0][1]["_id"]!=t["_id"]:raise RuntimeError("Target progress identity changed")
        # Never overwrite canonical progress, even if user resumes during migration.
        if src and dst!=[(k,t)]:raise RuntimeError("Target progress changed before source retirement")
        if not src and await dbs[i].series_progress.find_one({"_id":d["_id"]}):raise RuntimeError("Source progress row reassigned unexpectedly")

async def retire_conflicts(dbs,j):
    await verify_conflicts(dbs,j)
    for x in j.get("progress_conflicts",[]):
        d=x["before"];col=dbs[x["cluster"]].series_progress
        if not await col.find_one({"_id":d["_id"]}):continue
        # Full preimage lives in verified private journal. Exact CAS, canonical row untouched.
        result=await col.delete_one(d)
        if result.deleted_count!=1:raise RuntimeError("Source progress CAS failed")
    await verify_conflicts(dbs,j)

async def apply_group(fdb,dbs,r,fp,preflight):
    a,b=r["source_sid"],r["target_sid"];jid=journal_key(r);meta=dbs[1].series_maintenance
    async with fdb.catalogue_write("protectedyear179.group"):
        j=await meta.find_one({"_id":jid})
        if j:
            if j.get("manifest")!=fp or j.get("target")!=b:raise RuntimeError("Existing protected journal conflict")
            if j.get("status")=="complete":return "already_complete",len(j["moves"])
            if preflight:raise RuntimeError("Pending protected journal requires recovery")
        else:
            why,g=await prepare(dbs,r)
            if why:return why,0
            if preflight:return "eligible",len(g["moves"])
            j={"_id":jid,**g,"manifest":fp,"status":"pending","created":time.time()}
            if len(BSON.encode(j))>8_000_000:raise RuntimeError("Protected journal size bound")
            await meta.insert_one(j)
            if await meta.find_one({"_id":jid})!=j:raise RuntimeError("Protected journal verification failed")
        # Prove the private journal still binds every original audited file and
        # does not permit additional field changes, even on a resumed run.
        expected={(p["cluster"],p["uid"]):p["sha256"] for pp in r["snapshot"].values() for p in pp}
        actual={}
        target_show=j["target_show"][1]
        assert j["source"]==a and j["target"]==b and j["tmdb"]==r["tmdb_id"]
        assert target_show["_id"]==b and canonical_sid(target_show["title"],target_show["year"])==b
        for m in j["moves"]:
            d=m["before"];key=(m["cluster"],d["_id"])
            assert key not in actual and d["sid"]==a
            rec=replace(SeriesFile.from_doc(d),sid=b,show=target_show["title"],year=target_show["year"])
            assert m["after"]=={"sid":b,"show":target_show["title"],"year":target_show["year"],"dupe_key":duplicate_key(rec)}
            actual[key]=digest(d)
        for proof in j["target_proof"]:
            key=(proof["cluster"],proof["uid"])
            assert key not in actual
            actual[key]=proof["sha256"]
        assert actual==expected and len(j["moves"])==r["source_files"]
        for ref in j["references"]:
            before=ref["before"]
            assert ref["collection"] in ("series_watchlists","series_progress") and ref["cluster"] in (0,1)
            if ref["collection"]=="series_progress":assert before["sid"]==a and ref["after"]=={"sid":b}
            else:assert a in before["sids"] and ref["after"]=={"sids":replace_watchlist(before["sids"],a,b)}
        remaining=await verify_pending(dbs,j)
        for i,db in enumerate(dbs):
            ops=[UpdateOne({"_id":m["before"]["_id"],"sid":a},{"$set":m["after"]}) for m in remaining if m["cluster"]==i]
            for k in range(0,len(ops),100):
                chunk=ops[k:k+100];result=await db.series_files.bulk_write(chunk,ordered=True)
                if result.matched_count!=len(chunk):raise RuntimeError("Protected file write incomplete")
        if await verify_pending(dbs,j):raise RuntimeError("Protected file verification incomplete")
        await migrate_refs(dbs,j)
        await migrate_digest(dbs,j)
        src=dbs[j["source_show"][0]].series_shows;dst=dbs[j["target_show"][0]].series_shows
        total=sum([await db.series_files.count_documents({"sid":b}) for db in dbs])
        if total!=len(j["moves"])+len(j["target_proof"]):raise RuntimeError("Protected recount failed")
        await dst.update_one({"_id":b,"year_merge_sources":{"$ne":a}},{"$inc":{"hits":int(j["source_show"][1].get("hits",0))},"$addToSet":{"year_merge_sources":a},"$set":{"count":total}})
        await dst.update_one({"_id":b},{"$set":{"count":total}})
        existing=await dbs[1].series_show_aliases.find_one({"_id":a})
        if not existing:
            await dbs[1].series_show_aliases.insert_one({"_id":a,"sid":b,"updated":time.time(),"year_merge":jid})
        elif existing.get("sid")!=b or existing.get("year_merge")!=jid:raise RuntimeError("Protected alias conflict")
        if await references(dbs,a):raise RuntimeError("Late source reference")
        await verify_digest(dbs,j,complete=True)
        await src.delete_one({"_id":a,"year":j["source_show"][1].get("year") if (loki_candidate(r) or graph_candidate(r)) else None,"manual_title":{"$ne":True}})
        if await src.find_one({"_id":a}) or any([await db.series_files.count_documents({"sid":a}) for db in dbs]):raise RuntimeError("Protected source not retired")
        verify=await dst.find_one({"_id":b})
        if not verify or verify["count"]!=total or a not in verify.get("year_merge_sources",[]):raise RuntimeError("Protected target verification failed")
        if await references(dbs,a):raise RuntimeError("Late reference after retirement; journal retained")
        await verify_digest(dbs,j,complete=True)
        await meta.update_one({"_id":jid,"manifest":fp},{"$set":{"status":"complete","completed":time.time(),"moved":len(j["moves"]),"references_migrated":len(j["references"]),"progress_conflicts_archived":len(j.get("progress_conflicts",[]))}})
        return "applied",len(j["moves"])

async def main():
    fp,groups=registry();preflight="--preview" in sys.argv
    if not preflight and os.environ.get("APPROVE_PROTECTED")!="verified-reviewed-15":raise RuntimeError("Explicit protected manifest approval missing")
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    fdb=FederatedDB(*dbs);counts=Counter();files=0
    try:
        for r in groups:
            status,n=await apply_group(fdb,dbs,r,fp,preflight)
            counts[status]+=1;files+=n
            print("PROTECTED_PROGRESS",json.dumps({"groups":sum(counts.values()),"status":status,"files":files}),flush=True)
        print("PROTECTED_APPLY_COMPLETE",json.dumps({"statuses":dict(counts),"files":files,"preview":preflight,"media_deleted":0}),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=="__main__":asyncio.run(main())
