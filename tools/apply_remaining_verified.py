"""Apply only frozen P-Valley mapping and independently verified partial moves.
No media deletions, no partial-source retirement, and no progress overwrites.
"""
import asyncio, os, sys, json, time, hashlib
from pathlib import Path
from collections import Counter
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from bson import BSON
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from tools.apply_protected_years import apply_group
from tools.preview_year_consolidation import digest
from tools.trinity_office_audit import production, episode_title, title_match
from tools.identity_audit import TMDB
from tools.apply_year_consolidation import rows_for
from series_catalog import SeriesFile, duplicate_key, _strip_custom_promos, _parse_series_text, alias_title_is_safe
from series_parse import parse_series
from normalize import normalize, core_key
from alias_integrity import ACTIVE_KEY

PV=('6bb2dda78385','d530fe41e678')
MIX='e8b2f8999b95'
PLAIN='df7202768245'
US='a9878dabd97e'
SOURCES={MIX,PLAIN,'847e9dc09f9f','e6427457497f'}
ALLOWED={'banshee':1,'black mirror':2,'castlevania':21,'hi bye mama':16}
JID='targeted179:remaining-verified:01'

def compatible_caption(d,p,promos):
    cp=_parse_series_text(d.get('caption') or '',promos)
    return not (cp.kind in ('episode','pack') and cp.show and (cp.explicit or cp.uploader) and
        (normalize(cp.show)!=normalize(p.show) or cp.season!=p.season or cp.kind!=p.kind or tuple(cp.episodes)!=tuple(p.episodes) or (cp.year and p.year and cp.year!=p.year)))

async def plan(dbs):
    cfg=[await db.settings.find_one({'_id':'main'}) or {} for db in dbs]
    promos=set(x for c in cfg for x in c.get('series_promos',[]))
    manual=set(x for c in cfg for x in (c.get('manual_title_overrides') or {}))
    tm=TMDB(os.environ['TMDB_READ_TOKEN'],150)
    us=production(tm,'Shameless',2011,'US');uk=production(tm,'Shameless',2004,'GB')
    assert us['tmdb']==34307 and uk['tmdb']==1906
    shows={};moves=[];counts=Counter()
    for i,d in await rows_for(dbs,'series_files',{'sid':{'$in':[MIX,PLAIN]}}):
        a=d['sid']; p=parse_series(_strip_custom_promos(d.get('name') or '',promos))
        label=normalize(p.show)
        if a in manual or d.get('adopted') or d.get('manual_title') or not compatible_caption(d,p,promos):continue
        if (p.kind,p.season,list(p.episodes),bool(p.special),bool(p.absolute),p.part)!=(d.get('kind'),d.get('season'),d.get('episodes') or [],bool(d.get('special')),bool(d.get('absolute')),d.get('part')):continue
        if a==PLAIN and label=='shameless' and p.kind=='episode' and p.season and not (p.special or p.absolute or p.part) and p.year in (None,2011):
            title=episode_title(d.get('name') or '',p)
            if not title or not title_match(tm,us,p.season,list(p.episodes),title) or title_match(tm,uk,p.season,list(p.episodes),title):continue
            targets=await rows_for(dbs,'series_shows',{'_id':US})
            category='Shameless US'
        elif a==MIX and label in ALLOWED and p.kind in ('episode','pack') and alias_title_is_safe(p.show,promos):
            q={'key':core_key(label)}
            if p.year:q['year']=p.year
            targets=await rows_for(dbs,'series_shows',q)
            category=label
        else:continue
        if len(targets)!=1:continue
        ti,t=targets[0];b=t['_id']
        if b in SOURCES or b in manual or t.get('manual_title'):continue
        if category=='Shameless US':
            if b!=US or t.get('year')!=2011:continue
        else:
            if normalize(t['title'])!=label:continue
            q={'sid':b,'kind':p.kind,'season':p.season,'episodes':list(p.episodes),'special':bool(p.special)}
            if not any([await db.series_files.find_one(q,{'_id':1}) for db in dbs]):continue
        if any([await db.series_show_aliases.find_one({'_id':{'$in':[a,b]}},{'_id':1}) for db in dbs]):continue
        source=await rows_for(dbs,'series_shows',{'_id':a})
        if len(source)!=1 or source[0][1].get('manual_title'):continue
        shows[a]=list(source[0]);shows[b]=[ti,t]
        # Verify global physical UID uniqueness, including outside the source.
        if len(await rows_for(dbs,'series_files',{'_id':d['_id']}))!=1:raise RuntimeError('Repeated file UID')
        rec=replace(SeriesFile.from_doc(d),sid=b,show=t['title'],year=t.get('year'))
        moves.append({'cluster':i,'before':d,'after':{'sid':b,'show':t['title'],'year':t.get('year'),'dupe_key':duplicate_key(rec)}})
        counts[category]+=1
    assert counts['Shameless US']<=122 and all(counts[k]<=v for k,v in ALLOWED.items())
    assert len({m['before']['_id'] for m in moves})==len(moves)
    print('PARTIAL_PREVIEW',json.dumps(dict(counts)),flush=True)
    return {'_id':JID,'status':'pending','moves':moves,'shows':shows,'counts':dict(counts),'created':time.time()}

async def apply_partial(fdb,dbs):
    meta=dbs[1].series_maintenance
    async with fdb.catalogue_write('targeted179.remaining_verified'):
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
            assert d['sid'] in (MIX,PLAIN) and b not in SOURCES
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
            if not total:raise RuntimeError('Unexpected empty partial identity')
            if (await dbs[i].series_shows.update_one({'_id':sid},{'$set':{'count':total}})).matched_count!=1:raise RuntimeError('Recount failed')
            if (await dbs[i].series_shows.find_one({'_id':sid}))['count']!=total:raise RuntimeError('Recount verification failed')
        await meta.update_one({'_id':JID},{'$set':{'status':'complete','completed':time.time()}})
        print('PARTIAL_APPLIED',json.dumps({'counts':j['counts'],'files':len(j['moves']),'media_deleted':0}),flush=True)

async def main():
    raw=Path('audit/candidate-mappings.json').read_bytes()
    prior=json.loads(raw)
    assert len(prior)==320
    r,=[x for x in prior if (x['source_sid'],x['target_sid'])==PV]
    assert r['status']=='unique_production_candidate' and r['source_files']==66
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ('SERIES_MONGO_URI','SERIES_MONGO_URI_2')]
    dbs=[c[os.getenv(k) or os.getenv('SERIES_DB') or 'seriesbot'] for c,k in zip(clients,('SERIES_DB','SERIES_DB_2'))]
    fdb=FederatedDB(*dbs)
    try:
        fp=hashlib.sha256(raw).hexdigest()
        status,n=await apply_group(fdb,dbs,r,fp,True)
        print('P_VALLEY_PREVIEW',status,n,flush=True)
        if status in ('eligible','already_complete'):
            status,n=await apply_group(fdb,dbs,r,fp,False)
            print('P_VALLEY_RESULT',status,n,flush=True)
        await apply_partial(fdb,dbs)
    finally:
        for c in clients:await c.close()
if __name__=='__main__':asyncio.run(main())
