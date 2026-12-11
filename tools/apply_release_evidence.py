"""Bounded repair for remaining targeted contaminated file records.
Require specific production labels, provider agreement, or matching release signatures.
Preserve raw numbering, file IDs and all user references. No media deletions.
"""
import asyncio,os,sys,json,time,re
from pathlib import Path
from collections import Counter,defaultdict
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from bson import BSON
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from tools.apply_year_consolidation import rows_for
from tools.apply_remaining_verified import compatible_caption
from tools.trinity_office_audit import production,compatible,episode_title,title_match
from tools.identity_audit import TMDB
from series_catalog import SeriesFile,duplicate_key,_strip_custom_promos
from series_parse import parse_series
from normalize import normalize
from alias_integrity import ACTIVE_KEY
MIX='e8b2f8999b95'
PLAIN='df7202768245'
OFFICE='e6427457497f'
OFFICE_OLD='847e9dc09f9f'
SOURCES={MIX,PLAIN,OFFICE,OFFICE_OLD}
US='a9878dabd97e'
OFFICE_US='52b9baa5fc35'
OFFICE_UK='63d010d5496c'
JID='targeted179:release-evidence:01'
# Explicit, audited destination IDs and expected production years.
KOREAN={
 'crash landing on you':('3a50fa84a59e',2019,80),
 'encounter':('14ae2b5f48c1',2018,112),
 'city hunter':('469b76471c52',2011,20),
 'hospital playlist':('3fbb9cb7b09e',2020,2),
}
DATED_PACK=('29957a91e29f',2022)
LIMITS={MIX:247,PLAIN:152,OFFICE:186,OFFICE_OLD:15}

def signature(name,label):
    # Exact release filename after removing only an explicit production suffix
    # and premiere year adjacent to the title, never stripping episode/quality.
    s=normalize(name)
    base=normalize(label)
    if not s.startswith(base+' '):return ''
    tail=s[len(base):].strip()
    tail=re.sub(r'^(?:us|uk)\b\s*','',tail)
    tail=re.sub(r'^(?:2005|2011)\b\s*','',tail)
    return tail if re.match(r'^s\d{1,3}\s*e\d+',tail) else ''

def korea_marker(name):
    return bool(re.search(r'(?i)adrama[ ._-]*lovers|\[D&O\]|\[G&T\]|lookk?mane|dramaost',name))

def bounds_agree(prod,se,eps):
    return bool(eps) and compatible(prod,se,eps)

async def plan(dbs):
    cfg=[await db.settings.find_one({'_id':'main'}) or {} for db in dbs]
    promos=set(x for c in cfg for x in c.get('series_promos',[]))
    manual=set(x for c in cfg for x in (c.get('manual_title_overrides') or {}))
    tm=TMDB(os.environ['TMDB_READ_TOKEN'],240)
    prods={}
    for key,title,yr,country in [('shameless_us','Shameless',2011,'US'),('shameless_uk','Shameless',2004,'GB'),('office_us','The Office',2005,'US'),('office_uk','The Office',2001,'GB')]+[(key,key.title(),value[1],'KR') for key,value in KOREAN.items()]:
        try:prods[key]=production(tm,title,yr,country)
        except Exception as e:print('PROVIDER_HOLD',key,type(e).__name__,flush=True)
    expected={'shameless_us':34307,'shameless_uk':1906,'office_us':2316,'office_uk':2996}
    for key,tid in expected.items():
        if key in prods and prods[key]['tmdb']!=tid:raise RuntimeError('Provider identity changed')
    target_ids={US,OFFICE_US,OFFICE_UK,DATED_PACK[0]}|{x[0] for x in KOREAN.values()}
    targets={};sources={};counts=Counter();holds=Counter()
    for i,t in await rows_for(dbs,'series_shows',{'_id':{'$in':list(target_ids|SOURCES)}}):
        b=t['_id'];group=sources if b in SOURCES else targets
        if b in group:raise RuntimeError('Duplicate physical show')
        group[b]=[i,t]
    if set(sources)!=SOURCES:raise RuntimeError('Source identity set changed')
    # Use exact normalized release signatures only when explicit dated/US
    # target filenames agree with the same stored season and episode numbers.
    sigs=defaultdict(set)
    slots=defaultdict(set)
    for _,d in await rows_for(dbs,'series_files',{'sid':{'$in':list(target_ids)}}):
        b=d['sid'];slots[b].add((d.get('kind'),d.get('season'),tuple(d.get('episodes') or []),bool(d.get('special'))))
        if b not in (US,OFFICE_US,OFFICE_UK):continue
        p=parse_series(_strip_custom_promos(d.get('name') or '',promos))
        label='shameless' if b==US else 'the office'
        expected_label='shameless us' if b==US else ('the office us' if b==OFFICE_US else 'the office uk')
        yr=2011 if b==US else (2005 if b==OFFICE_US else 2001)
        if (normalize(p.show)==expected_label or (normalize(p.show)==label and p.year==yr)) and (p.kind,p.season,tuple(p.episodes))==(d.get('kind'),d.get('season'),tuple(d.get('episodes') or [])):
            sig=signature(d.get('name') or '',label)
            if sig:sigs[(label,p.season,tuple(p.episodes),sig)].add(b)
    moves=[];shows={};per=Counter()
    for i,d in await rows_for(dbs,'series_files',{'sid':{'$in':list(SOURCES)}}):
        a=d['sid'];per[a]+=1
        p=parse_series(_strip_custom_promos(d.get('name') or '',promos));label=normalize(p.show)
        se=d.get('season');eps=d.get('episodes') or [];name=d.get('name') or ''
        if a in manual or d.get('manual_title') or d.get('adopted') or sources[a][1].get('manual_title'):
            holds[(a,'protected')]+=1;continue
        if not compatible_caption(d,p,promos):
            holds[(a,'caption_conflict')]+=1;continue
        if (p.kind,p.season,list(p.episodes),bool(p.special),bool(p.absolute),p.part)!=(d.get('kind'),se,eps,bool(d.get('special')),bool(d.get('absolute')),d.get('part')):
            holds[(a,'numbering_conflict')]+=1;continue
        b=None;reason=''
        if a==MIX and label in KOREAN and label in prods and korea_marker(name) and p.year in (None,KOREAN[label][1],2021 if label=='hospital playlist' else KOREAN[label][1]) and p.kind=='episode' and len(eps)==1 and not p.special and not p.part:
            b=KOREAN[label][0]
            # Korean one-season absolute numbering is preserved at season 0.
            if not bounds_agree(prods[label],se or 1,eps):b=None
            else:reason='korean_provider_and_release'
        elif a==MIX and label=='delhi crime' and p.year==2022 and p.kind=='pack' and se==2:
            b=DATED_PACK[0];reason='explicit_dated_pack'
        elif a in (MIX,PLAIN) and label in ('shameless','shameless us') and 'shameless_us' in prods and 'shameless_uk' in prods and p.year in (None,2011) and p.kind=='episode' and se and eps and not (p.special or p.absolute or p.part):
            u,k=prods['shameless_us'],prods['shameless_uk']
            if bounds_agree(u,se,eps) and (label=='shameless us' or p.year==2011):
                b=US;reason='explicit_us'
            elif bounds_agree(u,se,eps) and not bounds_agree(k,se,eps) and all(e>k['bounds'].get(se,0) and (se,e) not in k['episodes'] for e in eps):
                b=US;reason='exclusive_us_numbering'
            else:
                sig=signature(name,'shameless')
                if sig and sigs.get(('shameless',se,tuple(eps),sig))=={US} and bounds_agree(u,se,eps):
                    b=US;reason='exact_us_release_signature'
        elif a in (OFFICE,OFFICE_OLD) and label in ('the office','the office us','the office uk') and 'office_us' in prods and 'office_uk' in prods and p.kind=='episode' and se and eps and not (p.special or p.absolute or p.part):
            u,k=prods['office_us'],prods['office_uk']
            sig=signature(name,'the office')
            matches=sigs.get(('the office',se,tuple(eps),sig),set()) if sig else set()
            if matches=={OFFICE_US} and bounds_agree(u,se,eps) and p.year in (None,2005) and label!='the office uk':
                b=OFFICE_US;reason='exact_us_release_signature'
            elif matches=={OFFICE_UK} and bounds_agree(k,se,eps) and p.year in (None,2001) and label!='the office us':
                b=OFFICE_UK;reason='exact_uk_release_signature'
        if not b or b not in targets or b in manual or targets[b][1].get('manual_title'):
            holds[(a,'insufficient_or_protected')]+=1;continue
        ti,t=targets[b]
        if reason=='korean_provider_and_release':
            yr=2021 if label=='hospital playlist' else KOREAN[label][1]
            if t.get('year')!=yr or normalize(t['title'])!=label:raise RuntimeError('Korean destination changed')
        if reason=='explicit_dated_pack' and (t.get('year')!=2022 or normalize(t['title'])!='delhi crime'):raise RuntimeError('Pack destination changed')
        if b in (US,OFFICE_US) and t.get('year')!=(2011 if b==US else 2005):raise RuntimeError('Canonical year changed')
        # Require a known corresponding target episode or pack in the same slot.
        if (p.kind,se,tuple(eps),bool(p.special)) not in slots[b]:
            holds[(a,'no_target_slot')]+=1;continue
        if any([await db.series_show_aliases.find_one({'_id':{'$in':[a,b]}},{'_id':1}) for db in dbs]):
            holds[(a,'alias_protected')]+=1;continue
        if len(await rows_for(dbs,'series_files',{'_id':d['_id']}))!=1:raise RuntimeError('Repeated file UID')
        rec=replace(SeriesFile.from_doc(d),sid=b,show=t['title'],year=t.get('year'))
        moves.append({'cluster':i,'before':d,'after':{'sid':b,'show':t['title'],'year':t.get('year'),'dupe_key':duplicate_key(rec)}})
        shows[a]=sources[a];shows[b]=targets[b];counts[t['title']+' | '+reason]+=1
    assert all(per[a]<=LIMITS[a] for a in SOURCES)
    assert all(per[a]==sources[a][1]['count'] for a in SOURCES)
    assert len(moves)==len({m['before']['_id'] for m in moves})
    print('RELEASE_EVIDENCE_PREVIEW',json.dumps(dict(counts)),flush=True)
    print('RELEASE_EVIDENCE_HOLDS',json.dumps([{'sid':a,'reason':r,'files':n} for (a,r),n in sorted(holds.items())]),flush=True)
    return {'_id':JID,'status':'pending','moves':moves,'shows':shows,'counts':dict(counts),'created':time.time()}
async def apply_partial(fdb,dbs):
    meta=dbs[1].series_maintenance
    async with fdb.catalogue_write('targeted179.release_evidence'):
        if any([await db.series_maintenance.find_one({'_id':ACTIVE_KEY}) for db in dbs]):raise RuntimeError('Alias quarantine active')
        j=await meta.find_one({'_id':JID})
        if j and j['status']=='complete':
            print('PARTIAL_ALREADY_COMPLETE',json.dumps(j['counts']),flush=True);return
        if not j:
            j=await plan(dbs)
            if not j['moves']:return
            if len(BSON.encode(j))>8_000_000:raise RuntimeError('Journal size bound')
            await meta.insert_one(j)
            if await meta.find_one({'_id':JID})!=j:raise RuntimeError('Journal not persisted')
        cfg=[await db.settings.find_one({'_id':'main'}) or {} for db in dbs]
        manual={x for c in cfg for x in (c.get('manual_title_overrides') or {})}
        for sid,(i,old) in j['shows'].items():
            rows=await rows_for(dbs,'series_shows',{'_id':sid})
            if len(rows)!=1 or rows[0][0]!=i or any(rows[0][1].get(k)!=old.get(k) for k in ('title','year','manual_title')) or sid in manual or old.get('manual_title'):raise RuntimeError('Identity changed')
            if any([await db.series_show_aliases.find_one({'_id':sid}) for db in dbs]):raise RuntimeError('Alias changed')
        # Check every preimage before beginning the batch; unchanged records only.
        pending=[]
        for m in j['moves']:
            d=m['before'];b=m['after']['sid'];t=j['shows'][b][1]
            assert d['sid'] in SOURCES and b not in SOURCES
            rec=replace(SeriesFile.from_doc(d),sid=b,show=t['title'],year=t.get('year'))
            assert m['after']=={'sid':b,'show':t['title'],'year':t.get('year'),'dupe_key':duplicate_key(rec)}
            rows=await rows_for(dbs,'series_files',{'_id':d['_id']})
            if len(rows)!=1 or rows[0][0]!=m['cluster']:raise RuntimeError('File UID changed')
            if rows[0][1]==d:pending.append(m)
            elif rows[0][1]!={**d,**m['after']}:raise RuntimeError('File preimage conflict')
        from pymongo import UpdateOne
        for i,db in enumerate(dbs):
            ops=[UpdateOne({'_id':m['before']['_id'],'sid':m['before']['sid']},{'$set':m['after']}) for m in pending if m['cluster']==i]
            if ops and (await db.series_files.bulk_write(ops,ordered=True)).matched_count!=len(ops):raise RuntimeError('Incomplete file update')
        for m in j['moves']:
            if await dbs[m['cluster']].series_files.find_one({'_id':m['before']['_id']})!={**m['before'],**m['after']}:raise RuntimeError('Postimage mismatch')
        for sid,(i,old) in j['shows'].items():
            total=sum([await db.series_files.count_documents({'sid':sid}) for db in dbs])
            if not total and sid not in SOURCES:raise RuntimeError('Unexpected empty destination')
            if (await dbs[i].series_shows.update_one({'_id':sid},{'$set':{'count':total}})).matched_count!=1:raise RuntimeError('Recount failed')
            if (await dbs[i].series_shows.find_one({'_id':sid}))['count']!=total:raise RuntimeError('Recount verification failed')
        await meta.update_one({'_id':JID},{'$set':{'status':'complete','completed':time.time()}})
        print('PARTIAL_APPLIED',json.dumps({'counts':j['counts'],'files':len(j['moves']),'media_deleted':0}),flush=True)

async def main():
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ('SERIES_MONGO_URI','SERIES_MONGO_URI_2')]
    dbs=[c[os.getenv(k) or os.getenv('SERIES_DB') or 'seriesbot'] for c,k in zip(clients,('SERIES_DB','SERIES_DB_2'))]
    try:await apply_partial(FederatedDB(*dbs),dbs)
    finally:
        for c in clients:await c.close()
if __name__=='__main__':asyncio.run(main())
