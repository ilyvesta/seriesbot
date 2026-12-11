"""Apply named Avatar episode matches from the prior independent audit.

Only exact audit records revalidated against both provider productions qualify.
No identity retirement or alias/reference migration. Journal preimages before
writing, and use the existing recoverable short-batch writer.
"""
import asyncio,json,os,sys,time
from pathlib import Path
from collections import Counter,defaultdict
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from series_catalog import SeriesFile,duplicate_key
from tools.apply_final_targeted import apply_batch
from tools.apply_year_consolidation import rows_for
from tools.apply_popular_cohorts import ordinary,slots,title_in_tail,provider_details,valid_caption
from tools.apply_release_pairs import metadata_safe
from tools.identity_audit import TMDB

SOURCE="c812582d69d9"
TARGETS={"live_action_named":("ac6851be6b8f",2024,82452),"animation_named":("1b91b9cf07e7",2005,246)}
JID="targeted179:avatar-named-audit:02"
TITLE="Avatar The Last Airbender"
def key(f):return int(f["channel"]),int(f["message_id"])
def after(f,status):
    sid,year,tid=TARGETS[status]
    p={"sid":sid,"show":TITLE,"year":year}
    p["dupe_key"]=duplicate_key(replace(SeriesFile.from_doc(f),**p))
    return p
def audit_rows():
    rows=json.loads(Path("audit-input/records.json").read_text())
    eligible=[r for r in rows if r["source"]==SOURCE and r["status"] in TARGETS]
    assert Counter(r["status"] for r in eligible)=={"live_action_named":18,"animation_named":45}
    assert len({key(r) for r in eligible})==63
    return eligible

async def plan(dbs,records):
    tm=TMDB(os.environ["TMDB_READ_TOKEN"],100)
    seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
    art=json.loads(Path("metadata/backdrops.json").read_text())
    for sid,year,tid in TARGETS.values():
        assert seed[sid]["tmdb"]==tid and metadata_safe(seed,art,SOURCE,sid,tid)
        await asyncio.to_thread(provider_details,tm,tid,year,TITLE)
    ids={SOURCE}|{x[0] for x in TARGETS.values()}
    sr=await rows_for(dbs,"series_shows",{"_id":{"$in":list(ids)}})
    assert len(sr)==3
    shows={d["_id"]:[i,d] for i,d in sr}
    assert set(shows)==ids
    for sid in ids:
        expected=None if sid==SOURCE else next(y for a,y,t in TARGETS.values() if a==sid)
        assert (shows[sid][1]["title"],shows[sid][1].get("year"))==(TITLE,expected)
        assert not shows[sid][1].get("manual_title")
    cfg=[await db.settings.find_one({"_id":"main"}) or {} for db in dbs]
    promos={x for c in cfg for x in (c.get("series_promos") or [])}
    assert not any(sid in (c.get("manual_title_overrides") or {}) for sid in ids for c in cfg)
    providers={tid:{s:await asyncio.to_thread(tm.season,tid,s) for s in (1,2,3)} for _,_,tid in TARGETS.values()}
    live=await rows_for(dbs,"series_files",{"sid":{"$in":list(ids)},"message_id":{"$in":[r["message_id"] for r in records]}})
    by=defaultdict(list)
    for i,f in live:by[key(f)].append((i,f))
    moves=[];counts=Counter()
    for r in records:
        k=key(r);status=r["status"];sid,year,tid=TARGETS[status]
        entries=by[k]
        if len(entries)!=1:counts["missing_or_duplicate"]+=1;continue
        i,f=entries[0];slot=slots(f)
        if f["name"]!=r["name"] or not slot or list(slot)!=r["slot"]:
            counts["changed"]+=1;continue
        if f["sid"]==sid and f.get("year")==year:counts["already_assigned"]+=1;continue
        if f["sid"]!=SOURCE or f.get("year") is not None or not ordinary(f) or not valid_caption(f,promos):
            counts["protected_or_changed"]+=1;continue
        s,e=slot
        expected=providers[tid][s].get(e)
        other=providers[246 if tid==82452 else 82452][s].get(e)
        if not expected or not title_in_tail(f,expected[0]) or (other and title_in_tail(f,other[0])):
            counts["provider_conflict"]+=1;continue
        moves.append({"cluster":i,"before":f,"after":after(f,status),"status":status})
        counts[status]+=1
    print("AVATAR_NAMED_PLAN",json.dumps(dict(counts)),flush=True)
    return {"_id":JID,"status":"pending","created":time.time(),"shows":shows,"moves":moves}

async def main():
    records=audit_rows();reviewed={key(r):r for r in records}
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    try:
        fdb=FederatedDB(*dbs);meta=dbs[1].series_maintenance
        j=await meta.find_one({"_id":JID})
        if not j:
            j=await plan(dbs,records)
            async with fdb.catalogue_write("avatar.named_audit_journal"):
                await meta.insert_one(j)
                assert await meta.find_one({"_id":JID})==j
        assert len(j["moves"])<=63
        for m in j["moves"]:
            d=m["before"];r=reviewed[key(d)]
            assert d["sid"]==SOURCE and d["name"]==r["name"] and list(slots(d))==r["slot"] and m["status"]==r["status"]
            assert m["after"]==after(d,r["status"])
        if j["status"]=="pending":
            for i in range(0,len(j["moves"]),20):
                await apply_batch(fdb,dbs,j,j["moves"][i:i+20])
                await asyncio.sleep(3)
            await meta.update_one({"_id":JID},{"$set":{"status":"complete","completed":time.time()}})
        for sid in j["shows"]:
            n=sum([await db.series_files.count_documents({"sid":sid}) for db in dbs])
            rows=await rows_for(dbs,"series_shows",{"_id":sid})
            assert len(rows)==1 and rows[0][1]["count"]==n
            print("AVATAR_NAMED_COUNT",sid,n,flush=True)
        print("AVATAR_NAMED_COMPLETE",json.dumps({"moved":len(j["moves"]),"by_production":dict(Counter(m["status"] for m in j["moves"])),"media_deleted":0}),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=="__main__":asyncio.run(main())
