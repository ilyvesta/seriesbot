"""v17.3 bounded, reviewed repairs. No automatic mutations on startup.

A plan stores before/after fingerprints and a durable cursor, not an entire
catalogue. The same federation reservation as indexing serializes each item.
Uncertain identities are reported, never silently deleted or merged.
"""
from __future__ import annotations
import asyncio
import copy
import hashlib
import json
import logging
import re
import secrets
import time
from alias_integrity import snapshot as alias_snapshot, reviewed_quarantine_plan, quarantine_one, MAX_ALIASES, ACTIVE_KEY
from dataclasses import replace
from html import escape

from normalize import normalize, core_key
from series_catalog import (SeriesFile, from_message, _strip_custom_promos, effective_promos,
                            alias_title_is_safe, show_id, adopt_episode_number)
from series_parse import parse_series, strip_title_groups, NON_INDEXABLE_EXTS, SUB_EXTS
from series_handlers import reparse_downgrade, _identity_destination
from identity175 import contextual_read, verified_target, manifest_fingerprint, retire_verified, VERIFIED, LEADING
from layouts175 import NEW_RULES, SKIP_RULES as NEW_SKIP_RULES, PATTERN as NEW_PATTERN, opaque

log = logging.getLogger(__name__)
LIMIT = 100
SCAN_LIMIT = 2000
# Only verified newly-supported layouts are recovered automatically from skipped
# records. Other skips remain for /reparse skipped or explicit run adoption.
SKIP_LAYOUT = r'^(?:AnimeRG_|\[SO\]\s*\[\d+\s*[-–]|\[(?:KR|TH|CN|JP|TW)\]\s*E)'
SKIP_QUERY = {'name':{'$regex':SKIP_LAYOUT,'$options':'i'},
              'category':{'$in':['ambiguous','unreadable','unrecognised_series']},
              'code':{'$nin':['non_video_file','possible_duplicate']},'repair_original':{'$exists':False}}
SKIP_RULES = {'animerg_numbered_episode','so_bracketed_episode','fanszz_episode_first','catalogue_parent','channel_context'} | NEW_SKIP_RULES
SKIP_QUERY['name']['$regex'] = '(?:'+SKIP_LAYOUT+')|(?:'+NEW_PATTERN.removeprefix('(?i)')+')|(?:'+LEADING.pattern.removeprefix('(?i)')+')'
# Mongo patterns narrow candidates; parser evidence decides the proposed change.
PATTERNS = {
    'v175-layouts': NEW_PATTERN.removeprefix('(?i)'),
    'anime-layouts': r'^(?:AnimeRG_|\[SO\]\s*\[\d+\s*[-–])',
    'end': r'(^|[._\s\-(])(?:end|finale|final)(?=$|[._\s\-)])',
    'timestamps': r'^\d{10}[._ -]',
    'codec': r'(?:\d{3,4}p[xh]26[45]|×26[45])',
    'numbering': r'(?:\b(?:19|20)\d{2}\b|[._\s](?:\d{3,4})[._\s]|\bE\d{1,4}\s*[-–]\s*\d|^\d{1,3}[._ -])',
    'unreadable': r'^(?:\d{10}[_-]\d+|[a-f0-9]{32}|[a-f0-9]{8}-[a-f0-9]{4}-|(?:S0S|SND|MA)-[^ ]+\s+\d+_hls|\d{2}\.\d{2}\.\d{4}[_ ]\d{2}\.\d{2}\.\d{2}[_ ]REC)',
    'years': r'(?<!\d)(?:19|20)\d{2}(?!\d)',
    'ranges': r'(?<![A-Za-z0-9])E\d{1,4}\s*[-–]\s*\d',
    'documents': r'\.(?:txt|nfo|pdf|epub|flac|mp3|aac|m4a|wav|ogg|opus|jpg|jpeg|png|gif|exe|apk)$',
    'prefixes': r'^(?:is\s+@ADrama_Lovers|\d{10}[._ -]|@ADrama_Lovers[._ -]|\d{1,3}[._ -]|(?:19|20)\d{2}[._-]\d{2}[._-]\d{2})',
    'episode-titles': r'^\s*(?:S\d{1,2}[ ._-]*E\d{1,4}|\d{1,2}x\d{1,4}|E(?:P(?:ISODE)?)?[ ._-]*\d{1,4})',
}
HELP = '''<b>Catalogue repair (v17.6)</b>
/repair fragments — preview frozen number-preserving corrections
/repair mst3k — preview original-series feature-year corrections
/repair groups preview BATCH — verified whole-series groups, no episode renumbering
/repair fragments status · review PAGE · apply TOKEN · resume · discard
/repair all — quarantine unsafe aliases then repair known patterns and affected shows
/repair aliases — read-only alias integrity summary
/repair all deep — one approval for a complete file identity scan
/repair all clean — targeted repair plus conservative isolation of confirmed invalid single-file identities
/repair bulk years — year candidates (verified manifest only for cross-year consolidation)
/repair identitymap — read-only count of approved external mappings
/repair bulk CATEGORY [argument] — one approval for a targeted operation (e.g. /repair bulk end or /repair bulk show Shameless US)
/repair bulk isolate all — explicitly return confirmed unresolved records to skipped review
/repair cancel — abandon a stopped bulk job (not undo)
/repair end dry — completion markers
/repair timestamps dry — timestamp prefixes
/repair codec dry — quality/codec tags
/repair numbering dry — candidate numbering issues
/repair years dry · /repair ranges dry
/repair prefixes dry · /repair documents dry · /repair unreadable dry
/repair episode-titles dry · /repair singles dry
/repair isolate documents|years|episode-titles|unreadable — preview moving confirmed unresolved records into skipped review
/repair promo TOKEN · /repair show EXACT TITLE (year optional)
/repair runs CHANNEL [AFTER_MESSAGE] — discover suspicious indexed runs
/repair run CHANNEL:FROM-TO | TITLE [(year)] | Season N (optional)
/repair review [page] — inspect every proposed change (including review-only records)
/repair apply TOKEN — approve a bulk job or a single manual preview
/repair next — next bounded page (after apply or discard)
/repair discard — discard unapplied preview, keep cursor
/repair status · /repair stop · /repair resume · /repair history
Bulk jobs automatically advance through internal batches after one approval. Uncertain results stay in the catalogue unless explicitly isolated after review. Documents and unresolved year collisions are not reassigned automatically. The clean option preserves original records in skipped review. Existing skipped runs still use /adopt. No Telegram posts are deleted.'''


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def policy_config(promos,rules):
    return fingerprint([promos,rules,"17.5",manifest_fingerprint()])


def _key(uid):
    return f'repair173:{int(uid)}'


async def _load(ctx, uid):
    return await ctx.series_catalog.maintenance_state.find_one({'_id': _key(uid)})


async def _save(ctx, uid, plan):
    await ctx.series_catalog.maintenance_state.update_one({'_id': _key(uid)}, {'$set': {k:v for k,v in plan.items() if k != '_id'}}, upsert=True)


async def _save_progress(ctx, uid, plan):
    await ctx.series_catalog.maintenance_state.update_one({'_id': _key(uid), 'token':plan['token']},
        {'$set': {k:plan[k] for k in ('status','pos','pending','applied','held','bulk') if k in plan}})


async def _inputs(ctx):
    settings = await ctx.settings()
    manual=await ctx.series_catalog.manual_title_map()
    manual.update(settings.get('manual_title_overrides') or {})
    return effective_promos(settings.get('series_promos', [])), settings.get('parser_rules'), manual


def _title_year(value):
    m = re.fullmatch(r'(.*?)\s*\((19\d{2}|20\d{2})\)', value.strip())
    return (m.group(1).strip(), int(m.group(2))) if m else (value.strip(), None)


async def _exact(ctx, value, allow_new=False):
    if value.startswith('sid:'):
        row=await ctx.series_catalog.shows.find_one({'_id':value[4:].strip()})
        if not row: raise ValueError('Show SID not found.')
        return row
    title, year = _title_year(value)
    if not title or len(title) > 110:
        raise ValueError('Supply a title of 1–110 characters.')
    query = {'key': core_key(normalize(title))}
    if year is not None: query['year'] = year
    rows = [d async for d in ctx.series_catalog.shows.find(query).limit(30)]
    if len(rows) > 1:
        raise ValueError('Multiple matching show identities. Include the year or use an exact show SID with /repair show sid:ID.')
    if rows: return rows[0]
    if allow_new: return {'_id':show_id(title,year), 'title':title,'year':year}
    raise ValueError('No matching show. Check the stored title with /showinfo.')


async def query_for(ctx, mode, argument, promos=None):
    cat=ctx.series_catalog
    if mode=='all':
        if argument not in ('','deep','clean'): raise ValueError('Use /repair all, /repair all deep or /repair all clean.')
        if argument=='deep': return {},None
        if promos is None: promos,_,_=await _inputs(ctx)
        patterns=list(PATTERNS.values())+[r'\.(?:mp4mp4|mkvmkv|aviavi)$',r'\.(?:mp4|mkv|avi)\.(?:mp4|mkv|avi)$']
        for promo in promos:
            words=[x for x in re.split(r'[._\s-]+',promo) if x]
            if words: patterns.append(r'(?<![A-Za-z0-9])'+r'[._\s-]+'.join(re.escape(x) for x in words)+r'(?![A-Za-z0-9])')
        pat='|'.join('(?:'+x+')' for x in patterns)
        query={'$or':[{'name':{'$regex':pat,'$options':'i'}},{'show':{'$regex':pat,'$options':'i'}}]}
        if VERIFIED: query['$or'].append({'sid':{'$in':list(VERIFIED)}})
        return query,({'clean':True} if argument=='clean' else None)
    if mode=='isolate':
        if argument not in ('documents','years','episode-titles','unreadable','all'):
            raise ValueError('Use /repair isolate documents|years|episode-titles|unreadable|all.')
        if argument=='all':
            pat='|'.join('(?:'+PATTERNS[x]+')' for x in ('documents','years','episode-titles','unreadable'))
            query={'$or':[{'name':{'$regex':pat,'$options':'i'}},{'show':{'$regex':pat,'$options':'i'}}]}
        else: query,_=await query_for(ctx,argument,'')
        return query,{'category':argument}
    if mode in PATTERNS:
        # Look at both stored and raw names; some earlier parses removed the clue.
        pat=PATTERNS[mode]
        q={'$or':[{'name':{'$regex':pat,'$options':'i'}},{'show':{'$regex':pat,'$options':'i'}}]}
        if mode=='years' and VERIFIED: q['$or'].append({'sid':{'$in':list(VERIFIED)}})
        return q,None
    if mode=='promo':
        if not argument or len(argument)>100: raise ValueError('Supply one promo token (1–100 characters).')
        pat=r'[._\s-]+'.join(re.escape(x) for x in argument.split())
        return {'$or':[{'name':{'$regex':pat,'$options':'i'}},{'show':{'$regex':pat,'$options':'i'}}]},None
    if mode=='show':
        if argument.startswith('sid:'):
            row=await cat.shows.find_one({'_id':argument[4:]})
            if not row: raise ValueError('Show SID not found.')
        else: row=await _exact(ctx,argument)
        return {'sid':row['_id']},None
    if mode=='run':
        parts=[x.strip() for x in argument.split('|')]
        if len(parts) not in (2,3): raise ValueError('Use CHANNEL:FROM-TO | TITLE | Season N (optional).')
        m=re.fullmatch(r'(-?\d+):(\d+)(?:-(\d+))?',parts[0])
        if not m: raise ValueError('Invalid channel/message range.')
        ch,lo,hi=int(m[1]),int(m[2]),int(m[3] or m[2])
        if hi<lo or hi-lo>3000: raise ValueError('Range must be ascending and at most 3000 message IDs wide.')
        dest=await _exact(ctx,parts[1],allow_new=True)
        season=None
        if len(parts)==3:
            sm=re.fullmatch(r'(?i)(?:season\s*)?(\d{1,2})',parts[2])
            if not sm: raise ValueError('Season must be 0–99.')
            season=int(sm[1])
        return {'channel':ch,'message_id':{'$gte':lo,'$lte':hi}}, {'sid':dest['_id'],'title':dest['title'],'year':dest.get('year'),'season':season}
    if mode=='singles':
        return {},None
    raise ValueError('Unknown repair category. /repair shows the available commands.')


def _review(old, reason):
    return {'before':old.as_doc(), 'after':None, 'reason':reason}


async def propose(ctx, old, mode, dest, promos, rules, manual, aliases, unattended=False):
    cat=ctx.series_catalog
    if old.adopted or old.manual_title or old.sid in manual: return None
    p=parse_series(_strip_custom_promos(old.name,promos),rules=rules)
    if mode=='all':
        if dest and dest.get('clean') and not old.caption and (opaque(old.name) or p.hint in ('non_video_file','music_video')):
            if await cat.files.count_documents({'sid':old.sid})==1 and not await cat.shows.find_one({'_id':old.sid,'manual_title':True}):
                from series_classify import classify_text
                cls=classify_text(old.name,old.caption,p)
                return {'before':old.as_doc(),'after':None,'skip':{'category':cls.category,'code':cls.code,'reason':cls.reason,
                        'title_guess':cls.title,'name':old.name,'channel':old.channel,'message_id':old.message_id},
                        'reason':'Confirmed invalid single-file identity; preserve original in skipped review'}
        return await propose_all(ctx,old,p,promos,rules,aliases)
    if mode=='singles' and await cat.files.count_documents({'sid':old.sid})!=1: return None
    if mode=='isolate':
        from series_catalog import _resolve_parsed, _parse_series_text
        from series_classify import classify_text
        hints={'documents':'non_video_file','years':'year_collision','episode-titles':'episode_title_only',
               'unreadable':'insufficient_title_information'}
        expected=p.hint if dest['category']=='all' else hints[dest['category']]
        if expected not in hints.values() or p.hint!=expected: return None
        # A year collision is intentionally not rescued by ingestion's caption
        # resolver. Nevertheless, explicit caption evidence makes unattended
        # isolation too risky, so leave it in the catalogue for review.
        if expected=='year_collision' and old.caption:
            cp=_parse_series_text(old.caption,promos,rules=rules)
            if cp.kind in ('episode','pack') and cp.show and (cp.explicit or cp.uploader):
                return _review(old,'Explicit caption may resolve release-year collision')
        resolved,_=_resolve_parsed(old.name,old.caption,promos,rules=rules)
        if resolved.kind in ('episode','pack') and resolved.show:
            return _review(old,'Caption supplies an identity; review manually instead of isolating')
        cls=classify_text(old.name,old.caption,p)
        if expected=='non_video_file':
            from series_classify import Classification, AMBIGUOUS
            cls=Classification(AMBIGUOUS,'non_video_file')
        return {'before':old.as_doc(),'after':None,'skip':{'category':cls.category,'code':cls.code,'reason':cls.reason,
                'title_guess':cls.title,'name':old.name,'channel':old.channel,'message_id':old.message_id},
                'reason':'Move to skipped review; preserve original record'}
    if mode=='run':
        if p.kind in ('episode','pack') and p.show and (p.explicit or p.uploader) and core_key(normalize(p.show))!=core_key(normalize(dest['title'])):
            return _review(old,'Filename confidently names a different series; not moved by run')
        if p.hint in ('non_video_file','year_collision','insufficient_title_information','ambiguous_dual_number') or old.special or old.kind!='episode':
            return _review(old,'Non-video, special or pack: manual review')
        eps=p.episodes
        if not eps:
            n=adopt_episode_number(old.name)
            if not n: return _review(old,'No reliable episode number')
            ps,ep=n; eps=(ep,); season=ps or 0
        else: season=p.season
        if dest['season'] is not None: season=dest['season']
        if len(old.episodes)>len(eps) and 'range_collision' not in p.rule_hits:
            return _review(old,'Would lose stored multi-episode information')
        if not alias_title_is_safe(dest['title'],promos): return _review(old,'Destination resembles a promo')
        new=replace(old,sid=dest['sid'],show=dest['title'],year=dest['year'],season=season,episodes=tuple(eps),absolute=not season,adopted=True)
        # Administrator explicitly chose the destination. Never silently follow a conflicting alias.
        canon=await cat.canonicalize_record(new)
        if canon.sid!=new.sid: return _review(old,'Destination alias changed; resolve it first')
        return {'before':old.as_doc(),'after':canon.as_doc(),'reason':'Administrator-selected run'} if old.as_doc()!=canon.as_doc() else None
    if unattended:
        if mode=='end' and not set(p.rule_hits)&{'finale_end','finale_word'}: return None
        if mode=='timestamps' and 'timestamp_prefix' not in p.rule_hits: return None
        if mode=='documents': return _review(old,p.hint or 'Non-video candidate; explicit isolation required')
        item=await propose_all(ctx,old,p,promos,rules,aliases)
        if mode=='codec' and item and item['after']:
            a=item['after']
            if (a['sid'],a['season'],a['episodes'],a['kind'])!=(old.sid,old.season,list(old.episodes),old.kind):
                return _review(old,'Identity or numbering differs; codec-only repair held')
        return item
    if p.kind not in ('episode','pack') or not p.show:
        if mode=='documents' or p.hint or mode in ('show','singles','episode-titles','years','ranges'):
            return _review(old,p.hint or 'No reliable filename identity; check caption or /repair run')
        return None
    cand=strip_title_groups(p.show,promos)
    if not alias_title_is_safe(cand,promos): return _review(old,'Unsafe promotional destination')
    sid,title,year=_identity_destination(p,cand,aliases,promos)
    # Do not create year/no-year twins when exactly one existing title matches.
    if sid==show_id(cand,p.year) and not p.year and not await cat.shows.find_one({'_id':sid}):
        matches=[x async for x in cat.shows.find({'key':core_key(normalize(cand))}).limit(2)]
        if len(matches)==1:
            sid,title,year=matches[0]['_id'],matches[0]['title'],matches[0].get('year')
        elif len(matches)>1: return _review(old,'Several year variants; select a destination manually')
    d=await cat.shows.find_one({'_id':sid})
    if d: title,year=d.get('title') or title,d.get('year')
    if reparse_downgrade(old,p): return _review(old,'Would weaken stored episode/special evidence')
    # Do not rewrite numbering based on a different weak reading. Known new
    # parser fixes may change the number only in an explicit reviewed run.
    changed_number=(p.season,p.episodes,p.kind)!=(old.season,old.episodes,old.kind)
    if changed_number and set(p.rule_hits)&{"wwf_dated_export","video_dimensions"}:
        return _review(old,"Historical numbering or frame dimensions changed; verify manually")
    verified_rule=bool(set(p.rule_hits)&{'uploader_sketch','numbered_hamish_macbeth','dated_programme_prefix','animerg_numbered_episode','so_bracketed_episode','fanszz_episode_first','anime_gallery_special'})
    explicit_correction=(mode=='show' and sid!=old.sid and (p.explicit or p.uploader or re.search(r'(?i)\bystv\b',old.name)))
    if changed_number and not (verified_rule or explicit_correction):
        return _review(old,f'Numbering differs: S{p.season} E{list(p.episodes)}; use /repair run after checking')
    if mode=='codec' and changed_number: return _review(old,'Numbering differs; codec-only repair held')
    if mode=='codec': sid,title,year=old.sid,old.show,old.year
    # Metadata enrichment only; never erase stored source, tags or special data.
    new=replace(old,sid=sid,show=title,year=year,resolution=p.resolution or old.resolution,codec=p.codec or old.codec,
                source=p.source or old.source,group=p.group or old.group,ext=(p.ext or old.ext or '').lower() or None)
    if changed_number:
        new=replace(new,season=p.season,episodes=p.episodes,kind=p.kind,absolute=p.absolute,
                    special=p.special,special_label=p.special_label,ep_title=p.ep_title or old.ep_title,part=p.part or old.part)
    # Category scans cannot use a broad token match to move an unrelated file.
    if mode=='end' and not set(p.rule_hits)&{'finale_end','finale_word'}:
        return None
    if mode=='timestamps' and 'timestamp_prefix' not in p.rule_hits: return None
    if mode=='documents': return None
    if d and d.get('manual_title') and sid!=old.sid:
        return _review(old,'Destination title is locked; use explicit run if intended')
    if new.as_doc()==old.as_doc(): return None
    return {'before':old.as_doc(),'after':new.as_doc(),'reason':'Filename-derived correction'}


async def propose_all(ctx, old, p, promos, rules, aliases):
    """Conservative unattended policy: no isolation, no speculative identity.

    An explicit filename can correct a misfiled record, but not contradict a
    credible caption, discard a year/part/special, or bypass a manual lock.
    Known contextual parser rules and registered promo stripping are evidence.
    """
    from series_catalog import _resolve_parsed, _parse_series_text
    cat=ctx.series_catalog
    original=p
    if set(p.rule_hits)&NEW_RULES or LEADING.match(_strip_custom_promos(old.name,promos)) or p.hint=='episode_title_only' and old.caption:
        p=await contextual_read(cat,old.name,old.caption,promos,rules,channel=old.channel,message_id=old.message_id)
    if p.hint=='episode_title_only' and old.caption and not p.episodes:
        p,_=_resolve_parsed(old.name,old.caption,promos,rules=rules)
    if p.kind not in ('episode','pack') or not p.show:
        return _review(old,p.hint or 'No reliable filename identity')
    cand=strip_title_groups(p.show,promos)
    if not alias_title_is_safe(cand,promos): return _review(old,'Unsafe promotional destination')
    key=lambda x:core_key(normalize(x))
    sid,title,year=_identity_destination(p,cand,aliases,promos)
    verified=await verified_target(cat,cand,p.year) if show_id(cand,p.year) in VERIFIED else None
    if verified:
        sid,title,year=verified['target_sid'],verified['target_title'],verified['target_year']
    changed_number=(p.season,p.episodes,p.kind)!=(old.season,old.episodes,old.kind)
    if changed_number and set(p.rule_hits)&{"wwf_dated_export","video_dimensions"}:
        return _review(old,"Historical numbering or frame dimensions changed; verify manually")
    # Most valid records in a deep scan need no database lookups at all.
    codec_fix=bool(re.search(PATTERNS['codec'],old.name,re.I))
    known=bool(set(p.rule_hits)&{'finale_end','finale_word','timestamp_prefix','numbered_upload_prefix',
                                'uploader_sketch','numbered_hamish_macbeth','dated_programme_prefix','animerg_numbered_episode','so_bracketed_episode','fanszz_episode_first','anime_gallery_special'})
    promo_fix=key(_strip_custom_promos(old.show,promos))==key(cand) and key(old.show)!=key(cand)
    identity=(old.sid!=sid if verified else (key(old.show)!=key(title) or (p.year is not None and p.year!=old.year)))
    # Do not manufacture yearless twins or rename an existing identity just
    # because the filename omits its year or has different punctuation/case.
    number_rule=bool(set(p.rule_hits)&{'uploader_sketch','numbered_hamish_macbeth','dated_programme_prefix','animerg_numbered_episode','so_bracketed_episode','fanszz_episode_first','anime_gallery_special'})
    number_rule=number_rule or bool(set(p.rule_hits)&NEW_RULES) or bool({'catalogue_parent','channel_context'} & set(p.rule_hits))
    known=known or number_rule or bool(verified)
    number_proven=bool(p.explicit or p.from_caption or number_rule or re.search(r'(?i)\bystv\b',old.name))
    layout_metadata=bool(set(p.rule_hits)&NEW_RULES and (p.part and p.part!=old.part or p.ep_title and p.ep_title!=old.ep_title or 'ESub' in p.tags and 'ESub' not in old.tags))
    if not identity and (not changed_number or not number_proven) and not codec_fix and not layout_metadata:
        return _review(old,'Numbering differs; verify manually') if changed_number else None
    # A leading episode marker with a quality/group tag can still be an
    # episode title, not a show. Never auto-move it on that evidence alone.
    lead=re.sub(r'^\s*(?:\[[^\]]{1,40}\]\s*)+', '', _strip_custom_promos(old.name,promos))
    if identity and re.match(PATTERNS['episode-titles'],lead,re.I) and not (p.uploader or p.from_caption or number_rule):
        return _review(old,'Leading episode marker; parent series uncertain')
    if old.kind!=p.kind: return _review(old,'Episode/pack classification differs')
    if 'absolute_known_title' in p.rule_hits and old.season>0 and not p.season: return _review(old,'Absolute vs season numbering; verify manually')
    if reparse_downgrade(old,p) or (old.part and old.part!=p.part):
        # A proven range collision with a matching explicit caption is the
        # only exception to the multi-episode downgrade guard.
        if not (reparse_downgrade(old,p)=='multi_episode_lost' and 'range_collision' in original.rule_hits
                and p.from_caption and not old.special and not old.part):
            return _review(old,'Would weaken stored episode/special/part evidence')
    reliable=bool(p.explicit or p.uploader or known or promo_fix or re.search(r'(?i)\bystv\b',old.name))
    if identity and not reliable: return _review(old,'Weak identity evidence; verify manually')
    if changed_number and not (number_proven or (identity and p.uploader)):
        return _review(old,'Numbering differs; verify manually')
    if old.year and p.year and old.year!=p.year and not (verified and old.sid in (verified['source_sid'],verified['target_sid'])): return _review(old,'Conflicting release years')
    if old.caption and not p.from_caption:
        cp=_parse_series_text(old.caption,promos,rules=rules)
        if cp.kind in ('episode','pack') and cp.show and (cp.explicit or cp.uploader):
            if (key(strip_title_groups(cp.show,promos))!=key(cand) or
                (cp.year and p.year and cp.year!=p.year) or
                (cp.season and p.season and cp.season!=p.season) or cp.episodes!=p.episodes):
                return _review(old,'Filename and caption conflict; verify manually')
    if identity:
        d=await cat.shows.find_one({'_id':sid})
        if not d and not p.year and not verified:
            matches=await cat.shows.find({'key':key(cand)}).limit(2).to_list(length=2)
            if len(matches)>1: return _review(old,'Several year variants; select a destination manually')
            if matches: d=matches[0]; sid=d['_id']
        if d:
            title,year=d.get('title') or title,d.get('year')
            if d.get('manual_title') and sid!=old.sid: return _review(old,'Destination title is locked')
        if old.year and not year and not verified: return _review(old,'Would lose stored release year')
        if old.year and year!=old.year and not verified: return _review(old,'Conflicting release years')
        if not alias_title_is_safe(title,promos): return _review(old,'Unsafe promotional destination')
    else: sid,title,year=old.sid,old.show,old.year
    # Only known codec fixes overwrite existing quality/codec; never erase
    # other metadata or import unrelated caption metadata.
    new=replace(old,sid=sid,show=title,year=year,
                resolution=(p.resolution or old.resolution) if codec_fix else (old.resolution or p.resolution),
                codec=(p.codec or old.codec) if codec_fix else (old.codec or p.codec),
                source=old.source or p.source,group=old.group or p.group,ext=old.ext or p.ext,
                ep_title=(p.ep_title or old.ep_title) if set(p.rule_hits)&NEW_RULES else old.ep_title,
                part=(p.part or old.part) if 'lettered_episode' in p.rule_hits else old.part,
                tags=tuple(dict.fromkeys((*old.tags,*p.tags))) if 'numbered_eng_sub' in p.rule_hits or 'advance_bravely_export' in p.rule_hits else old.tags,
                languages=tuple(x for x in old.languages if x!='English') if not old.caption and 'English' not in p.languages and {'numbered_eng_sub','advance_bravely_export'} & set(p.rule_hits) else old.languages)
    if changed_number:
        new=replace(new,season=p.season,episodes=p.episodes,kind=p.kind,absolute=p.absolute,
                    special=p.special,special_label=p.special_label,ep_title=p.ep_title or old.ep_title,part=p.part or old.part)
    if identity and p.special and 'anime_gallery_special' in p.rule_hits and not old.special:
        new=replace(new,special=True,special_label=p.special_label)
    if new.as_doc()==old.as_doc(): return None
    return {'before':old.as_doc(),'after':new.as_doc(),'reason':'Conservative automatic correction'}


async def catalogue_baseline(cat):
    return {'files':await cat.files.count_documents({}), 'shows':await cat.shows.count_documents({}),
            'singletons':await cat.shows.count_documents({'count':1}),
            'skips':await cat.skips.count_documents({}),
            'lookalikes':await cat.skips.count_documents({'category':'lookalike'})}


async def scan(ctx, uid, mode, argument, cursor=None, spec=None, bulk=None, previous=None):
    cat=ctx.series_catalog
    promos,rules,manual=await _inputs(ctx); aliases=await cat.alias_map()
    query,dest=await query_for(ctx,mode,argument,promos=promos) if spec is None else (json.loads(spec['query']),spec['dest'])
    if bulk and mode=='all' and spec is None:
        rows,shows,targets,bad,affected=await alias_snapshot(cat)
        entries=await reviewed_quarantine_plan(cat,rows,bad)
        # Previous interrupted/cancelled alias cleanup still needs file repair.
        async for d in cat.maintenance_state.find({'_id':{'$regex':'^alias174:'}}, {'original':1}):
            original=d.get('original') or {}
            affected.update(str(original[x]) for x in ('id','sid') if original.get(x))
            if len(affected)>2*MAX_ALIASES: raise ValueError('Alias repair history exceeds the safe bound; use targeted deep scan after review.')
        bulk=copy.deepcopy(bulk)
        bulk['baseline']=await catalogue_baseline(cat)
        bulk.update(alias_entries=entries,alias_pos=0,alias_removed=0,alias_held=0,
                    alias_affected=len(affected),alias_unsafe=len(bad),alias_done=not entries,
                    count_ids=sorted(affected),count_pos=0,count_fixed=0,count_held=0,count_done=not affected,
                    skip_candidates=await cat.skips.count_documents(SKIP_QUERY),skip_cursor=None,skip_pending=None,
                    skip_checked=0,skip_recovered=0,skip_held=0,skip_done=False)
        bulk['skip_done']=not bulk['skip_candidates']
        if affected and query:
            query={'$or':[query,{'sid':{'$in':sorted(affected)}}]}
        aliases={old:(target,shows[target].get('title'),shows[target].get('year'),bool(shows[target].get('manual_title')))
                 for old,target in targets.items()}
    config=policy_config(promos,rules)
    if bulk and bulk.get('config') and bulk['config']!=config:
        raise ValueError('Parser rules or promos changed. Cancel this bulk job and start a fresh preview.')
    if bulk:
        bulk=copy.deepcopy(bulk); bulk['config']=config
    items=[]; scanned=0; last=cursor; done=True
    async def candidates():
        if mode=='singles':
            # Only show documents claiming one file. Recheck the actual count
            # before proposing or applying any mutation.
            after=cursor
            while True:
                filt={'count':1}
                if after is not None: filt['_id']={'$gt':after}
                docs=await cat.shows.find(filt,{'_id':1}).sort('_id',1).limit(100).to_list(length=100)
                if not docs: break
                for d in docs:
                    rows=await cat.files.find({'sid':d['_id']}).limit(2).to_list(length=2)
                    yield (SeriesFile.from_doc(rows[0]) if len(rows)==1 else None), d['_id']
                after=docs[-1]['_id']
        else:
            async for batch,_ in cat.iter_file_batches(100,after_id=cursor,query=query):
                for old in batch: yield old,old.uid
                await asyncio.sleep(.05)
    async for old,position in candidates():
        if ctx.maintenance_stop.is_set() or scanned>=SCAN_LIMIT or len(items)>=LIMIT:
            done=False; break
        last=position; scanned+=1
        if old is not None:
            item=await propose(ctx,old,mode,dest,promos,rules,manual,aliases,unattended=bool(bulk))
            if item: items.append(item)
    plan={'mode':mode,'argument':argument,'spec':{'query':json.dumps(query),'dest':dest},'cursor':last,'done':done,'scanned':scanned,
          'items':items,'pos':0,'status':'preview','token':secrets.token_hex(4),'pending':False,'applied':0,'held':0,
          'config':config,'bulk':bulk}
    # Dry does not change any catalogue data. Save only the bounded maintenance plan.
    async with cat._catalogue_write('repair.preview'):
        prior=await _load(ctx,uid)
        if previous is not None and (not prior or prior['token']!=previous or prior['status']!='complete'):
            raise ValueError('Bulk checkpoint changed; resume the current job.')
        if prior and (prior.get('status') in ('applying','preview') or (_bulk_active(prior) and previous is None)):
            raise ValueError('Another preview/apply exists; complete or cancel it first.')
        await _save(ctx,uid,plan)
    return plan


def preview(plan,page=1):
    if plan.get('bulk'): return bulk_preview(plan,page)
    items=plan['items']; n=sum(x['after'] is not None or bool(x.get('skip')) for x in items); pages=max(1,(len(items)+5)//6); page=max(1,min(page,pages))
    lines=[f'<b>Repair {escape(plan["mode"])} — {escape(plan["status"])}</b>',f'Checked {plan["scanned"]:,} · actionable {n} · review only {len(items)-n} · applied {plan["applied"]} · held {plan["held"]}']
    for item in items[(page-1)*6:page*6]:
        b,a=item['before'],item['after']; lines.append(f'\n<code>{escape(str(b["channel"])+":"+str(b["message_id"]))}</code> {escape(b["name"][:160])}\n{escape(b["show"])} S{b["season"]} E{b["episodes"]}')
        if a: lines.append(f'→ {escape(a["show"])} S{a["season"]} E{a["episodes"]} · {escape(str(a.get("resolution") or "?"))} {escape(str(a.get("codec") or "?"))}')
        elif item.get('skip'): lines.append('→ Skipped review: '+escape(item['skip']['reason']))
        else: lines.append('Review only: '+escape(item['reason']))
    lines.append(f'\nPage {page}/{pages}. /repair review {min(page+1,pages)}')
    if plan['status']=='preview' and n: lines.append(f'Approve ALL {n} actionable changes in this preview batch: <code>/repair apply {plan["token"]}</code>')
    if plan['status']=='preview': lines.append('/repair discard skips this page-set without applying.')
    if not plan['done']: lines.append('/repair next continues from the saved cursor after apply/discard.')
    return '\n'.join(lines)


async def _recount(cat,b,a):
    # Recount destination first; verified source retirement preserves links and
    # user references only when *all* source files have moved across both DBs.
    sid=a['sid']; current=await cat.shows.find_one({'_id':sid})
    n=await cat.files.count_documents({'sid':sid})
    if n and not current: await cat.refresh_show_counts([], (sid,a['show'],a.get('year')))
    else: await cat.refresh_show_counts([sid])
    if a['sid']!=b['sid']:
        mapping=VERIFIED.get(b['sid'])
        if mapping and mapping['target_sid']==a['sid'] and not await cat.files.count_documents({'sid':b['sid']}):
            if not await retire_verified(cat,b,a):
                # Don't destroy the source link if retirement could not safely finish.
                await cat.shows.update_one({'_id':b['sid']},{'$set':{'count':0}})
        else: await cat.refresh_show_counts([b['sid']])


async def _apply_isolate(ctx, uid, plan, item, promos, rules, manual):
    """Write skipped reference + original before removing the catalogue row.

    A crash after either write is recoverable using the durable pending flag.
    An existing unrelated skip record is never overwritten. No Telegram call.
    """
    cat=ctx.series_catalog; b=item['before']; skip=item['skip']
    key=f"{b['channel']}:{b['message_id']}"
    current=await cat.get_file(b['_id']); saved=await cat.skips.find_one({'_id':key})
    owned=bool(saved and saved.get('repair_token')==plan['token'] and saved.get('repair_original')==b)
    if plan['pending'] and current is None and owned:
        await cat.refresh_show_counts([b['sid']]); return True
    if not current or current.as_doc()!=b or b.get('adopted') or b.get('manual_title') or b['sid'] in manual:
        return False
    if await cat.shows.find_one({'_id':b['sid'],'manual_title':True}): return False
    if policy_config(promos,rules)!=plan['config'] or (saved and not owned): return False
    fresh=await propose(ctx,current,plan['mode'],plan['spec']['dest'],promos,rules,manual,{},unattended=bool(plan.get('bulk')))
    if not fresh or fresh.get('skip')!=skip: return False
    plan['pending']=True; await _save_progress(ctx,uid,plan)
    if not owned:
        await cat.skips.update_one({'_id':key},{'$setOnInsert':{**skip,'at':time.time(),'classified_at':time.time(),
                                  'repair_token':plan['token'],'repair_original':b}},upsert=True)
    check=await cat.skips.find_one({'_id':key})
    if not check or check.get('repair_token')!=plan['token'] or check.get('repair_original')!=b:
        raise RuntimeError('Skipped reference could not be verified; catalogue row retained')
    await cat.files.delete_one({'_id':b['_id']})
    if await cat.get_file(b['_id']): raise RuntimeError('Catalogue row still present; resume after checking logs')
    await cat.refresh_show_counts([b['sid']]); return True


async def _history(ctx, uid, plan):
    col=ctx.series_catalog.maintenance_state
    prefix=f'repair173history:{int(uid)}:'
    await col.update_one({'_id':prefix+plan['token']},{'$set':{
        'mode':plan['mode'],'argument':plan['argument'],'applied':plan['applied'],
        'held':plan['held'],'at':time.time(),'scanned':plan['scanned']}},upsert=True)
    rows=await col.find({'_id':{'$regex':'^'+re.escape(prefix)}},{'_id':1}).sort('at',-1).limit(30).to_list(length=30)
    if len(rows)>20: await col.delete_many({'_id':{'$in':[r['_id'] for r in rows[20:]]}})


async def history_report(ctx,uid):
    prefix=f'repair173history:{int(uid)}:'
    rows=await ctx.series_catalog.maintenance_state.find({'_id':{'$regex':'^'+re.escape(prefix)}}).sort('at',-1).limit(10).to_list(length=10)
    lines=['<b>Recent completed repair batches</b> (summary, not undo)']
    for r in rows:
        stamp=time.strftime('%Y-%m-%d %H:%M UTC',time.gmtime(r['at']))
        lines.append(f'{stamp} · {escape(r["mode"])} {escape(r["argument"][:65])} · applied {r["applied"]} · held {r["held"]}')
    return '\n'.join(lines if rows else lines+['No completed batches.'])


async def indexed_runs(ctx, channel, after=0):
    """Read only, bounded channel-index scan. Never infer the parent series."""
    from series_handlers import _name_shape
    cat=ctx.series_catalog; promos,rules,manual=await _inputs(ctx)
    query={'channel':channel,'message_id':{'$gt':after},'name':{'$regex':PATTERNS['episode-titles'],'$options':'i'}}
    docs=await cat.files.find(query).sort('message_id',1).limit(1000).to_list(length=1000)
    runs=[]; cur=[]; shape=None
    def flush():
        if len(cur)>=5: runs.append(cur[:])
    for d in docs:
        r=SeriesFile.from_doc(d)
        if r.adopted or r.manual_title or r.sid in manual:
            flush(); cur=[]; shape=None; continue
        p=parse_series(_strip_custom_promos(r.name,promos),rules=rules)
        if p.hint!='episode_title_only':
            flush(); cur=[]; shape=None; continue
        newshape=_name_shape(r.name)
        if cur and (newshape!=shape or r.message_id-cur[-1].message_id>4): flush(); cur=[]
        cur.append(r); shape=newshape
    flush()
    lines=[f'<b>Suspicious indexed runs in {channel}</b> · {len(docs)} candidate records checked',
           'Confirm the range really belongs to one series. Other confidently named series are held by /repair run.']
    for group in runs[:6]:
        lo,hi=group[0].message_id,group[-1].message_id
        lines.append(f'\n{len(group)} records: {escape(group[0].name[:65])} … {escape(group[-1].name[:65])}\n<code>/repair run {channel}:{lo}-{hi} | SHOW TITLE</code>')
    if not runs: lines.append('No run of five or more matching episode-title-only files in this page.')
    if len(runs)>6:
        nxt=runs[5][-1].message_id
    elif len(docs)==1000:
        # Revisit the last four records to catch a run crossing the page boundary.
        nxt=max(after+1,int(docs[-5]['message_id']))
    else: nxt=None
    if nxt is not None: lines.append(f'\nContinue: <code>/repair runs {channel} {nxt}</code>')
    return '\n'.join(lines)


async def apply(ctx,uid,token=None,resume=False):
    cat=ctx.series_catalog
    async with cat._catalogue_write('repair.start'):
        plan=await _load(ctx,uid)
        if not plan: raise ValueError('No repair preview.')
        if plan.get('bulk') and not plan['bulk']['approved']: raise ValueError('Bulk job has not been approved.')
        if resume:
            if plan['status']!='applying': raise ValueError('No interrupted apply. Use /repair next or apply the preview.')
        elif plan['status']!='preview' or token!=plan['token']:
            raise ValueError('Wrong or expired preview token. Nothing changed.')
        plan['status']='applying'; await _save_progress(ctx,uid,plan)
    while True:
        if ctx.maintenance_stop.is_set(): return plan
        async with cat._catalogue_write('repair.item'):
            # Reload under the reservation to serialize with other workers.
            live=await _load(ctx,uid)
            if not live or live['token']!=plan['token'] or live['status']!='applying': return live or plan
            plan=live
            if plan['pos']>=len(plan['items']):
                await _history(ctx,uid,plan)
                if plan.get('bulk'): _bulk_account(plan)
                plan['status']='complete'; await _save_progress(ctx,uid,plan); return plan
            item=plan['items'][plan['pos']]; b,a=item['before'],item['after']
            if item.get('skip'):
                promos,rules,manual=await _inputs(ctx)
                if await _apply_isolate(ctx,uid,plan,item,promos,rules,manual): plan['applied']+=1
                else: plan['held']+=1
            elif a is not None:
                old=await cat.get_file(b['_id']); now=old.as_doc() if old else None
                if plan['pending'] and now==a:
                    await _recount(cat,b,a); plan['applied']+=1
                else:
                    if plan['pending']: await _recount(cat,b,a)
                    promos,rules,manual=await _inputs(ctx)
                    locked=await cat.shows.find_one({'_id':b['sid'],'manual_title':True})
                    if (now!=b or b.get('adopted') or b.get('manual_title') or b['sid'] in manual or locked
                            or policy_config(promos,rules)!=plan['config']):
                        plan['held']+=1
                    else:
                        from series_catalog import _resolve_parsed
                        parsed=parse_series(_strip_custom_promos(old.name,promos),rules=rules)
                        resolved,_=_resolve_parsed(old.name,old.caption,promos,rules=rules)
                        seeds={show_id(strip_title_groups(x.show,promos),x.year) for x in (parsed,resolved) if x.show}
                        _, ss, targets, _, _=await alias_snapshot(cat,seeds)
                        aliases={src:(dst,ss[dst].get('title'),ss[dst].get('year'),bool(ss[dst].get('manual_title'))) for src,dst in targets.items()}
                        fresh=await propose(ctx,old,plan['mode'],plan['spec']['dest'],promos,rules,manual,aliases,unattended=bool(plan.get('bulk')))
                        if not fresh or fresh['after']!=a or await cat.resolve_alias(a['sid'])!=a['sid']:
                            plan['held']+=1
                        else:
                            plan['pending']=True; await _save_progress(ctx,uid,plan)
                            fields={k:v for k,v in a.items() if k!='_id'}
                            await cat.files.update_one({'_id':b['_id']},{'$set':fields})
                            verify=await cat.get_file(b['_id'])
                            if not verify or verify.as_doc()!=a: raise RuntimeError('Repair write could not be verified; resume after checking logs')
                            await _recount(cat,b,a); plan['applied']+=1
            plan['pending']=False; plan['pos']+=1; await _save_progress(ctx,uid,plan)
        await asyncio.sleep(.05)


# A single bounded maintenance document carries the whole bulk checkpoint.
# Each completed page accounts for its totals in the SAME durable update as
# status=complete, so a restart cannot double-count or skip an approved page.
def _bulk_active(plan):
    return bool(plan and plan.get('bulk') and plan['status'] not in ('discarded','cancelled')
                and not (plan['status']=='complete' and plan['done'] and plan['bulk'].get('count_done',True) and plan['bulk'].get('skip_done',True)))


def new_bulk():
    return {'id':secrets.token_hex(4),'approved':False,'config':None,'batches':0,
            'scanned':0,'applied':0,'held':0,'review':0,'reasons':{},'examples':[]}


def _bulk_account(plan):
    b=plan['bulk']; b['batches']+=1
    for k in ('scanned','applied','held'): b[k]+=plan[k]
    for item in plan['items'][:plan['pos']]:
        if item['after'] is not None or item.get('skip'): continue
        b['review']+=1
        reason=item['reason']
        if reason.startswith('Numbering differs:'): reason='Numbering differs; verify manually'
        reason=reason.replace('.', ' ').replace('$','')[:160]
        if reason not in b['reasons'] and len(b['reasons'])>=30: reason='Other review reasons'
        b['reasons'][reason]=b['reasons'].get(reason,0)+1
        if len(b['examples'])<12:
            old=item['before']
            b['examples'].append({'ref':str(old['channel'])+':'+str(old['message_id']),
                                  'name':old['name'][:120],'reason':reason[:120]})


def bulk_preview(plan,page=1):
    b=plan['bulk']; status=plan['status']
    title=escape(plan['mode']+' '+plan['argument'])
    phase=status
    if _bulk_active(plan) and b['approved']:
        if not b.get('alias_done',True): phase='alias quarantine'
        elif status=='complete' and plan['done'] and not b.get('count_done',True): phase='affected-show recount'
        elif status=='complete' and plan['done'] and not b.get('skip_done',True): phase='skipped recovery'
    lines=[f'<b>Bulk repair {title.strip()} — {escape(phase)}</b>',
           f'Job {b["id"]} · completed batches {b["batches"]:,}',
           f'Checked {b["scanned"]:,} · repaired {b["applied"]:,} · review only {b["review"]:,} · held at write {b["held"]:,}']
    if status in ('preview','applying'):
        n=sum(x['after'] is not None or bool(x.get('skip')) for x in plan['items'])
        lines.append(f'Current batch: checked {plan["scanned"]:,} · actionable {n} · review only {len(plan["items"])-n} · applied {plan["applied"]} · held {plan["held"]}')
    if b.get('baseline'):
        x=b['baseline']; lines.append(f'Before: {x["shows"]:,} shows · {x["singletons"]:,} singletons · {x["files"]:,} files · {x["skips"]-x["lookalikes"]:,} non-look-alike skips')
    if b.get('after'):
        x=b['after']; lines.append(f'After: {x["shows"]:,} shows · {x["singletons"]:,} singletons · {x["files"]:,} files · {x["skips"]-x["lookalikes"]:,} non-look-alike skips (live indexing also changes totals)')
    if 'alias_entries' in b:
        lines.append(f'Alias integrity: {b["alias_unsafe"]:,} unsafe paths · {len(b["alias_entries"]):,} edges planned for quarantine · {b["alias_removed"]:,} backed up/quarantined · {b["alias_held"]:,} changed/held')
        lines.append(f'Affected identity IDs: {b["alias_affected"]:,}. Alias quarantine runs before file changes; original edges are journalled.')
        lines.append(f'Affected counts: {b["count_pos"]:,}/{len(b["count_ids"]):,} checked · {b["count_fixed"]:,} corrected · {b["count_held"]:,} held')
        lines.append(f'Skipped-layout candidates: {b["skip_candidates"]:,} · checked {b["skip_checked"]:,} · recovered {b["skip_recovered"]:,} · held {b["skip_held"]:,}. Audited layouts and corroborated parent identities; other skips stay unchanged.')
    if not b['approved'] and status=='preview':
        lines.extend(['This is a sample, NOT a complete dry-run count. One approval authorizes future matching batches under the same policy and parser settings.',
                      ('WARNING: this explicitly moves matching unresolved catalogue records to skipped review, preserving Telegram references and originals. Back up first.' if plan['mode']=='isolate' or plan.get('argument')=='clean' else 'No page-by-page confirmation. Unresolved identities are held. /repair all clean permits conservative isolation; ordinary /repair all does not.'),
                      f'Approve the ENTIRE operation: <code>/repair apply {plan["token"]}</code>',
                      '/repair discard cancels this unapproved job.'])
    elif _bulk_active(plan):
        lines.append('Approved for automatic continuation. /repair stop pauses; /repair resume continues without another approval. /repair cancel abandons stopped work (not undo).')
    elif status=='complete': lines.append('All matching batches completed. Review-only records remain unchanged.')
    elif status=='cancelled': lines.append('Cancelled. Earlier committed repairs remain in place.')
    elif status=='discarded': lines.append('Unapproved preview discarded. No catalogue changes.')
    if b['reasons']:
        lines.append('\n<b>Review reasons (completed batches)</b>')
        for reason,count in sorted(b['reasons'].items(),key=lambda x:-x[1])[:8]:
            lines.append(f'{count:,} · {escape(reason[:100])}')
    # Only a bounded sample is retained, never an unbounded MongoDB report.
    if b['examples']:
        lines.append('\n<b>Unresolved examples (not the full list)</b>')
        for e in b['examples'][:3]: lines.append(f'<code>{escape(e["ref"])}</code> {escape(e["name"][:80])}')
    if status in ('preview','applying') and plan['items']:
        lines.append('\n<b>Current batch examples</b>')
        pages=max(1,(len(plan['items'])+2)//3); page=max(1,min(page,pages))
        for item in plan['items'][(page-1)*3:page*3]:
            old,a=item['before'],item['after']
            result=(a['show']+f' S{a["season"]} E{str(a["episodes"])[:65]}') if a else ('Skipped review' if item.get('skip') else item['reason'])
            lines.append(f'<code>{old["channel"]}:{old["message_id"]}</code> {escape(old["name"][:100])}\n→ {escape(result[:140])}')
        lines.append(f'Optional sample review: page {page}/{pages} · /repair review {min(page+1,pages)}')
    return '\n'.join(lines)


async def _finish_counts(ctx,uid,p):
    cat=ctx.series_catalog
    async with cat._catalogue_write('repair.alias.recount'):
        p=await _load(ctx,uid); b=p['bulk']
        if b.get('count_done',True): return p
        sid=b['count_ids'][b['count_pos']]
        docs=await cat.shows.find({'_id':sid},{'count':1}).limit(2).to_list(length=2)
        n=await cat.files.count_documents({'sid':sid})
        # Keep empty identities and their links here; don't guess a missing
        # identity or overwrite conflicting physical show documents.
        if len(docs)==1:
            if docs[0].get('count')!=n:
                await cat.shows.update_one({'_id':sid},{'$set':{'count':n}})
                cat.clear_cache(); b['count_fixed']+=1
        elif docs or n: b['count_held']+=1
        b['count_pos']+=1; b['count_done']=b['count_pos']>=len(b['count_ids'])
        await _save_progress(ctx,uid,p)
        return p


async def _recover_skip(ctx,uid,p,client,promos,rules):
    """A durable, single-post skip cursor; no content downloads. Re-read the
    live Telegram message, verify the known filename convention, and reuse
    normal indexing. If interrupted after an insert, the saved candidate can
    be checked again without re-adding the file.
    """
    cat=ctx.series_catalog
    if client is None: raise ValueError('Telegram connection is required for skipped recovery. Resume through the bot command.')
    async with cat._catalogue_write('repair.skip.preview'):
        p=await _load(ctx,uid); b=p['bulk']
        if b.get('skip_done',True): return p
        if not b['skip_pending']:
            q=dict(SKIP_QUERY)
            if b['skip_cursor'] is not None: q['_id']={'$gt':b['skip_cursor']}
            docs=await cat.skips.find(q,{'name':1,'channel':1,'message_id':1}).sort('_id',1).limit(1).to_list(length=1)
            if not docs:
                b['skip_done']=True; await _save_progress(ctx,uid,p); return p
            b['skip_pending']=docs[0]; await _save_progress(ctx,uid,p)
        d=b['skip_pending']
    expected=await contextual_read(cat,d.get('name',''),'',promos,rules,channel=d.get('channel'),message_id=d.get('message_id'))
    rec=None
    if expected.kind=='episode' and expected.show and set(expected.rule_hits)&SKIP_RULES:
        try:
            ch,mid=int(d['channel']),int(d['message_id'])
            m=await client.get_messages(ch,mid)
            if isinstance(m,list): m=next((x for x in m if getattr(x,'id',None)==mid),None)
            if m and not getattr(m,'empty',False) and getattr(getattr(m,'chat',None),'id',None)==ch and getattr(m,'id',None)==mid:
                from series_catalog import from_message_catalogue
                r=await from_message_catalogue(cat,m,promos=promos,rules=rules)
                if r and (r.sid,r.season,r.episodes)==(show_id(expected.show,expected.year),expected.season,expected.episodes):
                    from series_catalog import _parse_series_text
                    cp=_parse_series_text(r.caption,promos,rules=rules) if r.caption else None
                    if not (cp and cp.kind in ('episode','pack') and cp.show and (cp.explicit or cp.uploader) and
                            (show_id(cp.show,cp.year)!=r.sid or cp.episodes!=r.episodes or (cp.season and r.season and cp.season!=r.season))):
                        rec=r
        except Exception:
            # Inaccessible/deleted messages and transient Telegram errors are
            # held, never remove their skipped record. Retry on a future run.
            log.warning('Skipped recovery fetch failed',exc_info=True)
    if ctx.maintenance_stop.is_set(): return p
    async with cat._catalogue_write('repair.skip.apply'):
        p=await _load(ctx,uid); b=p['bulk']
        if b['skip_pending']!=d: raise ValueError('Skipped checkpoint changed; resume current repair.')
        current=await cat.skips.find_one({'_id':d['_id']})
        live_promos,live_rules,_=await _inputs(ctx)
        if policy_config(live_promos,live_rules)!=b['config']:
            raise ValueError('Parser settings changed during Telegram fetch. Resume only after restoring settings.')
        recovered=False
        if rec and policy_config(promos,rules)==b['config']:

            canonical=await cat.canonicalize_record(rec)
            old=await cat.get_file(rec.uid)
            v=await verified_target(cat,rec.show,rec.year) if rec.sid in VERIFIED else None
            if v and canonical.sid==v['target_sid']: rec=canonical
            same=lambda r:r and (r.sid,r.season,r.episodes,r.channel,r.message_id)==(rec.sid,rec.season,rec.episodes,rec.channel,rec.message_id)
            if canonical.sid==rec.sid and not canonical.manual_title:
                if current and current.get('name')==d.get('name') and current.get('category') in SKIP_QUERY['category']['$in'] and not current.get('repair_original') and current.get('code') not in SKIP_QUERY['code']['$nin'] and not old:
                    await cat.add([rec]); old=await cat.get_file(rec.uid)
                if same(old) and (not current or current.get('name')==d.get('name')):
                    # Also covers a crash after insertion but before recount.
                    if await cat.shows.find_one({'_id':rec.sid}): await cat.refresh_show_counts([rec.sid])
                    else: await cat.refresh_show_counts([], (rec.sid,rec.show,rec.year))
                    if current and current.get('name')==d.get('name') and current.get('category') in SKIP_QUERY['category']['$in'] and not current.get('repair_original') and current.get('code') not in SKIP_QUERY['code']['$nin']:
                        await cat.skips.delete_many({'_id':d['_id'],'name':d.get('name'),'category':current['category'],'repair_original':{'$exists':False}})
                    recovered=True
        b['skip_checked']+=1
        b['skip_recovered' if recovered else 'skip_held']+=1
        b['skip_cursor']=d['_id']; b['skip_pending']=None
        await _save_progress(ctx,uid,p); return p


async def run_bulk(ctx,uid,token=None,resume=False,notify=None,client=None):
    cat=ctx.series_catalog
    async with cat._catalogue_write('repair.bulk.approve'):
        p=await _load(ctx,uid)
        if not _bulk_active(p): raise ValueError('No unfinished bulk repair.')
        if resume:
            if not p['bulk']['approved']: raise ValueError('Approve the bulk preview first.')
            if p['mode']=='all' and 'alias_entries' not in p['bulk']:
                if p['status']=='applying' and p['pending']:
                    # Finish a legacy interrupted write using its recorded
                    # before/after state. Do not resume the old whole sweep.
                    await apply(ctx,uid,resume=True)
                    raise ValueError('Legacy pending batch recovered. Cancel the old job and start /repair all.')
                raise ValueError('Legacy bulk job. Cancel it and start /repair all with v17.5.')
        else:
            if p['status']!='preview' or p['bulk']['approved'] or p['token']!=token:
                raise ValueError('Wrong or expired bulk approval token. Nothing changed.')
            promos,rules,_=await _inputs(ctx)
            if policy_config(promos,rules)!=p['bulk']['config']:
                raise ValueError('Parser rules or promos changed. Discard and start a fresh preview.')
            if p['mode']=='all':
                if 'alias_entries' not in p['bulk']:
                    raise ValueError('Old repair preview. Discard and start /repair all with v17.5.')
                rows,_,_,bad,_=await alias_snapshot(cat)
                if await reviewed_quarantine_plan(cat,rows,bad)!=p['bulk']['alias_entries']:
                    raise ValueError('Alias graph changed since preview. Discard and start /repair all again.')
                if p['bulk']['alias_entries']:
                    await cat.maintenance_state.update_one({'_id':ACTIVE_KEY},{'$set':{'entries':p['bulk']['alias_entries']}},upsert=True)
                    cat.clear_cache()
            p['bulk']['approved']=True
            await _save_progress(ctx,uid,p)
    last_edit=0.0
    # Journal and quarantine every approved suspect edge before touching files.
    # The saved position is advanced only after the exact edge was checked.
    while not ctx.maintenance_stop.is_set():
        async with cat._catalogue_write('repair.alias.quarantine'):
            p=await _load(ctx,uid)
            if not _bulk_active(p): return p
            b=p['bulk']
            if b.get('alias_done',True): break
            promos,rules,_=await _inputs(ctx)
            if policy_config(promos,rules)!=b['config']:
                raise ValueError('Parser rules or promos changed. Stop/cancel and start a fresh preview.')
            entry=b['alias_entries'][b['alias_pos']]
            if await quarantine_one(cat,entry): b['alias_removed']+=1
            else: b['alias_held']+=1
            b['alias_pos']+=1
            b['alias_done']=b['alias_pos']>=len(b['alias_entries'])
            if b['alias_done']:
                # The approval preview predates the alias quarantine. Re-scan
                # from the beginning under the same approved policy, otherwise
                # newly unblocked files in the preview page would be missed.
                p.update(status='complete',cursor=None,done=False,items=[],pos=0,
                         pending=False,scanned=0,applied=0,held=0)
                await _save(ctx,uid,p)
                # Only clear the blocklist after every approved edge is gone
                # or no longer matches its preview. A crash leaves it fail-closed.
                await cat.maintenance_state.delete_one({'_id':ACTIVE_KEY,'entries':b['alias_entries']})
                cat.clear_cache()
            else:
                await _save_progress(ctx,uid,p)
        if notify and time.monotonic()-last_edit>=30:
            try: await notify(bulk_preview(p))
            except Exception: log.warning('Alias repair progress edit failed',exc_info=True)
            last_edit=time.monotonic()
        await asyncio.sleep(.02)
    if ctx.maintenance_stop.is_set(): return await _load(ctx,uid)
    last_edit=0.0
    while not ctx.maintenance_stop.is_set():
        p=await _load(ctx,uid)
        if not _bulk_active(p):
            if p and p.get('bulk',{}).get('baseline') and not p['bulk'].get('after') and p['status']=='complete':
                async with cat._catalogue_write('repair.finalstats'):
                    p=await _load(ctx,uid); p['bulk']['after']=await catalogue_baseline(cat); await _save_progress(ctx,uid,p)
            return p
        # Always finish an interrupted pending write/recount, even if rules
        # changed. Remaining writes are individually held by apply().
        if p['status']!='applying':
            promos,rules,_=await _inputs(ctx)
            if policy_config(promos,rules)!=p['bulk']['config']:
                raise ValueError('Parser rules or promos changed. Cancel this bulk job and start a fresh preview.')
        if p['status']=='applying': p=await apply(ctx,uid,resume=True)
        elif p['status']=='preview': p=await apply(ctx,uid,p['token'])
        elif p['status']=='complete':
            if not p['done']:
                p=await scan(ctx,uid,p['mode'],p['argument'],p['cursor'],p['spec'],bulk=p['bulk'],previous=p['token'])
            elif not p['bulk'].get('count_done',True):
                p=await _finish_counts(ctx,uid,p)
            elif not p['bulk'].get('skip_done',True):
                p=await _recover_skip(ctx,uid,p,client,promos,rules)
                await asyncio.sleep(.15)
            else: return p
        else: return p
        if notify and time.monotonic()-last_edit>=30:
            try: await notify(bulk_preview(p))
            except Exception: log.warning('Bulk repair progress edit failed',exc_info=True)
            last_edit=time.monotonic()
    return await _load(ctx,uid)


async def cancel_bulk(ctx,uid):
    async with ctx.series_catalog._catalogue_write('repair.bulk.cancel'):
        p=await _load(ctx,uid)
        if not _bulk_active(p): raise ValueError('No unfinished bulk repair.')
        if p['pending'] or p['bulk'].get('skip_pending'): raise ValueError('An interrupted write needs recovery. /repair resume first.')
        if p['status']=='applying': _bulk_account(p)
        p['status']='cancelled'; await _save_progress(ctx,uid,p)
        return p


async def command(ctx, uid, args, say, spawn, client=None):
    if not getattr(ctx,'series_catalog',None): return await say('Series catalogue is not connected.')
    if not args: return await say(HELP)
    mode=args[0].lower(); arg=' '.join(args[1:]).strip()
    if mode in ('fragments','mst3k','groups'):
        from fragment_repair import command as fragments
        return await fragments(ctx,uid,arg,say,spawn,kind=mode)
    if mode=='stop':
        if ctx.maintenance=='repair': ctx.maintenance_stop.set(); return await say('Stop requested; current item will finish.')
        return await say('No repair running.')
    from fragment_repair import STATE as FRAGMENT_STATE
    fragment=await ctx.series_catalog.maintenance_state.find_one({'_id':FRAGMENT_STATE})
    if fragment and fragment.get('status') in ('preview','applying') and mode not in ('history','aliases','identitymap'):
        return await say('Repair plan active. Use /repair '+fragment.get('kind','fragments')+' status, apply, resume or discard.')
    if mode=='history': return await say(await history_report(ctx,uid))
    if mode=='identitymap':
        from identity175 import VERIFIED
        return await say(f'Verified year mappings: {len(VERIFIED):,}. No external requests are made by the bot. /repair bulk years or /repair all applies matching records after approval.')
    if mode=='aliases':
        rows,_,_,bad,affected=await alias_snapshot(ctx.series_catalog)
        entries=await reviewed_quarantine_plan(ctx.series_catalog,rows,bad)
        reasons={}
        for reason in bad.values(): reasons[reason]=reasons.get(reason,0)+1
        lines=[f'<b>Alias integrity audit</b> · {len(rows):,} physical records',f'Unsafe paths: {len(bad):,} · quarantine candidates: {len(entries):,} · affected IDs: {len(affected):,}']
        lines.extend(f'{escape(reason)}: {count:,}' for reason,count in sorted(reasons.items()))
        lines.append('Read-only. /repair all previews one approval for alias quarantine and affected-file repair.')
        return await say('\n'.join(lines))
    if mode=='runs':
        m=re.fullmatch(r'(-?\d+)(?:\s+(\d+))?',arg)
        if not m: return await say('Usage: /repair runs CHANNEL [AFTER_MESSAGE] — use the numeric source channel ID.')
        if ctx.maintenance: return await say('Another maintenance operation is running.')
        ctx.maintenance='repair'; ctx.maintenance_stop.clear()
        try: return await say(await indexed_runs(ctx,int(m[1]),int(m[2] or 0)))
        finally: ctx.maintenance=None; ctx.maintenance_stop.clear()
    if mode in ('status','review'):
        p=await _load(ctx,uid)
        if not p: return await say('No repair plan. /repair lists categories.')
        return await say(preview(p,int(arg) if arg.isdigit() else 1))
    if ctx.maintenance: return await say('Another maintenance operation is running. Stop or finish it first.')
    p=await _load(ctx,uid)
    if mode=='cancel':
        try: return await say(bulk_preview(await cancel_bulk(ctx,uid)))
        except ValueError as e: return await say(escape(str(e)))
    if _bulk_active(p) and mode not in ('apply','resume','discard'):
        return await say('A bulk job is saved. Apply, resume, discard (unapproved only) or cancel it first.')
    if p and p['status']=='applying' and mode!='resume': return await say('Interrupted apply exists. /repair resume first.')
    if mode=='discard':
        async with ctx.series_catalog._catalogue_write('repair.discard'):
            p=await _load(ctx,uid)
            if p and p.get('bulk') and p['bulk']['approved']:
                return await say('Approved bulk job: use /repair cancel after stopping it.')
            if p and p['status']=='preview':
                p['status']='discarded'; await _save(ctx,uid,p)
        return await say('Bulk preview discarded. No catalogue changes.' if p and p.get('bulk') else 'Preview discarded. No catalogue changes. /repair next continues.')
    if p and p['status']=='preview' and mode not in ('apply','next','discard'):
        return await say('A preview is already saved. Apply it or /repair discard first.')
    if mode=='next':
        if not p or p.get('bulk') or p['status'] not in ('complete','discarded') or p['done']: return await say('No next page; apply or discard the current preview first.')
    ctx.maintenance='repair'; ctx.maintenance_stop.clear()
    try: progress=await say('Repair operation started. /repair stop requests a safe stop.')
    except Exception: ctx.maintenance=None; raise
    async def job():
        try:
            if mode in ('apply','resume'):
                if p and p.get('bulk'): result=await run_bulk(ctx,uid,arg,resume=mode=='resume',notify=progress.edit_text,client=client)
                else: result=await apply(ctx,uid,arg,resume=mode=='resume')
            elif mode in ('all','bulk'):
                if mode=='all': target,argument='all',arg
                else:
                    target,_,argument=arg.partition(' '); target=target.lower(); argument=argument.strip()
                if argument=='dry': argument=''
                elif argument.endswith(' dry'): argument=argument[:-4].strip()
                if target not in (*PATTERNS,'all','promo','show','singles','run','isolate'):
                    raise ValueError('Use /repair bulk CATEGORY [argument], e.g. /repair bulk end.')
                result=await scan(ctx,uid,target,argument,bulk=new_bulk())
            elif mode=='next': result=await scan(ctx,uid,p['mode'],p['argument'],p['cursor'],p['spec'])
            else:
                if arg.endswith(' dry'): arg2=arg[:-4].strip()
                elif arg=='dry': arg2=''
                else: arg2=arg
                result=await scan(ctx,uid,mode,arg2)
            await progress.edit_text(preview(result))
        except ValueError as e: await progress.edit_text(escape(str(e)))
        except Exception:
            log.exception('Targeted repair failed')
            await progress.edit_text('Repair stopped with an error. Check logs and /repair status; an approved interrupted repair can be resumed.')
        finally: ctx.maintenance=None; ctx.maintenance_stop.clear()
    spawn(job())
