"""Read-only catalogue-wide spelling/spacing candidate discovery.
No catalogue reservation, no user-data export, no automatic alias or merge.
Provider evidence is required from both identities before recommending a pair.
"""
import json,os,sys,re
from pathlib import Path
from collections import defaultdict,Counter
from itertools import combinations
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from normalize import normalize
from tools.preview_year_consolidation import connect
from tools.identity_audit import TMDB,episode_evidence,verified_candidate

def compact(title):return normalize(title).replace(' ','')
def groups(rows):
    by=defaultdict(list)
    for d in rows:
        k=compact(d['title'])
        if len(k)>=4:by[k].append(d)
    exact=[]
    for k,rs in sorted(by.items()):
        if len({normalize(d['title']) for d in rs})>1:exact.append((k,rs))
    return exact

def typo_pairs(rows):
    # One character insertion, deletion or substitution, only long keys.
    # Discovery-only: never use edit distance as merge evidence.
    by=defaultdict(list)
    for d in rows:
        k=compact(d['title'])
        if len(k)>=8:by[k].append(d)
    signatures=defaultdict(set)
    for k in by:
        signatures[k].add(k)
        for i in range(len(k)):signatures[k[:i]+k[i+1:]].add(k)
    out=set()
    for keys in signatures.values():
        if len(keys)>40:continue
        for a,b in combinations(sorted(keys),2):
            if a!=b and abs(len(a)-len(b))<=1:out.add((a,b))
    return [(a,b,by[a],by[b]) for a,b in sorted(out)]

def safe_row(d):
    return {'sid':d['_id'],'title':d['title'],'year':d.get('year'),'count':d.get('count',0),'manual':bool(d.get('manual_title'))}

def provider_candidates(tm,rs):
    found={}
    for title in sorted({r['title'] for r in rs}):
        for page in range(1,4):
            data=tm.get('search/tv',{'query':title,'language':'en-US','include_adult':'false','page':page})
            if data.get('total_pages',1)>3:return None
            for p in data.get('results',[]):
                if compact(p.get('name'))==compact(title) or compact(p.get('original_name'))==compact(title):
                    found[p['id']]=p
            if page>=data.get('total_pages',1):break
    return list(found.values()) if 0<len(found)<=4 else None

def proof(dbs,d):
    evidence=set()
    for db in dbs:
        for f in db.series_files.find({'sid':d['_id']},{'name':1,'season':1,'episodes':1,'kind':1,'adopted':1,'manual_title':1},batch_size=200):
            if f.get('adopted') or f.get('manual_title'):continue
            e=episode_evidence(f,d['title'],d.get('year'))
            if e:evidence.add(e)
    return sorted(evidence)

def main():
    dbs=connect()
    rows=[d for db in dbs for d in db.series_shows.find({'count':{'$gt':0}},{'title':1,'year':1,'count':1,'manual_title':1})]
    if len(rows)!=len({d['_id'] for d in rows}):raise RuntimeError('Duplicate physical show IDs require reconciliation')
    manual={x for db in dbs for x in ((db.settings.find_one({'_id':'main'},{'manual_title_overrides':1}) or {}).get('manual_title_overrides') or {})}
    for d in rows:
        if d['_id'] in manual:d['manual_title']=True
    exact=groups(rows);typos=typo_pairs(rows)
    tm=TMDB(os.environ['TMDB_READ_TOKEN'],1200)
    out=[];counts=Counter()
    for k,rs in exact:
        row={'key':k,'identities':[safe_row(d) for d in rs]}
        status='review_required'
        if any(d.get('manual_title') for d in rs):status='protected'
        elif len({d['year'] for d in rs if d.get('year')})>1:status='multiple_dated_productions'
        elif tm.calls>=1100:status='provider_budget_hold'
        else:
            try:
                candidates=provider_candidates(tm,rs)
                if candidates:
                    matches=[]
                    for d in rs:
                        ev=proof(dbs,d)
                        result=verified_candidate(d,ev,candidates,tm)
                        if result:matches.append((result[0]['id'],len(result[1])))
                    if len(matches)==len(rs) and len({x[0] for x in matches})==1:
                        status='same_production_candidate'
                        row['tmdb']=matches[0][0]
                        row['episode_proofs']=[x[1] for x in matches]
                    else:status='insufficient_independent_episode_proof'
                else:status='provider_ambiguous'
            except Exception as e:status='provider_or_evidence_error';row['error_type']=type(e).__name__
        row['status']=status;counts[status]+=1;out.append(row)
        if status=='same_production_candidate':
            print('SPACING_VERIFIED_CANDIDATE',json.dumps(row,ensure_ascii=False),flush=True)
    root=Path('spelling-audit');root.mkdir(exist_ok=True)
    report={'catalogue_identities':len(rows),'spacing_groups':len(exact),'typo_pairs':len(typos),'spacing_status':dict(counts),'provider_requests':tm.calls,'database_writes':0,'reservation_acquired':False,'approved':False}
    (root/'summary.json').write_text(json.dumps(report,indent=2))
    (root/'spacing-groups.json').write_text(json.dumps(out,ensure_ascii=False,indent=2))
    (root/'typo-review.json').write_text(json.dumps([{'left':[safe_row(d) for d in x],'right':[safe_row(d) for d in y],'status':'review_only'} for _,_,x,y in typos],ensure_ascii=False,indent=2))
    print('SPELLING_AUDIT_COMPLETE',json.dumps(report),flush=True)
if __name__=='__main__':main()
