"""Move explicitly labelled remaining records without re-numbering releases.
Provider calls and full preimage collection happen before reserving writes.
Only small, journaled batches are applied. No media deletions.
"""
import asyncio,os,sys,json,time,re,hashlib
from pathlib import Path
from collections import Counter,defaultdict
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from bson import BSON
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from tools.apply_year_consolidation import rows_for
from tools.apply_protected_years import apply_group
from tools.preview_year_consolidation import digest
from tools.trinity_office_audit import production,compatible,episode_title
from tools.identity_audit import TMDB
from tools.apply_remaining_verified import compatible_caption
from series_catalog import SeriesFile,duplicate_key,_strip_custom_promos
from series_parse import parse_series
from normalize import normalize
from alias_integrity import ACTIVE_KEY

MIX='e8b2f8999b95'
PLAIN='df7202768245'
OFFICE='e6427457497f'
OFFICE_OLD='847e9dc09f9f'
OFFICE_US='52b9baa5fc35'
OFFICE_UK='63d010d5496c'
US='a9878dabd97e'
SOURCES={MIX,PLAIN,OFFICE,OFFICE_OLD}
# Exact live identities, not fuzzy destinations.
TARGETS={US,OFFICE_US,OFFICE_UK,'847d6cb101b4','8f2e48f71164','11722cee6300'}
PREFIX='targeted179:explicit-titles:'

def title_key(s):
    s=re.sub(r'(?i)\s*(?:\(\s*[12]\s*\)|\b(?:part|pt)\s*[12])\s*

def named_suffix(name):
    m=re.search(r'(?i)(?<![A-Za-z0-9])s\d{1,3}[ ._-]*e\d{1,4}(?:(?:[ ._+\-]*e)\d{1,4})*',name)
    if not m:return ''
    tail=name[m.end():].strip(' ._-')
    tail=re.split(r'(?i)(?:^|[ ._(-])(?:\d{3,4}p|4k|bluray|web[ ._-]?(?:dl|rip)|hdtv|dvdrip|x26[45]|h26[45]|hevc|mkv|mp4)(?:[ ._)-]|$)',tail,maxsplit=1)[0]
    tail=re.sub(r'(?i)[ ._-]+(?:part|pt)[ ._-]+[12](?:[ ._+-]+(?:part|pt)[ ._-]+[12])?$','',tail)
    return title_key(tail)

def same_title_in_season(tm,prod,se,title):
    if not title:return False
    t=[title_key(x[0]) for x in tm.season(prod['tmdb'],se).values()]
    v=[title_key(x) for (s,e),x in prod['episodes'].items() if s==se]
    return title in t and title in v

def explicit_office(name,se,eps):
    m=re.match(r'(?i)^the[ ._-]+office[ ._-]+us[ ._-]+s(\d{1,2})e(\d{1,2})(?:e(\d{1,2}))?[ ._-]',name)
    return bool(m and int(m[1])==se and [int(x) for x in m.groups()[1:] if x]==eps)

def brew_shameless(name,se,eps):
    m=re.fullmatch(r'(?i)@brewfiles[ ._-]+s(\d{1,2})e(\d{1,2})[ ._-]+shameless[ ._-]+us\.(?:mkv|mp4)',name)
    return bool(m and int(m[1])==se and [int(m[2])]==eps)

async def plan(dbs):
    tm=TMDB(os.environ['TMDB_READ_TOKEN'],250)
    prods={}
    for k,t,y,c in [('su','Shameless',2011,'US'),('sk','Shameless',2004,'GB'),('ou','The Office',2005,'US'),('ok','The Office',2001,'GB'),('delhi','Delhi Crime',2019,'IN'),('hospital','Hospital Playlist',2020,'KR'),('hot','Too Hot to Handle',2020,'US')]:
        try:prods[k]=await asyncio.to_thread(production,tm,t,y,c)
        except Exception as e:print('EXPLICIT_PROVIDER_HOLD',k,type(e).__name__,flush=True)
    for k,i in [('su',34307),('sk',1906),('ou',2316),('ok',2996)]:
        if k in prods and prods[k]['tmdb']!=i:raise RuntimeError('Provider identity changed')
    cfg=[await db.settings.find_one({'_id':'main'}) or {} for db in dbs]
    promos=set(x for c in cfg for x in c.get('series_promos',[]))
    manual=set(x for c in cfg for x in (c.get('manual_title_overrides') or {}))
    shows={}
    for i,d in await rows_for(dbs,'series_shows',{'_id':{'$in':list(SOURCES|TARGETS)}}):
        if d['_id'] in shows:raise RuntimeError('Duplicate show')
        shows[d['_id']]=[i,d]
    if not {MIX,PLAIN,OFFICE,US,OFFICE_US,OFFICE_UK}.issubset(shows):raise RuntimeError('Show set changed')
    all_rows=await rows_for(dbs,'series_files',{'sid':{'$in':list(SOURCES|TARGETS)}})
    slots=defaultdict(set)
    for _,d in all_rows:
        slots[d['sid']].add((d.get('kind'),d.get('season'),tuple(d.get('episodes') or [])))
    # Whole identity proof for 15 explicit US release-numbering variants.
    office_rows=[(i,d) for i,d in all_rows if d['sid']==OFFICE_OLD]
    whole=None
    if office_rows and OFFICE_OLD in shows and 'ou' in prods and 'ok' in prods:
        assert len(office_rows)<=15
        valid=True
        anchored=set()
        for _,d in office_rows:
            n=d.get('name') or '';se=d.get('season');ep=d.get('episodes') or []
            title=named_suffix(n)
            if explicit_office(n,se,ep) and same_title_in_season(tm,prods['ou'],se,title) and not same_title_in_season(tm,prods['ok'],se,title):
                anchored.add((se,tuple(ep)))
        for _,d in office_rows:
            n=d.get('name') or '';se=d.get('season');ep=d.get('episodes') or []
            p=parse_series(_strip_custom_promos(n,promos))
            if not explicit_office(n,se,ep) or d.get('kind')!='episode' or d.get('adopted') or d.get('manual_title') or d.get('special') or d.get('absolute') or not ep or se not in prods['ou']['bounds'] or max(ep)>prods['ou']['bounds'][se]+4 or not compatible_caption(d,p,promos):
                valid=False;break
        if len(anchored)<4 or len({se for se,_ in anchored})<3:valid=False
        seed=json.loads(Path('metadata/series-metadata.json').read_text())['entries']
        if OFFICE_OLD in seed or seed.get(OFFICE_US,{}).get('tmdb')!=2316:valid=False
        if valid:
            snap={k:[{'cluster':i,'uid':d['_id'],'sha256':digest(d)} for i,d in all_rows if d['sid']==k] for k in (OFFICE_OLD,OFFICE_US)}
            whole={'source_sid':OFFICE_OLD,'target_sid':OFFICE_US,'tmdb_id':2316,'source_files':len(office_rows),'snapshot':snap,'status':'explicit_office_variants'}
        print('OFFICE_WHOLE_PREVIEW',bool(whole),len(office_rows),len(anchored),flush=True)
    moves=[];counts=Counter();holds=Counter()
    for i,d in all_rows:
        a=d['sid']
        if a not in (MIX,PLAIN,OFFICE):continue
        n=d.get('name') or '';se=d.get('season');ep=d.get('episodes') or [];k=d.get('kind')
        p=parse_series(_strip_custom_promos(n,promos));label=normalize(p.show)
        b=None;reason=''
        if d.get('adopted') or d.get('manual_title') or d.get('special') or d.get('absolute') or d.get('part') or a in manual:
            holds[(a,'protected')]+=1;continue
        if a==MIX and 'su' in prods and k=='episode' and brew_shameless(n,se,ep) and compatible(prods['su'],se,ep):
            b=US;reason='explicit_brewfiles_us'
        elif a==MIX and 'su' in prods and k=='pack' and se==0 and not ep and re.fullmatch(r'(?i)@brewfiles shameless us complete\.zip',n):
            b=US;reason='explicit_series_pack'
        elif a==MIX and label=='delhi crime' and 'delhi' in prods and k=='pack' and se in prods['delhi']['bounds'] and re.match(r'(?i)^delhi[ ._-]+crime[ ._-]+(?:season[ ._-]+|s0*)'+str(se)+r'(?:[ ._-]|$)',n):
            b='847d6cb101b4';reason='delhi_explicit_season_pack'
        elif a==MIX and label=='hospital playlist' and 'hospital' in prods and k=='episode' and se==1 and compatible(prods['hospital'],se,ep):
            b='8f2e48f71164';reason='hospital_first_season'
        elif a==MIX and 'hot' in prods and k=='episode' and se==2 and len(ep)==1 and re.fullmatch(r'(?i)S2-\s*'+str(ep[0])+r' Too Hot To Handle \[Dual\] \[720p\] @TVSeriesWalker\.mkv',n) and compatible(prods['hot'],se,ep):
            b='11722cee6300';reason='explicit_hot_season'
        elif a==PLAIN and 'su' in prods and 'sk' in prods and label=='shameless' and k=='episode' and p.season==se and list(p.episodes)==ep and len(ep)==1:
            title=named_suffix(n) or title_key(episode_title(n,p))
            if same_title_in_season(tm,prods['su'],se,title) and not same_title_in_season(tm,prods['sk'],se,title) and compatible(prods['su'],se,ep):
                b=US;reason='unique_us_episode_title'
        elif a==OFFICE and 'ou' in prods and 'ok' in prods and label=='the office' and k=='episode' and p.season==se and list(p.episodes)==ep and p.year in (None,2001,2005):
            title=named_suffix(n)
            u=any(same_title_in_season(tm,prods['ou'],x,title) for x in [se])
            v=any(same_title_in_season(tm,prods['ok'],x,title) for x in [se])
            if u and not v and p.year in (None,2005):b=OFFICE_US;reason='unique_us_season_title'
            elif v and not u and p.year in (None,2001):b=OFFICE_UK;reason='unique_uk_season_title'
        if not b or b not in shows or b in manual or shows[b][1].get('manual_title') or not compatible_caption(d,p,promos) or (b==US and label not in ('shameless','shameless us','') and reason not in ('explicit_brewfiles_us','explicit_series_pack')):
            holds[(a,'insufficient_or_conflicting_evidence')]+=1;continue
        if k=='episode' and b not in (OFFICE_US,OFFICE_UK) and (k,se,tuple(ep)) not in slots[b]:
            holds[(a,'no_existing_episode_slot')]+=1;continue
        if reason not in ('explicit_brewfiles_us','explicit_series_pack','explicit_hot_season') and (p.kind,p.season,list(p.episodes))!=(k,se,ep):
            holds[(a,'parser_slot_conflict')]+=1;continue
        if any([await db.series_show_aliases.find_one({'_id':{'$in':[a,b]}},{'_id':1}) for db in dbs]):
            holds[(a,'alias_protected')]+=1;continue
        t=shows[b][1]
        if reason in ('delhi_explicit_season_pack','hospital_first_season','explicit_hot_season') and normalize(t['title'])!={'delhi_explicit_season_pack':'delhi crime','hospital_first_season':'hospital playlist','explicit_hot_season':'too hot to handle'}[reason]:raise RuntimeError('Destination title changed')
        if b in (US,OFFICE_US) and t.get('year')!=(2011 if b==US else 2005):raise RuntimeError('Canonical year changed')
        rec=replace(SeriesFile.from_doc(d),sid=b,show=t['title'],year=t.get('year'))
        moves.append({'cluster':i,'before':d,'after':{'sid':b,'show':t['title'],'year':t.get('year'),'dupe_key':duplicate_key(rec)},'reason':reason})
        counts[reason]+=1
    print('EXPLICIT_PREVIEW',json.dumps(dict(counts)),flush=True)
    print('EXPLICIT_HOLDS',json.dumps([{'sid':a,'reason':r,'files':n} for (a,r),n in sorted(holds.items())]),flush=True)
    return whole,moves,shows
async def apply_chunk(fdb,dbs,j):
    meta=dbs[1].series_maintenance
    jid=j['_id']
    async with fdb.catalogue_write('targeted179.explicit_titles'):
        if any([await db.series_maintenance.find_one({'_id':ACTIVE_KEY}) for db in dbs]):raise RuntimeError('Alias quarantine active')
        existing=await meta.find_one({'_id':jid})
        if existing and existing['status']=='complete':
            print('PARTIAL_ALREADY_COMPLETE',json.dumps(existing['counts']),flush=True);return
        if existing:
            if existing['moves']!=j['moves']:raise RuntimeError('Journal conflicts with current plan')
            j=existing
        else:
            if not j['moves']:return
            if len(BSON.encode(j))>8_000_000:raise RuntimeError('Journal size bound')
            await meta.insert_one(j)
            if await meta.find_one({'_id':jid})!=j:raise RuntimeError('Journal not persisted')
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
        await meta.update_one({'_id':jid},{'$set':{'status':'complete','completed':time.time()}})
        print('PARTIAL_APPLIED',json.dumps({'counts':j['counts'],'files':len(j['moves']),'media_deleted':0}),flush=True)

async def main():
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ('SERIES_MONGO_URI','SERIES_MONGO_URI_2')]
    dbs=[c[os.getenv(k) or os.getenv('SERIES_DB') or 'seriesbot'] for c,k in zip(clients,('SERIES_DB','SERIES_DB_2'))]
    try:
        fdb=FederatedDB(*dbs)
        whole,moves,shows=await plan(dbs)
        if whole:
            fp=hashlib.sha256(json.dumps(whole,sort_keys=True).encode()).hexdigest()
            status,n=await apply_group(fdb,dbs,whole,fp,False)
            print('OFFICE_WHOLE_RESULT',status,n,flush=True)
            await asyncio.sleep(5)
        for i in range(0,len(moves),20):
            chunk=moves[i:i+20];ids={m['before']['sid'] for m in chunk}|{m['after']['sid'] for m in chunk}
            key=hashlib.sha256(json.dumps(sorted(m['before']['_id'] for m in chunk)).encode()).hexdigest()[:20]
            j={'_id':PREFIX+key,'status':'pending','moves':chunk,'shows':{k:shows[k] for k in ids},'counts':dict(Counter(m['reason'] for m in chunk)),'created':time.time()}
            await apply_chunk(fdb,dbs,j)
            await asyncio.sleep(5)
        print('EXPLICIT_REPAIR_COMPLETE',len(moves),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=='__main__':asyncio.run(main())
,'',str(s or ''))
    return re.sub(r'\s+','',normalize(s))

def named_suffix(name):
    m=re.search(r'(?i)(?<![A-Za-z0-9])s\d{1,3}[ ._-]*e\d{1,4}(?:(?:[ ._+\-]*e)\d{1,4})*',name)
    if not m:return ''
    tail=name[m.end():].strip(' ._-')
    tail=re.split(r'(?i)(?:^|[ ._(-])(?:\d{3,4}p|4k|bluray|web[ ._-]?(?:dl|rip)|hdtv|dvdrip|x26[45]|h26[45]|hevc|mkv|mp4)(?:[ ._)-]|$)',tail,maxsplit=1)[0]
    tail=re.sub(r'(?i)[ ._-]+(?:part|pt)[ ._-]+[12](?:[ ._+-]+(?:part|pt)[ ._-]+[12])?$','',tail)
    return title_key(tail)

def same_title_in_season(tm,prod,se,title):
    if not title:return False
    t=[title_key(x[0]) for x in tm.season(prod['tmdb'],se).values()]
    v=[title_key(x) for (s,e),x in prod['episodes'].items() if s==se]
    return title in t and title in v

def explicit_office(name,se,eps):
    m=re.match(r'(?i)^the[ ._-]+office[ ._-]+us[ ._-]+s(\d{1,2})e(\d{1,2})(?:e(\d{1,2}))?[ ._-]',name)
    return bool(m and int(m[1])==se and [int(x) for x in m.groups()[1:] if x]==eps)

def brew_shameless(name,se,eps):
    m=re.fullmatch(r'(?i)@brewfiles[ ._-]+s(\d{1,2})e(\d{1,2})[ ._-]+shameless[ ._-]+us\.(?:mkv|mp4)',name)
    return bool(m and int(m[1])==se and [int(m[2])]==eps)

async def plan(dbs):
    tm=TMDB(os.environ['TMDB_READ_TOKEN'],250)
    prods={}
    for k,t,y,c in [('su','Shameless',2011,'US'),('sk','Shameless',2004,'GB'),('ou','The Office',2005,'US'),('ok','The Office',2001,'GB'),('delhi','Delhi Crime',2019,'IN'),('hospital','Hospital Playlist',2020,'KR'),('hot','Too Hot to Handle',2020,'US')]:
        try:prods[k]=await asyncio.to_thread(production,tm,t,y,c)
        except Exception as e:print('EXPLICIT_PROVIDER_HOLD',k,type(e).__name__,flush=True)
    for k,i in [('su',34307),('sk',1906),('ou',2316),('ok',2996)]:
        if k in prods and prods[k]['tmdb']!=i:raise RuntimeError('Provider identity changed')
    cfg=[await db.settings.find_one({'_id':'main'}) or {} for db in dbs]
    promos=set(x for c in cfg for x in c.get('series_promos',[]))
    manual=set(x for c in cfg for x in (c.get('manual_title_overrides') or {}))
    shows={}
    for i,d in await rows_for(dbs,'series_shows',{'_id':{'$in':list(SOURCES|TARGETS)}}):
        if d['_id'] in shows:raise RuntimeError('Duplicate show')
        shows[d['_id']]=[i,d]
    if not {MIX,PLAIN,OFFICE,US,OFFICE_US,OFFICE_UK}.issubset(shows):raise RuntimeError('Show set changed')
    all_rows=await rows_for(dbs,'series_files',{'sid':{'$in':list(SOURCES|TARGETS)}})
    slots=defaultdict(set)
    for _,d in all_rows:
        slots[d['sid']].add((d.get('kind'),d.get('season'),tuple(d.get('episodes') or [])))
    # Whole identity proof for 15 explicit US release-numbering variants.
    office_rows=[(i,d) for i,d in all_rows if d['sid']==OFFICE_OLD]
    whole=None
    if office_rows and OFFICE_OLD in shows and 'ou' in prods and 'ok' in prods:
        assert len(office_rows)<=15
        valid=True
        anchored=set()
        for _,d in office_rows:
            n=d.get('name') or '';se=d.get('season');ep=d.get('episodes') or []
            title=named_suffix(n)
            if explicit_office(n,se,ep) and same_title_in_season(tm,prods['ou'],se,title) and not same_title_in_season(tm,prods['ok'],se,title):
                anchored.add((se,tuple(ep)))
        for _,d in office_rows:
            n=d.get('name') or '';se=d.get('season');ep=d.get('episodes') or []
            p=parse_series(_strip_custom_promos(n,promos))
            if not explicit_office(n,se,ep) or d.get('kind')!='episode' or d.get('adopted') or d.get('manual_title') or d.get('special') or d.get('absolute') or (se,tuple(ep)) not in anchored or not compatible_caption(d,p,promos):
                valid=False;break
        seed=json.loads(Path('metadata/series-metadata.json').read_text())['entries']
        if OFFICE_OLD in seed or seed.get(OFFICE_US,{}).get('tmdb')!=2316:valid=False
        if valid:
            snap={k:[{'cluster':i,'uid':d['_id'],'sha256':digest(d)} for i,d in all_rows if d['sid']==k] for k in (OFFICE_OLD,OFFICE_US)}
            whole={'source_sid':OFFICE_OLD,'target_sid':OFFICE_US,'tmdb_id':2316,'source_files':len(office_rows),'snapshot':snap,'status':'explicit_office_variants'}
        print('OFFICE_WHOLE_PREVIEW',bool(whole),len(office_rows),len(anchored),flush=True)
    moves=[];counts=Counter();holds=Counter()
    for i,d in all_rows:
        a=d['sid']
        if a not in (MIX,PLAIN,OFFICE):continue
        n=d.get('name') or '';se=d.get('season');ep=d.get('episodes') or [];k=d.get('kind')
        p=parse_series(_strip_custom_promos(n,promos));label=normalize(p.show)
        b=None;reason=''
        if d.get('adopted') or d.get('manual_title') or d.get('special') or d.get('absolute') or d.get('part') or a in manual:
            holds[(a,'protected')]+=1;continue
        if a==MIX and 'su' in prods and k=='episode' and brew_shameless(n,se,ep) and compatible(prods['su'],se,ep):
            b=US;reason='explicit_brewfiles_us'
        elif a==MIX and 'su' in prods and k=='pack' and se==0 and not ep and re.fullmatch(r'(?i)@brewfiles shameless us complete\.zip',n):
            b=US;reason='explicit_series_pack'
        elif a==MIX and label=='delhi crime' and 'delhi' in prods and k=='pack' and se in prods['delhi']['bounds'] and re.match(r'(?i)^delhi[ ._-]+crime[ ._-]+(?:season[ ._-]+|s0*)'+str(se)+r'(?:[ ._-]|$)',n):
            b='847d6cb101b4';reason='delhi_explicit_season_pack'
        elif a==MIX and label=='hospital playlist' and 'hospital' in prods and k=='episode' and se==1 and compatible(prods['hospital'],se,ep):
            b='8f2e48f71164';reason='hospital_first_season'
        elif a==MIX and 'hot' in prods and k=='episode' and se==2 and len(ep)==1 and re.fullmatch(r'(?i)S2-\s*'+str(ep[0])+r' Too Hot To Handle \[Dual\] \[720p\] @TVSeriesWalker\.mkv',n) and compatible(prods['hot'],se,ep):
            b='11722cee6300';reason='explicit_hot_season'
        elif a==PLAIN and 'su' in prods and 'sk' in prods and label=='shameless' and k=='episode' and p.season==se and list(p.episodes)==ep and len(ep)==1:
            title=named_suffix(n) or title_key(episode_title(n,p))
            if same_title_in_season(tm,prods['su'],se,title) and not same_title_in_season(tm,prods['sk'],se,title) and compatible(prods['su'],se,ep):
                b=US;reason='unique_us_episode_title'
        elif a==OFFICE and 'ou' in prods and 'ok' in prods and label=='the office' and k=='episode' and p.season==se and list(p.episodes)==ep and p.year in (None,2001,2005):
            title=named_suffix(n)
            u=any(same_title_in_season(tm,prods['ou'],x,title) for x in [se])
            v=any(same_title_in_season(tm,prods['ok'],x,title) for x in [se])
            if u and not v and p.year in (None,2005):b=OFFICE_US;reason='unique_us_season_title'
            elif v and not u and p.year in (None,2001):b=OFFICE_UK;reason='unique_uk_season_title'
        if not b or b not in shows or b in manual or shows[b][1].get('manual_title') or not compatible_caption(d,p,promos):
            holds[(a,'insufficient_or_conflicting_evidence')]+=1;continue
        if k=='episode' and b not in (OFFICE_US,OFFICE_UK) and (k,se,tuple(ep)) not in slots[b]:
            holds[(a,'no_existing_episode_slot')]+=1;continue
        if reason not in ('explicit_brewfiles_us','explicit_series_pack','explicit_hot_season') and (p.kind,p.season,list(p.episodes))!=(k,se,ep):
            holds[(a,'parser_slot_conflict')]+=1;continue
        if any([await db.series_show_aliases.find_one({'_id':{'$in':[a,b]}},{'_id':1}) for db in dbs]):
            holds[(a,'alias_protected')]+=1;continue
        t=shows[b][1]
        rec=replace(SeriesFile.from_doc(d),sid=b,show=t['title'],year=t.get('year'))
        moves.append({'cluster':i,'before':d,'after':{'sid':b,'show':t['title'],'year':t.get('year'),'dupe_key':duplicate_key(rec)},'reason':reason})
        counts[reason]+=1
    print('EXPLICIT_PREVIEW',json.dumps(dict(counts)),flush=True)
    print('EXPLICIT_HOLDS',json.dumps([{'sid':a,'reason':r,'files':n} for (a,r),n in sorted(holds.items())]),flush=True)
    return whole,moves,shows
async def apply_chunk(fdb,dbs,j):
    meta=dbs[1].series_maintenance
    jid=j['_id']
    async with fdb.catalogue_write('targeted179.explicit_titles'):
        if any([await db.series_maintenance.find_one({'_id':ACTIVE_KEY}) for db in dbs]):raise RuntimeError('Alias quarantine active')
        existing=await meta.find_one({'_id':jid})
        if existing and existing['status']=='complete':
            print('PARTIAL_ALREADY_COMPLETE',json.dumps(existing['counts']),flush=True);return
        if existing:
            if existing['moves']!=j['moves']:raise RuntimeError('Journal conflicts with current plan')
            j=existing
        else:
            if not j['moves']:return
            if len(BSON.encode(j))>8_000_000:raise RuntimeError('Journal size bound')
            await meta.insert_one(j)
            if await meta.find_one({'_id':jid})!=j:raise RuntimeError('Journal not persisted')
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
        await meta.update_one({'_id':jid},{'$set':{'status':'complete','completed':time.time()}})
        print('PARTIAL_APPLIED',json.dumps({'counts':j['counts'],'files':len(j['moves']),'media_deleted':0}),flush=True)

async def main():
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ('SERIES_MONGO_URI','SERIES_MONGO_URI_2')]
    dbs=[c[os.getenv(k) or os.getenv('SERIES_DB') or 'seriesbot'] for c,k in zip(clients,('SERIES_DB','SERIES_DB_2'))]
    try:
        fdb=FederatedDB(*dbs)
        whole,moves,shows=await plan(dbs)
        if whole:
            fp=hashlib.sha256(json.dumps(whole,sort_keys=True).encode()).hexdigest()
            status,n=await apply_group(fdb,dbs,whole,fp,False)
            print('OFFICE_WHOLE_RESULT',status,n,flush=True)
            await asyncio.sleep(5)
        for i in range(0,len(moves),20):
            chunk=moves[i:i+20];ids={m['before']['sid'] for m in chunk}|{m['after']['sid'] for m in chunk}
            key=hashlib.sha256(json.dumps(sorted(m['before']['_id'] for m in chunk)).encode()).hexdigest()[:20]
            j={'_id':PREFIX+key,'status':'pending','moves':chunk,'shows':{k:shows[k] for k in ids},'counts':dict(Counter(m['reason'] for m in chunk)),'created':time.time()}
            await apply_chunk(fdb,dbs,j)
            await asyncio.sleep(5)
        print('EXPLICIT_REPAIR_COMPLETE',len(moves),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=='__main__':asyncio.run(main())
