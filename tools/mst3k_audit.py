"""Read-only focused MST3K identity and episode evidence audit across both clusters."""
from collections import Counter,defaultdict
import json,os,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import MongoClient
from series_catalog import _parse_series_text
from series_parse import VIDEO_EXTS
from normalize import normalize
import re

MST=re.compile(r'^(?:MST3K(?:\s+The\s+Return)?|Mystery\s+Science\s+Theater\s+3000(?:\s*:\s*The\s+Return)?)$',re.I)
def audit(dbs):
    config=dbs[0].settings.find_one({'_id':'main'},{'custom_promos':1,'parser_rules':1}) or {}
    shows=defaultdict(list)
    counts=Counter()
    for db in dbs:
        for d in db.series_shows.find({'title':MST},{'title':1,'year':1,'count':1,'manual_title':1},max_time_ms=30000):
            shows[d['_id']].append(d)
    counts['identities']=len(shows);counts['declared_files']=sum(max(d.get('count',0) for d in rows) for rows in shows.values())
    counts['pre_1988_identities']=sum(any(isinstance(d.get('year'),int) and d['year']<1988 for d in rows) for rows in shows.values())
    examples=[];families=Counter();seasons=Counter();full=Counter();all_files=Counter();ids_by_year=Counter();strict=Counter()
    main_targets={sid for sid,rows in shows.items() if len(rows)==1 and normalize(rows[0].get('title'))=='mst3k' and rows[0].get('year') is None and not rows[0].get('manual_title') and rows[0].get('count',0)>0}
    counts['yearless_main_targets']=len(main_targets)
    for sid,rows in shows.items():
        ids_by_year[str(rows[0].get('year'))]+=1
    for db in dbs:
        for d in db.series_files.find({'sid':{'$in':list(shows)}},{'sid':1,'name':1,'year':1,'show':1,'season':1,'episodes':1,'kind':1,'ext':1,'special':1,'part':1,'manual_title':1,'adopted':1},max_time_ms=30000).limit(5001):
            counts['files_examined']+=1
            if counts['files_examined']>5000:raise RuntimeError('Bounded audit exceeded; no repair inference')
            sid=d.get('sid');all_files[sid]+=1
            p=_parse_series_text(d.get('name') or '',config.get('custom_promos') or [],rules=config.get('parser_rules'))
            match=normalize(p.show) in {'mst3k','mystery science theater 3000'}
            equal_number=(p.season,p.episodes,p.kind)==(d.get('season',0),tuple(d.get('episodes') or ()),d.get('kind'))
            blocked=bool(d.get('manual_title') or d.get('adopted') or d.get('special') or d.get('part') or any(x.get('manual_title') for x in shows[sid]))
            ext=str(d.get('ext') or '').casefold()
            if blocked:counts['manual_special_or_adopted']+=1
            if not match:counts['parser_other_title']+=1
            if not equal_number:counts['number_or_kind_disagreement']+=1
            if p.year is None:counts['parser_year_omitted']+=1
            if p.year is not None and p.year<1988:counts['parser_still_pre_1988_year']+=1
            if match and equal_number and not blocked and ext in VIDEO_EXTS and p.year is None:
                full[sid]+=1
                if len(main_targets)==1 and sid not in main_targets and len(shows[sid])==1 and normalize(shows[sid][0].get('title'))=='mst3k' and shows[sid][0].get('year') is not None and 'mst3k_episode_film_year' in p.rule_hits:
                    strict[sid]+=1
            seasons[str(d.get('season'))]+=1
            key=' '.join(p.rule_hits) or 'generic'
            families[key]+=1
            # Only bounded filename examples (no IDs, channel or message metadata).
            if len(examples)<15 and (p.year is not None and p.year<1988 or (match and d.get('year') and d['year']<1988)):
                examples.append({'name':str(d.get('name') or '')[:180],'stored_year':d.get('year'),'parsed_year':p.year,'season':p.season,'episodes':list(p.episodes),'rule':key})
    counts['whole_identity_same_number_yearless_candidates']=sum(len(shows[sid])==1 and n==all_files[sid]==shows[sid][0].get('count') for sid,n in full.items())
    counts['strict_dated_source_files_with_unchanged_number']=sum(strict.values())
    counts['strict_whole_dated_source_identities']=sum(n==all_files[sid]==shows[sid][0].get('count') for sid,n in strict.items())
    counts['strict_whole_dated_source_files']=sum(n for sid,n in strict.items() if n==all_files[sid]==shows[sid][0].get('count'))
    counts['catalogue_writes']=0
    return {'counts':dict(counts),'seasons':dict(seasons),'year_distribution':dict(ids_by_year),'rules':dict(families),'examples':examples}

def main():
    clients=[]
    try:
        for key,dbkey in [('SERIES_MONGO_URI','SERIES_DB'),('SERIES_MONGO_URI_2','SERIES_DB_2')]:
            clients.append((MongoClient(os.environ[key],serverSelectionTimeoutMS=15000),os.environ.get(dbkey) or os.environ.get('SERIES_DB') or 'seriesbot'))
        result=audit([c[n] for c,n in clients])
        print('MST3K_AUDIT',json.dumps(result,ensure_ascii=False),flush=True)
    finally:
        for c,_ in clients:c.close()
if __name__=='__main__':main()
