"""Consolidate five explicitly reviewed Loki identity variants, never Project Loki."""
import asyncio,os,sys,json,re,hashlib
from pathlib import Path
from collections import Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from tools.preview_year_consolidation import connect
from tools.apply_release_pairs import snapshot,manifest,metadata_safe
from tools.apply_protected_years import apply_group,LOKI_BASES,LOKI_PREFIXES
from tools.identity_audit import TMDB
from normalize import normalize
TID=84958
EXPECTED={"a5b23f338648":139,"d00bb533731e":7,"aab26bd0b450":1,"1220cdabd945":1,"5060d7f54530":1}
MAIN="a5b23f338648";DATED="d00bb533731e"
PREFIX_LABELS={"aab26bd0b450":"mzoneloki","1220cdabd945":"mzoneloki","5060d7f54530":"ngefilm21loki"}
UNNUMBERED={170685,173213,173214,173215,173216,173217}
CHANNEL=-1004363838987

def compact(t):return re.sub(r'[^a-z0-9]','',normalize(t))
def exact_release(f):
    return (f.get("season"),tuple(f.get("episodes") or []),int(f.get("size") or 0))
def load():
    dbs=connect()
    tm=TMDB(os.environ["TMDB_READ_TOKEN"],60)
    try:
        p=tm.get("tv/"+str(TID),{"language":"en-US"})
        if p.get("id")!=TID or normalize(p.get("name"))!="loki" or str(p.get("first_air_date") or "")[:4]!="2021":raise RuntimeError("Loki provider identity changed")
        seasons={s:tm.season(TID,s) for s in (1,2)}
        if set(seasons[1])!=set(range(1,7)) or set(seasons[2])!=set(range(1,7)):raise RuntimeError("Provider episode set changed")
        assert compact(seasons[1][1][0])=="gloriouspurpose" and compact(seasons[1][3][0])=="lamentis"
        seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
        art=json.loads(Path("metadata/backdrops.json").read_text())
        owners=[k for k,v in seed.items() if v["tmdb"]==TID]
        if len(owners)>1 or (owners and owners[0] not in LOKI_BASES):raise RuntimeError("Unreviewed metadata owner")
        target=owners[0] if owners else DATED
        shows={}
        for i,db in enumerate(dbs):
            for d in db.series_shows.find({"_id":{"$in":list(EXPECTED)}}):
                if d["_id"] in shows:raise RuntimeError("Duplicate physical identity")
                shows[d["_id"]]=d
        files=[f for db in dbs for f in db.series_files.find({"sid":{"$in":list(EXPECTED)}})]
        if set(shows)!=set(EXPECTED) or Counter(f["sid"] for f in files)!=EXPECTED or any(d.get("count")!=EXPECTED[k] or d.get("manual_title") for k,d in shows.items()):raise RuntimeError("Reviewed catalogue set changed")
        for a,d in shows.items():
            if d.get("year")!=LOKI_BASES.get(a) or compact(d["title"])!=(PREFIX_LABELS[a] if a in PREFIX_LABELS else "loki"):raise RuntimeError("Reviewed title changed")
            if a!=target and not metadata_safe(seed,art,a,target,TID):raise RuntimeError("Source artwork requires reconciliation")
        base={exact_release(f) for f in files if f["sid"] in LOKI_BASES}
        anchored=set()
        for f in files:
            a=f["sid"];name=f.get("name") or "";key=compact(name);se=f.get("season");eps=f.get("episodes") or []
            if f.get("kind")!="episode" or any(f.get(k) for k in ("adopted","manual_title","special","part")) or len(eps)!=1:raise RuntimeError("Unreviewed file kind")
            if not any(key.startswith(x) for x in ("loki","mzoneloki","ngefilm21loki")):raise RuntimeError("Unrelated filename")
            if se==0:
                if int(f["channel"])!=CHANNEL or f["message_id"] not in UNNUMBERED or eps[0] not in seasons[1]:raise RuntimeError("Unnumbered episode changed")
            elif se not in seasons or eps[0] not in seasons[se]:raise RuntimeError("Unexpected episode slot")
            if a in LOKI_PREFIXES:
                if not key.startswith(PREFIX_LABELS[a]):raise RuntimeError("Prefix proof changed")
                if a!="5060d7f54530" and exact_release(f) not in base:raise RuntimeError("Exact release size evidence changed")
                if a=="5060d7f54530" and (int(f["channel"]),f["message_id"],se,eps)!=(CHANNEL,173218,1,[6]):raise RuntimeError("Upload sequence changed")
            if a==MAIN and se in seasons and compact(seasons[se][eps[0]][0]) in key:anchored.add((se,eps[0]))
            cap=f.get("caption") or ""
            if cap and "loki" not in normalize(cap):raise RuntimeError("Caption conflict")
        if len(anchored)<4:raise RuntimeError("Insufficient independent named episode anchors")
        # Verify the unnumbered 1–5 run and uploader-prefixed episode 6 are
        # immediately after the explicit six dated episodes in the same channel.
        lookup={(int(f["channel"]),f["message_id"]):f for f in files}
        for ep in range(1,7):
            x=lookup.get((CHANNEL,173206+ep));y=lookup.get((CHANNEL,173212+ep))
            if not x or not y or x["sid"]!=DATED or x["episodes"]!=[ep] or y["episodes"]!=[ep]:raise RuntimeError("Loki sequence changed")
        print("LOKI_PLAN",target,len(files),len(anchored),flush=True)
        return target
    finally:
        for db in dbs:db.client.close()

def pair(a,b):
    dbs=connect()
    try:
        s=snapshot(dbs,a,b)
        if not s:raise RuntimeError("Loki pair changed")
        by,files=s
        if by[a]["count"]!=EXPECTED[a]:raise RuntimeError("Loki source count changed")
        return manifest(a,b,TID,files,"verified_loki_production")
    finally:
        for db in dbs:db.client.close()

async def main():
    target=await asyncio.to_thread(load)
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    try:
        fdb=FederatedDB(*dbs);results={}
        # Small prefix groups first; reserve catalogue only for exact journaled writes.
        for a in [*sorted(LOKI_PREFIXES),next(x for x in LOKI_BASES if x!=target)]:
            r=await asyncio.to_thread(pair,a,target)
            fp=hashlib.sha256(json.dumps(r,sort_keys=True,separators=(",",":")).encode()).hexdigest()
            status,n=await apply_group(fdb,dbs,r,fp,False)
            results[a]=status
            print("LOKI_RESULT",a,target,status,n,flush=True)
            await asyncio.sleep(3)
        print("LOKI_COMPLETE",json.dumps(results),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=="__main__":asyncio.run(main())
