"""Exact Moonshine (2021) resolution-suffix repair. Preview by default."""
from __future__ import annotations
import asyncio,os,re,sys,json,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from fragment_repair import digest,STATE,refs
from alias_integrity import ACTIVE_KEY
from series_catalog import show_id, MongoSeriesCatalog
from series_parse import parse_series
from multidb import FederatedDB
from pymongo import AsyncMongoClient,UpdateOne
from tools.cdl_recovery import selected,rows_for,recount,restore_fields,IDENTITY,EVIDENCE

TITLE='Moonshine';YEAR=2021
TARGET=show_id(TITLE,YEAR)
SOURCES={show_id('MoonShine 2021 '+q):q for q in ('540','720')}
CONTROL='moonshine-repair:20261225'
PAT=re.compile(r'^@ADrama_Lovers?[ ._-]+EP0*(\d{1,2})[ ._-]+(?:(END)[ ._-]+)?MoonShine[ ._-]+2021[ ._-]+(540|720)[ ._-]+x26[45][ ._-]+HDTV\.mkv$',re.I)
def match(d,sid):
    m=PAT.fullmatch(d.get('name') or '')
    return bool(m and m[3]==SOURCES[sid] and 1<=int(m[1])<=16 and
        d.get('episodes')==[int(m[1])] and d.get('season',0)==0 and d.get('kind')=='episode' and
        d.get('sid')==sid and d.get('show')=='MoonShine 2021 '+SOURCES[sid] and d.get('year') is None and
        str(d.get('ext') or '').casefold()=='mkv' and not any(d.get(k) for k in ('caption','manual_title','adopted','special','part','absolute')))

async def preview(cat,db):
    active=await cat.maintenance_state.find_one({'_id':STATE})
    if active and (active.get('pending') or active.get('status') in ('preview','applying')):raise ValueError('Group repair active')
    if await cat.maintenance_state.find_one({'_id':ACTIVE_KEY}):raise ValueError('Alias repair active')
    if await cat.maintenance_state.find_one({'_id':CONTROL}):raise ValueError('Existing recovery checkpoint; inspect it before retrying')
    ids=[TARGET,*SOURCES]
    manual=(await db.settings.find_one({'_id':'main'},{'manual_title_overrides':1}) or {}).get('manual_title_overrides') or {}
    if any(sid in manual for sid in ids):raise ValueError('Manual lock')
    if await cat.aliases.find_one({'$or':[{'_id':{'$in':ids}},{'sid':{'$in':ids}}]}):raise ValueError('Alias lock')
    shows=await rows_for(cat.shows,'_id',ids)
    if any(len(shows.get(sid,[]))!=1 or shows[sid][0].get('manual_title') for sid in ids):raise ValueError('Missing, duplicate or protected identity')
    target=shows[TARGET][0]
    if target.get('title')!=TITLE or target.get('year')!=YEAR:raise ValueError('Target identity changed')
    existing=[d async for d in cat.files.find({'sid':TARGET}).limit(100)]
    if len(existing)<2 or sum(1 for d in existing if (lambda p:p.show.casefold()==TITLE.casefold() and p.year==YEAR and p.kind==d['kind'] and p.season==d.get('season',0) and p.episodes==tuple(d.get('episodes') or []))(parse_series(d.get('name') or ''))) <2:raise ValueError('Insufficient independent target evidence')
    plan=[]
    for sid,q in sorted(SOURCES.items()):
        if await refs(cat,sid):raise ValueError('Source has user references')
        source=shows[sid][0]
        if source.get('title')!='MoonShine 2021 '+q or source.get('year') is not None:raise ValueError('Source identity changed')
        files=[d async for d in cat.files.find({'sid':sid}).limit(17)]
        if len(files)!=16 or source.get('count')!=16 or any(not match(d,sid) for d in files) or {d['episodes'][0] for d in files}!=set(range(1,17)):raise ValueError('Incomplete or inconsistent source evidence')
        for d in files:
            plan.append({'uid':d['_id'],'before':selected(d,IDENTITY),'after':restore_fields(d,target),'evidence':digest(selected(d,EVIDENCE+IDENTITY)),'snapshot':d})
    if len({r['uid'] for r in plan})!=32:raise ValueError('Duplicate physical identity')
    return sorted(plan,key=lambda r:r['uid'])

async def apply(db,cat,approval):
    async with cat._catalogue_write('moonshine.repair.approved'):
        plan=await preview(cat,db)
        if digest(plan)!=approval:raise ValueError('Preview changed; no writes')
        # Full preimages, including original file identity, are backed up
        # before any mutation. Never change numbers or Telegram pointers.
        await cat.maintenance_state.update_one({'_id':CONTROL},{'$setOnInsert':{'status':'applying','digest':approval,'plan':plan,'at':time.time()}},upsert=True)
        saved=await cat.maintenance_state.find_one({'_id':CONTROL})
        if not saved or saved.get('plan')!=plan:raise RuntimeError('Backup verification failed')
        rows=await rows_for(cat.files,'_id',[r['uid'] for r in plan])
        if any(len(rows.get(r['uid'],[]))!=1 or digest(selected(rows[r['uid']][0],EVIDENCE+IDENTITY))!=r['evidence'] for r in plan):raise RuntimeError('File changed after preview')
        result=await cat.files.bulk_write([UpdateOne({'_id':r['uid'],'sid':r['before']['sid']},{'$set':r['after']}) for r in plan],ordered=False)
        if result.matched_count!=len(plan):raise RuntimeError('Write count differs; preserve checkpoint')
        actual=await rows_for(cat.files,'_id',[r['uid'] for r in plan])
        for r in plan:
            if len(actual.get(r['uid'],[]))!=1 or selected(actual[r['uid']][0],IDENTITY)!=r['after'] or selected(actual[r['uid']][0],EVIDENCE)!=selected(r['snapshot'],EVIDENCE):raise RuntimeError('Readback differs; preserve checkpoint')
        counts=await recount(cat,[TARGET,*SOURCES])
        if any(counts.get(sid,0) for sid in SOURCES):raise RuntimeError('Source did not empty')
        retired=0
        for sid in SOURCES:
            # Empty catalogue identities only; no Telegram files or user state.
            if not await refs(cat,sid):
                retired+=(await cat.shows.delete_one({'_id':sid,'count':0,'manual_title':{'$ne':True}})).deleted_count
        await cat.maintenance_state.update_one({'_id':CONTROL},{'$set':{'status':'complete','applied':len(plan),'target_count':counts[TARGET],'retired':retired,'completed_at':time.time()}})
        return {'applied':len(plan),'target_count':counts[TARGET],'retired_empty_identities':retired,'telegram_deletions':0,'user_reference_redirects':0}

async def main():
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=60000) for k in ('SERIES_MONGO_URI','SERIES_MONGO_URI_2')]
    try:
        dbs=[c[os.getenv(k) or os.getenv('SERIES_DB') or 'seriesbot'] for c,k in zip(clients,('SERIES_DB','SERIES_DB_2'))]
        db=FederatedDB(*dbs);cat=MongoSeriesCatalog(db)
        approval=os.getenv('APPROVAL','')
        if approval:
            if not re.fullmatch('[a-f0-9]{64}',approval):raise ValueError('Exact digest required')
            await db.load_state()
            report=await apply(db,cat,approval)
        else:
            plan=await preview(cat,db)
            report={'planned':len(plan),'source_identities':2,'plan_digest':digest(plan),'catalogue_writes':0}
        print('MOONSHINE_REPAIR_SUMMARY',json.dumps(report),flush=True)
    finally:
        for c in clients:await c.close()

if __name__=='__main__':asyncio.run(main())
