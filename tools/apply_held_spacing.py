"""Recheck six audited spacing variants outside lock; merge only complete safe pairs."""
import asyncio,os,sys,json,hashlib,re
from pathlib import Path
from collections import Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from tools.spelling_identity_audit import compact,provider_candidates,proof
from tools.identity_audit import TMDB,verified_candidate
from tools.preview_year_consolidation import connect,digest
from tools.apply_protected_years import SPACING_GROUPS,apply_group,journal_key
from series_catalog import _strip_custom_promos
from series_parse import parse_series
from normalize import normalize

# Prefer conventional spelling, except where the existing verified metadata
# owner is the other member. Never rekey or drop artwork in this operation.
PREFERRED={13905:'fe273c0d25d3',13943:'8f6fa7d8ddcd',61381:'46ba8865b2e6',293155:'59bd1d8ec271',86233:'4d6c3a448b4a',85385:'c1209794b4b8'}

def plan():
    dbs=connect()
    tm=TMDB(os.environ['TMDB_READ_TOKEN'],400)
    seed=json.loads(Path('metadata/series-metadata.json').read_text())['entries']
    art=json.loads(Path('metadata/backdrops.json').read_text())
    audit=Path('spelling-audit/spacing-groups.json').read_bytes()
    groups=[r for r in json.loads(audit) if r['status']=='same_production_candidate']
    assert len(groups)==6
    proposals=[]
    for r in groups:
        ids=frozenset(x['sid'] for x in r['identities']);tid=r['tmdb']
        if tid not in (61381,13943):continue
        assert SPACING_GROUPS[ids]==tid
        status=None
        docs=[(i,d) for i,db in enumerate(dbs) for d in db.series_shows.find({'_id':{'$in':list(ids)}})]
        if len(docs)!=2 or {d['_id'] for _,d in docs}!=ids:status='identity_changed'
        elif any(d.get('year') is not None or d.get('manual_title') for _,d in docs):status='protected'
        if status:print('SPACING_HOLD',tid,status,flush=True);continue
        owners=[k for k,v in seed.items() if v['tmdb']==tid]
        if any(k in seed and seed[k]['tmdb']!=tid for k in ids) or len(owners)>1 or (owners and owners[0] not in ids):
            print('SPACING_HOLD',tid,'metadata_identity_conflict',flush=True);continue
        b=owners[0] if owners else PREFERRED[tid];a=next(x for x in ids if x!=b)
        if a in seed or a in art:raise RuntimeError('Source metadata would be lost')
        if tid==61381 and b!='46ba8865b2e6':
            print('SPACING_HOLD',tid,'metadata_owner_requires_separate_review',flush=True);continue
        by={d['_id']:d for _,d in docs}
        snapshots={a:[],b:[]}
        files=[(i,f) for i,db in enumerate(dbs) for f in db.series_files.find({'sid':{'$in':list(ids)}})]
        if len(files)!=len({f['_id'] for _,f in files}) or any(sum(f['sid']==k for _,f in files)!=by[k]['count'] for k in ids):
            print('SPACING_HOLD',tid,'file_count_changed',flush=True);continue
        candidates=provider_candidates(tm,list(by.values()))
        if not candidates:
            print('SPACING_HOLD',tid,'provider_ambiguous',flush=True);continue
        if any(not (v:=verified_candidate(d,proof(dbs,d),candidates,tm)) or v[0]['id']!=tid for d in by.values()):
            print('SPACING_HOLD',tid,'provider_evidence_changed',flush=True);continue
        # Require each file to retain its exact episode reading, explicit
        # parent title, and an episode slot in the independently matched show.
        # Competing-production episode slots must have unique title evidence.
        cfg=[db.settings.find_one({'_id':'main'},{'series_promos':1}) or {} for db in dbs]
        promos=set(x for c in cfg for x in c.get('series_promos',[]))
        target_text_packs=sum(f['sid']==b and f.get('kind')=='pack' and str(f.get('ext') or '').lower()=='txt' for _,f in files)
        if tid==61381 and target_text_packs!=2:
            print('SPACING_HOLD',tid,'target_pack_set_changed',flush=True);continue
        for i,f in files:
            d=by[f['sid']]
            # Only the two existing Black-ish target text packs are exempt.
            # They are fingerprinted, not moved, and must remain unchanged.
            if tid==61381 and b=='46ba8865b2e6' and f['sid']==b and f.get('kind')=='pack' and str(f.get('ext') or '').lower()=='txt':
                if f.get('adopted') or f.get('manual_title') or not re.match(r'(?i)^black[ ._-]+ish[ ._-]+s\d{1,2}[ ._-]',f.get('name') or ''):
                    status='unverified_target_text_pack';break
                snapshots[b].append({'cluster':i,'uid':f['_id'],'sha256':digest(f)})
                continue
            if f.get('adopted') or f.get('manual_title') or f.get('special') or f.get('part') or f.get('absolute') or f.get('kind')!='episode':
                status='nonstandard_or_protected_file';break
            p=parse_series(_strip_custom_promos(f.get('name') or '',promos))
            if compact(p.show)!=compact(d['title']) or p.kind!='episode' or p.season!=f.get('season') or list(p.episodes)!=(f.get('episodes') or []) or (not p.season and tid!=13943) or not p.episodes or p.special or p.part:
                status='filename_identity_or_numbering_conflict';break
            if p.year and str(p.year)!=next(str(c.get('first_air_date') or '')[:4] for c in candidates if c['id']==tid):
                status='filename_year_conflict';break
            cp=parse_series(_strip_custom_promos(f.get('caption') or '',promos))
            if cp.kind=='episode' and cp.show and (cp.explicit or cp.uploader) and (compact(cp.show)!=compact(p.show) or cp.season!=p.season or tuple(cp.episodes)!=tuple(p.episodes)):
                status='caption_conflict';break
            target=tm.season(tid,p.season)
            if not p.season and tid==13943:
                # Special episodes need exact provider title evidence, never a slot-only match.
                from tools.apply_explicit_titles import named_suffix,title_key
                if len(p.episodes)!=1 or title_key(target.get(p.episodes[0],('',))[0])!=named_suffix(f.get('name') or '') or not named_suffix(f.get('name') or ''):
                    status='special_title_unverified';break
            if any(e not in target for e in p.episodes):
                status='provider_episode_missing';break
            for c in candidates:
                if c['id']==tid:continue
                other=tm.season(c['id'],p.season)
                if any(e in other for e in p.episodes):
                    if len(p.episodes)!=1 or not p.ep_title or normalize(p.ep_title)!=target[p.episodes[0]][0] or normalize(p.ep_title)==other.get(p.episodes[0],('',))[0]:
                        status='competing_production_ambiguous';break
            if status:break
            snapshots[f['sid']].append({'cluster':i,'uid':f['_id'],'sha256':digest(f)})
        if status:print('SPACING_HOLD',tid,status,flush=True);continue
        proposals.append({'source_sid':a,'target_sid':b,'tmdb_id':tid,'status':'verified_spacing_candidate','source_files':len(snapshots[a]),'snapshot':snapshots})
        print('SPACING_READY',tid,by[a]['title'],by[b]['title'],len(snapshots[a]),flush=True)
    return proposals

async def main():
    proposals=await asyncio.to_thread(plan)
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ('SERIES_MONGO_URI','SERIES_MONGO_URI_2')]
    dbs=[c[os.getenv(k) or os.getenv('SERIES_DB') or 'seriesbot'] for c,k in zip(clients,('SERIES_DB','SERIES_DB_2'))]
    try:
        fdb=FederatedDB(*dbs);counts=Counter()
        for r in proposals:
            fp=hashlib.sha256(json.dumps(r,sort_keys=True,separators=(',',':')).encode()).hexdigest()
            status,n=await apply_group(fdb,dbs,r,fp,False)
            counts[status]+=1
            print('SPACING_RESULT',r['source_sid'],r['target_sid'],status,n,flush=True)
            # Yield between independent groups so ingestion can acquire its lock.
            await asyncio.sleep(5)
        print('SPACING_APPLY_COMPLETE',json.dumps(dict(counts)),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=='__main__':asyncio.run(main())
