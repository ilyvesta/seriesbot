"""Bounded alias analysis. Self anchors are valid; cycles and conflicting live
identities fail closed. No file/user mutations in this module.
"""
from __future__ import annotations
import hashlib
import json
from normalize import normalize, core_key

MAX_ALIASES = 12000
MAX_HOPS = 32
ACTIVE_KEY = "alias174-active"
REVIEWED_DANGLING = "verified dangling alias"


def identity(doc):
    return (core_key(normalize(doc.get('title') or '')), doc.get('year'))


def analyze(rows, shows, blocked=None):
    """Return terminal targets, unsafe source reasons, and all affected IDs.
    Duplicate physical edges with conflicting targets are never resolved.
    A live source differing from its live terminal is not safe to redirect.
    Propagate unsafe paths to every upstream alias.
    """
    edges={}; bad={}; variants={}
    for r in rows:
        source=str(r['_id']); target=str(r.get('sid') or '')
        variants.setdefault(source,set()).add(target)
        edges[source]=target
    for source, values in variants.items():
        if len(values)!=1: bad[source]='conflicting physical aliases'
        elif not edges[source]: bad[source]='empty alias destination'
    bad.update(blocked or {})
    # Evaluate paths independently, bounded even if a malformed graph is huge.
    paths={}; terminals={}
    for source in sorted(edges):
        path=[]; seen=set(); current=source; reason=None
        for _ in range(MAX_HOPS+1):
            if current in bad:
                reason=bad[current]; break
            if current in seen:
                reason='circular alias'; break
            seen.add(current); path.append(current)
            nxt=edges.get(current,current)
            if nxt==current: break
            current=nxt
        else: reason='alias chain too long'
        paths[source]=path
        if reason: bad[source]=reason; continue
        terminals[source]=current
        if current not in shows and current!=source:
            bad[source]='missing terminal identity'; continue
        if source!=current and source in shows and current in shows and identity(shows[source])!=identity(shows[current]):
            bad[source]='conflicting live identities'
    # A path through a conflicting live source is not trustworthy either.
    for source,path in paths.items():
        if source not in bad and any(x in bad for x in path):
            bad[source]='unsafe upstream alias'
    targets={s:t for s,t in terminals.items() if s not in bad and t in shows}
    affected=set(bad)
    for source in bad:
        affected.update(paths.get(source,()))
        affected.update(variants.get(source,()))
    affected.discard('')
    return targets,bad,affected


async def snapshot(cat, seeds=None):
    """Read graph in bounded chunks; optional frontier for hot indexing path."""
    rows=[]; seen=set()
    if seeds is None:
        async for row in cat.aliases.find({}, {'sid':1,'updated':1},batch_size=500):
            rows.append(row)
            if len(rows)>MAX_ALIASES: raise ValueError('Alias graph exceeds safe audit bound; no alias changes made.')
        ids={str(r['_id']) for r in rows}|{str(r.get('sid') or '') for r in rows}
    else:
        frontier=set(map(str,seeds))
        for _ in range(MAX_HOPS+1):
            frontier-=seen
            if not frontier: break
            seen.update(frontier)
            batch=[r async for r in cat.aliases.find({'_id':{'$in':list(frontier)}},{'sid':1,'updated':1})]
            rows.extend(batch)
            if len(rows)>MAX_ALIASES: raise ValueError('Alias graph exceeds safe audit bound.')
            frontier={str(r.get('sid') or '') for r in batch}-seen
        # A truncated path must not look like a terminal.
        for x in frontier-seen: rows.append({'_id':x,'sid':''})
        ids=seen|frontier
    ids.discard(''); shows={}; ids=sorted(ids)
    for i in range(0,len(ids),500):
        async for row in cat.shows.find({'_id':{'$in':ids[i:i+500]}},{'title':1,'year':1,'manual_title':1}):
            sid=str(row['_id'])
            if sid in shows and identity(shows[sid])!=identity(row):
                # Treat conflicting physical show identities as an unsafe destination.
                shows[sid]={'title':'','year':None,'conflict':True}
            elif not shows.get(sid,{}).get('conflict'): shows[sid]=row
    # Keep the entire approved suspect network disabled while its edges are
    # being removed one at a time. Otherwise breaking the first edge of a
    # cycle could temporarily make the remaining feeders appear trustworthy.
    active=await cat.maintenance_state.find_one({'_id':ACTIVE_KEY},{'entries':1}) or {}
    exact={(e['id'],e['sid'],str(e['updated'])):e['reason'] for e in active.get('entries',())}
    blocked={str(r['_id']):exact[(str(r['_id']),str(r.get('sid') or ''),str(r.get('updated')))]
             for r in rows if (str(r['_id']),str(r.get('sid') or ''),str(r.get('updated'))) in exact}
    targets,bad,affected=analyze(rows,shows,blocked)
    for source,target in list(targets.items()):
        if shows.get(target,{}).get('conflict') or shows.get(source,{}).get('conflict'):
            targets.pop(source); bad[source]='conflicting physical show identities'; affected.update((source,target))
    return rows,shows,targets,bad,affected


def quarantine_plan(rows,bad):
    # Do not remove a dangling alias merely because a previously deleted show
    # might be recreated. Disable it at runtime; preserve it for manual review.
    entries={}
    for r in rows:
        source=str(r['_id'])
        if source not in bad or bad[source] in ('missing terminal identity',REVIEWED_DANGLING): continue
        entry={'id':source,'sid':str(r.get('sid') or ''),'updated':r.get('updated'),'reason':bad[source]}
        entries[(source,entry['sid'],str(entry['updated']))]=entry
    return [entries[k] for k in sorted(entries)]


async def reviewed_dangling_safe(cat, edge, mapping):
    """Only a specifically reviewed direct stale edge can be retired. Recheck
    both live identities and the absence of the orphan across the federation.
    No general policy change for missing-terminal aliases."""
    a,b=mapping['source_sid'],mapping['target_sid']; orphan=edge['sid']
    if mapping.get('stale_alias')!=edge or edge['id'] not in (a,b) or orphan in (a,b): return False
    ids=[a,b,orphan]
    shows=[d async for d in cat.shows.find({'_id':{'$in':ids}},{'title':1,'year':1,'manual_title':1})]
    if len(shows)!=2 or {d['_id'] for d in shows}!={a,b}: return False
    for d in shows:
        role='source' if d['_id']==a else 'target'
        if d.get('manual_title') or normalize(d.get('title'))!=normalize(mapping[role+'_title']) or d.get('year')!=mapping[role+'_year']: return False
    aliases=[d async for d in cat.aliases.find({'_id':{'$in':ids}},{'sid':1,'updated':1})]
    if any(d['_id']==orphan for d in aliases): return False
    nonself=[d for d in aliases if d.get('sid')!=d['_id']]
    if len(nonself)!=1 or any(sum(x['_id']==d['_id'] for x in aliases)!=1 for d in aliases): return False
    d=nonself[0]
    if {'id':d['_id'],'sid':d.get('sid'),'updated':d.get('updated')}!=edge: return False
    if await cat.files.find_one({'sid':orphan},{'_id':1}): return False
    if await cat.files.find_one({'sid':{'$in':[a,b]},'$or':[{'adopted':True},{'manual_title':True}]},{'_id':1}): return False
    settings=await cat._db.settings.find_one({'_id':'main'},{'manual_title_overrides':1}) or {}
    if any(k in (settings.get('manual_title_overrides') or {}) for k in (a,b)): return False
    return True


async def reviewed_quarantine_plan(cat, rows, bad):
    """Add only manifest-reviewed, still-dangling exact edges to the normal plan."""
    from identity175 import VERIFIED
    entries=quarantine_plan(rows,bad)
    for mapping in VERIFIED.values():
        edge=mapping.get('stale_alias')
        if not edge or bad.get(edge['id']) not in ('missing terminal identity',REVIEWED_DANGLING): continue
        if await reviewed_dangling_safe(cat,edge,mapping):
            entries.append({**edge,'reason':REVIEWED_DANGLING})
    return sorted(entries,key=lambda e:(e['id'],e['sid'],str(e['updated'])))


async def quarantine_one(cat, entry):
    """Journal original edge before deleting matching records on either shard.
    A retry after deletion is safe; a changed edge is not touched.
    Caller holds the catalogue reservation.
    """
    filt={'_id':entry['id'],'sid':entry['sid'],'updated':entry['updated']}
    key='alias174:'+hashlib.sha256(json.dumps(entry,sort_keys=True).encode()).hexdigest()
    existing=await cat.maintenance_state.find_one({'_id':key})
    if entry['reason']==REVIEWED_DANGLING and await cat.aliases.find_one(filt):
        from identity175 import VERIFIED
        edge={k:entry[k] for k in ('id','sid','updated')}
        matches=[m for m in VERIFIED.values() if m.get('stale_alias')==edge]
        if len(matches)!=1 or not await reviewed_dangling_safe(cat,edge,matches[0]): return False
    if not existing:
        # Preserve physical source records including any extra fields. The
        # database facade returns both shards' rows, not just the first.
        originals=[r async for r in cat.aliases.find(filt)]
        if not originals: return False
        await cat.maintenance_state.update_one({'_id':key},{'$setOnInsert':{'original':entry,'records':originals}},upsert=True)
    saved=await cat.maintenance_state.find_one({'_id':key})
    if not saved or saved.get('original')!=entry: raise RuntimeError('Alias backup could not be verified')
    await cat.aliases.delete_many(filt)
    if await cat.aliases.find_one(filt): raise RuntimeError('Alias quarantine could not be verified')
    cat.clear_cache()
    return True
