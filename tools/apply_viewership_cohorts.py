"""Measured viewing priority: three reviewed full identity cohorts and one split.

All provider calls and snapshot preparation happen outside write reservations.
The split preserves both show identities and every user reference.
"""
import asyncio,hashlib,json,os,re,sys,time
from pathlib import Path
from collections import Counter
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from series_catalog import SeriesFile,duplicate_key
from tools.preview_year_consolidation import connect
from tools.apply_release_pairs import snapshot,manifest,metadata_safe
from tools.apply_protected_years import VIEWERSHIP_PAIRS,graph_candidate,apply_group,protected
from tools.apply_popular_cohorts import ordinary,slots,title_in_tail,provider_details,valid_caption
from tools.identity_audit import TMDB
from tools.apply_final_targeted import apply_batch
from tools.apply_year_consolidation import rows_for
from normalize import normalize

C=-1002351756007
TITLES={"02083f4579e0":"The Body","ff28fd5efcc4":"The Empress","c3ed0ebc2fef":"Beauty in Black"}
SPLIT_SOURCE="c415c0566354";SPLIT_TARGET="3c14fdc43594"
JID="targeted179:viewership-gentlemen:01"
def plan():
    dbs=connect();tm=TMDB(os.environ["TMDB_READ_TOKEN"],120)
    try:
        seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
        art=json.loads(Path("metadata/backdrops.json").read_text())
        cfg=[db.settings.find_one({"_id":"main"},{"series_promos":1,"manual_title_overrides":1}) or {} for db in dbs]
        promos={x for c in cfg for x in (c.get("series_promos") or [])}
        manual={x for c in cfg for x in (c.get("manual_title_overrides") or {})}
        plans=[]
        for (a,b),(n,sy,ty,yr,tid,bound) in VIEWERSHIP_PAIRS.items():
            def hold(reason):print("VIEW_REPAIR_HOLD",a,b,reason,flush=True)
            live=snapshot(dbs,a,b)
            if not live:hold("snapshot_changed");continue
            by,files=live;title=TITLES[a]
            if (by[a]["title"],by[b]["title"],by[a].get("year"),by[b].get("year"),by[a]["count"])!=(title,title,sy,ty,n) or by[b]["count"]>bound or manual&{a,b}:
                hold("identity_changed");continue
            if not metadata_safe(seed,art,a,b,tid):hold("metadata_owner_conflict");continue
            p=provider_details(tm,tid,yr,title)
            src=[f for _,f in files if f["sid"]==a];dst=[f for _,f in files if f["sid"]==b]
            anchors=set();target_anchors=set();ok=True
            for f in src:
                if not ordinary(f) or not valid_caption(f,promos) or f.get("year")!=sy:
                    ok=False;break
                s,e=slots(f);name=f["name"]
                eps=tm.season(tid,s)
                if e not in eps:ok=False;break
                if tid==291507:
                    if s!=1 or not 1<=e<=8 or int(f["channel"])!=C or f["message_id"] not in (62469+e,63359+e) or not title_in_tail(f,eps[e][0]):ok=False;break
                elif tid==131488:
                    if not re.match(r"^The[._ ]Empress[._ ]S\d+E\d+",name,re.I) or s not in (1,2,3) or not 1<=e<=6:ok=False;break
                    # All three season sets reviewed: named Netflix releases,
                    # German/dubbed ION10 and German-English dual audio.
                    if not (title_in_tail(f,eps[e][0]) or re.search(r"GERMAN|DUBBED|DUAL.AUDIO.GER.ENG",name,re.I)):
                        ok=False;break
                elif tid==246246:
                    if s!=2 or not 1<=e<=8 or int(f["channel"])!=C or f["message_id"]!=20886+e or name!=f"Beauty in Black (2025) - S02E{e:02d} 720p.mkv" or eps[e][1]!="2025":ok=False;break
                anchors.add((s,e))
            if not ok:hold("source_evidence_changed");continue
            expected={(1,e) for e in range(1,9)} if tid==291507 else {(s,e) for s in (1,2,3) for e in range(1,7)} if tid==131488 else {(2,e) for e in range(1,9)}
            if anchors!=expected:hold("source_slots_changed");continue
            for f in dst:
                if not ordinary(f):continue
                s,e=slots(f)
                if s not in p["seasons"]:continue
                eps=tm.season(tid,s)
                if e not in eps:continue
                if tid==131488:
                    # Destination season-three cohort explicitly uses the
                    # verified premiere year; source named anchors corroborate
                    # season three independently.
                    if re.fullmatch(r"The\.Empress\.2022\.S03E\d{2}\.720p\.HEVC\.x265-MeGusta\.mkv",f["name"],re.I) and s==3 and any(slots(g)==(s,e) and title_in_tail(g,eps[e][0]) for g in src):target_anchors.add((s,e))
                elif title_in_tail(f,eps[e][0]):target_anchors.add((s,e))
            if len(target_anchors)<(6 if tid==131488 else 8):hold("target_anchors_insufficient");continue
            if tid==131488 and any(sum(slots(f)==(s,e) and title_in_tail(f,tm.season(tid,s)[e][0]) for f in src)==0 for s in (1,3) for e in range(1,7)):hold("named_season_anchors_missing");continue
            m=manifest(a,b,tid,files,"graph_verified_v1")
            m.update(source_title=title,target_title=title,source_year=sy,target_year=ty,target_files=by[b]["count"],premiere_year=yr,method="reviewed_popular_cohort",source_covered=n,source_anchor_slots=len(anchors),target_anchor_slots=len(target_anchors))
            if not graph_candidate(m):raise RuntimeError("Manifest scope mismatch")
            plans.append(m)
            print("VIEW_REPAIR_READY",title,n,flush=True)
        # No alias, reference rekey or identity retirement for this mixed show.
        split=None
        a,b=SPLIT_SOURCE,SPLIT_TARGET
        if not dbs[1].series_maintenance.find_one({"_id":JID}):
            live=snapshot(dbs,a,b)
            if live:
                by,files=live
                p=provider_details(tm,236235,2024,"The Gentlemen")
                ep=tm.season(236235,2)
                src=[(i,f) for i,f in files if f["sid"]==a];dst=[f for _,f in files if f["sid"]==b]
                selected=[(i,f) for i,f in src if int(f["channel"])==C and f["message_id"]==52560]
                others=[f for _,f in src if f["message_id"]!=52560]
                if (by[a]["title"],by[a].get("year"),by[b]["title"],by[b].get("year"),len(src))==("The Gentlemen",None,"The Gentlemen",2024,10) and not manual&{a,b} and metadata_safe(seed,art,a,b,236235) and len(selected)==1 and len(others)==9 and all(re.fullmatch(r"Gentlemen_S01E\d{2}_Gentlemen_Ep_\d+_1080p_AT_WEB_DL_AAC2_0_H_264_Archie\.mkv",f["name"]) for f in others) and 4 in ep:
                    i,f=selected[0]
                    if ordinary(f) and valid_caption(f,promos) and slots(f)==(2,4) and title_in_tail(f,ep[4][0]) and f["name"]=="The.Gentlemen.S02E04.The.Bigger.Picture.720p.HEVC.x265-M.mkv" and any(int(g["channel"])==C and g["message_id"]==52559 and slots(g)==(2,1) for g in dst):
                        after={"sid":b,"show":by[b]["title"],"year":2024}
                        after["dupe_key"]=duplicate_key(replace(SeriesFile.from_doc(f),**after))
                        shows={k:[i,d] for i,db in enumerate(dbs) for d in db.series_shows.find({"_id":{"$in":[a,b]}}) for k in [d["_id"]]}
                        split={"_id":JID,"status":"pending","created":time.time(),"shows":shows,"moves":[{"cluster":i,"before":f,"after":after}],"provider":236235}
        return plans,split
    finally:
        for db in dbs:db.client.close()

async def main():
    plans,split=await asyncio.to_thread(plan)
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    counts=Counter();moved=0
    try:
        fdb=FederatedDB(*dbs);meta=dbs[1].series_maintenance
        for r in plans:
            fp=hashlib.sha256(json.dumps(r,sort_keys=True,separators=(",",":")).encode()).hexdigest()
            status,n=await apply_group(fdb,dbs,r,fp,False)
            counts[status]+=1
            if status=="applied":
                if any([await db.series_files.count_documents({"sid":r["source_sid"]}) for db in dbs]):raise RuntimeError("Source files remain")
                moved+=n
            print("VIEW_REPAIR_RESULT",r["source_title"],status,n,flush=True)
            await asyncio.sleep(3)
        j=await meta.find_one({"_id":JID})
        if not j and split:
            async with fdb.catalogue_write("viewership.gentlemen_journal"):
                if await protected(dbs,{SPLIT_SOURCE,SPLIT_TARGET}):raise RuntimeError("Settings or alias protection")
                await meta.insert_one(split)
                j=await meta.find_one({"_id":JID})
                if j!=split:raise RuntimeError("Split journal mismatch")
        if j and j["status"]=="pending":
            m=j["moves"][0];d=m["before"]
            assert len(j["moves"])==1 and j["provider"]==236235
            assert d["sid"]==SPLIT_SOURCE and int(d["channel"])==C and d["message_id"]==52560 and slots(d)==(2,4)
            expected={"sid":SPLIT_TARGET,"show":"The Gentlemen","year":2024}
            expected["dupe_key"]=duplicate_key(replace(SeriesFile.from_doc(d),**expected))
            assert m["after"]==expected
            await apply_batch(fdb,dbs,j,j["moves"])
            await meta.update_one({"_id":JID},{"$set":{"status":"complete","completed":time.time()}})
            moved+=1;counts["partial_applied"]+=1
            print("VIEW_SPLIT_APPLIED",SPLIT_SOURCE,SPLIT_TARGET,1,flush=True)
        elif not j:print("VIEW_SPLIT_HOLD",flush=True)
        print("VIEW_REPAIR_COMPLETE",json.dumps({"statuses":dict(counts),"migrated":moved,"media_deleted":0}),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=="__main__":asyncio.run(main())
