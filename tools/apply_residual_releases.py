"""Final targeted release-level review and bounded identity-only corrections.

Only the audited sources are considered. No media deletion, no renumbering,
no inferred pack-to-episode conversion, and no blanket US/UK aliases.
"""
import asyncio,os,sys,json,hashlib,time,re
from pathlib import Path
from collections import Counter,defaultdict
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from tools.apply_year_consolidation import rows_for
from tools.apply_explicit_titles import apply_chunk, title_key
from tools.apply_remaining_verified import compatible_caption
from tools.trinity_office_audit import production
from tools.identity_audit import TMDB
from series_catalog import SeriesFile,duplicate_key,_strip_custom_promos
from series_parse import parse_series
from normalize import normalize

MIX='e8b2f8999b95'
SHAM='df7202768245'
OFF='e6427457497f'
SU='a9878dabd97e'
SK='f7aef4bb470f'
OU='52b9baa5fc35'
OK='63d010d5496c'
DELHI='847d6cb101b4'
DELHI22='29957a91e29f'
HOT='11722cee6300'
SOURCES={MIX,SHAM,OFF}
TARGETS={SU,SK,OU,OK,DELHI,DELHI22,HOT}

def slot(d):
    return d.get('season'),tuple(d.get('episodes') or [])
def eligible(d):
    return not any(d.get(x) for x in ('manual_title','adopted','special','absolute','part'))
def full_title(name):
    # Remove only the episode prefix and terminal media extension. Unlike the
    # earlier helper, retain apostrophes and support X / combined notation.
    m=re.match(r'(?i)^(?:the[ ._-]+office|shameless)[ ._-]+(?:s\d{1,3}[ ._-]*[ex]\d{1,4}(?:[ ._+\-]*e\d{1,4})*|\d{1,2}x\d{1,4})[ ._-]+(.+?)\.(?:mkv|mp4|avi)$',name)
    if not m:return ''
    tail=m[1]
    if re.search(r'(?i)\b(?:\d{3,4}p|x26[45]|web[ ._-]?dl|webrip|bluray|hdtv|br|archive_series|pahe)\b',tail):return ''
    return title_key(tail)
def provider_slots(prod,se):
    return {e for s,e in prod['episodes'] if s==se}
def title_matches(tm,prod,se,title):
    if not title:return False
    return title in {title_key(v[0]) for v in tm.season(prod['tmdb'],se).values()} and title in {title_key(v) for (s,e),v in prod['episodes'].items() if s==se}
def fingerprint(d,base):
    if not eligible(d) or d.get('kind')!='episode' or not d.get('size') or d['size']<=0:return None
    n=normalize(d.get('name'))
    if not n.startswith(base+' '):return None
    tail=n[len(base):].strip()
    tail=re.sub(r'^(?:(?:us|uk|2005|2001|2011|2004) )+','',tail)
    if not re.match(r'^s\d{1,3}e\d+',tail):return None
    if not re.search(r'\b(?:\d{3,4}p|x26[45]|hevc|web|webrip|bluray|hdtv|brrip)\b',tail):return None
    return (slot(d),tail,d['size'],str(d.get('ext') or '').lower(),str(d.get('resolution') or ''),str(d.get('codec') or ''))
def same_reading(d,p):
    return (p.kind,p.season,tuple(p.episodes),bool(p.special),bool(p.absolute),p.part)==(d.get('kind'),d.get('season'),tuple(d.get('episodes') or []),bool(d.get('special')),bool(d.get('absolute')),d.get('part'))

async def plan(dbs):
    tm=TMDB(os.environ['TMDB_READ_TOKEN'],280)
    prods={}
    for k,t,y,c,tid in [(SU,'Shameless',2011,'US',34307),(SK,'Shameless',2004,'GB',1906),(OU,'The Office',2005,'US',2316),(OK,'The Office',2001,'GB',2996)]:
        prods[k]=await asyncio.to_thread(production,tm,t,y,c)
        if prods[k]['tmdb']!=tid:raise RuntimeError('Provider identity changed')
    # Check provider title/year directly when TVmaze country labels are missing.
    # Search without country restriction, reject multiple exact-title matches.
    def provider(title,year):
        candidates={}
        for page in range(1,4):
            r=tm.get('search/tv',{'query':title,'first_air_date_year':year,'language':'en-US','include_adult':'false','page':page})
            if r.get('total_pages',1)>3:return None
            for x in r.get('results',[]):
                if normalize(x.get('name'))==normalize(title) and str(x.get('first_air_date') or '')[:4]==str(year):candidates[x['id']]=x
            if page>=r.get('total_pages',1):break
        if len(candidates)!=1:return None
        tid=next(iter(candidates))
        d=tm.get(f'tv/{tid}',{'language':'en-US'})
        if d.get('id')!=tid or normalize(d.get('name'))!=normalize(title):return None
        return {'tmdb':tid,'bounds':{s['season_number']:s.get('episode_count',0) for s in d.get('seasons',[]) if s.get('season_number',0)>0}}
    for k,t,y in [(DELHI,'Delhi Crime',2019),(HOT,'Too Hot to Handle',2020)]:
        try:
            d=await asyncio.to_thread(provider,t,y)
            if d:prods[k]=d
        except Exception as e:print('RESIDUAL_PROVIDER_HOLD',k,type(e).__name__,flush=True)
    settings=[await db.settings.find_one({'_id':'main'}) or {} for db in dbs]
    promos={x for cfg in settings for x in cfg.get('series_promos',[])}
    manual={x for cfg in settings for x in (cfg.get('manual_title_overrides') or {})}
    shows={}
    for i,d in await rows_for(dbs,'series_shows',{'_id':{'$in':list(SOURCES|TARGETS)}}):
        if d['_id'] in shows:raise RuntimeError('Duplicate physical show')
        shows[d['_id']]=[i,d]
    rows=await rows_for(dbs,'series_files',{'sid':{'$in':list(SOURCES|TARGETS)}})
    targets=defaultdict(set);slots=defaultdict(set);named=defaultdict(set)
    for _,d in rows:
        b=d['sid']
        if b not in TARGETS:continue
        slots[b].add(slot(d))
        if b in (SU,SK,OU,OK):
            base='the office' if b in (OU,OK) else 'shameless'
            sig=fingerprint(d,base)
            if sig:targets[b].add(sig)
    # Explicit destination IDs remain fixed. Confirm names/years live before writing.
    expected={SU:('shameless us',2011),SK:('shameless uk',None),OU:('the office us',2005),OK:('the office uk',None),DELHI:('delhi crime',None),DELHI22:('delhi crime',2022),HOT:('too hot to handle',None)}
    for b,(title,yr) in expected.items():
        if b not in shows or normalize(shows[b][1]['title'])!=title or shows[b][1].get('year')!=yr:raise RuntimeError('Destination changed '+b)
    moves=[];holds=Counter();counts=Counter()
    for i,d in rows:
        a=d['sid']
        if a not in SOURCES:continue
        name=d.get('name') or '';se,eps=slot(d)
        p=parse_series(_strip_custom_promos(name,promos));label=normalize(p.show)
        b=None;reason=''
        if not eligible(d) or a in manual or shows[a][1].get('manual_title'):
            holds[(a,'protected_or_nonstandard')]+=1;continue
        if a in (OFF,SHAM) and d.get('kind')=='episode' and same_reading(d,p) and label==('the office' if a==OFF else 'shameless') and p.year is None:
            choices=(OU,OK) if a==OFF else (SU,SK)
            base='the office' if a==OFF else 'shameless'
            sig=fingerprint(d,base)
            match=[x for x in choices if sig and sig in targets[x] and eps and all(e in provider_slots(prods[x],se) for e in eps)]
            title=full_title(name)
            title_match=[x for x in choices if title_matches(tm,prods[x],se,title) and eps and all(e in provider_slots(prods[x],se) for e in eps)]
            # Named titles may confirm a release order different from TMDB;
            # TVmaze must still contain the stored slots. Conflicting evidence holds.
            if len(title_match)==1 and (not match or match==title_match):
                b=title_match[0];reason='dual_provider_episode_title'
            elif len(match)==1 and not title_match and not title:
                b=match[0];reason='exact_release_fingerprint'
        elif a==MIX and d.get('kind')=='pack' and not eps and DELHI in prods and se in (1,2) and se in prods[DELHI]['bounds'] and re.match(r'(?i)^delhi[ ._-]+crime[ ._-]+(?:season[ ._-]+|s0*)'+str(se)+r'(?:[ ._-]|$)',name):
            if label=='delhi crime' and p.kind=='pack' and p.season==se and not p.episodes:
                b=DELHI22 if p.year==2022 and se==2 else DELHI if p.year is None or (p.year==2019 and se==1) else None
                reason='explicit_delhi_season_pack'
        elif a==MIX and HOT in prods and d.get('kind')=='episode' and se==2 and len(eps)==1 and re.fullmatch(r'(?i)S2-\s*'+str(eps[0])+r' Too Hot To Handle \[Dual\] \[720p\] @TVSeriesWalker\.mkv',name):
            if eps[0] in tm.season(prods[HOT]['tmdb'],2) and (se,eps) in slots[HOT]:
                b=HOT;reason='explicit_hot_title_and_slot'
        if not b or b in manual or shows[b][1].get('manual_title') or not compatible_caption(d,p,promos):
            holds[(a,'insufficient_or_conflicting_evidence')]+=1;continue
        if any([await db.series_show_aliases.find_one({'_id':{'$in':[a,b]}},{'_id':1}) for db in dbs]):
            holds[(a,'alias_protected')]+=1;continue
        t=shows[b][1];rec=replace(SeriesFile.from_doc(d),sid=b,show=t['title'],year=t.get('year'))
        moves.append({'cluster':i,'before':d,'after':{'sid':b,'show':t['title'],'year':t.get('year'),'dupe_key':duplicate_key(rec)},'reason':reason})
        counts[(a,b,reason)]+=1
    print('RESIDUAL_PREVIEW',json.dumps([{'source':a,'target':b,'reason':r,'files':n} for (a,b,r),n in sorted(counts.items())]),flush=True)
    print('RESIDUAL_HOLDS',json.dumps([{'sid':a,'reason':r,'files':n} for (a,r),n in sorted(holds.items())]),flush=True)
    return moves,shows

async def main():
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ('SERIES_MONGO_URI','SERIES_MONGO_URI_2')]
    dbs=[c[os.getenv(k) or os.getenv('SERIES_DB') or 'seriesbot'] for c,k in zip(clients,('SERIES_DB','SERIES_DB_2'))]
    try:
        fdb=FederatedDB(*dbs)
        moves,shows=await plan(dbs)
        for i in range(0,len(moves),20):
            chunk=moves[i:i+20];ids={m['before']['sid'] for m in chunk}|{m['after']['sid'] for m in chunk}
            key=hashlib.sha256(json.dumps(sorted(m['before']['_id'] for m in chunk)).encode()).hexdigest()[:20]
            j={'_id':'targeted179:residual:'+key,'status':'pending','moves':chunk,'shows':{k:shows[k] for k in ids},'counts':dict(Counter(m['reason'] for m in chunk)),'created':time.time()}
            await apply_chunk(fdb,dbs,j)
            await asyncio.sleep(5)
        print('RESIDUAL_COMPLETE',len(moves),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=='__main__':asyncio.run(main())
