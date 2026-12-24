"""Shared number-preserving group evidence; no database mutations."""
import hashlib,json,re
from normalize import normalize
from series_catalog import _parse_series_text, alias_title_is_safe
from series_parse import VIDEO_EXTS

MAX_GROUP=50
MAX_CANDIDATES=3000
FIELD_NAMES=('sid','show','year','name','caption','ext','kind','season','episodes','manual_title','adopted','special','part','absolute')

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,default=str,separators=(',',':')).encode()).hexdigest()

def identity_hash(doc,source=False):
    keys=('title','year','manual_title','count') if source else ('title','year','manual_title')
    return digest([str(doc['_id']),*[doc.get(k) for k in keys]])

def file_evidence_hash(rows):
    return digest(sorted([[str(d['_id']),*[d.get(k) for k in FIELD_NAMES]] for d in rows],key=lambda r:r[0]))

def entry(source,target,rows):
    return {'source':source['_id'],'target':target['_id'],'count':len(rows),'source_hash':identity_hash(source,True),'target_hash':identity_hash(target),'evidence':file_evidence_hash(rows)}

def manifest(groups):
    return {'schema':1,'kind':'whole-series-number-preserving','groups':sorted(groups,key=lambda x:x['source'])}

def validate_manifest(obj):
    if set(obj)!={'schema','kind','groups'} or obj['schema']!=1 or obj['kind']!='whole-series-number-preserving' or not isinstance(obj['groups'],list) or not 1<=len(obj['groups'])<=MAX_CANDIDATES:
        raise ValueError('Invalid series group registry')
    sources=set();targets=set()
    for row in obj['groups']:
        if set(row)!={'source','target','count','source_hash','target_hash','evidence'} or any(not isinstance(row[k],str) or not re.fullmatch('[a-f0-9]{12}',row[k]) for k in ('source','target')) or any(not isinstance(row[k],str) or not re.fullmatch('[a-f0-9]{64}',row[k]) for k in ('source_hash','target_hash','evidence')) or type(row['count']) is not int or not 1<=row['count']<=MAX_GROUP or row['source'] in sources:
            raise ValueError('Invalid series group evidence')
        sources.add(row['source']);targets.add(row['target'])
    if sources&targets or sum(r['count'] for r in obj['groups'])>15000 or obj!=manifest(obj['groups']):
        raise ValueError('Chained, oversized or unordered registry')
    return obj['groups']

def check_file(d,s,t,cfg):
    if not alias_title_is_safe(t.get('title'),cfg.get('custom_promos') or []):return 'unsafe_uploader_destination'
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
