"""Bounded, exact-evidence MST3K family repair. Original series only.
The fragment journal engine owns every write, including recovery after interruption.
"""
from collections import Counter, defaultdict
import json
from dataclasses import replace
import re
from fragment_repair import VIDEO, digest, guard
from normalize import normalize
from series_catalog import SeriesFile, _parse_series_text, show_id, duplicate_key, stored_dupe_key

MAX_SHOWS=100
MAX_GROUP=20
MAX_FILES=250
TITLE='MST3K'
TARGET=show_id(TITLE,None)

def evidence(doc,cfg):
    if any(doc.get(k) for k in ('manual_title','adopted','special','part','absolute')):
        return 'protected or special file'
    if normalize(doc.get('show'))!='mst3k' or not isinstance(doc.get('year'),int):
        return 'wrong source identity'
    if doc.get('kind')!='episode' or len(doc.get('episodes') or [])!=1:
        return 'not a single episode'
    name=doc.get('name') or ''
    ext=str(doc.get('ext') or '').casefold()
    if ext not in VIDEO or name.rsplit('.',1)[-1].casefold()!=ext:
        return 'video extension evidence'
    promos=cfg.get('custom_promos') or []
    rules=cfg.get('parser_rules')
    p=_parse_series_text(name,promos,rules=rules)
    number=(doc.get('season',0),tuple(doc.get('episodes') or ()),doc.get('kind'))
    if (normalize(p.show)!='mst3k' or p.year is not None or (p.season,p.episodes,p.kind)!=number
        or 'mst3k_episode_film_year' not in p.rule_hits or p.special or p.part or p.absolute):
        return 'filename or episode evidence'
    # The stored year must be the title-of-the-feature year, not an unrelated year.
    m=re.search(r'\((\d{4})\)\s*$',p.ep_title or '')
    if not m or int(m[1])!=doc['year']:
        return 'feature year evidence'
    for line in (doc.get('caption') or '').splitlines():
        c=_parse_series_text(line,promos,rules=rules)
        if c.kind in ('episode','pack') and c.show:
            if normalize(c.show)!='mst3k' or (c.season,c.episodes,c.kind)!=number or c.year not in (None,doc['year']) or c.special or c.part:
                return 'caption disagreement'
            if c.ep_title and p.ep_title and normalize(c.ep_title)!=normalize(p.ep_title):
                return 'caption episode title disagreement'
    return None

def build_group(source,target,children,cfg):
    if source.get('manual_title') or target.get('manual_title'):
        return None,'manual protection'
    sid=source['_id']
    if (target['_id']!=TARGET or target.get('title')!=TITLE or target.get('year') is not None
        or source.get('title')!=TITLE or not isinstance(source.get('year'),int)
        or sid!=show_id(TITLE,source['year']) or sid==TARGET):
        return None,'noncanonical identity'
    if not 1<=len(children)<=MAX_GROUP or source.get('count')!=len(children) or len({d['_id'] for d in children})!=len(children):
        return None,'incomplete physical child set'
    rows=[]
    for doc in sorted(children,key=lambda d:d['_id']):
        if doc.get('sid')!=sid or doc.get('year')!=source['year'] or doc.get('show')!=source['title']:
            return None,'source identity disagreement'
        why=evidence(doc,cfg)
        if why:return None,why
        rec=replace(SeriesFile.from_doc(doc),sid=TARGET,show=TITLE,year=None)
        rows.append({'before':doc,'before_sha256':digest(doc),'after_fields':{'sid':TARGET,'show':TITLE,'year':None,'dupe_key':stored_dupe_key(duplicate_key(rec))}})
    return {'source_sid':sid,'rows':rows},None

def fingerprint(groups):
    return digest({'schema':1,'kind':'mst3k','groups':groups})

async def build_registry(ctx):
    cat=ctx.series_catalog;cfg=await ctx.settings()
    shows=[d async for d in cat.shows.find({'title':TITLE}).limit(MAX_SHOWS+1)]
    if len(shows)>MAX_SHOWS:raise ValueError('MST3K identity bound exceeded, no preview.')
    targets=[d for d in shows if d.get('year') is None]
    if len(targets)!=1 or targets[0]['_id']!=TARGET or targets[0].get('count',0)<2:
        raise ValueError('No unique established yearless MST3K destination.')
    target=targets[0]
    if await cat.files.count_documents({'sid':TARGET,'ext':{'$in':list(VIDEO)+[e.upper() for e in VIDEO]},'kind':'episode'})<2:
        raise ValueError('Insufficient existing destination video evidence.')
    by=defaultdict(list)
    for d in shows:by[d['_id']].append(d)
    groups=[];held=Counter();total=0
    for sid,docs in sorted(by.items()):
        if sid==TARGET:continue
        if ctx.maintenance_stop.is_set():raise ValueError('Preview stopped.')
        children=[d async for d in cat.files.find({'sid':sid}).limit(MAX_GROUP+1)]
        total+=len(children)
        if total>MAX_FILES:raise ValueError('MST3K file bound exceeded; no preview.')
        if len(docs)!=1:
            held['duplicate source identity']+=len(children);continue
        g,why=build_group(docs[0],target,children,cfg)
        if why:held[why]+=len(children)
        else:groups.append(g)
    if len(json.dumps(groups,ensure_ascii=False,default=str).encode())>2_000_000:raise ValueError('MST3K frozen evidence exceeds safe size.')
    return groups,fingerprint(groups),dict(held)

async def guarded(ctx,g,pending=False):
    cfg=await ctx.settings()
    if await ctx.series_catalog.files.count_documents({'sid':TARGET,'ext':{'$in':list(VIDEO)+[e.upper() for e in VIDEO]},'kind':'episode'})<2:
        return 'destination video evidence',None
    for r in g['rows']:
        b=r['before'];a=r['after_fields']
        why=evidence(b,cfg)
        if why:return why,None
        rec=replace(SeriesFile.from_doc(b),sid=TARGET,show=TITLE,year=None)
        if (digest(b)!=r['before_sha256'] or b['sid']!=g['source_sid'] or
            a!={'sid':TARGET,'show':TITLE,'year':None,'dupe_key':stored_dupe_key(duplicate_key(rec))}):
            return 'frozen mapping changed',None
    return await guard(ctx,g,pending)
