"""Independent read-only review jobs. No catalogue reservation, no database writes."""
import argparse,json,os,sys,re
from pathlib import Path
from collections import Counter,defaultdict
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.preview_year_consolidation import connect
from tools.identity_audit import TMDB,verified_candidate
from tools.spelling_identity_audit import proof,compact
from tools.trinity_office_audit import production,episode_title,compatible
from tools.apply_explicit_titles import named_suffix,title_key,explicit_office,brew_shameless
from tools.apply_remaining_verified import compatible_caption
from series_catalog import _strip_custom_promos
from series_parse import parse_series
from normalize import normalize

def save(name,obj):
    root=Path('parallel-review');root.mkdir(exist_ok=True)
    (root/(name+'.json')).write_text(json.dumps(obj,indent=2,ensure_ascii=False))
def distance_one(a,b):
    if a==b or abs(len(a)-len(b))>1:return False
    if len(a)==len(b):return sum(x!=y for x,y in zip(a,b))==1
    if len(a)>len(b):a,b=b,a
    return any(b[:i]+b[i+1:]==a for i in range(len(b)))

def live(dbs,row):
    rs=[d for db in dbs for d in db.series_shows.find({'_id':row['sid']},{'title':1,'year':1,'count':1,'manual_title':1})]
    if len(rs)!=1:return None
    d=rs[0]
    if d.get('manual_title') or d.get('title')!=row['title'] or d.get('year')!=row.get('year'):return None
    return d

def typo(dbs,tm,shard,shards):
    raw=json.loads(Path('spelling-audit/typo-review.json').read_text())
    manual={x for db in dbs for x in ((db.settings.find_one({'_id':'main'},{'manual_title_overrides':1}) or {}).get('manual_title_overrides') or {})}
    pairs=[]
    for r in raw:
        for a in r['left']:
            for b in r['right']:
                if a['sid'] in manual or b['sid'] in manual or a.get('manual') or b.get('manual'):continue
                if a.get('year') and b.get('year') and a['year']!=b['year']:continue
                if min(a['count'],b['count'])<2 or not distance_one(compact(a['title']),compact(b['title'])):continue
                pairs.append((a,b))
    # Focus first on long, substantial identities with fewer obvious false matches.
    pairs.sort(key=lambda x:(-min(len(compact(d['title'])) for d in x),-min(d['count'] for d in x),x[0]['sid'],x[1]['sid']))
    selected=pairs[shard::shards][:150]
    cache={};out=[];counts=Counter()
    for a,b in selected:
        if tm.calls>=420:break
        rec={'left':a,'right':b};status='insufficient_evidence'
        try:
            rows=[live(dbs,d) for d in (a,b)]
            if not all(rows):status='identity_changed'
            else:
                for d in rows:
                    if d['_id'] not in cache:
                        ev=proof(dbs,d)
                        # Search both original spellings. The returned candidates must
                        # match either spelling exactly after compact normalization.
                        cache[d['_id']]=ev
                if all(len({(x[0],x[1]) for x in cache[d['_id']]})>=2 for d in rows):
                    cand={};keys={compact(d['title']) for d in rows}
                    exhaustive=True
                    for d in rows:
                        for page in range(1,4):
                            x=tm.get('search/tv',{'query':d['title'],'language':'en-US','include_adult':'false','page':page})
                            if x.get('total_pages',1)>3:exhaustive=False;break
                            for p in x.get('results',[]):
                                if compact(p.get('name')) in keys or compact(p.get('original_name')) in keys:cand[p['id']]=p
                            if page>=x.get('total_pages',1):break
                    if exhaustive and 0<len(cand)<=4:
                        matches=[verified_candidate(d,cache[d['_id']],list(cand.values()),tm) for d in rows]
                        if all(matches) and matches[0][0]['id']==matches[1][0]['id']:
                            status='same_production_candidate';rec['tmdb']=matches[0][0]['id']
                            rec['proof_counts']=[len(m[1]) for m in matches]
                        else:status='not_verified'
                    else:status='provider_ambiguous'
        except Exception as e:status='provider_or_evidence_hold';rec['error_type']=type(e).__name__
        rec['status']=status;counts[status]+=1;out.append(rec)
        if status=='same_production_candidate':print('TYPO_CANDIDATE',json.dumps(rec,ensure_ascii=False),flush=True)
    save('typo-'+str(shard),{'eligible_pairs':len(pairs),'shard':shard,'assigned':len(selected),'reviewed':len(out),'statuses':dict(counts),'provider_requests':tm.calls,'results':out,'database_writes':0})
    print('TYPO_REVIEW_COMPLETE',shard,len(out),json.dumps(dict(counts)),flush=True)

def targeted(dbs,tm):
    specs={'ou':('The Office',2005,'US'),'ok':('The Office',2001,'GB'),'su':('Shameless',2011,'US'),'sk':('Shameless',2004,'GB')}
    prods={}
    for k,(t,y,c) in specs.items():
        try:prods[k]=production(tm,t,y,c)
        except Exception as e:print('TARGET_PROVIDER_HOLD',k,type(e).__name__,flush=True)
    ids=['847e9dc09f9f','e6427457497f','df7202768245','e8b2f8999b95','f8ce17eb5de9','8f6fa7d8ddcd','46ba8865b2e6','171a57b7c179']
    promos={x for db in dbs for x in ((db.settings.find_one({'_id':'main'},{'series_promos':1}) or {}).get('series_promos') or [])}
    out=[]
    for sid in ids:
        counts=Counter();examples=defaultdict(list)
        for db in dbs:
            for d in db.series_files.find({'sid':sid}):
                n=d.get('name') or '';se=d.get('season');eps=d.get('episodes') or []
                p=parse_series(_strip_custom_promos(n,promos))
                reasons=[]
                if d.get('manual_title') or d.get('adopted'):reasons.append('protected')
                if d.get('kind')!='episode':reasons.append('non_episode_'+str(d.get('ext')))
                if d.get('special') or d.get('absolute') or d.get('part') or not se:reasons.append('special_or_numbering_variant')
                if (p.season,list(p.episodes),p.kind)!=(se,eps,d.get('kind')):reasons.append('parser_numbering_disagreement')
                if not compatible_caption(d,p,promos):reasons.append('caption_disagreement')
                if sid=='847e9dc09f9f':
                    if not explicit_office(n,se,eps):reasons.append('explicit_us_label_unconfirmed')
                    if 'ou' in prods and eps and max(eps)>prods['ou']['bounds'].get(se,0):reasons.append('alternate_episode_order')
                if sid in ('e6427457497f','df7202768245') and se and eps:
                    title=named_suffix(n) or title_key(episode_title(n,p))
                    matches=[]
                    keys=('ou','ok') if sid=='e6427457497f' else ('su','sk')
                    for k in keys:
                        if k not in prods:continue
                        prod=prods[k]
                        if title and title in {title_key(v[0]) for v in tm.season(prod['tmdb'],se).values()} and title in {title_key(v) for (s,e),v in prod['episodes'].items() if s==se}:matches.append(k)
                    reasons.append('title_match_'+('_'.join(matches) if matches else 'none'))
                for reason in reasons or ['standard_file']:
                    counts[reason]+=1
                    if len(examples[reason])<4:examples[reason].append({'name':n[:180],'season':se,'episodes':eps,'parsed_show':p.show,'parsed_season':p.season,'parsed_episodes':list(p.episodes)})
        row={'sid':sid,'reasons':dict(counts),'examples':dict(examples)}
        out.append(row)
        print('TARGET_REVIEW',sid,json.dumps(dict(counts)),flush=True)
    save('targeted',{'results':out,'provider_requests':tm.calls,'database_writes':0})
    print('TARGET_REVIEW_COMPLETE',len(out),flush=True)
def main():
    ap=argparse.ArgumentParser();ap.add_argument('mode',choices=['typo','targeted']);ap.add_argument('--shard',type=int,default=0);ap.add_argument('--shards',type=int,default=4)
    args=ap.parse_args();dbs=connect();tm=TMDB(os.environ['TMDB_READ_TOKEN'],500)
    try:
        if args.mode=='typo':typo(dbs,tm,args.shard,args.shards)
        else:targeted(dbs,tm)
    finally:
        for db in dbs:db.client.close()
if __name__=='__main__':main()
