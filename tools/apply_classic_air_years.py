"""Consolidate the original Twilight Zone's verified air-year release cohorts."""
import asyncio,hashlib,json,os,re,sys
from pathlib import Path
from collections import Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from tools.preview_year_consolidation import connect
from tools.apply_release_pairs import snapshot,manifest,metadata_safe
from tools.apply_protected_years import FINAL_CLASSIC_PAIRS,graph_candidate,apply_group
from tools.apply_popular_cohorts import ordinary,slots,provider_details,valid_caption
from tools.identity_audit import TMDB
TARGET="57d3672c99bc";TITLE="The Twilight Zone";TID=6357
PAT=re.compile(r"The\.Twilight\.Zone\.(19\d{2})\.S(\d{2})E(\d{2})\.720p\.BluRay\.x265\.HEVC\.2CH-MRN\.mkv",re.I)
EXPECTED={
"fa3b5c593533":{(1,e) for e in range(13,37) if e!=29}|{(2,e) for e in range(1,12)},
"ba42d1081087":{(2,e) for e in range(12,30)}|{(3,e) for e in range(1,16)},
"954c1532b152":{(3,e) for e in range(16,38)},
"fe6f473551dc":{(4,e) for e in range(1,19)}|{(5,e) for e in range(1,14)},
"9e15b243050b":{(5,e) for e in range(14,37)},
}
ORIGINAL={(1,e) for e in range(1,13)}|{(1,29)}
def filename_slot(f):
    m=PAT.fullmatch(f.get("name") or "")
    if not m:return None
    return int(m[1]),(int(m[2]),int(m[3]))
def prepare_one(a,b,tm,seed,art):
    dbs=connect()
    try:
        n,sy,ty,yr,tid,bound=FINAL_CLASSIC_PAIRS[a,b]
        cfg=[db.settings.find_one({"_id":"main"},{"series_promos":1,"manual_title_overrides":1}) or {} for db in dbs]
        promos={x for c in cfg for x in (c.get("series_promos") or [])}
        if any(k in (c.get("manual_title_overrides") or {}) for c in cfg for k in (a,b)):return "manual_hold",None
        snap=snapshot(dbs,a,b)
        if not snap:return "snapshot_hold",None
        by,files=snap
        if (by[a]["title"],by[b]["title"],by[a].get("year"),by[b].get("year"),by[a]["count"])!=(TITLE,TITLE,sy,ty,n):return "identity_hold",None
        if not metadata_safe(seed,art,a,b,tid):return "metadata_hold",None
        provider_details(tm,tid,yr,TITLE)
        src=[f for _,f in files if f["sid"]==a];dst=[f for _,f in files if f["sid"]==b]
        expected={s:tm.season(tid,s) for s in range(1,6)}
        seen=set();target=set()
        for f in src:
            slot=slots(f)
            if not slot or filename_slot(f)!=(sy,slot) or f.get("year")!=sy or not ordinary(f) or not valid_caption(f,promos):return "source_evidence_hold",None
            s,e=slot
            if e not in expected[s] or expected[s][e][1]!=str(sy):return "source_air_year_hold",None
            seen.add(slot)
        if seen!=EXPECTED[a] or len(src)!=len(seen):return "source_slots_hold",None
        allowed=ORIGINAL|set().union(*EXPECTED.values())
        for f in dst:
            slot=slots(f);p=filename_slot(f)
            if not slot or not p or p[1]!=slot or slot not in allowed or not ordinary(f) or f.get("year")!=1959:return "target_evidence_hold",None
            s,e=slot
            # Some files previously migrated in this same workflow retain
            # the original filename year. Validate that against the episode.
            if e not in expected[s]:return "target_air_year_hold",None
            if expected[s][e][1]!=str(p[0]):
                # The one reviewed preexisting S01E29 filename uses the
                # premiere year, not its 1960 broadcast year.
                if not (slot==(1,29) and p[0]==1959 and expected[s][e]==("nightmare as a child","1960")):return "target_air_year_hold",None
            target.add(slot)
        if not ORIGINAL<=target or seen&target:return "target_slots_hold",None
        m=manifest(a,b,tid,files,"graph_verified_v1")
        m.update(source_title=TITLE,target_title=TITLE,source_year=sy,target_year=ty,target_files=by[b]["count"],premiere_year=yr,method="reviewed_popular_cohort",source_covered=n,source_anchor_slots=len(seen),target_anchor_slots=len(target))
        assert graph_candidate(m)
        return "ready",m
    finally:
        for db in dbs:db.client.close()
async def main():
    seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
    art=json.loads(Path("metadata/backdrops.json").read_text())
    tm=TMDB(os.environ["TMDB_READ_TOKEN"],100)
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    try:
        fdb=FederatedDB(*dbs);counts=Counter();moved=0
        for a,b in FINAL_CLASSIC_PAIRS:
            status,r=await asyncio.to_thread(prepare_one,a,b,tm,seed,art)
            if not r:
                counts[status]+=1;print("CLASSIC_HOLD",a,status,flush=True);continue
            fp=hashlib.sha256(json.dumps(r,sort_keys=True,separators=(",",":")).encode()).hexdigest()
            status,n=await apply_group(fdb,dbs,r,fp,False)
            counts[status]+=1
            if status=="applied":moved+=n
            print("CLASSIC_RESULT",a,b,status,n,flush=True)
            await asyncio.sleep(3)
        print("CLASSIC_COMPLETE",json.dumps({"statuses":dict(counts),"migrated":moved,"media_deleted":0}),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=="__main__":asyncio.run(main())
