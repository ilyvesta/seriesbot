"""Vesta v18 schedule cache, daily briefing and 13:00 Digest deadline.

Separate operational collection; no catalogue mutations. A persisted publication
claim prevents duplicate sends across restart/overlapping workers. Uncertain
Telegram delivery is held for manual review rather than retried automatically.
"""
import asyncio
import html
import logging
import time
from datetime import datetime, timezone
from pymongo.errors import DuplicateKeyError
from release_schedule import local_now,due_cutoff,catalogue_status,rank_sids,relevant,briefing_rows

log=logging.getLogger(__name__)
MAX_AGE=24*3600

def collection(ctx):
    from multidb import FederatedDB
    db=ctx.store.db
    # Stable physical home, independent of the federation active write target.
    return (db.secondary if isinstance(db,FederatedDB) else db)["series_digest_control"]

async def snapshot(ctx, key="schedule"):
    if key not in ("schedule","anime_schedule"): raise ValueError("Unknown schedule cache.")
    row=await collection(ctx).find_one({"_id":key}) or {}
    data=row.get("data") or {}
    if data.get("schema")!=1 or not 0<=time.time()-float(data.get("fetched_at",0))<=MAX_AGE:return {}
    shows=[s for s in data.get("shows",[]) if relevant(s)]
    allowed={s["tmdb"] for s in shows}
    return {**data,"shows":shows,"availability":[r for r in data.get("availability",[]) if r.get("tmdb") in allowed]} if "availability" in data else {**data,"shows":shows}

async def popularity_map(ctx):
    from series_metadata import registry
    from schedule_identity import binding_matches
    data=await snapshot(ctx);seed=registry()
    by_id={r["tmdb"]:r["popularity"] for r in data.get("shows",[]) if r.get("episodes") or r.get("pinned")}
    scores={sid:by_id[r["tmdb"]] for sid,r in seed.items() if r["tmdb"] in by_id}
    # Revalidate only schedule extensions that are actually present in the current pool.
    for sid,b in (data.get("bindings") or {}).items():
        if sid not in seed and b["tmdb"] in by_id and binding_matches(await ctx.series_catalog.get_show(sid),b,b["tmdb"]):
            scores[sid]=by_id[b["tmdb"]]
    return scores

async def scheduled_slots(ctx,scores,until):
    """Exact dated episode slots for the current verified schedule identities."""
    from series_metadata import registry
    from release_schedule import date_value
    data=await snapshot(ctx);seed=registry()
    reverse={r["tmdb"]:sid for sid,r in seed.items() if sid in scores}
    for sid,b in (data.get("bindings") or {}).items():
        if sid in scores and b["tmdb"] not in reverse:reverse[b["tmdb"]]=sid
    day=local_now(datetime.fromtimestamp(until,timezone.utc)).date()
    out={}
    for show in data.get("shows",[]):
        sid=reverse.get(show["tmdb"])
        if not sid:continue
        for e in show.get("episodes",[]):
            aired=date_value(e.get("air_date"))
            if aired and aired<=day:out.setdefault(sid,set()).add((e["season"],e["episode"]))
    return out

def restore_order(ranked,prior,cap):
    # Preserve the relative order of selected survivors; append newly eligible titles.
    available=set(ranked)
    first=list(dict.fromkeys(x for x in prior if x in available))
    return (first+[x for x in ranked if x not in first])[:cap]

async def saved_order(ctx,since,now=None):
    row=await collection(ctx).find_one({"_id":"draft"}) or {}
    if row.get("day")!=local_now(now).date().isoformat() or row.get("since")!=float(since):return []
    return row.get("manual_order",[])

async def remember_selection(ctx,draft):
    # Only explicit curation actions persist an override; opening a preview
    # alone does not freeze automatic discovery or the publication window.
    if draft["mode"]!="new":return
    await collection(ctx).update_one({"_id":"draft"},{"$set":{
        "since":float(draft["since"]),"day":local_now().date().isoformat(),
        "included":list(draft.get("manual_included",[]))[:30],
        "excluded":list(draft.get("manual_excluded",[]))[:300],
        "manual_order":list(draft.get("order",[]))[:30] if draft.get("manual_order") else []}},upsert=True)

async def saved_selection(ctx,since,now=None):
    row=await collection(ctx).find_one({"_id":"draft"}) or {}
    if row.get("day")!=local_now(now).date().isoformat() or row.get("since")!=float(since):return [],[]
    return row.get("included",[]),row.get("excluded",[])

def _lock(ctx):
    if not hasattr(ctx,"digest_publish_lock"):ctx.digest_publish_lock=asyncio.Lock()
    return ctx.digest_publish_lock

async def publish(ctx,client,draft,send,now=None):
    """One new post per Lagos day. Edits remain possible via existing control."""
    async with _lock(ctx):
        s=await ctx.store.settings()
        if not s.get("series_digest_enabled") or not s.get("series_digest_channel"):return False,"Digest is disabled or not configured."
        post=s.get("series_digest_post") or {};day=local_now(now).date().isoformat()
        if draft["mode"]=="edit":
            if not post.get("message_id") or float(draft["until"])<float(post.get("until") or 0):
                return False,"The post changed. Refresh the preview."
            return await send(ctx,client,draft)
        if not draft.get("order"):return False,"Nothing selected."
        if post.get("sent_at") and local_now(datetime.fromtimestamp(post["sent_at"],timezone.utc)).date().isoformat()==day:
            return False,"Today's digest is already posted. Use Edit last post."
        last=s.get("series_digest_last_cutoff")
        if last is not None and float(last)!=float(draft["since"]):return False,"The digest window changed. Refresh the preview."
        col=collection(ctx);key="publish:"+day
        try:
            await col.insert_one({"_id":key,"status":"pending","created":time.time(),"since":draft["since"],"until":draft["until"],"channel":s["series_digest_channel"]})
        except DuplicateKeyError:return False,"Today's publication is already claimed; review the channel before retrying."
        # A crash or unknown outcome leaves a durable hold. Never resend blindly.
        try:
            ok,info=await send(ctx,client,draft)
        except Exception:
            await col.update_one({"_id":key,"status":"pending"},{"$set":{"status":"review","completed":time.time()}})
            log.warning("Digest publication outcome requires review")
            return False,"Publication outcome requires review; check the channel before retrying."
        await col.update_one({"_id":key,"status":"pending"},{"$set":{"status":"sent" if ok else "review","completed":time.time()}})
        return ok,info

async def deadline_draft(ctx,now=None):
    """Read-only planning shared by the local worker and external fallback."""
    from series_handlers import build_digest_draft,digest_publish
    now=local_now(now);cutoff=due_cutoff(now)
    s=await ctx.store.settings()
    if cutoff is None or not s.get("series_digest_enabled") or not s.get("series_digest_channel") or not s.get("series_digest_deadline",True):return
    day=now.date().isoformat();col=collection(ctx)
    if await col.find_one({"_id":"publish:"+day}):return
    # One bounded empty-window check per five minutes, not every 30 seconds.
    if getattr(ctx,"digest_empty_check",0)>time.monotonic():return
    post=s.get("series_digest_post") or {}
    if post.get("sent_at") and local_now(datetime.fromtimestamp(post["sent_at"],timezone.utc)).date()==now.date():return
    last=s.get("series_digest_last_cutoff")
    since=float(last) if last is not None else cutoff-86400
    if since>=cutoff:return
    included,excluded=await saved_selection(ctx,since,now)
    draft=await build_digest_draft(ctx,since,cutoff,"new",included)
    order=[x for x in draft["entries"] if x not in excluded]
    selected=rank_sids(draft["entries"],order)
    # Preserve explicitly included available entries within the configured cap.
    pinned=[x for x in selected if x in included]
    chosen=pinned+[x for x in selected if x not in pinned][:max(0,draft["cap"]-len(pinned))]
    draft["order"]=rank_sids(draft["entries"],chosen[:draft["cap"]])
    prior=await saved_order(ctx,since,now)
    if prior:
        draft["order"]=restore_order(draft["order"],prior,draft["cap"])
        draft["manual_order"]=True
    if not draft["order"]:
        ctx.digest_empty_check=time.monotonic()+300
        return None
    return draft

async def deadline_tick(ctx,client,now=None):
    from series_handlers import digest_publish
    draft=await deadline_draft(ctx,now)
    if not draft:return {"status":"nothing_due"}
    ok,info=await digest_publish(ctx,client,draft,now=now)
    if not ok:
        # A concurrent winner is normal, not a delivery error.
        row=await collection(ctx).find_one({"_id":"publish:"+local_now(now).date().isoformat()}) or {}
        if row.get("status") in ("pending","sent"):return {"status":"already_claimed"}
        if row.get("status") not in ("pending","sent"):
            from handlers import notify_admins
            await notify_admins(ctx,client,"Digest deadline could not publish: "+html.escape(info))
    return {"status":"sent" if ok else "not_sent"}

async def briefing(ctx,client,data,now=None):
    now=local_now(now)
    if now.hour<8:return
    col=collection(ctx);key="briefing:"+now.date().isoformat()
    if await col.find_one({"_id":key}):return
    rows=data.get("availability")
    if rows is None:return  # only the external reconciler supplies a briefing snapshot
    rows=briefing_rows(data,rows,now)
    groups=[("New series premieres","premiere"),("Missing releases","missing"),("Awaiting files","awaiting"),("Identity review / new releases","identity_review"),("Expected today","expected_today"),("Upcoming releases","upcoming")]
    lines=["<b>Vesta · Series release briefing</b>","Trending, popular premieres and active shows. TMDB dates; catalogue availability at last refresh."]
    for label,status in groups:
        subset=[r for r in rows if r.get("premiere_episode")] if status=="premiere" else [r for r in rows if r["status"]==status and not (r.get("premiere_episode"))]
        lines.append(f"\n<b>{label} ({len(subset)})</b>")
        by={}
        for r in subset:by.setdefault((r["tmdb"],r["season"],r["air_date"],r["title"],r["status"]),[]).append(r["episode"])
        for (_,sn,day,title,st),eps in list(by.items())[:8]:
            nums=", ".join(f"E{n:02d}" for n in sorted(set(eps))[:12])
            state=" · "+st.replace("_"," ") if status=="premiere" else ""
            lines.append(f"{html.escape(title[:90])} · S{sn:02d} {nums} · {day}{state}")
    try:await col.insert_one({"_id":key,"status":"pending","created":time.time()})
    except DuplicateKeyError:return
    from handlers import notify_admins
    while len("\n".join(lines))>3800:lines.pop()
    await notify_admins(ctx,client,"\n".join(lines))
    await col.update_one({"_id":key},{"$set":{"status":"attempted"}})

async def control_action(ctx,client,cb,show,act):
    from ui import Btn,series_digest_settings_screen
    if not ctx.is_admin(cb.from_user.id):
        await cb.answer("Admins only.",show_alert=True);return
    if act in ("deadline","schedule"):
        key="series_digest_deadline" if act=="deadline" else "series_schedule_enabled"
        s=await ctx.settings()
        await ctx.set_setting(key,not s.get(key,True))
        t,r=series_digest_settings_screen(await ctx.settings())
        await show(t,r);await cb.answer("Updated.");return
    data=await snapshot(ctx)
    rows=[[Btn("Back to Digest","sdg:menu")]]
    if not data:
        await show("<b>Release schedule unavailable</b>\nThe external schedule refresh has not supplied a recent snapshot. No missing releases are inferred from stale data.",rows)
        await cb.answer();return
    await cb.answer("Checking indexed episodes…")
    items=briefing_rows(data,await catalogue_status(ctx,data))
    groups={"missing":{"missing","awaiting","identity_review"},"upcoming":{"upcoming","expected_today"},"calendar":{"upcoming","expected_today","missing","awaiting","available","identity_review"}}
    items=[x for x in items if x["status"] in groups[act]]
    if act=="calendar":items.sort(key=lambda r:(r["air_date"],-r["popularity"],r["season"],r["episode"]))
    merged={}
    for r in items:
        key=(r["tmdb"],r["title"],r["season"],r["air_date"],r["status"])
        merged.setdefault(key,[]).append(r["episode"])
    lines=[f"<b>{ {'missing':'Missing / awaiting releases','upcoming':'Expected and upcoming','calendar':'Release calendar'}[act] }</b>",f"{len(items)} episodes · {len(merged)} release groups","TMDB dates; availability requires verified identity and video."]
    for (_,title,sn,day,status),eps in list(merged.items())[:30]:
        from episode_queries import compact
        lines.append(f"{html.escape(title[:90])} · S{sn:02d} {html.escape(compact(eps)[:100])} · {day} · {status.replace('_',' ')}")
    if len(merged)>30:lines.append(f"… {len(merged)-30} further groups")
    while len("\n".join(lines))>3800:lines.pop(-2)
    await show("\n".join(lines),rows)

async def schedule_loop(ctx,client):
    """Read compact snapshots only. Never fetch TMDB from the bot host."""
    while not getattr(ctx,"shutting_down",False):
        await asyncio.sleep(30)
        if not getattr(ctx,"ready",False):continue
        try:
            s=await ctx.settings()
            if s.get("series_schedule_enabled",True):
                data=await snapshot(ctx)
                if data:await briefing(ctx,client,data)
            from anime import daily_anime_briefing
            anime_data=await snapshot(ctx,"anime_schedule")
            if anime_data:await daily_anime_briefing(ctx,client,anime_data)
        except Exception:log.warning("Release schedule refresh/briefing unavailable",exc_info=True)
        await asyncio.sleep(870)

async def deadline_loop(ctx,client):
    registered=False
    while not getattr(ctx,"shutting_down",False):
        await asyncio.sleep(30)
        if not getattr(ctx,"ready",False):continue
        try:
            if not registered and getattr(ctx,"bot_id",None):
                await collection(ctx).update_one({"_id":"runtime"},{"$set":{"protocol":1,"bot_id":int(ctx.bot_id),"username":str(ctx.bot_username),"registered_at":time.time()}},upsert=True)
                registered=True
            await deadline_tick(ctx,client)
        except Exception:log.exception("Digest control tick failed")

async def run(ctx,client):
    await asyncio.gather(schedule_loop(ctx,client),deadline_loop(ctx,client))
