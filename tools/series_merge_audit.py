"""Read-only audit of complete series repair journals against live files and TMDB."""
from __future__ import annotations
import asyncio,json,os,re,sys
from collections import Counter,defaultdict
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from fragment_repair import PREFIX,digest
from normalize import normalize
from series_catalog import _parse_series_text,alias_title_is_safe
from series_parse import VIDEO_EXTS
from series_metadata import registry
from mst3k_repair import evidence as mst3k_evidence

IDENTITY=('sid','show','year')
NUMBER=('season','episodes','kind')
EVIDENCE=('name','caption','ext',*NUMBER,'special','part','absolute')
TECH_TRAIL=re.compile(r'\b(?:19|20)\d{2}\s+(?:2160|1440|1080|720|576|540|480|360|240)p?$',re.I)

def values(doc,fields):
    return tuple((doc.get(k) or '') if k=='caption' else bool(doc.get(k)) if k in ('special','absolute') else doc.get(k) for k in fields)

def contains(text,word):
    return bool(normalize(word)) and (' '+normalize(word)+' ') in (' '+normalize(text)+' ')

def baseline(j,row,live,correction=None):
    b=row.get('before') or {};a=row.get('after_fields') or {};s=j.get('source_show') or {}
    if (j.get('status')!='complete' or j.get('group',{}).get('source_sid')!=b.get('sid')
        or s.get('_id')!=b.get('sid') or s.get('title')!=b.get('show')
        or s.get('year')!=b.get('year') or digest(b)!=row.get('before_sha256')
        or set(a)!={'sid','show','year','dupe_key'}):
        return 'archive_review'
    if len(live)!=1:return 'missing_or_duplicate_physical_file'
    d=live[0]
    if values(d,NUMBER)!=values(b,NUMBER):return 'number_changed'
    if a['show']=='CDL' and values(d,IDENTITY)==values(b,IDENTITY):
        return 'cdl_restored' if values(d,EVIDENCE)==values(b,EVIDENCE) else 'cdl_restored_evidence_changed'
    if (correction and a.get('show') in ('MoonShine 2021 540','MoonShine 2021 720')
        and correction.get('uid')==b.get('_id') and values(correction.get('before',{}),IDENTITY)==values(a,IDENTITY)
        and values(correction.get('after',{}),IDENTITY)==values(d,IDENTITY) and values(d,EVIDENCE)==values(b,EVIDENCE)
        and d.get('show')=='Moonshine' and d.get('year')==2021):return 'moonshine_corrected'
    if values(d,IDENTITY)!=values(a,IDENTITY):return 'identity_changed_since_archive'
    if values(d,EVIDENCE)!=values(b,EVIDENCE):return 'evidence_changed_since_archive'
    return None

def explicit_episode_label(b):
    """Use only a literal single-episode marker and the complete text before release tags."""
    name=str(b.get('name') or '')
    if b.get('kind')!='episode' or len(b.get('episodes') or [])!=1:return ''
    stem=name.rsplit('.',1)[0]
    markers=list(re.finditer(r'(?i)(?<![A-Za-z0-9])(?:S(\d{1,3})[ ._-]*E(\d{1,4})|(\d{1,3})x(\d{1,4}))(?!\d|[ ._-]*E\d)',stem))
    if len(markers)!=1:return ''
    m=markers[0];season=int(m.group(1) or m.group(3));episode=int(m.group(2) or m.group(4))
    if (season,episode)!=(b.get('season'),b['episodes'][0]):return ''
    tail=stem[m.end():].strip(' ._-')
    tail=re.split(r'(?i)(?:^|[ ._-])(?:\d{3,4}p|HDTV|WEB[ ._-]?(?:DL|RIP)|BluRay|HEVC|x26[45]|h26[45])(?:$|[ ._-])',tail,maxsplit=1)[0].strip(' ._-')
    return tail if len(normalize(tail))>=3 else ''

def full_label_matches(left,right):
    # Only full episode-label evidence may use compact punctuation equivalence.
    # Dated production matches and exact season/episode checks still apply.
    def compact(v):return ''.join(c for c in normalize(v) if c.isalnum())
    def variants(v):
        n=normalize(v)
        return {compact(n),compact(n[4:])} if n.startswith('the ') else {compact(n)}
    return bool(left and right and (variants(left)&variants(right))- {''})

def classify(b,a,cfg):
    """Evidence classification, never an automatic write recommendation."""
    title=a['show'];name=b.get('name') or '';ext=str(b.get('ext') or '').casefold()
    if not alias_title_is_safe(title,cfg.get('custom_promos') or []) or TECH_TRAIL.search(normalize(title)):
        return 'suspicious_destination_title',None
    if ext not in VIDEO_EXTS or name.rsplit('.',1)[-1].casefold()!=ext:return 'extension_review',None
    if any(b.get(k) for k in ('manual_title','adopted','special','part')):return 'protected_review',None
    if title=='MST3K' and mst3k_evidence(b,cfg) is None:return 'mst3k_feature_year_verified',None
    parse=lambda raw:_parse_series_text(raw,cfg.get('custom_promos') or [],rules=cfg.get('parser_rules'))
    p=parse(name);num=(b.get('season'),tuple(b.get('episodes') or ()),b.get('kind'))
    matches=lambda x:(x.season,x.episodes,x.kind)==num
    captions=[parse(line) for line in (b.get('caption') or '').splitlines() if line.strip()]
    cap=[c for c in captions if c.kind in ('episode','pack') and c.show]
    raw_label=explicit_episode_label(b)
    if any(not matches(c) or normalize(c.show)!=normalize(title) or c.year not in (None,a.get('year')) for c in cap):
        if raw_label and matches(p) and all(matches(c) and (a.get('year') is None or c.year in (None,a.get('year'))) and (normalize(c.show)==normalize(title) or full_label_matches(c.show,raw_label)) for c in cap) and (a.get('year') is None or p.year in (None,a.get('year'))):
            return 'episode_metadata_needed',('',raw_label)
        return 'caption_conflict_review',None
    if normalize(p.show)==normalize(title) and matches(p):
        if p.year is not None and p.year!=a.get('year'):
            if raw_label and a.get('year') is None:return 'episode_metadata_needed',('',raw_label)
            return 'year_conflict_review',None
        if b.get('year')!=a.get('year') and p.year!=a.get('year'):
            if raw_label and p.year is None:return 'episode_metadata_needed',('',raw_label)
            return 'year_review',None
        if contains(name,title) or (len(normalize(title))>=4 and cap):return 'filename_agreement',None
        if '…' in name and contains(name.replace('…',''),title):return 'ellipsis_title_agreement',None
        return 'parser_agreement_title_not_literal',None
    if cap and p.kind=='none' and (p.season,p.episodes)==num[:2]:return 'caption_agreement',None
    source=b.get('show') or ''
    candidate=p.ep_title if (p.season,p.episodes)==num[:2] else ''
    if not candidate and matches(p) and normalize(p.show)==normalize(source):candidate=source
    if not candidate and p.hint=='episode_title_only' and (p.season,p.episodes)==num[:2]:candidate=source
    if (candidate and normalize(candidate)!=normalize(title) and len(normalize(candidate))>=3
        and contains(name,candidate) and type(num[0]) is int and num[0]>0 and len(num[1])==1):
        return 'episode_metadata_needed',(candidate,raw_label) if raw_label and normalize(raw_label)!=normalize(candidate) else candidate
    return 'filename_title_or_number_review',None

class Provider:
    def __init__(self,api,seed):
        self.api=api;self.seed=seed;self.cache={};self.errors=0;self.observed=defaultdict(set)
    async def get(self,path,params):
        key=(path,tuple(sorted(params.items())))
        if key not in self.cache:
            async def fetch():
                if self.api.calls>=700:return None
                try:return await self.api.get(path,params)
                except Exception:
                    self.errors+=1;return None
            self.cache[key]=asyncio.create_task(fetch())
        return await self.cache[key]
    async def identities(self,a):
        title=a['show'];year=a.get('year');r=self.seed.get(a['sid'])
        if r and normalize(r.get('title'))==normalize(title) and r.get('year')==year:return [r['tmdb']]
        # M*A*S*H is a specific spelling, not a general punctuation-collapse rule.
        query='M*A*S*H' if normalize(title)=='mash' else title
        data=await self.get('search/tv',{'query':query,'language':'en-US','include_adult':'false',**({'first_air_date_year':year} if year else {})})
        if not data or data.get('total_pages',1)>1:return []
        accepted={normalize(title),normalize(query)}
        hits={x['id'] for x in data.get('results',[]) if type(x.get('id')) is int and not x.get('adult')
              and accepted.intersection((normalize(x.get('name')),normalize(x.get('original_name'))))
              and (year is None or str(x.get('first_air_date',''))[:4]==str(year))}
        return sorted(hits) if len(hits)<=5 else []
    async def check(self,a,b,label):
        candidate,full_label=label if isinstance(label,tuple) else (label,explicit_episode_label(b))
        ids=await self.identities(a)
        if not ids:return 'provider_identity_review',None
        successful=False;missing=False;matches=set()
        for tid in ids:
            returned=False
            for locale in ('en-US','es-ES','es-MX'):
                data=await self.get(f"tv/{tid}/season/{b['season']}",{'language':locale})
                if not data:continue
                returned=True;successful=True
                for ep in data.get('episodes',[]):
                    if ep.get('season_number')==b['season'] and ep.get('episode_number')==b['episodes'][0] and ep.get('name'):
                        self.observed[(a['sid'],b['season'],b['episodes'][0])].add(str(ep['name'])[:150])
                if any(ep.get('season_number')==b['season'] and ep.get('episode_number')==b['episodes'][0] and ((candidate and normalize(ep.get('name'))==normalize(candidate)) or full_label_matches(full_label,ep.get('name'))) for ep in data.get('episodes',[])):
                    matches.add(tid);break
            # For same-title candidates, missing seasons may indicate the
            # production simply lacks this season, but cannot prove it here.
            if not returned:missing=True
        if len(matches)>1:return 'provider_multiple_episode_matches',None
        if len(matches)==1:
            tid=next(iter(matches))
            if len(ids)==1:return 'provider_episode_agreement',tid
            if missing:return 'provider_unique_match_other_edition_unverified',tid
            return 'provider_unique_edition_episode_agreement',tid
        return ('provider_episode_review' if successful else 'provider_unavailable'),None

async def main():
    from pymongo import AsyncMongoClient
    import aiohttp
    from release_schedule import TMDB
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=60000) for k in ('SERIES_MONGO_URI','SERIES_MONGO_URI_2')]
    try:
        dbs=[c[os.getenv(k) or os.getenv('SERIES_DB') or 'seriesbot'] for c,k in zip(clients,('SERIES_DB','SERIES_DB_2'))]
        cfg={}
        for db in dbs:
            settings=await db.settings.find_one({'_id':'main'},{'custom_promos':1,'parser_rules':1}) or {}
            if settings.get('custom_promos') or settings.get('parser_rules'):cfg.update(settings)
        archives=[];groups=0;pending=0;corrections={}
        controls=[]
        for db in dbs:
            control=await db.series_maintenance.find_one({'_id':'moonshine-repair:20261225'})
            if control:controls.append(control)
        if len(controls)==1 and controls[0].get('status')=='complete':
            control=controls[0];plan=control.get('plan') or []
            if len(plan)==32 and digest(plan)==control.get('digest') and control.get('applied')==32:
                corrections={r['uid']:r for r in plan}
        for db in dbs:
            async for j in db.series_maintenance.find({'_id':{'$regex':'^'+PREFIX}}).limit(10001):
                groups+=1
                if groups>10000:raise ValueError('Journal group budget exceeded')
                if j.get('status')!='complete':pending+=1;continue
                for row in j.get('group',{}).get('rows',[]):
                    archives.append((j,row))
                    if len(archives)>25000:raise ValueError('Journal row budget exceeded')
        ids=sorted({r.get('before',{}).get('_id') for _,r in archives if r.get('before',{}).get('_id')})
        physical=defaultdict(list)
        projection={k:1 for k in ('_id',*IDENTITY,*EVIDENCE)}
        for i in range(0,len(ids),400):
            for db in dbs:
                async for d in db.series_files.find({'_id':{'$in':ids[i:i+400]}},projection):
                    physical[d['_id']].append(d)
        print('Journal groups',groups,'archived moves',len(archives),'physical IDs',len(ids),flush=True)
        targets=defaultdict(Counter);examples=defaultdict(list)
        def record(a,b,category):
            key=(a.get('show') or '(invalid)',a.get('year'),a.get('sid'))
            targets[key][category]+=1
            if category not in ('filename_agreement','provider_episode_agreement','cdl_restored','moonshine_corrected','mst3k_feature_year_verified','caption_agreement','ellipsis_title_agreement') and len(examples[category])<12:
                sample={'target':key[0],'source':b.get('show'),'name':str(b.get('name',''))[:160],'stored_year':b.get('year'),'target_year':a.get('year'),'season':b.get('season'),'episodes':b.get('episodes')}
                if category=='caption_conflict_review':
                    sample['parsed_captions']=[{'title':p.show,'year':p.year,'season':p.season,'episodes':p.episodes} for p in (_parse_series_text(line,cfg.get('custom_promos') or [],rules=cfg.get('parser_rules')) for line in (b.get('caption') or '').splitlines()) if p.kind in ('episode','pack') and p.show][:3]
                examples[category].append(sample)
        needs=[];matched_editions=defaultdict(Counter)
        for j,r in archives:
            a=r.get('after_fields') or {};b=r.get('before') or {}
            why=baseline(j,r,physical.get(b.get('_id'),[]),corrections.get(b.get('_id')))
            if why:record(a,b,why);continue
            why,label=classify(b,a,cfg)
            if label:needs.append((a,b,label))
            else:record(a,b,why)
        print('Exact episode evidence needed:',len(needs),flush=True)
        token=os.getenv('TMDB_READ_TOKEN');calls=0;errors=0
        if token and needs:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                api=TMDB(session,token);provider=Provider(api,registry())
                for i in range(0,len(needs),40):
                    batch=needs[i:i+40]
                    result=await asyncio.gather(*(provider.check(a,b,label) for a,b,label in batch))
                    for (a,b,_),(why,tid) in zip(batch,result):
                        record(a,b,why)
                        if why=='provider_episode_review' and examples[why] and examples[why][-1]['name']==str(b.get('name',''))[:160]:
                            examples[why][-1]['provider_episode_titles']=sorted(provider.observed.get((a['sid'],b['season'],b['episodes'][0]),[]))[:12]
                        if tid:matched_editions[(a['show'],a.get('year'))][tid]+=1
                calls=api.calls;errors=provider.errors
        else:
            for a,b,_ in needs:record(a,b,'provider_unavailable')
        totals=Counter()
        for v in targets.values():totals.update(v)
        rows=sorted([{'title':k[0],'year':k[1],'counts':dict(v),'moves':sum(v.values())} for k,v in targets.items()],key=lambda x:(-x['moves'],x['title']))
        summary={'journal_groups':groups,'incomplete_groups':pending,'journal_moves':len(archives),'unique_file_ids':len(ids),'targets':len(rows),'counts':dict(totals),'tmdb_requests':calls,'tmdb_errors':errors,'catalogue_writes':0}
        print('MERGE_AUDIT_SUMMARY',json.dumps(summary,ensure_ascii=False),flush=True)
        for row in rows:
            if row['moves']>=10 or 'suspicious_destination_title' in row['counts']:print('MERGE_AUDIT_TARGET',json.dumps(row,ensure_ascii=False),flush=True)
        for (title,year),matches in sorted(matched_editions.items(),key=lambda kv:kv[0][0]):
            if title in ('MASH','MacGyver','Lost in Space') or len(matches)>1:print('MERGE_AUDIT_EDITIONS',json.dumps({'title':title,'year':year,'tmdb_episode_matches':dict(matches)}),flush=True)
        for reason,items in examples.items():print('MERGE_AUDIT_EXAMPLES',json.dumps({'reason':reason,'items':items},ensure_ascii=False),flush=True)
        Path('merge-audit-summary.json').write_text(json.dumps({'summary':summary,'targets':rows,'examples':examples},ensure_ascii=False,indent=2))
    finally:
        for c in clients:await c.close()

if __name__=='__main__':asyncio.run(main())
