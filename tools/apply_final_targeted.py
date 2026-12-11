"""Finish the reviewed 230-file Office/Shameless repair.

Exact source manifest and independently confirmed upload-batch anchors.
Journal all original records before changing anything. Bound each reservation
to 20 files. Empty identities are retired only after reference checks.
"""
import asyncio,hashlib,json,os,sys,time,re
from pathlib import Path
from collections import Counter
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from bson import BSON
from pymongo import AsyncMongoClient,UpdateOne
from multidb import FederatedDB
from series_catalog import SeriesFile,duplicate_key
from tools.apply_year_consolidation import rows_for
from tools.apply_protected_years import references,protected,alias_guard
from tools.trinity_office_audit import production
from tools.identity_audit import TMDB
from alias_integrity import ACTIVE_KEY

MIX='e8b2f8999b95';SHAM='df7202768245';OFF='e6427457497f'
SU='a9878dabd97e';OU='52b9baa5fc35';OK='63d010d5496c'
SOURCES={MIX,SHAM,OFF}
TITLES={SU:('Shameless US',2011),OU:('The Office (US)',2005),OK:('The Office UK',None),
'747226cfe111':('The Flash',2014),'fb4782a571a3':('Criminal Justice Behind Closed Doors',None),
'66558a28dbfa':('Shameless Hall of Shame',None),'419263cb035a':('Vinland Saga',None),'373cf8aadc3c':('Perry Mason',None)}
TARGETS=set(TITLES)
JID='targeted179:final-reviewed-cohorts:01'
A=-1004363838987;B=-1002019316808
# Anchors already assigned to independently verified productions.
ANCHORS=[
(A,6382,SU,r'^Shameless\.S01E08\.BR\.720p\.x265\['),
(A,6386,SU,r'^Shameless\.S01E12\.BR\.720p\.x265\['),
(A,6397,SU,r'^Shameless\.S02E11\.BR\.720p\.x265\['),
(A,6407,SU,r'^Shameless\.S03E09\.BR\.720p\.x265\['),
(A,6422,SU,r'^Shameless\.S04E12\.BR\.720p\.x265\['),
(B,1028095,SU,r'^Shameless\.US\.S05E12.*Pahe'),
(B,1028120,SU,r'^Shameless\.US\.S08E01.*Pahe'),
(A,3201,SU,r'^Shameless\.Us\.S08E12'),
(A,3207,SU,r'^Shameless\.US\.S09E06.*Bia2HD'),
(A,348400,SU,r'^Shameless S03E08 Where There'),
(A,348440,SU,r'^Shameless S06E12 Familia'),
(A,349434,SU,r'^Shameless S11E08 Cancelled'),
(A,349486,OU,r'^The Office S01E01 Pilot'),
(A,349487,OU,r'^The Office S01E02 Diversity Day'),
(B,896893,OU,r'^The\.Office\.US\.S02E12.*RARBG'),
(B,897016,OU,r'^The\.Office\.US\.S08E02.*RARBG'),
(A,74361,OU,r'^The\.Office\.US\.S08E20'),
(A,574605,OK,r'^The Office S01E01 Downsize'),
(A,574609,OK,r'^The Office S01E05 New Girl'),
(A,574616,OK,r'^The Office S02E06 Interview'),
(A,9031,'747226cfe111',r'^The\.Flash\.2014\.S02E16'),
(A,9035,'747226cfe111',r'^the\.flash\.2014\.219'),
(B,1028267,'fb4782a571a3',r'^Criminal_Justice_Behind_Closed_Doors_S02E01'),
(A,3241,'66558a28dbfa',r'^\d+_shameless_hall_of_shame_s01e02'),
(A,666201,'419263cb035a',r'^Vinland\.Saga\.S02E16'),
(A,671829,'373cf8aadc3c',r'^Perry\.Mason\.S02E01\.480p\.x264-ZMNT'),
(A,671845,'373cf8aadc3c',r'^Perry\.Mason\.S02E01\.1080p\.x265-ZMNT'),
]

def key(d):return (int(d['channel']),int(d['message_id']))
def manifest():
    raw=Path('tools/final_targeted_manifest.json').read_bytes()
    m=json.loads(raw);rows=m['records']
    assert m['schema']==1 and len(rows)==230
    assert len({key(d) for d in rows})==230
    assert Counter(d['sid'] for d in rows)=={SHAM:108,OFF:116,MIX:6}
    assert Counter(d['target'] for d in rows)=={SU:108,OU:113,OK:3,'747226cfe111':1,'fb4782a571a3':1,'66558a28dbfa':1,'419263cb035a':1,'373cf8aadc3c':2}
    return hashlib.sha256(raw).hexdigest(),{key(d):d for d in rows}

def fields(d,r,t):
    assert r['sid']==d['sid'] and r['target'] in TARGETS
    assert all(d.get(k)==r[k] for k in ('name','season','episodes','kind','size'))
    assert key(d)==key(r) and not d.get('manual_title') and not d.get('adopted') and not d.get('part')
    patch=dict(r['patch'])
    assert set(patch)<= {'season','episodes','kind','ep_title','special','special_label','absolute'}
    if r['reason']=='office_us_webisode':
        assert patch.get('special') is True and re.search(r'S\d{2}X\d{2}',d['name'],re.I)
    elif r['reason'] not in ('flash_2014_episode','hall_of_shame_episode1','vinland_saga_episode16'):
        assert not patch
    after={'sid':r['target'],'show':t['title'],'year':t.get('year'),**patch}
    kwargs=dict(after)
    if 'episodes' in kwargs:kwargs['episodes']=tuple(kwargs['episodes'])
    rec=replace(SeriesFile.from_doc(d),**kwargs)
    after['dupe_key']=duplicate_key(rec)
    return after

async def verify_anchors(dbs):
    for channel,message,sid,pattern in ANCHORS:
        rows=await rows_for(dbs,'series_files',{'channel':channel,'message_id':message})
        if len(rows)!=1 or rows[0][1]['sid']!=sid or not re.search(pattern,rows[0][1].get('name') or '',re.I):
            raise RuntimeError('Independent upload anchor changed: '+str(message))

async def plan(dbs,fp,expected):
    # Read provider evidence outside all write reservations.
    tm=TMDB(os.environ['TMDB_READ_TOKEN'],100)
    for title,year,country,tid in [('Shameless',2011,'US',34307),('Shameless',2004,'GB',1906),('The Office',2005,'US',2316),('The Office',2001,'GB',2996)]:
        p=await asyncio.to_thread(production,tm,title,year,country)
        if p['tmdb']!=tid:raise RuntimeError('Production identity changed')
        if tid==2316 and not all((5,e) in p['episodes'] for e in range(1,27)):raise RuntimeError('Season 5 anchor changed')
        if tid==2996 and 5 in p['bounds']:raise RuntimeError('Competing UK season 5')
    await verify_anchors(dbs)
    shows={}
    for i,d in await rows_for(dbs,'series_shows',{'_id':{'$in':list(SOURCES|TARGETS)}}):
        if d['_id'] in shows:raise RuntimeError('Duplicate physical identity')
        shows[d['_id']]=[i,d]
    if set(shows)!=SOURCES|TARGETS:raise RuntimeError('Show set changed')
    for sid,(t,y) in TITLES.items():
        if (shows[sid][1]['title'],shows[sid][1].get('year'))!=(t,y):raise RuntimeError('Destination identity changed '+sid)
    cfg=[await db.settings.find_one({'_id':'main'}) or {} for db in dbs]
    manual={x for c in cfg for x in (c.get('manual_title_overrides') or {})}
    if manual&(SOURCES|TARGETS) or any(v[1].get('manual_title') for v in shows.values()):raise RuntimeError('Manual title protection')
    if any([await db.series_show_aliases.find_one({'_id':{'$in':list(SOURCES|TARGETS)}}) for db in dbs]):raise RuntimeError('Outgoing alias changed')
    current=await rows_for(dbs,'series_files',{'sid':{'$in':list(SOURCES)}})
    if len(current)!=230 or {key(d) for _,d in current}!=set(expected):raise RuntimeError('Live reviewed file set changed')
    moves=[]
    for i,d in current:
        r=expected[key(d)];t=shows[r['target']][1]
        moves.append({'cluster':i,'before':d,'after':fields(d,r,t),'reason':r['reason']})
    moves.sort(key=lambda m:(m['before']['sid'],key(m['before'])))
    j={'_id':JID,'manifest':fp,'status':'pending','created':time.time(),'moves':moves,'shows':shows}
    if len(BSON.encode(j))>8_000_000:raise RuntimeError('Journal exceeds safety bound')
    print('FINAL_REVIEWED_PLAN',len(moves),json.dumps(dict(Counter(m['reason'] for m in moves))),flush=True)
    return j

async def apply_batch(fdb,dbs,j,batch):
    meta=dbs[1].series_maintenance
    async with fdb.catalogue_write('targeted179.final_cohort_batch'):
        if any([await db.series_maintenance.find_one({'_id':ACTIVE_KEY}) for db in dbs]):raise RuntimeError('Alias quarantine active')
        ids={m['before']['sid'] for m in batch}|{m['after']['sid'] for m in batch}
        for sid in ids:
            i,old=j['shows'][sid]
            rows=await rows_for(dbs,'series_shows',{'_id':sid})
            if len(rows)!=1 or rows[0][0]!=i or any(rows[0][1].get(k)!=old.get(k) for k in ('title','year','manual_title')):raise RuntimeError('Show changed')
            if any([await db.series_show_aliases.find_one({'_id':sid}) for db in dbs]):raise RuntimeError('Alias changed')
        cfg=[await db.settings.find_one({'_id':'main'}) or {} for db in dbs]
        if any(x in (c.get('manual_title_overrides') or {}) for c in cfg for x in ids):raise RuntimeError('Manual setting changed')
        pending=[]
        for m in batch:
            d=m['before'];rows=await rows_for(dbs,'series_files',{'_id':d['_id']})
            if len(rows)!=1 or rows[0][0]!=m['cluster']:raise RuntimeError('Physical file changed')
            if rows[0][1]==d:pending.append(m)
            elif rows[0][1]!={**d,**m['after']}:raise RuntimeError('File preimage changed')
        for i,db in enumerate(dbs):
            ops=[UpdateOne(m['before'],{'$set':m['after']}) for m in pending if m['cluster']==i]
            if ops and (await db.series_files.bulk_write(ops,ordered=True)).matched_count!=len(ops):raise RuntimeError('Incomplete batch')
        for m in batch:
            if await dbs[m['cluster']].series_files.find_one({'_id':m['before']['_id']})!={**m['before'],**m['after']}:raise RuntimeError('File postimage mismatch')
        for sid in ids:
            i,old=j['shows'][sid]
            count=sum([await db.series_files.count_documents({'sid':sid}) for db in dbs])
            if (await dbs[i].series_shows.update_one({'_id':sid},{'$set':{'count':count}})).matched_count!=1:raise RuntimeError('Recount failed')
        print('FINAL_COHORT_BATCH',len(pending),len(batch),flush=True)

async def retire_empty(fdb,dbs,a,b,seed,art):
    # For a split generic identity do not create a misleading one-production alias.
    meta=dbs[1].series_maintenance;jid='targeted179:empty-retirement:'+a
    async with fdb.catalogue_write('targeted179.empty_identity'):
        if any([await db.series_files.count_documents({'sid':a}) for db in dbs]):return 'new_or_unmoved_files'
        j=await meta.find_one({'_id':jid})
        if j and j.get('status')=='complete':return 'already_complete'
        if a in seed or a in art:return 'source_metadata_requires_reconciliation'
        if (why:=await protected(dbs,{a})):return why
        if not j:
            rows=await rows_for(dbs,'series_shows',{'_id':a})
            if not rows:return 'already_absent'
            if len(rows)!=1 or rows[0][1].get('count')!=0 or rows[0][1].get('manual_title'):return 'empty_show_changed'
            refs=await references(dbs,a)
            if b is None:
                if refs or any([await db.series_show_aliases.find_one({'$or':[{'_id':a},{'sid':a}]}) for db in dbs]):return 'split_identity_references'
            elif (why:=await alias_guard(dbs,a,b)):return why
            refplan=[]
            for col,i,d in refs:
                if col!='series_progress':return 'unexpected_reference_type'
                matches=await rows_for(dbs,'series_progress',{'sid':b,'uid':d['uid']})
                if len(matches)>1:return 'duplicate_target_progress'
                refplan.append({'collection':col,'cluster':i,'before':d,'target':list(matches[0]) if matches else None})
            # Preserve full user-state preimages and collision counterparts privately.
            j={'_id':jid,'source':a,'target':b,'source_show':list(rows[0]),'references':refplan,'status':'pending','created':time.time()}
            await meta.insert_one(j)
            if await meta.find_one({'_id':jid})!=j:raise RuntimeError('Retirement journal missing')
        if j['source']!=a or j['target']!=b:raise RuntimeError('Retirement journal conflict')
        i,old=j['source_show']
        for r in j['references']:
            d=r['before'];col=dbs[r['cluster']].series_progress
            live=await col.find_one({'_id':d['_id']})
            if r['target']:
                k,t=r['target']
                if live is None:continue
                if live!=d or await dbs[k].series_progress.find_one({'_id':t['_id']})!=t:raise RuntimeError('Progress collision changed')
                # Canonical progress remains untouched; original preserved in journal.
                if (await col.delete_one(d)).deleted_count!=1:raise RuntimeError('Progress retirement failed')
            else:
                if live=={**d,'sid':b}:continue
                if live!=d or await rows_for(dbs,'series_progress',{'sid':b,'uid':d['uid']}):raise RuntimeError('Progress changed')
                if (await col.update_one(d,{'$set':{'sid':b}})).matched_count!=1:raise RuntimeError('Progress migration failed')
                if await col.find_one({'_id':d['_id']})!={**d,'sid':b}:raise RuntimeError('Progress migration verification failed')
        if await references(dbs,a):raise RuntimeError('Late source reference')
        if b:
            if (why:=await alias_guard(dbs,a,b,j)):raise RuntimeError('Alias guard: '+why)
            existing=await meta.database.series_show_aliases.find_one({'_id':a})
            if not existing:await meta.database.series_show_aliases.insert_one({'_id':a,'sid':b,'updated':time.time(),'year_merge':jid})
            elif existing.get('sid')!=b or existing.get('year_merge')!=jid:raise RuntimeError('Retirement alias conflict')
        elif any([await db.series_show_aliases.find_one({'$or':[{'_id':a},{'sid':a}]}) for db in dbs]):raise RuntimeError('Late split alias')
        if any([await db.series_files.count_documents({'sid':a}) for db in dbs]):raise RuntimeError('Late source files')
        live=await dbs[i].series_shows.find_one({'_id':a})
        if live:
            if live!=old:raise RuntimeError('Empty show changed')
            if (await dbs[i].series_shows.delete_one(old)).deleted_count!=1:raise RuntimeError('Empty show retirement failed')
        if await rows_for(dbs,'series_shows',{'_id':a}):raise RuntimeError('Source retirement verification failed')
        await meta.update_one({'_id':jid},{'$set':{'status':'complete','completed':time.time()}})
        return 'retired'

async def main():
    fp,expected=manifest()
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ('SERIES_MONGO_URI','SERIES_MONGO_URI_2')]
    dbs=[c[os.getenv(k) or os.getenv('SERIES_DB') or 'seriesbot'] for c,k in zip(clients,('SERIES_DB','SERIES_DB_2'))]
    try:
        fdb=FederatedDB(*dbs);meta=dbs[1].series_maintenance
        j=await meta.find_one({'_id':JID})
        if not j:
            j=await plan(dbs,fp,expected)
            async with fdb.catalogue_write('targeted179.final_cohort_journal'):
                await meta.insert_one(j)
                if await meta.find_one({'_id':JID})!=j:raise RuntimeError('Journal verification failed')
        assert j['manifest']==fp and len(j['moves'])==230 and {key(m['before']) for m in j['moves']}==set(expected)
        for m in j['moves']:
            r=expected[key(m['before'])]
            assert m['after']==fields(m['before'],r,j['shows'][r['target']][1])
        if j['status']=='pending':
            for i in range(0,len(j['moves']),20):
                await apply_batch(fdb,dbs,j,j['moves'][i:i+20])
                await asyncio.sleep(3)
            for a in SOURCES:
                if any([await db.series_files.count_documents({'sid':a}) for db in dbs]):raise RuntimeError('Unexpected remaining source files')
            await meta.update_one({'_id':JID},{'$set':{'status':'files_complete','files_completed':time.time()}})
        seed=json.loads(Path('metadata/series-metadata.json').read_text())['entries']
        art=json.loads(Path('metadata/backdrops.json').read_text())
        results={}
        for a,b in [(SHAM,SU),(MIX,SU),(OFF,None)]:
            results[a]=await retire_empty(fdb,dbs,a,b,seed,art)
            print('FINAL_SOURCE_RETIREMENT',a,results[a],flush=True)
            await asyncio.sleep(3)
        for a in sorted(SOURCES):
            n=sum([await db.series_files.count_documents({'sid':a}) for db in dbs])
            print('FINAL_SOURCE_FILES',a,n,flush=True)
            assert n==0
        for b in sorted(TARGETS):
            n=sum([await db.series_files.count_documents({'sid':b}) for db in dbs])
            rows=await rows_for(dbs,'series_shows',{'_id':b})
            assert len(rows)==1 and rows[0][1]['count']==n
            print('FINAL_TARGET_COUNT',b,n,flush=True)
        if all(s in ('retired','already_complete','already_absent') for s in results.values()):
            await meta.update_one({'_id':JID},{'$set':{'status':'complete','completed':time.time()}})
        print('FINAL_REVIEWED_COMPLETE',json.dumps({'files':230,'source_retirement':results,'media_deleted':0}),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=='__main__':asyncio.run(main())
