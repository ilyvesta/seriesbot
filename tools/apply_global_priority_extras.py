"""Repair two individually reviewed globally popular title splits."""
import asyncio,hashlib,json,os,sys,re
from pathlib import Path
from collections import Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from tools.preview_year_consolidation import connect
from tools.apply_release_pairs import snapshot,manifest,metadata_safe
from tools.apply_protected_years import POPULAR_EXTRA_PAIRS,graph_candidate,apply_group
from tools.apply_popular_cohorts import ordinary,slots,title_in_tail,provider_details,target_named,valid_caption,A
from tools.identity_audit import TMDB
from normalize import normalize

TITLES={"1e80ae8a78f8":("GameofThrones","Game of Thrones"),"ba0b4345c5d6":("Greys Anathomy","Greys Anatomy")}
def plan():
    dbs=connect();tm=TMDB(os.environ["TMDB_READ_TOKEN"],100)
    try:
        seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
        art=json.loads(Path("metadata/backdrops.json").read_text())
        cfg=[db.settings.find_one({"_id":"main"},{"series_promos":1,"manual_title_overrides":1}) or {} for db in dbs]
        promos={x for c in cfg for x in (c.get("series_promos") or [])}
        manual={x for c in cfg for x in (c.get("manual_title_overrides") or {})}
        plans=[]
        for (a,b),(n,sy,ty,yr,tid,bound) in POPULAR_EXTRA_PAIRS.items():
            def hold(reason):print("GLOBAL_REPAIR_HOLD",a,b,reason,flush=True)
            live=snapshot(dbs,a,b)
            if not live:hold("snapshot_changed");continue
            by,files=live;st,tt=TITLES[a]
            if (by[a]["title"],by[b]["title"],by[a].get("year"),by[b].get("year"),by[a]["count"])!=(st,tt,sy,ty,n) or by[b]["count"]>bound or manual&{a,b}:
                hold("identity_changed_or_protected");continue
            if not metadata_safe(seed,art,a,b,tid):hold("metadata_owner_conflict");continue
            p=provider_details(tm,tid,yr,tt)
            src=[f for _,f in files if f["sid"]==a];dst=[f for _,f in files if f["sid"]==b]
            if not all(ordinary(f) and valid_caption(f,promos) and f.get("year")==sy for f in src):hold("source_file_conflict");continue
            anchors=set()
            if tid==1399:
                eps=tm.season(tid,8)
                for f in src:
                    s,e=slots(f);name=f.get("name") or ""
                    if s!=8 or e not in eps or int(f["channel"])!=A or f["message_id"]!=247796+e or not re.match(r"^Game\+of\+Thrones\+S08E\d{2}\+",name,re.I) or not title_in_tail(f,eps[e][0]):
                        break
                    anchors.add((s,e))
                if anchors!={(8,e) for e in range(1,7)}:hold("named_episode_cohort_changed");continue
            elif tid==1416:
                f=src[0]
                if (slots(f),int(f["channel"]),f["message_id"],f["size"],f["name"])!=((7,22),A,303791,173933788,"Greys Anathomy S07E22.mp4"):
                    hold("reviewed_typo_changed");continue
                eps=tm.season(tid,7)
                if 22 not in eps:hold("provider_slot_missing");continue
                expected={303790:((6,24),"Greys Anatomy S06E24.mp4"),303792:((7,21),"Greys Anatomy  S07E21.mp4"),303793:((7,1),"Greys Anatomy S07E01.mp4")}
                if any(len([g for g in dst if int(g["channel"])==A and g["message_id"]==mid and (slots(g),g["name"])==proof])!=1 for mid,proof in expected.items()):
                    hold("upload_neighbors_changed");continue
                if not any(slots(g)==(7,22) and title_in_tail(g,eps[22][0]) for g in dst):hold("target_episode_anchor_missing");continue
                anchors.add((7,22))
            ta=target_named(dst,tt,p,tm)
            if len(ta)<2:hold("target_named_anchors_insufficient");continue
            m=manifest(a,b,tid,files,"graph_verified_v1")
            m.update(source_title=st,target_title=tt,source_year=sy,target_year=ty,target_files=by[b]["count"],premiere_year=yr,method="reviewed_popular_cohort",source_covered=n,source_individual_matches=n,source_anchor_slots=len(anchors),target_anchor_slots=len(ta))
            if not graph_candidate(m):raise RuntimeError("Manifest guard mismatch")
            plans.append(m)
            print("GLOBAL_REPAIR_READY",a,b,n,flush=True)
        return plans
    finally:
        for db in dbs:db.client.close()

async def main():
    plans=await asyncio.to_thread(plan)
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    counts=Counter();moved=0
    try:
        fdb=FederatedDB(*dbs)
        for r in plans:
            fp=hashlib.sha256(json.dumps(r,sort_keys=True,separators=(",",":")).encode()).hexdigest()
            status,n=await apply_group(fdb,dbs,r,fp,False)
            counts[status]+=1
            if status=="applied":
                a,b=r["source_sid"],r["target_sid"]
                if any([await db.series_files.count_documents({"sid":a}) for db in dbs]):raise RuntimeError("Source still present")
                if any([await db.series_shows.find_one({"_id":a}) for db in dbs]):raise RuntimeError("Source identity still present")
                moved+=n
            print("GLOBAL_REPAIR_RESULT",r["source_sid"],r["target_sid"],status,n,flush=True)
            await asyncio.sleep(3)
        print("GLOBAL_REPAIR_COMPLETE",json.dumps({"statuses":dict(counts),"migrated":moved,"media_deleted":0}),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=="__main__":asyncio.run(main())
