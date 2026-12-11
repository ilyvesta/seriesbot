"""Repair reviewed Avatar release cohorts without merging ambiguous identities."""
import asyncio,json,os,re,sys,time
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
from normalize import normalize

SOURCE="c812582d69d9";ANIM="1b91b9cf07e7";LIVE="ac6851be6b8f"
TITLE="Avatar The Last Airbender";JID="targeted179:avatar-release-cohorts:03"
A=-1004363838987;C=-1002351756007
HDTV={295053:(2,21),295055:(2,22),295057:(2,23),295059:(2,24),295061:(2,25),295063:(2,26),295065:(2,27),295067:(2,28),295069:(2,29),295071:(2,30),295073:(2,31),295080:(2,35),295082:(2,36),295084:(2,37),295086:(2,38),295092:(3,41),295094:(3,42),295096:(3,43),295098:(3,44),295100:(3,45),295104:(3,47),295106:(3,48),295114:(3,52),295116:(3,53),295122:(3,56)}
def key(f):return int(f["channel"]),int(f["message_id"])
def scope(f):
    ch,mid=key(f)
    if ch==C and 62730<=mid<=62737:return "dated_live"
    if ch==A and mid in HDTV:return "absolute_numbered"
    if ch==A and (553447<=mid<=553484 or 553505<=mid<=553519):return "chapter_release"
    return None
def patch(f,rule):
    d={"sid":LIVE if rule=="dated_live" else ANIM,"show":TITLE,"year":2024 if rule=="dated_live" else 2005}
    if rule=="absolute_numbered":
        s,e=HDTV[key(f)[1]]
        d.update(episodes=[e-20*(s-1)],absolute=False)
    kwargs=dict(d)
    if "episodes" in kwargs:kwargs["episodes"]=tuple(kwargs["episodes"])
    d["dupe_key"]=duplicate_key(replace(SeriesFile.from_doc(f),**kwargs))
    return d
def chapter_proof(f,eps):
    s=f["season"];es=f.get("episodes") or []
    if not es or any(e not in eps for e in es):return False
    m=re.match(r"^Avatar_The_Last_Airbender_S(\d{2})E(\d{2})(?:_E(\d{2}))?_Chapter_([A-Za-z]+)_(.+)\.mkv$",f["name"],re.I)
    if not m or int(m[1])!=s or [int(m[2])]+([int(m[3])] if m[3] else [])!=es:return False
    # Full names independently anchor the cohort. Truncated names remain
    # held rather than relying on their sequence alone.
    label=normalize(m[5]);expected=eps[es[0]][0]
    # Provider may include the chapter prefix in the official title.
    expected=re.sub(r"^chapter \w+ ","",expected)
    return bool(expected and (label==expected or label.startswith(expected+" ")))
async def plan(dbs):
    tm=TMDB(os.environ["TMDB_READ_TOKEN"],100)
    seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
    art=json.loads(Path("metadata/backdrops.json").read_text())
    for sid,yr,tid in ((ANIM,2005,246),(LIVE,2024,82452)):
        assert metadata_safe(seed,art,SOURCE,sid,tid) and seed[sid]["tmdb"]==tid
        await asyncio.to_thread(provider_details,tm,tid,yr,TITLE)
    old={s:await asyncio.to_thread(tm.season,246,s) for s in (1,2,3)}
    new={s:await asyncio.to_thread(tm.season,82452,s) for s in (1,2,3)}
    ids={SOURCE,ANIM,LIVE}
    sr=await rows_for(dbs,"series_shows",{"_id":{"$in":list(ids)}})
    assert len(sr)==3
    shows={d["_id"]:[i,d] for i,d in sr}
    assert set(shows)==ids
    for sid,y in ((SOURCE,None),(ANIM,2005),(LIVE,2024)):
        assert (shows[sid][1]["title"],shows[sid][1].get("year"))==(TITLE,y)
        assert not shows[sid][1].get("manual_title")
    cfg=[await db.settings.find_one({"_id":"main"}) or {} for db in dbs]
    assert not any(sid in (c.get("manual_title_overrides") or {}) for sid in ids for c in cfg)
    promos={x for c in cfg for x in (c.get("series_promos") or [])}
    src=await rows_for(dbs,"series_files",{"sid":SOURCE})
    moves=[];counts=Counter();seen=set()
    for i,f in src:
        rule=scope(f)
        if not rule:continue
        k=key(f)
        if k in seen:raise RuntimeError("Duplicate physical upload")
        seen.add(k)
        if f.get("year") is not None or f.get("kind")!="episode" or any(f.get(x) for x in ("adopted","manual_title","special","part","absolute")) or str(f.get("ext")).lower() not in ("mkv","mp4") or not valid_caption(f,promos):
            counts[rule+"_protected"]+=1;continue
        s=f["season"];es=f.get("episodes") or []
        ok=False
        if rule=="dated_live":
            e=k[1]-62729
            ok=slots(f)==(1,e) and e in new[1] and f["name"]==f"Avatar.The.Last.Airbender.S01E{e:02d}.2024.1080p.WEB-DL.x264.6CH-.mkv"
        elif rule=="absolute_numbered":
            s,e=HDTV[k[1]];local=e-20*(s-1)
            m=re.fullmatch(r"Avatar_The_Last_Airbender_S(\d{2})_E(\d{2})_(.+)_720p_HDTV\.mp4",f["name"])
            label=old[s].get(local,("",None))[0]
            label=re.sub(r"^chapter \w+ ","",label)
            ok=slots(f)==(s,e) and bool(m and int(m[1])==s and int(m[2])==e and label and normalize(m[3])==label)
        elif rule=="chapter_release":
            ok=s in old and chapter_proof(f,old[s])
            if ok and len(es)==1 and es[0] in new[s] and title_in_tail(f,new[s][es[0]][0]):ok=False
        if not ok:counts[rule+"_evidence_hold"]+=1;continue
        moves.append({"cluster":i,"before":f,"after":patch(f,rule),"rule":rule})
        counts[rule]+=1
    print("AVATAR_RELEASE_PLAN",json.dumps(dict(counts)),flush=True)
    # Report ambiguous cohorts for the next evidence pass. Do not move them
    # solely because BluRay, Netflix, or an uploader label appears.
    groups=defaultdict(list)
    for _,f in src:
        if key(f) in seen:continue
        if f.get("kind")!="episode":continue
        name=f.get("name") or ""
        if re.search(r"BluRay|480pBD|BDRip",name,re.I):
            pattern=re.sub(r"(?i)S0?\d{1,2}[._ ]?E?\d{1,3}(?:E\d{1,3})*","SxxExx",name)
            groups[(int(f["channel"]),pattern)].append(f)
    for (ch,pattern),fs in sorted(groups.items(),key=lambda kv:-len(kv[1])):
        print("AVATAR_DISC_COHORT",json.dumps({"channel":ch,"pattern":pattern,"records":len(fs),"slots_beyond_live_action":sum(bool(f.get("episodes")) and any(e not in new.get(f.get("season"),{}) for e in f["episodes"]) for f in fs)},ensure_ascii=False),flush=True)
    return {"_id":JID,"status":"pending","created":time.time(),"shows":shows,"moves":moves}
async def main():
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    try:
        fdb=FederatedDB(*dbs);meta=dbs[1].series_maintenance
        j=await meta.find_one({"_id":JID})
        if not j:
            j=await plan(dbs)
            async with fdb.catalogue_write("avatar.release_cohort_journal"):
                await meta.insert_one(j)
                assert await meta.find_one({"_id":JID})==j
        assert len(j["moves"])<=86
        for m in j["moves"]:
            d=m["before"]
            assert d["sid"]==SOURCE and scope(d)==m["rule"] and m["after"]==patch(d,m["rule"])
        if j["status"]=="pending":
            for i in range(0,len(j["moves"]),20):
                await apply_batch(fdb,dbs,j,j["moves"][i:i+20])
                await asyncio.sleep(3)
            await meta.update_one({"_id":JID},{"$set":{"status":"complete","completed":time.time()}})
        for sid in j["shows"]:
            n=sum([await db.series_files.count_documents({"sid":sid}) for db in dbs])
            rows=await rows_for(dbs,"series_shows",{"_id":sid})
            assert len(rows)==1 and rows[0][1]["count"]==n
            print("AVATAR_RELEASE_COUNT",sid,n,flush=True)
        print("AVATAR_RELEASE_COMPLETE",json.dumps({"moved":len(j["moves"]),"by_rule":dict(Counter(m["rule"] for m in j["moves"])),"media_deleted":0}),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=="__main__":asyncio.run(main())
