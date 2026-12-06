"""v17.5 identity evidence, bounded manifest and catalogue-aware parsing.

No TMDB calls in the bot. A deployment-local, strictly validated manifest is
produced/reviewed off-host. Ambiguous or unsupported evidence fails closed.
"""
from __future__ import annotations
import hashlib, json, logging, math, re
from dataclasses import replace
from pathlib import Path
from normalize import normalize, core_key

log=logging.getLogger(__name__)
MAX_MAP=5000
MAX_BYTES=1024*1024
MANIFEST=Path(__file__).with_name('verified-identities.json')
LEADING=re.compile(r'(?i)^\s*(?:\[[^\]]{1,40}\]\s*)*(?:S\s*\d{1,2}[ ._-]*E(?:P)?[ ._-]*\d{1,4}|\d{1,2}x\d{1,4}|E(?:P(?:ISODE)?)?[ ._-]*\d{1,4})(?=[ ._\-\])]|$)')


def key(t): return core_key(normalize(t))

def sid(t,y): return hashlib.sha1((key(t)+(f'-{y}' if y else '')).encode()).hexdigest()[:12]

def read_manifest(path=MANIFEST):
    if not Path(path).exists(): return {}
    if Path(path).stat().st_size>MAX_BYTES: raise ValueError('Identity manifest exceeds 1 MB')
    obj=json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(obj,dict) or obj.get('schema')!=1 or not isinstance(obj.get('mappings'),list): raise ValueError('Invalid identity manifest schema')
    if len(obj['mappings'])>MAX_MAP: raise ValueError('Too many verified mappings')
    out={}
    for row in obj['mappings']:
        if not isinstance(row,dict) or row.get('verified') is not True: raise ValueError('Manifest contains unverified entry')
        a,b=row.get('source_title'),row.get('target_title'); y,z=row.get('source_year'),row.get('target_year')
        if not all(isinstance(t,str) and 0<len(t)<=110 for t in (a,b)) or normalize(a)!=normalize(b):
            raise ValueError('Only exact normalized same-title year mappings are accepted')
        if any(v is not None and (type(v) is not int or not 1888<=v<=2100) for v in (y,z)) or y==z: raise ValueError('Invalid year mapping')
        if type(row.get('tmdb_id')) is not int or row['tmdb_id']<=0: raise ValueError('Missing verified TMDB ID')
        if not isinstance(row.get('evidence'),str) or not 8<=len(row['evidence'])<=500: raise ValueError('Missing verification evidence')
        src,dst=sid(a,y),sid(b,z)
        if src in out or src==dst: raise ValueError('Duplicate or self identity mapping')
        edge=row.get('stale_alias')
        if edge is not None:
            if (not isinstance(edge,dict) or set(edge)!={'id','sid','updated'} or
                edge.get('id') not in (src,dst) or not isinstance(edge.get('sid'),str) or
                not re.fullmatch(r'[a-f0-9]{12}',edge['sid']) or edge['sid'] in (src,dst) or
                type(edge.get('updated')) not in (int,float) or not math.isfinite(edge['updated'])):
                raise ValueError('Invalid reviewed stale alias')
        out[src]={**row,'source_sid':src,'target_sid':dst}
    if any(r['target_sid'] in out for r in out.values()): raise ValueError('Chained/circular verified mappings are not allowed')
    return out

try:
    VERIFIED=read_manifest()
except (ValueError,OSError,TypeError) as exc:
    log.error('Invalid identity manifest; canonical mapping disabled: %s',exc)
    VERIFIED={}


def manifest_fingerprint():
    return hashlib.sha256(json.dumps(VERIFIED,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


async def verified_target(cat, title, year):
    """Only apply an explicit reviewed mapping to a live, unlocked target.
    The alias graph is checked separately, never overwritten here."""
    row=VERIFIED.get(sid(title,year))
    if not row or normalize(title)!=normalize(row['source_title']) or year!=row['source_year']: return None
    from alias_integrity import snapshot
    a,b=row['source_sid'],row['target_sid']
    _,shows,targets,bad,_=await snapshot(cat,{a,b})
    if a in bad or b in bad or targets.get(a,a) not in (a,b) or targets.get(b,b)!=b: return None
    src,dst=shows.get(a),shows.get(b)
    if src and (src.get('manual_title') or normalize(src.get('title'))!=normalize(row['source_title']) or src.get('year')!=row['source_year']): return None
    if not dst or dst.get('manual_title') or normalize(dst.get('title'))!=normalize(row['target_title']) or dst.get('year')!=row['target_year']: return None
    if await cat.files.find_one({'sid':a,'$or':[{'adopted':True},{'manual_title':True}]},{'_id':1}): return None
    settings=await cat._db.settings.find_one({'_id':'main'},{'manual_title_overrides':1}) or {}
    if a in (settings.get('manual_title_overrides') or {}) or b in (settings.get('manual_title_overrides') or {}): return None
    return row


async def corroborate_parent(cat, title, year, season, eps, *, require_episode_evidence=False, rules=None):
    """A unique existing parent across both clusters. For episode-first text,
    require independently title-first filenames covering nearby episodes.
    A singleton or technical tag cannot prove a parent."""
    from series_parse import parse_series
    if not title or not eps: return None
    rows=await cat.shows.find({'key':key(title)}).limit(12).to_list(length=12)
    if len(rows)>=12: return None
    rows=[r for r in rows if normalize(r.get('title'))==normalize(title) and (year is None or r.get('year')==year)]
    # Do not pick the most popular year or a random physical record.
    if len(rows)!=1: return None
    r=rows[0]
    if not require_episode_evidence: return r if r.get('manual_title') or int(r.get('count',0) or 0)>=1 else None
    if r.get('manual_title'): return r
    if int(r.get('count',0) or 0)<2: return None
    around=sorted({n for e in eps for n in (e-1,e,e+1) if n>=0})[:90]
    # Two bounded samples: nearby episodes and title-first evidence from the
    # same season. No full-catalogue cache or regex scan in the hot path.
    nearby=await cat.files.find({'sid':r['_id'],'season':season,'episodes':{'$in':around}}, {'name':1,'episodes':1}).limit(12).to_list(length=12)
    proof=set()
    for d in nearby:
        n=d.get('name','')
        if LEADING.match(n): continue
        p=parse_series(n,rules=rules)
        if p.kind=='episode' and normalize(p.show)==normalize(title) and p.season==season and (not year or not p.year or p.year==year):
            proof.update(p.episodes)
    return r if len(proof)>=2 else None


async def bracketed_run(cat, p, channel, message_id, rules=None):
    """Four immediately adjacent posts, all independently parsed, with exact
    sequential numbering. Never infer a parent from a single neighbour or
    from the existing contaminated series label."""
    if channel is None or message_id is None or len(p.episodes)!=1 or not p.season or p.year:
        return None
    e=p.episodes[0]
    if e<3 or message_id<3: return None
    offsets=(-2,-1,1,2)
    mids=[message_id+d for d in offsets]
    rows=await cat.files.find({'channel':int(channel),'message_id':{'$in':mids}}, {'sid':1,'show':1,'year':1,'season':1,'episodes':1,'name':1,'message_id':1,'adopted':1,'manual_title':1}).limit(5).to_list(length=5)
    if len(rows)!=4 or len({d.get('sid') for d in rows})!=1: return None
    from series_parse import parse_series
    by_mid={d['message_id']:d for d in rows}
    for delta in offsets:
        d=by_mid.get(message_id+delta)
        if not d or d.get('adopted') or d.get('manual_title') or d.get('season')!=p.season or d.get('episodes')!=[e+delta] or LEADING.match(d.get('name','')): return None
        r=parse_series(d.get('name',''),rules=rules)
        if r.kind!='episode' or not r.explicit or r.season!=p.season or r.episodes!=(e+delta,) or normalize(r.show)!=normalize(d.get('show')) or r.year and r.year!=d.get('year'): return None
    dst=rows[0]
    parent=await cat.shows.find_one({'_id':dst['sid']})
    if not parent or parent.get('manual_title') or parent.get('year')!=dst.get('year') or normalize(parent.get('title'))!=normalize(dst.get('show')): return None
    return parent


async def contextual_read(cat, name, caption='', promos=(), rules=None, *, channel=None, message_id=None):
    """Return the parse, or an explicitly held reading. Only ambiguous layouts
    perform indexed parent lookups. Pure title-first parsing stays unchanged."""
    from series_catalog import _resolve_parsed, _strip_custom_promos, _parse_series_text
    from series_parse import SeriesParsed, strip_title_groups
    p,_=_resolve_parsed(name,caption,promos,rules=rules)
    raw=_strip_custom_promos(name,promos)
    if 'parent_required' in p.rule_hits:
        parent=await corroborate_parent(cat,p.show,p.year,p.season,p.episodes,rules=rules)
        if not parent: return replace(p,kind='none',ep_title=p.ep_title or p.show,show='',hint='episode_title_only')
        p=replace(p,show=parent['title'],year=parent.get('year'),rule_hits=(*p.rule_hits,'catalogue_parent'))
    lead=LEADING.match(raw)
    from parser_rules import is_protected_title
    if p.kind=='episode' and p.show and is_protected_title(p.show,rules): return p
    if not lead or p.from_caption or p.uploader or (set(p.rule_hits)-{'catalogue_parent','parent_required'}) & __import__('layouts175').NEW_RULES: return p
    # Technical metadata or a leading bracket alone does not prove identity.
    if p.kind not in ('episode','none') or not p.episodes: return p
    if caption:
        cp=_parse_series_text(caption,promos,rules=rules)
        if cp.kind=='episode' and cp.show and cp.explicit and not LEADING.match(_strip_custom_promos(caption,promos)) and cp.episodes==p.episodes and (not p.season or not cp.season or p.season==cp.season):
            # A credible explicit conflicting filename is handled below, not
            # automatically overridden by a different named caption.
            if p.kind=='none' or normalize(p.show)==normalize(cp.show): return replace(cp,from_caption=True)
    title=p.show or p.ep_title
    if not title: return p
    title=strip_title_groups(title,promos)
    parent=await corroborate_parent(cat,title,p.year,p.season,p.episodes,require_episode_evidence=True,rules=rules)
    ep_title=''
    # A delimited "Series - Episode Title" is recoverable if the series is
    # corroborated. Never recursively truncate ordinary hyphenated titles.
    if not parent:
        tail=raw[lead.end():].strip(' -_.')
        match=re.match(r'(.+?)\s+[-–—]\s+(.+)',tail)
        if match:
            t=strip_title_groups(match[1],promos)
            parent=await corroborate_parent(cat,t,p.year,p.season,p.episodes,require_episode_evidence=True,rules=rules)
            if parent: ep_title=re.sub(r'(?i)\.(mkv|mp4|avi|webm)$','',match[2])
    if not parent and not caption and title and not await cat.shows.find_one({'key':key(title),'$or':[{'count':{'$gt':1}},{'manual_title':True}]},{'_id':1}):
        parent=await bracketed_run(cat,p,channel,message_id,rules)
        if parent: return replace(p,kind='episode',show=parent['title'],year=parent.get('year'),ep_title=p.ep_title or title,hint='',explicit=True,rule_hits=(*p.rule_hits,'channel_context'))
    if not parent: return replace(p,kind='none',show='',ep_title=p.ep_title or title,hint='episode_title_only')
    return replace(p,kind='episode',show=parent['title'],year=parent.get('year'),ep_title=ep_title or (p.ep_title if p.kind=='episode' else ''),hint='',explicit=True,rule_hits=(*p.rule_hits,'catalogue_parent'))


async def retire_verified(cat, before, after):
    """Retire a fully emptied verified identity. Called inside repair's durable
    pending item and federation lock. Reference updates are idempotent.
    Non-verified parser fragments are not aliases: their old links may have
    been ambiguous and should not redirect to arbitrary destinations."""
    row=VERIFIED.get(before['sid'])
    if not row or row['target_sid']!=after['sid']: return False
    a,b=before['sid'],after['sid']
    if await cat.files.count_documents({'sid':a}): return False
    check=await verified_target(cat,row['source_title'],row['source_year'])
    if not check: return False
    src=await cat.shows.find_one({'_id':a})
    if src and src.get('manual_title'): return False
    await cat.maintenance_state.update_one({'_id':'identity175:'+a},{'$setOnInsert':{'mapping':row,'original_show':src or {}}},upsert=True)
    async for d in cat.watch.find({'sids':a},{'uid':1,'sids':1}):
        sids=list(dict.fromkeys(b if x==a else x for x in d.get('sids',[])))
        await cat.watch.update_one({'_id':d['_id']},{'$set':{'sids':sids}})
    async for d in cat.progress.find({'sid':a}):
        await cat.progress.update_one({'uid':d['uid'],'sid':b},{'$setOnInsert':{k:d.get(k) for k in ('season','episode','resolution','updated')}},upsert=True)
        await cat.progress.delete_one({'_id':d['_id']})
    await cat.requests.update_many({'sid':a},{'$set':{'sid':b}})
    await cat.movies.update_many({'sid':a},{'$set':{'sid':b}})
    # Write the redirect only after source removal, so v17.4's live-identity
    # conflict guard never blesses an incomplete consolidation.
    await cat.shows.delete_many({'_id':a,'manual_title':{'$ne':True}})
    await cat.aliases.update_one({'_id':a},{'$set':{'sid':b},'$setOnInsert':{'updated':__import__('time').time()}},upsert=True)
    cat.clear_cache()
    return True
