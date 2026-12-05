"""v17.3 bounded, reviewed repairs. No automatic mutations on startup.

A plan stores before/after fingerprints and a durable cursor, not an entire
catalogue. The same federation reservation as indexing serializes each item.
Uncertain identities are reported, never silently deleted or merged.
"""
from __future__ import annotations
import asyncio
import hashlib
import json
import logging
import re
import secrets
import time
from dataclasses import replace
from html import escape

from normalize import normalize, core_key
from series_catalog import (SeriesFile, _strip_custom_promos, effective_promos,
                            alias_title_is_safe, show_id, adopt_episode_number)
from series_parse import parse_series, strip_title_groups, NON_INDEXABLE_EXTS, SUB_EXTS
from series_handlers import reparse_downgrade, _identity_destination

log = logging.getLogger(__name__)
LIMIT = 100
SCAN_LIMIT = 2000
# Mongo patterns narrow candidates; parser evidence decides the proposed change.
PATTERNS = {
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
HELP = '''<b>Targeted catalogue repair (v17.3)</b>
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
/repair apply TOKEN — approve only the current preview's actionable records
/repair next — next bounded page (after apply or discard)
/repair discard — discard unapplied preview, keep cursor
/repair status · /repair stop · /repair resume · /repair history
Uncertain results stay in the catalogue unless explicitly isolated after review. Documents and year collisions are not reassigned automatically. Existing skipped runs still use /adopt. No Telegram posts are deleted.'''


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def _key(uid):
    return f'repair173:{int(uid)}'


async def _load(ctx, uid):
    return await ctx.series_catalog.maintenance_state.find_one({'_id': _key(uid)})


async def _save(ctx, uid, plan):
    await ctx.series_catalog.maintenance_state.update_one({'_id': _key(uid)}, {'$set': {k:v for k,v in plan.items() if k != '_id'}}, upsert=True)


async def _save_progress(ctx, uid, plan):
    await ctx.series_catalog.maintenance_state.update_one({'_id': _key(uid), 'token':plan['token']},
        {'$set': {k:plan[k] for k in ('status','pos','pending','applied','held')}})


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


async def query_for(ctx, mode, argument):
    cat=ctx.series_catalog
    if mode=='isolate':
        if argument not in ('documents','years','episode-titles','unreadable'):
            raise ValueError('Use /repair isolate documents|years|episode-titles|unreadable.')
        query,_=await query_for(ctx,argument,'')
        return query,{'category':argument}
    if mode in PATTERNS:
        # Look at both stored and raw names; some earlier parses removed the clue.
        pat=PATTERNS[mode]
        return {'$or':[{'name':{'$regex':pat,'$options':'i'}},{'show':{'$regex':pat,'$options':'i'}}]}, None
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


async def propose(ctx, old, mode, dest, promos, rules, manual, aliases):
    cat=ctx.series_catalog
    if old.adopted or old.manual_title or old.sid in manual: return None
    p=parse_series(_strip_custom_promos(old.name,promos),rules=rules)
    if mode=='singles' and await cat.files.count_documents({'sid':old.sid})!=1: return None
    if mode=='isolate':
        from series_catalog import _resolve_parsed
        from series_classify import classify_text
        expected={'documents':'non_video_file','years':'year_collision','episode-titles':'episode_title_only',
                  'unreadable':'insufficient_title_information'}[dest['category']]
        if p.hint!=expected: return None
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
    verified_rule=bool(set(p.rule_hits)&{'uploader_sketch','numbered_hamish_macbeth','dated_programme_prefix'})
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


async def scan(ctx, uid, mode, argument, cursor=None, spec=None):
    cat=ctx.series_catalog
    query,dest=await query_for(ctx,mode,argument) if spec is None else (json.loads(spec['query']),spec['dest'])
    promos,rules,manual=await _inputs(ctx); aliases=await cat.alias_map()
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
            item=await propose(ctx,old,mode,dest,promos,rules,manual,aliases)
            if item: items.append(item)
    plan={'mode':mode,'argument':argument,'spec':{'query':json.dumps(query),'dest':dest},'cursor':last,'done':done,'scanned':scanned,
          'items':items,'pos':0,'status':'preview','token':secrets.token_hex(4),'pending':False,'applied':0,'held':0,
          'config':fingerprint([promos,rules])}
    # Dry does not change any catalogue data. Save only the bounded maintenance plan.
    async with cat._catalogue_write('repair.preview'):
        prior=await _load(ctx,uid)
        if prior and prior.get('status') in ('applying','preview'): raise ValueError('Another preview/apply exists; complete or discard it first.')
        await _save(ctx,uid,plan)
    return plan


def preview(plan,page=1):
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
    # Rebuild only affected identities; use stored destination title/year, and
    # retain existing titles and locks. A retry repairs partial count writes.
    for doc in (a,b):
        sid=doc['sid']; current=await cat.shows.find_one({'_id':sid})
        n=await cat.files.count_documents({'sid':sid})
        if n and not current:
            await cat.refresh_show_counts([], (sid,doc['show'],doc.get('year')))
        else: await cat.refresh_show_counts([sid])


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
    if fingerprint([promos,rules])!=plan['config'] or (saved and not owned): return False
    fresh=await propose(ctx,current,'isolate',plan['spec']['dest'],promos,rules,manual,{})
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
                            or fingerprint([promos,rules])!=plan['config']):
                        plan['held']+=1
                    else:
                        cat._alias_cache=(0.0,{})
                        aliases=await cat.alias_map()
                        fresh=await propose(ctx,old,plan['mode'],plan['spec']['dest'],promos,rules,manual,aliases)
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


async def command(ctx, uid, args, say, spawn):
    if not getattr(ctx,'series_catalog',None): return await say('Series catalogue is not connected.')
    if not args: return await say(HELP)
    mode=args[0].lower(); arg=' '.join(args[1:]).strip()
    if mode=='stop':
        if ctx.maintenance=='repair': ctx.maintenance_stop.set(); return await say('Stop requested; current item will finish.')
        return await say('No repair running.')
    if mode=='history': return await say(await history_report(ctx,uid))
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
    if p and p['status']=='applying' and mode!='resume': return await say('Interrupted apply exists. /repair resume first.')
    if mode=='discard':
        async with ctx.series_catalog._catalogue_write('repair.discard'):
            p=await _load(ctx,uid)
            if p and p['status']=='preview':
                p['status']='discarded'; await _save(ctx,uid,p)
        return await say('Preview discarded. No catalogue changes. /repair next continues.')
    if p and p['status']=='preview' and mode not in ('apply','next','discard'):
        return await say('A preview is already saved. Apply it or /repair discard first.')
    if mode=='next':
        if not p or p['status'] not in ('complete','discarded') or p['done']: return await say('No next page; apply or discard the current preview first.')
    ctx.maintenance='repair'; ctx.maintenance_stop.clear()
    try: progress=await say('Repair operation started. /repair stop requests a safe stop.')
    except Exception: ctx.maintenance=None; raise
    async def job():
        try:
            if mode in ('apply','resume'): result=await apply(ctx,uid,arg,resume=mode=='resume')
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
            await progress.edit_text('Repair stopped with an error. Check logs and /repair status; an interrupted apply can be resumed.')
        finally: ctx.maintenance=None; ctx.maintenance_stop.clear()
    spawn(job())
