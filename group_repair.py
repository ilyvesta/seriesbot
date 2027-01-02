"""Whole-series repairs from the read-only evidence registry.
Only an approved, bounded preview can reach the existing journaled writer.
"""
from collections import Counter,defaultdict
from dataclasses import replace
from pathlib import Path
import json
from fragment_repair import VIDEO,digest,guard
from series_catalog import SeriesFile,duplicate_key,stored_dupe_key
from series_group_evidence import MAX_GROUP,check_file,entry,identity_hash,file_evidence_hash,validate_manifest,manifest

PATH=Path(__file__).with_name('series-group-registry.json')
SUPPLEMENT_PATH=Path(__file__).with_name('series-group-supplement-20270102.json')
MAX_BATCH_FILES=1000
MAX_BATCH_GROUPS=140
MAX_PLAN_BYTES=2_000_000
MAX_DESTINATION_SAMPLE=80

def load_manifest(path=None):
    def read(p):
        if p.stat().st_size>2_000_000:raise ValueError('Group registry exceeds safe size')
        obj=json.loads(p.read_text(encoding='utf-8'))
        return obj,validate_manifest(obj)
    obj,entries=read(path or PATH)
    if path is not None:
        return entries,digest(obj)
    extra,additional=read(SUPPLEMENT_PATH)
    # Retain the original batch order, append the bounded addendum, and validate
    # the combined graph so an older rule cannot chain into a new destination.
    combined=entries+additional
    validate_manifest(manifest(combined))
    return combined,digest({'base':obj,'supplement':extra})

def split_batches(entries):
    result=[];batch=[];files=0
    for item in entries:
        if batch and (len(batch)>=MAX_BATCH_GROUPS or files+item['count']>MAX_BATCH_FILES):
            result.append(batch);batch=[];files=0
        batch.append(item);files+=item['count']
    if batch:result.append(batch)
    return result

def expected_fields(doc,target):
    record=replace(SeriesFile.from_doc(doc),sid=target['_id'],show=target['title'],year=target.get('year'))
    return {'sid':target['_id'],'show':target['title'],'year':target.get('year'),'dupe_key':stored_dupe_key(duplicate_key(record))}

def build_group(item,source,target,children,cfg):
    if source.get('manual_title') or target.get('manual_title'):
        return None,'manual protection'
    if not 1<=len(children)<=MAX_GROUP or source.get('count')!=len(children) or len({r['_id'] for r in children})!=len(children):
        return None,'incomplete physical child set'
    if entry(source,target,children)!=item:
        return None,'audit evidence changed'
    rows=[]
    for doc in sorted(children,key=lambda d:str(d['_id'])):
        why=check_file(doc,source,target,cfg)
        if why:return None,why
        rows.append({'before':doc,'before_sha256':digest(doc),'after_fields':expected_fields(doc,target)})
    return {'source_sid':source['_id'],'evidence':item,'rows':rows},None

def fingerprint(groups,batch,manifest_hash):
    return digest({'schema':1,'kind':'groups','batch':batch,'manifest':manifest_hash,'groups':groups})

async def build_registry(ctx,batch):
    entries,mhash=load_manifest()
    batches=split_batches(entries)
    if type(batch) is not int or not 1<=batch<=len(batches):
        raise ValueError(f'Choose /repair groups preview 1–{len(batches)}.')
    cat=ctx.series_catalog;cfg=await ctx.settings()
    selected=batches[batch-1]
    ids={r['source'] for r in selected}|{r['target'] for r in selected}
    shows=defaultdict(list)
    for d in [d async for d in cat.shows.find({'_id':{'$in':list(ids)}})]:
        shows[d['_id']].append(d)
    held=Counter();groups=[];size=0
    for item in selected:
        if ctx.maintenance_stop.is_set():raise ValueError('Preview stopped; no catalogue changes.')
        sid=item['source'];source=shows[sid];target=shows[item['target']]
        if not source:
            # Missing identity is not evidence that repair succeeded. Detect orphaned children.
            n=await cat.files.count_documents({'sid':sid})
            held['absent source with children' if n else 'source no longer present']+=n or item['count']
            continue
        if len(source)!=1 or len(target)!=1:
            held['missing or duplicate identity']+=item['count'];continue
        if identity_hash(source[0],True)!=item['source_hash'] or identity_hash(target[0])!=item['target_hash']:
            held['audit identity or count changed']+=item['count'];continue
        children=[d async for d in cat.files.find({'sid':sid}).limit(MAX_GROUP+1)]
        g,why=build_group(item,source[0],target[0],children,cfg)
        if why:held[why]+=item['count'];continue
        n=len(json.dumps(g,ensure_ascii=False,default=str).encode())
        if size+n>MAX_PLAN_BYTES:
            held['batch size limit; re-preview this batch']+=item['count'];continue
        size+=n;groups.append(g)
    return groups,fingerprint(groups,batch,mhash),dict(held),len(batches),mhash

async def destination_evidence(cat,target,cfg,exclude):
    # Existing files must independently agree with their destination and numbering.
    rows=[d async for d in cat.files.find({'sid':target['_id'],'kind':'episode','ext':{'$in':list(VIDEO)+[e.upper() for e in VIDEO]}}).limit(MAX_DESTINATION_SAMPLE)]
    valid=set()
    for d in rows:
        if d['_id'] in exclude:continue
        if check_file(d,target,target,cfg) is None:valid.add(d['_id'])
        if len(valid)>=2:return True
    return False

async def guarded(ctx,g,pending=False):
    cat=ctx.series_catalog;cfg=await ctx.settings()
    item=g['evidence'];rr=g['rows'];source_sid=g['source_sid']
    if item['source']!=source_sid or len(rr)!=item['count'] or file_evidence_hash([r['before'] for r in rr])!=item['evidence']:
        return 'frozen audit evidence changed',None
    shows=[d async for d in cat.shows.find({'_id':{'$in':[source_sid,item['target']]}})]
    sources=[d for d in shows if d['_id']==source_sid]
    targets=[d for d in shows if d['_id']==item['target']]
    if len(targets)!=1 or identity_hash(targets[0])!=item['target_hash']:
        return 'destination identity evidence changed',None
    # Pending groups may already have moved children and retired the source.
    # The journal and common guard validate the exact remaining child set.
    if not pending and (len(sources)!=1 or identity_hash(sources[0],True)!=item['source_hash']):
        return 'source identity evidence changed',None
    first=rr[0]['before'];source={'_id':source_sid,'title':first['show'],'year':first.get('year')}
    target=targets[0]
    for r in rr:
        b=r['before'];a=r['after_fields']
        why=check_file(b,source,target,cfg)
        if why:return why,None
        if digest(b)!=r['before_sha256'] or a!=expected_fields(b,target):
            return 'frozen mapping changed',None
    if not await destination_evidence(cat,target,cfg,{r['before']['_id'] for r in rr}):
        return 'existing destination video evidence',None
    return await guard(ctx,g,pending)
