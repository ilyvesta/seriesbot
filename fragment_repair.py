"""v17.6 explicit frozen file repair. No parser changes or startup writes.
Each source group is checked completely; a durable group journal precedes writes.
Interrupted groups are resumed, not discarded. No aliases or user state redirected."""
from __future__ import annotations
import hashlib,json,logging,re,secrets,time
from pathlib import Path
from collections import defaultdict
from html import escape
from dataclasses import replace
from series_catalog import SeriesFile,duplicate_key
from alias_integrity import snapshot,ACTIVE_KEY
log=logging.getLogger(__name__)
PATH=Path(__file__).with_name("fragment-repairs.json")
STATE="fragment176:active"
PREFIX="fragment176:journal:"
VIDEO={"mkv","mp4","avi","webm","mov","m4v","mpg","mpeg","wmv","3gp","ts","flv"}
def digest(d):
    return hashlib.sha256(json.dumps(d,sort_keys=True,ensure_ascii=False,default=str,separators=(",",":")).encode()).hexdigest()
def load_registry(path=PATH):
    if path.stat().st_size>2_000_000:raise ValueError("Registry exceeds safe size")
    obj=json.loads(path.read_text(encoding="utf-8"))
    if obj.get("schema")!=1 or not isinstance(obj.get("groups"),list):raise ValueError("Invalid registry")
    groups=obj["groups"]; uids=set();sources=set();targets=set()
    if not 1<=len(groups)<=1000:raise ValueError("Invalid group count")
    for g in groups:
        s=g["source_sid"]
        if not re.fullmatch("[a-f0-9]{12}",s) or s in sources:raise ValueError("Invalid source")
        sources.add(s)
        if not 1<=len(g["rows"])<=5:raise ValueError("Invalid complete source group")
        for r in g["rows"]:
            b=r["before"];a=r["after_fields"];t=a["sid"];u=b["_id"]
            if u in uids or b["sid"]!=s or not re.fullmatch("[a-f0-9]{12}",t) or t==s:raise ValueError("Invalid file mapping")
            uids.add(u);targets.add(t)
            if digest(b)!=r["before_sha256"]:raise ValueError("Invalid snapshot hash")
            if set(a)!={"sid","show","year","dupe_key"}:raise ValueError("Unexpected changed fields")
            if b.get("adopted") or b.get("manual_title") or b.get("kind")!="episode" or b.get("special") or b.get("part") or str(b.get("ext","")).lower() not in VIDEO or not isinstance(b.get("season"),int) or b["season"]<1 or len(b.get("episodes",[]))!=1 or b["episodes"][0]<1:raise ValueError("Ineligible file")
            if not isinstance(a["show"],str) or not 1<=len(a["show"])<=110:raise ValueError("Invalid target title")
            rec=replace(SeriesFile.from_doc(b),sid=t,show=a["show"],year=a["year"])
            if duplicate_key(rec)!=a["dupe_key"]:raise ValueError("Invalid destination duplicate key")
    if sources&targets or len(uids)>1500:raise ValueError("Chained or oversized mapping")
    return groups,digest(obj)
def after_doc(r):return {**r["before"],**r["after_fields"]}
def journal_id(token,s):return PREFIX+token+":"+s
async def refs(cat,s):
    for col,field in [(cat.watch,"sids"),(cat.progress,"sid"),(cat.requests,"sid"),(cat.movies,"sid")]:
        if await col.find_one({field:s},{"_id":1}):return True
    return False
async def guard(ctx,g,pending=False):
    cat=ctx.series_catalog;s=g["source_sid"];rr=g["rows"];ts={r["after_fields"]["sid"] for r in rr}
    if await cat.maintenance_state.find_one({"_id":ACTIVE_KEY}):return "active alias quarantine",None
    cfg=await ctx.settings();manual=cfg.get("manual_title_overrides") or {}
    if any(x in manual for x in {s,*ts}):return "manual protection",None
    edges,_,redirects,bad,_=await snapshot(cat,{s,*ts})
    if any(x in bad or redirects.get(x,x)!=x for x in {s,*ts}):return "unsafe alias",None
    if await cat.aliases.find_one({"sid":s,"_id":{"$ne":s}}):return "incoming alias",None
    # A self anchor would become a dangling historical record after retirement.
    if await cat.aliases.find_one({"_id":s}):return "source alias record",None
    if await refs(cat,s):return "user reference",None
    shows=[d async for d in cat.shows.find({"_id":{"$in":[s,*ts]}})]
    by=defaultdict(list)
    for d in shows:by[d["_id"]].append(d)
    if any(len(v)!=1 for v in by.values()):return "duplicate show identity",None
    source=by.get(s,[None])[0]
    current=[d async for d in cat.files.find({"_id":{"$in":[r["before"]["_id"] for r in rr]}})]
    if len(current)!=len(rr) or len({d["_id"] for d in current})!=len(rr):return "missing or duplicate file",None
    live={d["_id"]:d for d in current};remaining=[]
    for r in rr:
        b=r["before"];a=r["after_fields"];d=live[b["_id"]]
        target=by.get(a["sid"],[None])[0]
        if not target or target.get("manual_title") or target.get("title")!=a["show"] or target.get("year")!=a["year"] or target.get("count",0)<2:return "destination changed or protected",None
        if d==b:remaining.append(r)
        elif not pending or d!=after_doc(r):return "file snapshot changed",None
    for t in ts:
        if await cat.files.count_documents({"sid":t})<2:return "destination actual count too low",None
    if source:
        if source.get("manual_title") or source.get("title")!=rr[0]["before"]["show"] or source.get("year")!=rr[0]["before"].get("year"):return "source changed or protected",None
        if not pending and source.get("count")!=len(rr):return "source stored count changed",None
    elif remaining or not pending:return "source missing",None
    children=[d async for d in cat.files.find({"sid":s},{"_id":1}).limit(len(rr)+1)]
    if len(children)!=len(remaining) or {d["_id"] for d in children}!={r["before"]["_id"] for r in remaining}:return "source child set changed",None
    return None,{"source":source,"remaining":remaining}
async def preview(ctx,kind="fragments",batch=1):
    cat=ctx.series_catalog
    held=defaultdict(int)
    batches=None;manifest_hash=None
    if kind=="mst3k":
        from mst3k_repair import build_registry,guarded
        groups,fp,initial_held=await build_registry(ctx)
        held.update(initial_held);guard_fn=guarded
    elif kind=="groups":
        from group_repair import build_registry,guarded
        groups,fp,initial_held,batches,manifest_hash=await build_registry(ctx,batch)
        held.update(initial_held);guard_fn=guarded
    else:groups,fp=load_registry();guard_fn=guard
    async with cat._catalogue_write("fragments.preview.start"):
        old=await cat.maintenance_state.find_one({"_id":STATE})
        if old and old["status"] in ("applying","preview"):raise ValueError("Existing fragment preview/apply; use status, apply, resume or discard.")
    accepted=[]
    for g in groups:
        if ctx.maintenance_stop.is_set():raise ValueError("Preview stopped; no catalogue changes.")
        async with cat._catalogue_write("fragments.preview.group"):
            reason,_=await guard_fn(ctx,g)
        if reason:held[reason]+=len(g["rows"])
        else:accepted.append(g["source_sid"])
    if kind=="groups":
        # Only accepted groups belong to the approved fingerprint. Held groups
        # cannot later be added to the write list by editing a checkpoint.
        from group_repair import fingerprint
        selected=set(accepted)
        groups=[g for g in groups if g["source_sid"] in selected]
        fp=fingerprint(groups,batch,manifest_hash)
    async with cat._catalogue_write("fragments.preview.save"):
        old=await cat.maintenance_state.find_one({"_id":STATE})
        if old and old["status"] in ("applying","preview"):raise ValueError("Another fragment plan exists.")
        p={"_id":STATE,"token":secrets.token_hex(8),"status":"complete" if kind=="groups" and not accepted else "preview","registry":fp,"groups":accepted,"pos":0,"pending":False,"applied":0,"held":0,"preview_held":dict(held),"kind":kind,"frozen_groups":groups if kind in ("mst3k","groups") else [],"batch":batch if kind=="groups" else None,"batches":batches,"manifest":manifest_hash,"planned":sum(len(g["rows"]) for g in groups if g["source_sid"] in set(accepted))}
        await cat.maintenance_state.update_one({"_id":STATE},{"$set":{k:v for k,v in p.items() if k!="_id"}},upsert=True)
        if await cat.maintenance_state.find_one({"_id":STATE})!=p:raise RuntimeError("Preview persistence failed")
    return p
async def apply(ctx,token=None,resume=False,kind="fragments"):
    cat=ctx.series_catalog
    if kind=="mst3k":
        from mst3k_repair import fingerprint,guarded
        saved=await cat.maintenance_state.find_one({"_id":STATE})
        if not saved or saved.get("kind")!=kind:raise ValueError("No MST3K preview.")
        groups=saved.get("frozen_groups",[]);fp=fingerprint(groups);guard_fn=guarded
    elif kind=="groups":
        from group_repair import fingerprint,guarded
        saved=await cat.maintenance_state.find_one({"_id":STATE})
        if not saved or saved.get("kind")!=kind:raise ValueError("No series group preview.")
        groups=saved.get("frozen_groups",[]);fp=fingerprint(groups,saved.get("batch"),saved.get("manifest"));guard_fn=guarded
    else:groups,fp=load_registry();guard_fn=guard
    by={g["source_sid"]:g for g in groups}
    async with cat._catalogue_write("fragments.start"):
        p=await cat.maintenance_state.find_one({"_id":STATE})
        if not p or p.get("kind","fragments")!=kind or p["registry"]!=fp:raise ValueError("Missing plan or registry changed; no writes.")
        if kind=="groups" and p["groups"]!=[g["source_sid"] for g in groups]:raise ValueError("Approved group list changed; no writes.")
        if resume:
            if p["status"]!="applying":raise ValueError("No interrupted fragment apply.")
        elif p["status"]!="preview" or token!=p["token"]:raise ValueError("Wrong preview token.")
        await cat.maintenance_state.update_one({"_id":STATE,"token":p["token"]},{"$set":{"status":"applying"}})
    while not ctx.maintenance_stop.is_set():
        async with cat._catalogue_write("fragments.group"):
            p=await cat.maintenance_state.find_one({"_id":STATE})
            if p["status"]!="applying" or p["registry"]!=fp:raise ValueError("Plan changed.")
            if kind=="groups" and p["groups"]!=[g["source_sid"] for g in groups]:raise ValueError("Approved group list changed; no writes.")
            if p["pos"]>=len(p["groups"]):
                await cat.maintenance_state.update_one({"_id":STATE},{"$set":{"status":"complete"}})
                return await cat.maintenance_state.find_one({"_id":STATE})
            s=p["groups"][p["pos"]];g=by[s];jid=journal_id(p["token"],s)
            reason,live=await guard_fn(ctx,g,p["pending"])
            if reason:
                if p["pending"]:raise ValueError("Interrupted group blocked: "+reason+". Journal retained; do not discard.")
                await cat.maintenance_state.update_one({"_id":STATE},{"$inc":{"pos":1,"held":len(g["rows"])}})
                continue
            if not p["pending"]:
                # Archive full preimage and original show before any catalogue mutation.
                await cat.maintenance_state.update_one({"_id":jid},{"$setOnInsert":{"registry":fp,"group":g,"source_show":live["source"],"status":"pending","at":time.time()}},upsert=True)
                archived=await cat.maintenance_state.find_one({"_id":jid})
                if not archived or archived.get("group")!=g or archived.get("registry")!=fp:raise RuntimeError("Journal verification failed")
                await cat.maintenance_state.update_one({"_id":STATE},{"$set":{"pending":True}})
                saved=await cat.maintenance_state.find_one({"_id":STATE})
                if not saved or not saved.get("pending") or saved.get("token")!=p["token"] or saved.get("pos")!=p["pos"]:raise RuntimeError("Pending checkpoint not verified")
            else:
                archived=await cat.maintenance_state.find_one({"_id":jid})
                if not archived or archived.get("group")!=g or archived.get("registry")!=fp:raise RuntimeError("Pending journal missing or changed")
            for r in live["remaining"]:
                b=r["before"];a=r["after_fields"]
                # Match the full frozen document, including missing optional fields.
                # Federation reservation serializes catalogue writers.
                current=await cat.files.find_one({"_id":b["_id"]})
                if current!=b:raise RuntimeError("Frozen source changed during group")
                await cat.files.update_one({"_id":b["_id"],"sid":b["sid"]},{"$set":a})
                if await cat.files.find_one({"_id":b["_id"]})!=after_doc(r):raise RuntimeError("Write verification failed")
            if await cat.files.count_documents({"sid":s}):raise RuntimeError("Source did not empty; journal retained")
            targets={r["after_fields"]["sid"] for r in g["rows"]}
            await cat.refresh_show_counts(targets)
            for t in targets:
                n=await cat.files.count_documents({"sid":t})
                target=await cat.shows.find_one({"_id":t})
                if not target or target.get("count")!=n:raise RuntimeError("Destination recount not verified")
            # Never redirect an episode-title identity or alter user state.
            if await refs(cat,s):raise RuntimeError("New user reference; interrupted group retained")
            await cat.refresh_show_counts([s])
            if await cat.shows.find_one({"_id":s}):raise RuntimeError("Source retirement not verified")
            await cat.maintenance_state.update_one({"_id":jid},{"$set":{"status":"complete"}})
            await cat.maintenance_state.update_one({"_id":STATE},{"$set":{"pending":False},"$inc":{"pos":1,"applied":len(g["rows"])}})
    return await cat.maintenance_state.find_one({"_id":STATE})
def report(p,kind="fragments"):
    if not p:return f"No {kind} plan. /repair {kind} preview"
    label={"mst3k":"MST3K","groups":"Series group"}.get(kind,"Fragment")
    lines=[f"<b>{label} repair — {escape(p['status'])}</b>",f"Planned {p['planned']:,} files · groups {p['pos']:,}/{len(p['groups']):,}",f"Applied {p['applied']:,} · held at write {p['held']:,} · pending group {p['pending']}"]
    if kind=="groups":lines.insert(1,f"Batch {p.get('batch')} / {p.get('batches')}")
    lines.extend(f"{escape(k)}: {n}" for k,n in p.get("preview_held",{}).items())
    if p["status"]=="preview":lines.append(f"/repair {kind} apply {p['token']}")
    if kind=="groups" and p["status"]=="complete" and p.get("batch",0)<p.get("batches",0):lines.append(f"/repair groups preview {p['batch']+1}")
    if p["status"]=="applying":lines.append(f"/repair {kind} resume")
    lines.append("Number-preserving only; no Telegram deletions or user-reference redirects.")
    return "\n".join(lines)
async def command(ctx,uid,arg,say,spawn,kind="fragments"):
    cat=ctx.series_catalog;mode,_,value=arg.partition(" ");mode=mode or "preview"
    p=await cat.maintenance_state.find_one({"_id":STATE})
    if p and p.get("kind","fragments")!=kind:
        if p["status"] in ("preview","applying"):return await say(f"Use /repair {p.get('kind','fragments')} status, apply, resume or discard.")
        p=None
    if mode=="status":return await say(report(p,kind))
    if mode=="review":
        groups=(p or {}).get("frozen_groups",[]) if kind in ("mst3k","groups") else load_registry()[0];accepted=set(p.get("groups",[])) if p else set()
        rows=[g for g in groups if g["source_sid"] in accepted];page=max(1,int(value)) if value.isdigit() else 1
        lines=[f"<b>{kind} review {page}</b>"]
        flat=[r for g in rows for r in g["rows"]]
        for r in flat[(page-1)*12:page*12]:lines.append(escape(r["before"]["show"]+" ("+str(r["before"].get("year"))+") → "+r["after_fields"]["show"]+" · "+r["before"]["name"][:100]))
        return await say("\n".join(lines))
    if ctx.maintenance:return await say("Another maintenance operation is running.")
    # Do not overlap an interrupted ordinary repair.
    from catalogue_repair import _load,_bulk_active
    old=await _load(ctx,uid)
    if old and (_bulk_active(old) or old.get("status") in ("applying","preview")):return await say("Finish or discard the existing repair plan first.")
    if mode=="discard":
        async with cat._catalogue_write("fragments.discard"):
            p=await cat.maintenance_state.find_one({"_id":STATE})
            if not p or p.get("kind","fragments")!=kind or p["status"]!="preview":return await say("Only an unapplied preview may be discarded.")
            await cat.maintenance_state.update_one({"_id":STATE},{"$set":{"status":"discarded"}})
        return await say("Fragment preview discarded. No catalogue writes.")
    if mode not in ("preview","apply","resume"):return await say(f"/repair {kind} preview|apply TOKEN|resume|status|review PAGE|discard")
    if kind=="groups" and mode=="preview" and value and (not value.isdigit() or len(value)>3 or int(value)<1):return await say("Use /repair groups preview BATCH (a positive integer).")
    batch=int(value) if kind=="groups" and mode=="preview" and value else 1
    ctx.maintenance="repair";ctx.maintenance_stop.clear()
    try:msg=await say("Fragment repair operation started. /repair stop requests a safe stop.")
    except Exception:ctx.maintenance=None;raise
    async def job():
        try:
            result=await preview(ctx,kind=kind,batch=batch) if mode=="preview" else await apply(ctx,value,resume=mode=="resume",kind=kind)
            await msg.edit_text(report(result,kind))
        except ValueError as exc:await msg.edit_text(escape(str(exc)))
        except Exception:
            log.exception("Fragment repair interrupted")
            await msg.edit_text(f"{kind} repair interrupted. Check logs and /repair {kind} status. Pending group journal retained.")
        finally:ctx.maintenance=None;ctx.maintenance_stop.clear()
    spawn(job())
