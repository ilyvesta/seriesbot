"""Lossless compaction of existing series_files documents, not a dedupe.
No deletes, no inserts, no catalogue count or identity changes.
"""
from __future__ import annotations
import asyncio
import logging
import re
from bson import BSON
from pymongo import UpdateOne
from series_catalog import COMPACT_DEFAULTS, redundant_field, stored_dupe_key
from multidb import FederatedCollection

log=logging.getLogger(__name__)
BATCH=400

def plan(row):
    unset={k:"" for k in COMPACT_DEFAULTS if k in row and redundant_field(k,row[k])}
    values={}
    key=row.get("dupe_key")
    if key is None and "dupe_key" in row:unset["dupe_key"]=""
    elif isinstance(key,str) and re.fullmatch(r"[0-9a-f]{40}",key):
        values["dupe_key"]=stored_dupe_key(key)
    if not unset and not values:return None,0
    new={k:v for k,v in row.items() if k not in unset}
    new.update(values)
    # Exact preconditions preserve a concurrent meaningful metadata change.
    fields={k:{"$exists":True,"$eq":row[k]} for k in (*unset,*values)}
    filt={"_id":row["_id"],**fields}
    update={}
    if unset:update["$unset"]=unset
    if values:update["$set"]=values
    return UpdateOne(filt,update,upsert=False),len(BSON.encode(row))-len(BSON.encode(new))

def columns(ctx):
    col=ctx.series_catalog.files
    return col.parts() if isinstance(col,FederatedCollection) else [col]

async def run(ctx,status,apply):
    cat=ctx.series_catalog
    scanned=planned=saved=modified=0
    try:
        for i,col in enumerate(columns(ctx)):
            key=f"compaction_v1_part{i+1}"
            settings=await ctx.store.settings()
            last=settings.get(key) if apply else None
            while not ctx.compaction_stop:
                if getattr(ctx,"index_job",None) or getattr(ctx,"maintenance",None) not in (None,"compaction"):
                    raise RuntimeError("Another maintenance operation is active")
                query={"_id":{"$gt":last}} if last is not None else {}
                # Lock only the small batch. Source delivery and ordinary user actions continue.
                async with cat._catalogue_write("storage.compaction"):
                    docs=await col.find(query).sort("_id",1).limit(BATCH).to_list(length=BATCH)
                    if not docs:
                        if apply:await ctx.store.set_setting(key,None)
                        break
                    ops=[]
                    for row in docs:
                        op,delta=plan(row)
                        if op is not None:ops.append(op);saved+=delta
                    if apply and ops:
                        result=await col.bulk_write(ops,ordered=False)
                        modified+=result.modified_count
                    scanned+=len(docs);planned+=len(ops)
                    last=docs[-1]["_id"]
                    if apply:await ctx.store.set_setting(key,last)
                if scanned//BATCH % 25 == 0:
                    try:await status.edit_text(f"Compaction {'apply' if apply else 'preview'}: cluster {i+1}; scanned {scanned:,}; candidates {planned:,}; modified {modified:,}; estimated BSON saving {saved/1e6:.2f} MB.")
                    except Exception:pass
                await asyncio.sleep(0.15)
            if ctx.compaction_stop:break
        await status.edit_text(f"Compaction {'paused' if ctx.compaction_stop else 'complete'}: scanned {scanned:,}; candidates {planned:,}; modified {modified:,}; estimated document savings {saved/1e6:.2f} MB. No files or identities deleted. Index savings not included.")
    except Exception:
        log.exception("Compaction paused; completed batches retained")
        try:await status.edit_text("Compaction paused; see logs. Run /compactdb apply to resume. No records deleted.")
        except Exception:pass
    finally:
        ctx.compaction_task=None
        ctx.maintenance=None

async def command(ctx,args,say):
    if not getattr(ctx,"ready",False) or not getattr(ctx,"series_catalog",None):
        await say("Catalogue is not ready.");return
    if args==["stop"]:
        ctx.compaction_stop=True;await say("Compaction will stop at a safe batch boundary.");return
    if getattr(ctx,"compaction_task",None) or getattr(ctx,"maintenance",None) or getattr(ctx,"index_job",None) or getattr(ctx,"media_audit_task",None):
        await say("Pause existing maintenance or media audit first.");return
    if args not in ([],["preview"],["apply"]):
        await say("Usage: /compactdb preview | apply | stop");return
    apply=args==["apply"]
    status=await say("Starting lossless compaction." if apply else "Starting read-only compaction preview.")
    ctx.maintenance="compaction";ctx.compaction_stop=False
    ctx.compaction_task=asyncio.create_task(run(ctx,status,apply))
