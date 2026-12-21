"""Second-pass read-only validation of whole-series census candidates.
Re-reads bounded complete physical groups; does not authorize or move files.
"""
from pathlib import Path
import os,sys,json,time
from collections import Counter,defaultdict
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import MongoClient
from normalize import normalize
from series_catalog import _parse_series_text
from series_parse import VIDEO_EXTS
from alias_integrity import analyze,MAX_ALIASES,ACTIVE_KEY
from parser_catalogue_audit import audit

MAX_GROUP=50
MAX_CANDIDATES=3000
RULES={'audited_export_prefix','dp_episode_title','repeated_episode_labels','contextual_promo','episode_title_family'}

def by_sid(dbs,coll,field,keys,projection=None):
    out=defaultdict(list)
    if not keys:return out
    for db in dbs:
        for d in db[coll].find({field:{'$in':list(keys)}},projection,max_time_ms=60000):
            out[d[field]].append(d)
    return out

def check_file(d,s,t,cfg):
    if any(d.get(k) for k in ('manual_title','adopted','special','part','absolute')):return 'protected_file'
    if d.get('sid')!=s['_id'] or d.get('show')!=s.get('title') or d.get('year')!=s.get('year'):return 'source_file_identity_disagreement'
    ext=str(d.get('ext') or '').casefold();name=d.get('name') or ''
    if ext not in VIDEO_EXTS or name.rsplit('.',1)[-1].casefold()!=ext:return 'filename_extension_disagreement'
    if d.get('kind')!='episode' or len(d.get('episodes') or [])!=1:return 'pack_or_non_single_episode'
    parse=lambda text:_parse_series_text(text,cfg.get('custom_promos') or [],rules=cfg.get('parser_rules'))
    p=parse(name);num=(d.get('season',0),tuple(d.get('episodes') or ()),d.get('kind'))
    if normalize(p.show)!=normalize(t.get('title')) or (p.season,p.episodes,p.kind)!=num or p.special or p.part or p.absolute:return 'filename_or_number_disagreement'
    if p.year is not None and p.year!=t.get('year') or s.get('year')!=t.get('year') and p.year!=t.get('year'):return 'year_disagreement'
    for line in (d.get('caption') or '').splitlines():
        c=parse(line)
        if c.kind in ('episode','pack') and c.show and (normalize(c.show)!=normalize(t.get('title')) or (c.season,c.episodes,c.kind)!=num or c.year is not None and c.year!=t.get('year')):
            return 'caption_disagreement'
    return None

def validate(dbs,complete,shows,cfg):
    counts=Counter()
    if len(complete)>MAX_CANDIDATES:raise RuntimeError('Candidate review bound exceeded')
    source_ids=set(complete);all_ids=source_ids|set(complete.values())
    configs=[db.settings.find_one({'_id':'main'},{'manual_title_overrides':1}) or {} for db in dbs]
    manual=set().union(*(set(c.get('manual_title_overrides') or {}) for c in configs))
    alias_rows=[]
    for db in dbs:
        if db.series_maintenance.find_one({'_id':ACTIVE_KEY},{'_id':1}):raise RuntimeError('Active alias quarantine; group review held')
        alias_rows.extend(db.series_show_aliases.find({},{'sid':1},max_time_ms=60000).limit(MAX_ALIASES+1))
        if len(alias_rows)>MAX_ALIASES:raise RuntimeError('Alias graph bound exceeded')
    live_shows={sid:ds[0] for sid,ds in shows.items() if len(ds)==1}
    redirects,bad,_=analyze(alias_rows,live_shows)
    source_alias={r['_id'] for r in alias_rows}|{r.get('sid') for r in alias_rows}
    for start in range(0,len(complete),75):
        batch=list(sorted(complete))[start:start+75]
        eligible=[sid for sid in batch if 1<=shows[sid][0].get('count',0)<=MAX_GROUP]
        counts['review_held_group_size']+=len(batch)-len(eligible)
        ids=set(eligible)|{complete[sid] for sid in eligible}
        current=by_sid(dbs,'series_shows','_id',ids,{'title':1,'year':1,'count':1,'manual_title':1})
        files=by_sid(dbs,'series_files','sid',set(eligible),{'sid':1,'show':1,'year':1,'name':1,'caption':1,'ext':1,'kind':1,'season':1,'episodes':1,'manual_title':1,'adopted':1,'special':1,'part':1,'absolute':1})
        refs=set()
        for db in dbs:
            for coll,field in [('series_watchlists','sids'),('series_progress','sid'),('requests','sid'),('series_movies','sid')]:
                refs.update(set(db[coll].distinct(field,{field:{'$in':eligible}},maxTimeMS=60000))&set(eligible))
        for sid in eligible:
            dest=complete[sid];docs=current[sid];targets=current[dest];rows=files[sid]
            counts['review_groups_checked']+=1
            counts['review_files_checked']+=len(rows)
            why=None
            if sid==dest or dest in source_ids:why='chained_destination'
            elif sid in manual or dest in manual or len(docs)!=1 or len(targets)!=1 or docs[0].get('manual_title') or targets[0].get('manual_title'):why='identity_or_manual_lock'
            elif sid in source_alias or any(x in bad or redirects.get(x,x)!=x for x in (sid,dest)):why='alias_reference'
            elif sid in refs:why='user_reference'
            elif (not rows or len(rows)!=docs[0].get('count') or len(rows)!=shows[sid][0].get('count') or len({d['_id'] for d in rows})!=len(rows) or targets[0].get('count',0)<2):why='changed_complete_source_or_target'
            elif any(docs[0].get(k)!=shows[sid][0].get(k) or targets[0].get(k)!=shows[dest][0].get(k) for k in ('title','year')):why='changed_identity'
            else:
                for d in rows:
                    why=check_file(d,docs[0],targets[0],cfg)
                    if why:break
            if why:
                counts['review_held_'+why]+=1;counts['review_held_files']+=len(rows)
            else:
                counts['review_groups_passing_read_only_checks']+=1
                counts['review_files_passing_read_only_checks']+=len(rows)
        print('Second-pass groups checked:',counts['review_groups_checked'],flush=True)
    counts['catalogue_writes']=0
    return counts

def main():
    clients=[]
    try:
        for key,db in [('SERIES_MONGO_URI','SERIES_DB'),('SERIES_MONGO_URI_2','SERIES_DB_2')]:
            clients.append((MongoClient(os.environ[key],serverSelectionTimeoutMS=15000,timeoutMS=90000),os.environ.get(db) or os.environ.get('SERIES_DB') or 'seriesbot'))
        result=audit([c[n] for c,n in clients],review=validate)
        print('SERIES_GROUP_PREFLIGHT',json.dumps(result),flush=True)
    except Exception as exc:
        print('Group review stopped:',type(exc).__name__,flush=True)
        raise SystemExit(1)
    finally:
        for c,_ in clients:c.close()
if __name__=='__main__':main()
