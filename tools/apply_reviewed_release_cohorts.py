"""Apply the eight manually reviewed full-release cohorts, not all graph matches."""
import asyncio,hashlib,json,os,re,sys
from collections import Counter,defaultdict
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from tools.preview_year_consolidation import connect
from tools.apply_release_pairs import snapshot,manifest,metadata_safe
from tools.apply_protected_years import GRAPH_EXACT_RELEASE_PAIRS,graph_candidate,apply_group
from tools.catalogue_graph_audit import release,compatible,compact
from tools.verify_graph_candidates import file_proof,search_exact
from tools.identity_audit import TMDB
from series_catalog import _strip_custom_promos
from series_parse import parse_series

REVIEWED={
    ("77e2eb5789a0","64ac325e1f76"):("Extraordinary Attorney Woo","Extraordinary Attorney Woo",2022,None,287),
    ("8e7717949a72","8b3e193db333"):("Tehparadox Home Before Dark","Home Before Dark",None,2020,44),
    ("5cb3f37fd6ed","b44fd78b2a43"):("Outcast","Outcast",2016,None,60),
    ("97e9113d8384","1a58aaa7d263"):("Warrior Nun","Warrior Nun",2020,None,76),
    ("53b0dfc569cd","fd119ffb772c"):("Gang Of London","Gangs of London",None,None,214),
    ("c2a6688b1e2d","05be8ca7eacc"):("Mr and Mrs Smith","Mr and Mrs Smith",None,2024,40),
    ("79a9241ed30a","e27f847b03a4"):("GoodOmens","Good Omens",None,None,76),
    ("c4529c9b6873","042d210a4455"):("Travelers 2CH HEVC-PSA","Travelers",None,None,95),
}

def dated(f,year,promos):
    n=_strip_custom_promos(f.get("name") or "",promos)
    return parse_series(n).year==year or bool(re.search(r"(?<!\d)"+str(year)+r"(?!\d)",n))

def match_release(f,g,year,ambiguous,promos):
    x,y=release(f),release(g)
    if not x or not y or x[0]!=y[0] or not compatible(x[1],y[1]):return False
    if x[2] and y[2] and x[2]!=y[2]:return False
    if ambiguous and not (dated(f,year,promos) or dated(g,year,promos)):return False
    return True

def plan():
    dbs=connect();tm=TMDB(os.environ["TMDB_READ_TOKEN"],300)
    plans=[];holds=Counter()
    try:
        seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
        art=json.loads(Path("metadata/backdrops.json").read_text())
        cfg=[db.settings.find_one({"_id":"main"},{"series_promos":1,"manual_title_overrides":1}) or {} for db in dbs]
        manual={x for c in cfg for x in (c.get("manual_title_overrides") or {})}
        promos={x for c in cfg for x in (c.get("series_promos") or [])}
        for (a,b),(n,year,known) in GRAPH_EXACT_RELEASE_PAIRS.items():
            def hold(reason):
                holds[reason]+=1
                print("EXACT_COHORT_HOLD",a,b,reason,flush=True)
            try:
                st,tt,sy,ty,tn=REVIEWED[(a,b)]
                result=snapshot(dbs,a,b)
                if not result:hold("snapshot_changed");continue
                by,files=result
                if (by[a]["title"],by[b]["title"],by[a].get("year"),by[b].get("year"),by[a]["count"],by[b]["count"])!=(st,tt,sy,ty,n,tn):
                    hold("reviewed_identity_changed");continue
                if manual&{a,b}:hold("manual_protection");continue
                candidates=search_exact(tm,tt)
                selected=[x for x in candidates if str(x.get("first_air_date") or "")[:4]==str(year) and (known is None or x["id"]==known)]
                if len(selected)!=1:hold("provider_identity_ambiguous");continue
                tid=selected[0]["id"]
                p=tm.get(f"tv/{tid}",{"language":"en-US"})
                if p.get("id")!=tid or str(p.get("first_air_date") or "")[:4]!=str(year) or compact(tt) not in {compact(p.get("name")),compact(p.get("original_name"))}:
                    hold("provider_identity_changed");continue
                if not metadata_safe(seed,art,a,b,tid):hold("metadata_owner_conflict");continue
                src=[f for _,f in files if f["sid"]==a]
                dst=[f for _,f in files if f["sid"]==b]
                target=defaultdict(list)
                # Only corroborating target files matter; untouched target
                # exceptions do not veto an independently complete source set.
                for f in dst:
                    if file_proof(f,by[b],by[a],year,promos) and (x:=release(f)):
                        target[x[0]].append(f)
                anchors=set();unmatched=0
                for f in src:
                    proof=file_proof(f,by[a],by[b],year,promos)
                    x=release(f)
                    if not proof or not x:unmatched+=1;continue
                    se,eps=proof[0]
                    expected=tm.season(tid,se)
                    if not all(e in expected for e in eps):unmatched+=1;continue
                    if not any(match_release(f,g,year,len(candidates)>1,promos) for g in target[x[0]]):
                        unmatched+=1;continue
                    anchors.add((se,eps))
                if unmatched or len(anchors)<2:
                    hold("source_unmatched_"+str(unmatched));continue
                m=manifest(a,b,tid,files,"graph_verified_v1")
                m.update(source_title=st,target_title=tt,source_year=sy,target_year=ty,target_files=tn,premiere_year=year,
                    method="reviewed_complete_release_match",source_covered=n,source_individual_matches=n,
                    source_anchor_slots=len(anchors),target_anchor_slots=len(anchors))
                if not graph_candidate(m):raise RuntimeError("Manifest guard mismatch")
                plans.append(m)
                print("EXACT_COHORT_READY",a,b,n,len(anchors),flush=True)
            except Exception as e:hold("provider_or_file_error_"+type(e).__name__)
        print("EXACT_COHORT_PLAN",json.dumps({"verified":len(plans),"files":sum(m["source_files"] for m in plans),"holds":dict(holds)}),flush=True)
        return plans
    finally:
        for db in dbs:db.client.close()

async def main():
    proposals=await asyncio.to_thread(plan)
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    counts=Counter();moved=0
    try:
        fdb=FederatedDB(*dbs)
        for r in proposals:
            fp=hashlib.sha256(json.dumps(r,sort_keys=True,separators=(",",":")).encode()).hexdigest()
            status,n=await apply_group(fdb,dbs,r,fp,False)
            counts[status]+=1
            if status in ("applied","already_complete"):
                a,b=r["source_sid"],r["target_sid"]
                if any([await db.series_files.count_documents({"sid":a}) for db in dbs]):raise RuntimeError("Source file remains")
                if any([await db.series_shows.find_one({"_id":a}) for db in dbs]):raise RuntimeError("Source show remains")
                total=sum([await db.series_files.count_documents({"sid":b}) for db in dbs])
                target= [d for db in dbs if (d:=await db.series_shows.find_one({"_id":b},{"count":1}))]
                if len(target)!=1 or target[0]["count"]!=total:raise RuntimeError("Count mismatch")
                moved+=n
            print("EXACT_COHORT_RESULT",r["source_sid"],r["target_sid"],status,n,flush=True)
            await asyncio.sleep(3)
        print("EXACT_COHORT_COMPLETE",json.dumps({"statuses":dict(counts),"files":moved,"media_deleted":0}),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=="__main__":asyncio.run(main())
