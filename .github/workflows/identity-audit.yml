#!/usr/bin/env python3
"""Off-host, read-only federated catalogue audit. Never updates Mongo or Koyeb.

TMDB metadata is fetched only for candidate groups. Strong suggested mappings
require independent exact episode-title evidence from BOTH catalogue identities.
The output manifest is inert until deliberately installed by the operator.
"""
from __future__ import annotations
import argparse, collections, json, os, re, sys, time, urllib.request, urllib.parse, urllib.error
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from normalize import normalize
from identity175 import sid, read_manifest, MAX_MAP
from series_parse import parse_series

EP=re.compile(r'(?i)(?<![a-z0-9])S\d{1,2}[ ._-]*E\d{1,4}(?=[ ._-])')
TECH=re.compile(r'(?i)(?:^|[ ._-])(?:\d{3,4}p|[xh]26[45]|HEVC|WEB(?:[ ._-]?DL|Rip)?|BluRay|HDTV|DVD(?:Rip)?|AAC|DDP|NF|AMZN|10bit|8bit|PSA|Pahe|MeGusta|RARBG)(?=$|[ ._-])')
COMMON={'the','a','an','my','your','our','in','of','on','and','to','new','old','love','star','world','end','part','season','series','collection','special','us','uk','au','kr','jp','tv','show','episode','movie','with','for','from','all','one','two','three','is','it','no','i','you','he','she','they','we','this','that','life','what','when','where','who','how','why','family','little','big','good','bad','night','day','last','first','great','super','secret','true','dark','red','black','white','blue','story','stories','live','kids','extra','specials','returns','reboot'}


def promo_candidates(shows):
    """Discover recurring edge words/phrases attached to multiple existing titles.
    These are candidates, not a global deletion list."""
    known=collections.defaultdict(list)
    for d in shows: known[normalize(d['title'])].append(d)
    groups=collections.defaultdict(dict)
    for d in shows:
        words=normalize(d['title']).split()
        for n in range(1,min(4,len(words)-1)):
            for edge,promo,base in [('prefix',' '.join(words[:n]),' '.join(words[n:])),('suffix',' '.join(words[-n:]),' '.join(words[:-n]))]:
                if promo in COMMON or all(w in COMMON for w in promo.split()) or len(base)<4: continue
                parents=[r for r in known.get(base,[]) if r['_id']!=d['_id'] and (d.get('year') is None or r.get('year') in (None,d['year']))]
                if len(parents)!=1: continue
                groups[(edge,promo)][base]={'stored_title':d['title'],'stored_sid':d['_id'],'candidate_parent':parents[0]['title'],'parent_sid':parents[0]['_id']}
    return [{'edge':e,'token':p,'independent_parents':len(v),'examples':list(v.values())[:10], 'status':'review_only'} for (e,p),v in sorted(groups.items(),key=lambda x:(-len(x[1]),x[0])) if len(v)>=3][:300]


def exact_groups(shows):
    g=collections.defaultdict(dict)
    for d in shows: g[normalize(d['title'])][d['_id']]=d
    return sorted([(k,list(v.values())) for k,v in g.items() if len(v)>1 and len({x.get('year') for x in v.values()})>1],key=lambda x:x[0])


def episode_evidence(doc, title, year):
    n=doc.get('name') or ''; p=parse_series(n)
    if p.kind!='episode' or p.season<=0 or len(p.episodes)!=1 or normalize(p.show)!=normalize(title): return None
    if p.year and year and p.year!=year: return None
    if p.season!=doc.get('season') or list(p.episodes)!=doc.get('episodes'): return None
    m=EP.search(n)
    if not m or m.start()==0: return None
    tail=re.sub(r'\.(mkv|mp4|avi|flv|webm)$','',n[m.end():],flags=re.I).strip(' ._-')
    tail=TECH.split(tail,maxsplit=1)[0]; tail=re.sub(r'\[[^\]]*\]|@\w+','',tail)
    t=normalize(tail)
    if len(t)<5 or len(t.split())<1 or re.fullmatch(r'\d+|episode \d+|part \d+',t): return None
    return p.season,p.episodes[0],t


class TMDB:
    def __init__(self,token,budget): self.token=token; self.budget=budget; self.calls=0; self.cache={}
    def get(self,path,params=None):
        if self.calls>=self.budget: raise RuntimeError('TMDB request budget reached')
        self.calls+=1; time.sleep(.25)
        url='https://api.themoviedb.org/3/'+path+'?'+urllib.parse.urlencode(params or {})
        req=urllib.request.Request(url,headers={'Authorization':'Bearer '+self.token,'Accept':'application/json'})
        with urllib.request.urlopen(req,timeout=15) as r:
            raw=r.read(2*1024*1024+1)
            if len(raw)>2*1024*1024: raise RuntimeError('TMDB response exceeds limit')
            return json.loads(raw)
    def search(self,title):
        found=[]; page=1
        while page<=3:
            r=self.get('search/tv',{'query':title,'language':'en-US','include_adult':'false','page':page})
            if r.get('total_pages',1)>3: return None
            found.extend(x for x in r.get('results',[]) if normalize(x.get('name'))==normalize(title) or normalize(x.get('original_name'))==normalize(title))
            if page>=r.get('total_pages',1): break
            page+=1
        found=list({x['id']:x for x in found}.values())
        return found if 0<len(found)<=4 else None
    def season(self,id,s):
        k=(id,s)
        if k not in self.cache:
            if len(self.cache)>=128: self.cache.pop(next(iter(self.cache)))
            r=self.get(f'tv/{id}/season/{s}',{'language':'en-US'})
            self.cache[k]={e['episode_number']:(normalize(e.get('name')),str(e.get('air_date') or '')[:4]) for e in r.get('episodes',[])}
        return self.cache[k]


def verified_candidate(row, evidence, candidates, tmdb):
    """Never infer identity from a title, year or popularity alone."""
    matches=[]; all_matches=[]
    for c in candidates:
        proof=[]
        for season,ep,title in evidence:
            expected=tmdb.season(c['id'],season).get(ep)
            if expected and title==expected[0]: proof.append((season,ep,title,expected[1]))
        if proof: all_matches.append(c['id'])
        if len({(x[0],x[1]) for x in proof})>=2:
            y=row.get('year'); premiere=str(c.get('first_air_date') or '')[:4]
            if y and str(y)!=premiere and not any(x[3]==str(y) for x in proof): continue
            if y and any(other['id']!=c['id'] and str(other.get('first_air_date') or '')[:4]==str(y) for other in candidates): continue
            matches.append((c,proof))
    return matches[0] if len(matches)==1 and len(set(all_matches))==1 else None


def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--offset',type=int,default=0); ap.add_argument('--limit',type=int,default=50); ap.add_argument('--max-requests',type=int,default=200); ap.add_argument('--out',default='identity-audit'); args=ap.parse_args()
    if not 0<=args.offset<=100000 or not 1<=args.limit<=200 or not 1<=args.max_requests<=1000: ap.error('invalid audit bounds')
    from pymongo import MongoClient
    uris=[os.environ.get('SERIES_MONGO_URI'),os.environ.get('SERIES_MONGO_URI_2')]
    if not all(uris): ap.error('Both read-only Series Mongo URI secrets required')
    names=[os.environ.get('SERIES_DB') or 'seriesbot',os.environ.get('SERIES_DB_2') or os.environ.get('SERIES_DB') or 'seriesbot']
    clients=[MongoClient(u,serverSelectionTimeoutMS=10000,connectTimeoutMS=10000,socketTimeoutMS=20000) for u in uris]
    dbs=[c[n] for c,n in zip(clients,names)]
    try:
        shows=[]
        for i,db in enumerate(dbs):
            for d in db.series_shows.find({}, {'title':1,'year':1,'count':1,'manual_title':1}).batch_size(500):
                if len(shows)>=100000: raise RuntimeError('Show scan bound exceeded; no manifest written')
                if isinstance(d.get('title'),str) and isinstance(d.get('_id'),str): shows.append({**d,'cluster':i})
        groups=exact_groups(shows); output=Path(args.out); output.mkdir(parents=True,exist_ok=True)
        (output/'promo-candidates.json').write_text(json.dumps(promo_candidates(shows),ensure_ascii=False,indent=2))
        token=os.environ.get('TMDB_READ_TOKEN'); tmdb=TMDB(token,args.max_requests) if token else None
        report=[]; proposed=[]; processed=0
        for title,rows in groups[args.offset:args.offset+args.limit]:
            result={'title':title,'identities':rows,'status':'review_only'}
            if tmdb:
                try:
                    candidates=tmdb.search(rows[0]['title']); result['tmdb_candidates']=[{k:c.get(k) for k in ('id','name','original_name','first_air_date','origin_country','original_language')} for c in candidates or []]
                    found=collections.defaultdict(list)
                    if candidates:
                        for row in rows:
                            if row.get('manual_title') or row['_id']!=sid(row['title'],row.get('year')): continue
                            ev=set()
                            for db in dbs:
                                for d in db.series_files.find({'sid':row['_id']},{'name':1,'season':1,'episodes':1}).limit(80):
                                    if x:=episode_evidence(d,row['title'],row.get('year')): ev.add(x)
                            proof=verified_candidate(row,sorted(ev)[:12],candidates,tmdb)
                            if proof: found[proof[0]['id']].append((row,proof[0],proof[1]))
                    for ident,items in found.items():
                        if len(items)<2: continue
                        target,c,proof=max(items,key=lambda x:(str(x[0].get('year') or '')==str(x[1].get('first_air_date') or '')[:4],x[0].get('count') or 0,x[0]['_id']))
                        for row,_,ev in items:
                            if row['_id']==target['_id']: continue
                            proposed.append({'source_title':row['title'],'source_year':row.get('year'),'target_title':target['title'],'target_year':target.get('year'),'tmdb_id':ident,'verified':True,'evidence':f'Both identities matched >=2 distinct TMDB episode titles. Source {[(x[0],x[1]) for x in ev[:4]]}; target {[(x[0],x[1]) for x in proof[:4]]}.'})
                    result['status']='strong_evidence_candidate' if any(normalize(x['source_title'])==title for x in proposed) else 'review_only'
                except (RuntimeError,urllib.error.URLError,ValueError,KeyError):
                    result['status']='metadata_unavailable_or_budget_reached'; report.append(result); processed+=1
                    if tmdb.calls>=tmdb.budget: break
                    continue
            report.append(result); processed+=1
        (output/'year-candidates.json').write_text(json.dumps({'groups_total':len(groups),'offset':args.offset,'processed':processed,'next_offset':args.offset+processed,'tmdb_calls':tmdb.calls if tmdb else 0,'groups':report},ensure_ascii=False,indent=2))
        # A candidate manifest is deliberately NOT installed in the bot repo.
        # Operator reviews report and copies approved file after validating.
        path=output/'verified-identities.json'; path.write_text(json.dumps({'schema':1,'mappings':proposed[:MAX_MAP]},ensure_ascii=False,indent=2)); read_manifest(path)
        print(f'Catalogue rows {len(shows)}; year candidate groups {len(groups)}; processed {processed}; strong mappings {len(proposed)}. No database writes.')
    finally:
        for c in clients: c.close()

if __name__=='__main__': main()
