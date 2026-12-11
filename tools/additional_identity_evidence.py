"""Additional release-level evidence. Read-only; never approves a merge."""
import argparse,json,os,sys,re
from pathlib import Path
from collections import Counter,defaultdict
from itertools import combinations
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.preview_year_consolidation import connect
from tools.identity_audit import TMDB
from tools.trinity_office_audit import production
from tools.apply_explicit_titles import named_suffix,title_key,explicit_office
from tools.spelling_identity_audit import compact
from series_parse import parse_series
from normalize import normalize

def signature(d,title):
    if d.get('manual_title') or d.get('adopted') or d.get('kind')!='episode' or d.get('special') or d.get('part') or d.get('absolute'):return None
    if type(d.get('size')) is not int or d['size']<=0:return None
    p=parse_series(d.get('name') or '')
    if normalize(p.show)!=normalize(title) or p.kind!='episode' or not p.season or len(p.episodes)!=1 or p.special or p.part:return None
    if (p.season,list(p.episodes))!=(d.get('season'),d.get('episodes')):return None
    n=normalize(d.get('name'));head=normalize(p.show)
    if not n.startswith(head+' '):return None
    tail=n[len(head):].strip()
    if not re.search(r'\b(?:[0-9]{3,4}p|bluray|webrip|web|x26[45]|hevc|hdtv)\b',tail):return None
    return (p.season,p.episodes[0],tail,d['size'],str(d.get('resolution') or ''),str(d.get('codec') or ''),str(d.get('source') or ''),str(d.get('ext') or '').lower())

def output(name,data):
    p=Path('additional-evidence');p.mkdir(exist_ok=True)
    (p/(name+'.json')).write_text(json.dumps(data,ensure_ascii=False,indent=2))

def releases(dbs):
    rows=json.loads(Path('spelling-audit/spacing-groups.json').read_text())
    raw=json.loads(Path('spelling-audit/typo-review.json').read_text())
    pairs=[]
    for r in rows:
        if r['status'] not in ('same_production_candidate','multiple_dated_productions','protected'):
            pairs.extend(combinations(r['identities'],2))
    # Limit to substantial likely variants; exact matching is not merge permission.
    typos=[(a,b) for r in raw for a in r['left'] for b in r['right'] if min(a['count'],b['count'])>=5 and len(compact(a['title']))>=8 and len(compact(b['title']))>=8]
    typos.sort(key=lambda x:(-min(z['count'] for z in x),-min(len(compact(z['title'])) for z in x),x[0]['sid'],x[1]['sid']))
    pairs.extend(typos[:400])
    cache={};out=[];counts=Counter()
    manual={x for db in dbs for x in ((db.settings.find_one({'_id':'main'},{'manual_title_overrides':1}) or {}).get('manual_title_overrides') or {})}
    for a,b in pairs:
        if a.get('manual') or b.get('manual') or a['sid'] in manual or b['sid'] in manual or (a.get('year') and b.get('year') and a['year']!=b['year']):
            counts['protected_or_different_year']+=1;continue
        for r in (a,b):
            sid=r['sid']
            if sid in cache:continue
            ds=[d for db in dbs for d in db.series_shows.find({'_id':sid},{'title':1,'year':1,'manual_title':1,'count':1})]
            if len(ds)!=1 or ds[0].get('manual_title') or ds[0]['title']!=r['title'] or ds[0].get('year')!=r.get('year') or ds[0]['count']>2000:
                cache[sid]=None;continue
            sigs=set()
            for db in dbs:
                for d in db.series_files.find({'sid':sid},{'name':1,'size':1,'kind':1,'season':1,'episodes':1,'special':1,'part':1,'absolute':1,'manual_title':1,'adopted':1,'resolution':1,'codec':1,'source':1,'ext':1}).limit(2000):
                    x=signature(d,r['title'])
                    if x:sigs.add(x)
            cache[sid]=sigs
        if cache[a['sid']] is None or cache[b['sid']] is None:counts['changed_or_large_identity']+=1;continue
        shared=cache[a['sid']]&cache[b['sid']]
        slots=sorted({(s,e) for s,e,*_ in shared})
        if len(slots)>=2:
            r={'left':a,'right':b,'matching_release_signatures':len(shared),'matching_episode_slots':slots,'status':'release_evidence_candidate_not_approved'}
            out.append(r);counts['release_evidence_candidate']+=1
            print('RELEASE_MATCH_CANDIDATE',json.dumps(r,ensure_ascii=False),flush=True)
        else:counts['insufficient_release_matches']+=1
    output('release-review',{'pairs':len(pairs),'statuses':dict(counts),'results':out,'database_writes':0})
    print('RELEASE_MATCH_COMPLETE',json.dumps(dict(counts)),flush=True)

def office(dbs):
    tm=TMDB(os.environ['TMDB_READ_TOKEN'],200)
    us=production(tm,'The Office',2005,'US');uk=production(tm,'The Office',2001,'GB')
    assert us['tmdb']==2316 and uk['tmdb']==2996
    out=[]
    for db in dbs:
        for d in db.series_files.find({'sid':'847e9dc09f9f'}):
            name=d.get('name') or '';se=d.get('season');eps=d.get('episodes') or []
            title=named_suffix(name)
            matches=sorted(e for e,v in tm.season(2316,se).items() if title and title_key(v[0])==title)
            maze=sorted(e for (s,e),v in us['episodes'].items() if s==se and title and title_key(v)==title)
            other=sorted(e for e,v in tm.season(2996,se).items() if title and title_key(v[0])==title)
            r={'name':name[:180],'season':se,'stored_episodes':eps,'explicit_us':explicit_office(name,se,eps),'tmdb_episode_matches':matches,'tvmaze_episode_matches':maze,'uk_title_matches':other,'protected':bool(d.get('adopted') or d.get('manual_title')),'combined_or_extended':len(eps)>1 or 'extended' in name.lower()}
            out.append(r)
            print('OFFICE_ORDER_EVIDENCE',json.dumps(r),flush=True)
    output('office-order',{'rows':out,'database_writes':0})
    print('OFFICE_ORDER_COMPLETE',len(out),flush=True)
def main():
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['release','office']);a=p.parse_args()
    dbs=connect()
    try:
        (releases if a.mode=='release' else office)(dbs)
    finally:
        for db in dbs:db.client.close()
if __name__=='__main__':main()
