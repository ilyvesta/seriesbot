"""Consolidate narrowly audited release pairs and explicitly labelled Office variants.
All provider reads and file fingerprinting precede the write reservation.
"""
import asyncio,os,sys,json,hashlib,re
from pathlib import Path
from collections import Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from tools.preview_year_consolidation import connect,digest
from tools.apply_protected_years import apply_group
from tools.additional_identity_evidence import signature
from tools.trinity_office_audit import production,compatible
from tools.identity_audit import TMDB
from tools.apply_explicit_titles import explicit_office,named_suffix,title_key
from series_parse import parse_series
from normalize import normalize

PAIRS=[
    ('d0131aa573fc','68154c439e64','Heel on Wheels','Hell on Wheels',2011,50,50),
    ('efb23dac6117','ec78e11da3aa','You re the Worst',"You're the Worst",2014,10,9),
]
OFFICE_OLD='847e9dc09f9f'
OFFICE_US='52b9baa5fc35'
OFFICE_SLOTS={
    (4,(15,)):('night out',11),
    (4,(16,)):('did i stutter',12),
    (4,(17,)):('job fair',13),
    (4,(18,19)):('goodbye toby',14),
    (5,(27,)):('cafe disco',25),
    (5,(28,)):('company picnic',26),
    (6,(25,)):('the chump',23),
    (6,(26,)):('whistleblower',24),
    (7,(25,26)):('search committee',24),
    (9,(24,25)):('finale',23),
}

def snapshot(dbs,a,b):
    docs=[(i,d) for i,db in enumerate(dbs) for d in db.series_shows.find({'_id':{'$in':[a,b]}})]
    if len(docs)!=2 or {d['_id'] for _,d in docs}!={a,b}:return None
    by={d['_id']:d for _,d in docs}
    if any(d.get('manual_title') for d in by.values()):return None
    files=[(i,d) for i,db in enumerate(dbs) for d in db.series_files.find({'sid':{'$in':[a,b]}})]
    if len(files)!=len({f['_id'] for _,f in files}) or any(sum(f['sid']==k for _,f in files)!=by[k]['count'] for k in (a,b)):return None
    return by,files

def manifest(a,b,tid,files,status):
    return {'source_sid':a,'target_sid':b,'tmdb_id':tid,'status':status,'source_files':sum(f['sid']==a for _,f in files),'snapshot':{k:[{'cluster':i,'uid':f['_id'],'sha256':digest(f)} for i,f in files if f['sid']==k] for k in (a,b)}}

def metadata_safe(seed,art,a,b,tid):
    if a in seed or a in art:return False
    if b in seed and seed[b]['tmdb']!=tid:return False
    if b in art and art[b]['tmdb']!=tid:return False
    return all(k==b for k,v in seed.items() if v['tmdb']==tid)

def protected_file(f):
    return bool(f.get('manual_title') or f.get('adopted') or f.get('special') or f.get('absolute') or f.get('part') or f.get('kind')!='episode')

def plan_release(dbs,tm,seed,art):
    out=[]
    for a,b,source,title,yr,n,min_matches in PAIRS:
        s=snapshot(dbs,a,b)
        if not s:print('RELEASE_PAIR_HOLD',a,'identity_changed',flush=True);continue
        by,files=s
        if normalize(by[a]['title'])!=normalize(source) or normalize(by[b]['title'])!=normalize(title) or any(d.get('year') is not None for d in by.values()) or by[a]['count']!=n:
            print('RELEASE_PAIR_HOLD',a,'identity_or_count_changed',flush=True);continue
        try:prod=production(tm,title,yr,'US')
        except Exception as e:print('RELEASE_PAIR_HOLD',a,'provider',type(e).__name__,flush=True);continue
        tid=prod['tmdb']
        if not metadata_safe(seed,art,a,b,tid):
            print('RELEASE_PAIR_HOLD',a,'metadata_conflict',flush=True);continue
        target={signature(f,by[b]['title']) for _,f in files if f['sid']==b}
        target.discard(None)
        matches=0;missing=[];valid=True
        for _,f in files:
            if f['sid']!=a:continue
            sig=signature(f,by[a]['title'])
            if not sig or protected_file(f) or not compatible(prod,f.get('season'),f.get('episodes') or []):
                valid=False;break
            cap=f.get('caption') or ''
            if cap and normalize(cap)!=normalize(f.get('name')):
                p=parse_series(cap)
                if p.kind=='episode' and p.show and (normalize(p.show) not in {normalize(by[a]['title']),normalize(by[b]['title'])} or p.season!=f['season'] or list(p.episodes)!=f['episodes']):
                    valid=False;break
            if sig in target:matches+=1
            else:missing.append(sig)
        if not valid or matches<min_matches:
            print('RELEASE_PAIR_HOLD',a,'fingerprints_or_file_conflict',matches,flush=True);continue
        # One unmatched episode permitted only in the independently verified
        # single-season ten-file You're the Worst release set, with identical
        # release pattern to nine other fingerprint-matched episodes.
        if missing:
            if a!='efb23dac6117' or len(missing)!=1 or missing[0][:2]!=(1,9):
                print('RELEASE_PAIR_HOLD',a,'unmatched_release',flush=True);continue
            m=missing[0]
            def pattern(x):return re.sub(r'\bs\d+e\d+\b','episode',x[2],count=1),x[4:]
            if sum(pattern(x)==pattern(m) for x in target)<9:
                print('RELEASE_PAIR_HOLD',a,'release_pattern_conflict',flush=True);continue
        out.append(manifest(a,b,tid,files,'verified_release_pair'))
        print('RELEASE_PAIR_READY',a,b,tid,n,matches,flush=True)
    return out

def plan_office(dbs,tm,seed,art):
    s=snapshot(dbs,OFFICE_OLD,OFFICE_US)
    if not s:print('OFFICE_VARIANT_HOLD','identity_changed',flush=True);return None
    by,files=s
    if by[OFFICE_OLD]['count']!=15 or by[OFFICE_OLD].get('year') is not None or by[OFFICE_US].get('year')!=2005 or not metadata_safe(seed,art,OFFICE_OLD,OFFICE_US,2316):
        print('OFFICE_VARIANT_HOLD','count_or_metadata',flush=True);return None
    us=production(tm,'The Office',2005,'US');uk=production(tm,'The Office',2001,'GB')
    assert us['tmdb']==2316 and uk['tmdb']==2996
    anchored=set();seen=set();n=0
    for _,f in files:
        if f['sid']!=OFFICE_OLD:continue
        name=f.get('name') or '';se=f.get('season');eps=f.get('episodes') or []
        slot=(se,tuple(eps));expected=OFFICE_SLOTS.get(slot)
        cap=f.get('caption') or ''
        if not expected or protected_file(f) or not explicit_office(name,se,eps) or (cap and not explicit_office(cap,se,eps)):
            print('OFFICE_VARIANT_HOLD','file_label_conflict',flush=True);return None
        seen.add(slot);n+=1
        title,tm_ep=expected
        if named_suffix(name)==title_key(title):
            match=tm.season(2316,se).get(tm_ep)
            if match and title_key(match[0])==title_key(title) and not any(title_key(v[0])==title_key(title) for v in tm.season(2996,se).values()) and all((se,e) in us['episodes'] for e in eps):
                anchored.add(slot)
    if n!=15 or seen!=set(OFFICE_SLOTS) or len(anchored)<6 or len({s for s,e in anchored})<3:
        print('OFFICE_VARIANT_HOLD','insufficient_order_anchors',len(anchored),flush=True);return None
    print('OFFICE_VARIANT_READY',n,len(anchored),flush=True)
    return manifest(OFFICE_OLD,OFFICE_US,2316,files,'explicit_office_variants')

def plan(mode):
    dbs=connect();tm=TMDB(os.environ['TMDB_READ_TOKEN'],150)
    try:
        seed=json.loads(Path('metadata/series-metadata.json').read_text())['entries']
        art=json.loads(Path('metadata/backdrops.json').read_text())
        if mode=='release':return plan_release(dbs,tm,seed,art)
        r=plan_office(dbs,tm,seed,art);return [r] if r else []
    finally:
        for db in dbs:db.client.close()

async def main(mode):
    proposals=await asyncio.to_thread(plan,mode)
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ('SERIES_MONGO_URI','SERIES_MONGO_URI_2')]
    dbs=[c[os.getenv(k) or os.getenv('SERIES_DB') or 'seriesbot'] for c,k in zip(clients,('SERIES_DB','SERIES_DB_2'))]
    try:
        fdb=FederatedDB(*dbs);counts=Counter()
        for r in proposals:
            fp=hashlib.sha256(json.dumps(r,sort_keys=True,separators=(',',':')).encode()).hexdigest()
            status,n=await apply_group(fdb,dbs,r,fp,False)
            counts[status]+=1
            print('IDENTITY_PAIR_RESULT',r['source_sid'],r['target_sid'],status,n,flush=True)
            await asyncio.sleep(5)
        print('IDENTITY_PAIR_COMPLETE',mode,json.dumps(dict(counts)),flush=True)
    finally:
        for c in clients:await c.close()

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['release','office'])
    asyncio.run(main(p.parse_args().mode))
