"""Bounded replay of the exact CDL group-repair journals; preview by default.
No Telegram operations, no file deletions, no alias/user-state redirects.
Existing files keep their IDs, numbers, source pointers and reusable media IDs.
"""
from __future__ import annotations
import argparse,asyncio,json,os,sys,time
from collections import Counter,defaultdict
from dataclasses import replace
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient,UpdateOne
from multidb import FederatedDB
from series_catalog import MongoSeriesCatalog,SeriesFile,show_id,duplicate_key,stored_dupe_key
from series_parse import cdl_episode,cdl_marker,VIDEO_EXTS,parse_series
from fragment_repair import digest,STATE,PREFIX,refs
from alias_integrity import ACTIVE_KEY
from normalize import normalize,core_key

CDL=show_id('CDL')
MAX_FILES=10000
MAX_GROUPS=500
CONTROL='cdl-recovery:20261224'
IDENTITY=('sid','show','year','dupe_key')
PROTECTED=('manual_title','adopted','special','part','absolute')
# Transport fields, e.g. a newly refreshed file_id, are NOT restored from old data.
EVIDENCE=('name','caption','kind','season','episodes','ext','size',*PROTECTED)

def selected(d,keys):
    return {k:d.get(k) for k in keys}
def valid_file(d):
    marker=cdl_marker(d.get('name'))
    return (marker is not None and d.get('kind')=='episode' and len(d.get('episodes') or [])==1
            and not any(d.get(k) for k in PROTECTED)
            and str(d.get('ext') or '').casefold() in VIDEO_EXTS
            and str(d.get('name') or '').rsplit('.',1)[-1].casefold()==str(d.get('ext') or '').casefold()
            and (marker[0],marker[1])==(d.get('season',0),d['episodes'][0]))
def restore_fields(d,show):
    rec=replace(SeriesFile.from_doc(d),sid=show['_id'],show=show['title'],year=show.get('year'))
    return {'sid':rec.sid,'show':rec.show,'year':rec.year,'dupe_key':stored_dupe_key(duplicate_key(rec))}

def archive_valid(j,row):
    before=row.get('before',{}); after=row.get('after_fields',{}); source=j.get('source_show') or {}
    return (j.get('status')=='complete' and j.get('group',{}).get('source_sid')==source.get('_id')==before.get('sid')
            and source.get('_id')!=CDL and source.get('title')==before.get('show')
            and source.get('year')==before.get('year') and not source.get('manual_title')
            and bool(source.get('title')) and core_key(normalize(source['title']))!='cdl'
            and set(after)==set(IDENTITY) and after.get('sid')==CDL and after.get('show')=='CDL'
            and digest(before)==row.get('before_sha256') and valid_file(before))

def archived_move(j,row,live):
    if not archive_valid(j,row):return None,'invalid_archive'
    if live is None:return None,'missing_or_duplicate_file'
    b=row['before'];a=row['after_fields'];source=j['source_show']
    if selected(live,EVIDENCE)!=selected(b,EVIDENCE):return None,'file_evidence_changed'
    dest=restore_fields(live,source)
    if selected(live,IDENTITY)==dest:return None,'already_restored'
    # A compacted legacy dupe key can differ in encoding; do not silently
    # restore an identity unless all of the last repair's fields still match.
    if selected(live,IDENTITY)!=selected(a,IDENTITY):return None,'file_identity_changed'
    return {'uid':live['_id'],'evidence':digest(selected(live,EVIDENCE+IDENTITY)),
            'before':selected(live,IDENTITY),'after':dest,'journal':j['_id']},None

def same_show(a,b):
    return a['_id']==b['_id'] and a.get('title')==b.get('title') and a.get('year')==b.get('year') and not a.get('manual_title')
def public_summary(plan,stats):
    return {**dict(stats),'planned':len(plan['moves']),
            'destinations':len({r['after']['sid'] for r in plan['moves']}),
            'plan_digest':digest(plan),'catalogue_writes':0,'telegram_posts':0}

async def rows_for(col,field,ids):
    found=defaultdict(list)
    ids=sorted(set(ids))
    for i in range(0,len(ids),400):
        async for d in col.find({field:{'$in':ids[i:i+400]}}):
            found[d[field]].append(d)
    return found

async def make_plan(cat,db):
    active=await cat.maintenance_state.find_one({'_id':STATE},{'status':1,'pending':1})
    if active and (active.get('status') in ('preview','applying') or active.get('pending')):
        raise ValueError('Another group repair is active')
    if await cat.maintenance_state.find_one({'_id':ACTIVE_KEY},{'_id':1}):
        raise ValueError('Alias repair active')
    config=await db.settings.find_one({'_id':'main'},{'manual_title_overrides':1}) or {}
    manual=set(config.get('manual_title_overrides') or {})
    journals=[j async for j in cat.maintenance_state.find(
        {'_id':{'$regex':'^'+PREFIX},'group.rows.after_fields.sid':CDL}).limit(MAX_GROUPS+1)]
    if not journals or len(journals)>MAX_GROUPS:raise ValueError('Journal evidence absent or exceeds bound')
    journals.sort(key=lambda j:j['_id'])
    if len({j['_id'] for j in journals})!=len(journals) or any(j.get('status')!='complete' for j in journals):
        raise ValueError('Incomplete or duplicate rollback journal')
    archives={};shows={};stats=Counter(journal_groups=len(journals));moves=[]
    for j in journals:
        source=j.get('source_show') or {}; sid=source.get('_id')
        rows=j.get('group',{}).get('rows') or []
        if not sid or not 1<=len(rows)<=50:raise ValueError('Malformed rollback group')
        if sid in shows and not same_show(shows[sid],source):raise ValueError('Archive identity disagreement')
        shows[sid]=source
        for row in rows:
            uid=row.get('before',{}).get('_id')
            if not uid or uid in archives:raise ValueError('Duplicate/missing journal file ID')
            archives[uid]=(j,row)
    if len(archives)>MAX_FILES:raise ValueError('Archive file bound exceeded')
    stats['journal_files']=len(archives)
    current=await rows_for(cat.files,'_id',archives)
    cdl_rows=[d async for d in cat.files.find({'sid':CDL}).limit(MAX_FILES+1)]
    if len(cdl_rows)>MAX_FILES:raise ValueError('CDL file bound exceeded')
    stats['current_cdl_files']=len(cdl_rows)
    for uid,(j,row) in archives.items():
        live=current.get(uid,[])
        move,why=archived_move(j,row,live[0] if len(live)==1 else None)
        if move:moves.append(move)
        else:stats[why]+=1
    # Legacy CDL rows that were not part of the bad merge are separate from
    # the exact journal reversal. Only the anchored single-episode format,
    # with consistent caption/number and an unambiguous catalogue title, qualifies.
    loose=[d for d in cdl_rows if d['_id'] not in archives]
    stats['nonjournal_cdl_files']=len(loose)
    parsed=defaultdict(list)
    for d in loose:
        p=cdl_episode(d.get('name'))
        if not valid_file(d) or not p or d.get('year') is not None or d.get('show')!='CDL':
            stats['unarchived_filename_review']+=1;continue
        conflict=False
        for line in (d.get('caption') or '').splitlines():
            c=parse_series(line)
            if c.kind in ('episode','pack') and c.show and (normalize(c.show)!=normalize(p.show) or c.year!=p.year or c.season!=p.season or c.episodes!=p.episodes):
                conflict=True;break
        if conflict:stats['unarchived_caption_review']+=1;continue
        parsed[show_id(p.show,p.year)].append((p,d))
    ids={CDL,*shows,*parsed}
    existing=await rows_for(cat.shows,'_id',ids)
    cdlshow=existing.get(CDL,[])
    if len(cdlshow)!=1 or cdlshow[0].get('manual_title') or cdlshow[0].get('title')!='CDL' or CDL in manual:
        # Idempotent verification of a completed cleanup can see zero CDL rows.
        if cdl_rows or cdlshow:raise ValueError('CDL identity changed or protected')
    aliasrows=[d async for d in cat.aliases.find({'$or':[{'_id':{'$in':list(ids)}},{'sid':{'$in':list(ids)}}]},{'_id':1,'sid':1})]
    blocked=manual|{x for d in aliasrows for x in (d['_id'],d.get('sid')) if x}
    if CDL in blocked:raise ValueError('CDL alias/manual lock; review before moving')
    for sid,pairs in parsed.items():
        p=pairs[0][0];ex=existing.get(sid,[])
        target=shows.get(sid) or (ex[0] if len(ex)==1 else None)
        if target is None:
            if len({d['episodes'][0] for _,d in pairs})<2:
                stats['unarchived_singleton_review']+=len(pairs);continue
            target={'_id':sid,'title':p.show,'year':p.year,'key':core_key(normalize(p.show))}
        if any(q.year!=target.get('year') or
               (normalize(q.show)!=normalize(target['title']) and not
                (q.year is not None and len(ex)==1 and same_show(ex[0],target) and
                 core_key(normalize(q.show))==core_key(normalize(target['title']))))
               for q,_ in pairs):
            stats['unarchived_title_review']+=len(pairs);continue
        # No dated/undated guessing, even when a new undated ID would be valid.
        key=core_key(normalize(p.show))
        others=[x async for x in cat.shows.find({'key':key},{'_id':1,'title':1,'year':1}).limit(5)]
        if any(x['_id']!=sid for x in others):
            # Explicit year + existing exact identity is safe. For an undated
            # filename, never pick a dated edition; allow the existing undated
            # identity only with independent exact title/season evidence.
            corroborated=bool(len(ex)==1 and same_show(ex[0],target) and p.year is not None)
            if len(ex)==1 and same_show(ex[0],target) and p.year is None:
                seasons={q.season for q,_ in pairs};seen=defaultdict(set)
                async for d in cat.files.find({'sid':sid,'season':{'$in':list(seasons)},'kind':'episode'}).limit(100):
                    q=parse_series(d.get('name') or '')
                    if (q.kind=='episode' and normalize(q.show)==normalize(target['title'])
                        and q.year is None and q.season==d.get('season')
                        and q.episodes==tuple(d.get('episodes') or ())
                        and str(d.get('ext') or '').casefold() in VIDEO_EXTS):
                        seen[q.season].update(q.episodes)
                corroborated=all(len(seen[season])>=2 for season in seasons)
            if not corroborated:
                stats['unarchived_edition_review']+=len(pairs);continue
        shows.setdefault(sid,{k:target[k] for k in ('_id','title','year','key','manual_title') if k in target})
        for _,d in pairs:
            moves.append({'uid':d['_id'],'evidence':digest(selected(d,EVIDENCE+IDENTITY)),
                          'before':selected(d,IDENTITY),'after':restore_fields(d,target),'journal':None})
    # Guard both old source IDs and new parsed destinations against current
    # manual metadata and alias changes. Never overwrite an existing show.
    accepted=[]
    for m in moves:
        sid=m['after']['sid']; ex=existing.get(sid,[])
        if sid in blocked or len(ex)>1 or ex and not same_show(ex[0],shows[sid]):
            stats['destination_protected_or_changed']+=1;continue
        accepted.append(m)
    if len({m['uid'] for m in accepted})!=len(accepted):raise ValueError('Repeated file in approved set')
    # Include exact identity metadata from archived shows, not mutable live hits/counts.
    selected_shows={sid:shows[sid] for sid in sorted({m['after']['sid'] for m in accepted})}
    plan={'schema':1,'moves':sorted(accepted,key=lambda m:m['uid']),'shows':selected_shows}
    stats['journal_planned']=sum(bool(m['journal']) for m in accepted)
    stats['unarchived_planned']=len(accepted)-stats['journal_planned']
    return plan,stats

async def recount(cat,ids):
    counts={}
    for i in range(0,len(ids),400):
        group=ids[i:i+400]
        rows=await cat.files.aggregate([{'$match':{'sid':{'$in':group}}},{'$group':{'_id':'$sid','n':{'$sum':1}}}])
        counts.update({d['_id']:d['n'] async for d in rows})
    ops=[UpdateOne({'_id':sid},{'$set':{'count':counts.get(sid,0)}}) for sid in ids]
    if ops:await cat.shows.bulk_write(ops,ordered=False)
    actual=await rows_for(cat.shows,'_id',ids)
    if any(len(actual.get(sid,[]))!=1 or actual[sid][0].get('count')!=counts.get(sid,0) for sid in ids):
        raise RuntimeError('Show count verification failed')
    return counts

async def apply(db,cat,approval):
    # Serialize with the running bot's existing federation reservation.
    async with cat._catalogue_write('cdl.recovery.approved'):
        plan,stats=await make_plan(cat,db)
        summary=public_summary(plan,stats)
        if summary['plan_digest']!=approval:raise ValueError('Live plan changed; run preview again')
        old_control=await cat.maintenance_state.find_one({'_id':CONTROL}) or {}
        pending_ids=set(old_control.get('targets',[])) if old_control.get('status')=='applying' else set()
        if not plan['moves'] and not pending_ids:return summary
        ids=sorted(plan['shows'])
        # Archive exact preimages for the small unjournaled subset; the original
        # journals already contain the complete preimages for the other files.
        for m in plan['moves']:
            if m['journal'] is None:
                rid=CONTROL+':file:'+m['uid']
                await cat.maintenance_state.update_one({'_id':rid},{'$setOnInsert':{'move':m,'at':time.time()}},upsert=True)
                saved=await cat.maintenance_state.find_one({'_id':rid})
                if saved.get('move')!=m:raise RuntimeError('Nonjournal backup differs')
        all_ids=sorted(set(ids)|pending_ids|{CDL})
        await cat.maintenance_state.update_one({'_id':CONTROL},{'$set':{'status':'applying','digest':approval,'targets':all_ids,'planned':len(plan['moves']),'at':time.time()}},upsert=True)
        # Restore original identity metadata for retired sources; never replace
        # a live show record. The numeric count is subsequently recalculated.
        existing=await rows_for(cat.shows,'_id',ids)
        inserts=[]
        for sid in ids:
            if sid in existing:continue
            d=dict(plan['shows'][sid]);d.pop('_id');d['count']=0
            d.setdefault('added',time.time());d.setdefault('hits',0)
            inserts.append(UpdateOne({'_id':sid},{'$setOnInsert':d},upsert=True))
        if inserts:await cat.shows.bulk_write(inserts,ordered=False)
        moved=0
        for offset in range(0,len(plan['moves']),300):
            batch=plan['moves'][offset:offset+300]
            live=await rows_for(cat.files,'_id',[m['uid'] for m in batch])
            if any(len(live.get(m['uid'],[]))!=1 or digest(selected(live[m['uid']][0],EVIDENCE+IDENTITY))!=m['evidence'] for m in batch):
                raise RuntimeError('File evidence changed after approval')
            result=await cat.files.bulk_write([UpdateOne({'_id':m['uid']},{'$set':m['after']}) for m in batch],ordered=False)
            if result.matched_count!=len(batch):raise RuntimeError('File write count mismatch')
            actual=await rows_for(cat.files,'_id',[m['uid'] for m in batch])
            for m in batch:
                if len(actual.get(m['uid'],[]))!=1:raise RuntimeError('File disappeared during verification')
                a=actual[m['uid']][0]
                if selected(a,IDENTITY)!=m['after'] or selected(a,EVIDENCE)!=selected(live[m['uid']][0],EVIDENCE):
                    raise RuntimeError('File verification mismatch')
            moved+=len(batch)
            print('CDL restored files:',moved,flush=True)
        # Also repair counts from any earlier interrupted run.
        if not await cat.shows.find_one({'_id':CDL},{'_id':1}) and not await cat.files.count_documents({'sid':CDL}):
            all_ids=[x for x in all_ids if x!=CDL]
        counts=await recount(cat,all_ids)
        retired=False
        if not counts.get(CDL,0) and not await refs(cat,CDL):
            result=await cat.shows.delete_one({'_id':CDL,'title':'CDL','count':0,'manual_title':{'$ne':True}})
            retired=bool(result.deleted_count)
        summary['empty_uploader_identity_retired']=retired
        await cat.maintenance_state.update_one({'_id':CONTROL},{'$set':{'status':'complete','restored':moved,'remaining_cdl':counts.get(CDL,0),'completed_at':time.time()}})
        summary.update({'catalogue_writes':moved,'restored':moved,'remaining_cdl':counts.get(CDL,0),'recounted':len(all_ids)})
        return summary

async def main(approval=None):
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=60000) for k in ('SERIES_MONGO_URI','SERIES_MONGO_URI_2')]
    try:
        dbs=[c[os.getenv(k) or os.getenv('SERIES_DB') or 'seriesbot'] for c,k in zip(clients,('SERIES_DB','SERIES_DB_2'))]
        db=FederatedDB(*dbs);cat=MongoSeriesCatalog(db)
        if approval:
            await db.load_state()
            summary=await apply(db,cat,approval)
        else:
            plan,stats=await make_plan(cat,db)
            summary=public_summary(plan,stats)
        print('CDL_RECOVERY_SUMMARY',json.dumps(summary,sort_keys=True),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--approve');args=ap.parse_args()
    if args.approve and (len(args.approve)!=64 or any(c not in '0123456789abcdef' for c in args.approve)):
        ap.error('exact preview digest required')
    asyncio.run(main(args.approve))
