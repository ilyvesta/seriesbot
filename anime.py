"""Anime announcements and entry-scoped force join. No catalogue copies or media downloads.

Configuration lives in settings; one small durable record per episode/destination lives in
series_maintenance. A send is claimed before Telegram is called and remains reviewable if
its outcome is uncertain. Only live fresh index events call queue_live.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import string
import time
from datetime import datetime, timezone
from html import escape
from anime_details import (DEFAULT_TEMPLATE, FIELDS, AUTO_DELAY, EDIT_DELAY,
                           auto_allowed, update_allowed, plain_caption, render_caption, forward_channel)

from payload import encode_anime, decode_anime, encode_anime_range, decode_anime_range
from ui import Btn, join_screen
from pyrogram.enums import ChatMemberStatus, ChatType

log = logging.getLogger("seriesbot.anime")
MAX_SHOWS = 30
MAX_CAPTION = 1024
SID_RE = re.compile(r"[0-9a-f]{12}")
KEY_RE = re.compile(r"[0-9a-f]{24}")


def episode_version(f, episode):
    """A playable, unambiguous catalogue version of this episode (including explicit multi-episode files)."""
    return (getattr(f, "kind", None) == "episode" and not getattr(f, "special", False)
            and not getattr(f, "part", None) and episode in getattr(f, "episodes", ())
            and isinstance(f.season, int) and 0 <= f.season <= 99999
            and isinstance(episode, int) and 1 <= episode <= 999999
            and (f.ext or "").lower() not in {"srt", "ass", "ssa", "vtt", "sub", "idx"})


def normal_episode(f):
    # Automatic announcements must identify exactly one complete episode.
    episodes=getattr(f,"episodes",())
    from series_parse import VIDEO_EXTS
    return len(episodes)==1 and episode_version(f,episodes[0]) and (f.ext or "").casefold() in VIDEO_EXTS


def key_for(sid, season, episode, channel):
    return hashlib.sha256(f"{sid}:{season}:{episode}:{channel}".encode()).hexdigest()[:24]


def _id(key):
    return "anime:" + key


def _records(ctx):
    return ctx.series_catalog.maintenance_state


async def configs(ctx):
    return dict((await ctx.settings()).get("anime_announcements") or {})


async def get_candidate(ctx, key):
    if not KEY_RE.fullmatch(key):
        return None
    return await _records(ctx).find_one({"_id": _id(key), "record_type": "anime_announcement"})


async def exact_files(ctx, sid, season, episode):
    return [f for f in await ctx.series_catalog.show_files(sid, season)
            if episode_version(f,episode)]


async def open_episode(ctx, show, uid, sid, season, episode):
    import series_handlers
    if not await ctx.series_catalog.get_show(sid):
        await show("That anime show is no longer indexed.")
        return
    text, rows = await series_handlers.episode_screen(ctx, sid, season, episode, exact=True)
    if not rows:
        await show(text)
        return
    sent = await show(text, rows)
    now = time.monotonic()
    # Same bounded message-scoped session store as the ordinary series interface.
    ctx.series_sessions = {k:v for k,v in ctx.series_sessions.items() if v.get("until",0)>now}
    if len(ctx.series_sessions) >= 400:
        ctx.series_sessions.pop(min(ctx.series_sessions, key=lambda k: ctx.series_sessions[k].get("until",0)), None)
    ctx.series_sessions[(sent.chat.id, sent.id)] = {"origin":"anime", "profile":"anime", "owner":uid,
        "sid":sid,"season":season,"episode":episode,"until":now+1800}
    ctx.watch(sent.chat.id, sent.id, (await ctx.settings())["result_ttl_min"])


async def range_files(ctx,sid,season,first,last):
    from series_parse import VIDEO_EXTS
    files=[f for f in await ctx.series_catalog.show_files(sid,season) if
           (f.ext or "").casefold() in VIDEO_EXTS and any(first<=n<=last and episode_version(f,n) for n in f.episodes)]
    present={n for f in files for n in f.episodes if first<=n<=last and episode_version(f,n)}
    return files,present


def announcement_label(doc):
    return (f"Episodes {doc['episode']:02d}–{doc['range_end']:02d}" if doc.get("range_end")
            else f"Episode {doc['episode']:02d}")


async def open_range(ctx,show,uid,sid,season,first,last,page=0):
    title=(await ctx.series_catalog.get_show(sid) or {}).get("title")
    if not title:return await show("That anime show is no longer indexed.")
    _,present=await range_files(ctx,sid,season,first,last)
    items=sorted(present); pages=max(1,(len(items)+23)//24)
    page=max(0,min(page,pages-1))
    rows=[[Btn(f"Episode {n:02d}",f"ae:rangeep:{n}")] for n in items[page*24:(page+1)*24]]
    nav=[]
    if page:nav.append(Btn("‹ Previous",f"ae:rangepage:{page-1}"))
    if page+1<pages:nav.append(Btn("Next ›",f"ae:rangepage:{page+1}"))
    if nav:rows.append(nav)
    rows.append([Btn("Close","ae:close")])
    text=f"<b>{escape(title)} · {'Season '+str(season) if season else 'Absolute episodes'}</b>\nEpisodes {first}–{last} · {len(items)}/{last-first+1} indexed\nChoose an episode · Page {page+1}/{pages}"
    sent=await show(text,rows)
    if sent:
        now=time.monotonic()
        ctx.series_sessions={k:v for k,v in ctx.series_sessions.items() if v.get("until",0)>now}
        if len(ctx.series_sessions)>=400:ctx.series_sessions.pop(next(iter(ctx.series_sessions)))
        ctx.series_sessions[(sent.chat.id,sent.id)]={"origin":"anime","profile":"anime","owner":uid,"sid":sid,"season":season,"first":first,"last":last,"until":now+1800}
        ctx.watch(sent.chat.id,sent.id,(await ctx.settings())["result_ttl_min"])


async def start(ctx, client, m, payload):
    import handlers
    span=decode_anime_range(payload)
    target = decode_anime(payload)
    if not target and not span:
        await m.reply_text("This anime episode link is invalid. Open the announcement again.")
        return
    if m.chat.type != ChatType.PRIVATE:
        await m.reply_text("Open the anime episode link in a private chat with me.")
        return
    if not getattr(ctx,"ready",False) or getattr(ctx,"series_catalog",None) is None:
        await m.reply_text("The catalogue is warming up. Open the announcement again shortly.")
        return
    if span:
        sid,season,first,last=span
        uid=m.from_user.id; show=handlers.reply_to(m)
        action={"type":"anime_range","profile":"anime","sid":sid,"season":season,"first":first,"last":last}
        if not await require_join(ctx,client,uid,show,action):await open_range(ctx,show,uid,*span)
        return
    sid, season, episode = target
    uid = m.from_user.id
    show = handlers.reply_to(m)
    action = {"type":"anime_episode","profile":"anime","sid":sid,"season":season,"episode":episode}
    if not await require_join(ctx, client, uid, show, action):
        await open_episode(ctx, show, uid, sid, season, episode)


def _pending(ctx):
    return getattr(ctx, "anime_pending", {})


async def require_join(ctx, client, uid, show, action):
    import handlers
    missing = await handlers.missing_channels(ctx, client, uid, profile="anime")
    if not missing:
        return False
    text, rows = join_screen(missing)
    rows[-1] = [Btn("I've joined", "afj:ok")]
    sent = await show(text, rows)
    now = time.monotonic()
    pending = _pending(ctx)
    for key in list(pending):
        if pending[key]["until"] <= now: pending.pop(key, None)
    if len(pending) >= 5000: pending.pop(next(iter(pending)))
    pending[(uid, sent.chat.id, sent.id)] = {**action, "missing":{c["chat"] for c in missing}, "until":now+ctx.PENDING_SECONDS}
    ctx.watch(sent.chat.id, sent.id, (await ctx.settings())["result_ttl_min"])
    return True


async def _resume(ctx, client, uid, show, action):
    if action["type"] == "anime_range":
        await open_range(ctx,show,uid,action["sid"],action["season"],action["first"],action["last"])
    elif action["type"] == "anime_episode":
        await open_episode(ctx, show, uid, action["sid"], action["season"], action["episode"])
    elif action["type"] == "anime_file":
        import series_handlers
        f = await ctx.series_catalog.get_file(action["uid"])
        if not f or not episode_version(f,action["episode"]) or (f.sid,f.season) != (action["sid"],action["season"]):
            await show("That episode version is no longer available. Open the announcement again.")
            return
        await show("Thanks for joining. Sending your file…")
        await series_handlers.deliver_file(ctx, client, uid, f)


async def joined(ctx, client, cb):
    import handlers
    uid, msg = cb.from_user.id, cb.message
    key = (uid,msg.chat.id,msg.id)
    pending = _pending(ctx)
    action = pending.get(key)
    if not action or action["until"] <= time.monotonic():
        pending.pop(key,None)
        await cb.answer("This anime entry expired. Open the announcement again.",show_alert=True)
        return
    missing = await handlers.missing_channels(ctx,client,uid,fresh=True,profile="anime")
    if pending.get(key) is not action:
        await cb.answer("Already resumed."); return
    if missing:
        action["missing"] = {c["chat"] for c in missing}
        text, rows = join_screen(missing,still=True)
        rows[-1]=[Btn("I've joined","afj:ok")]
        await handlers.edit_of(msg)(text,rows)
        await cb.answer("Not all joined yet.")
        return
    pending.pop(key,None)
    await cb.answer()
    async def show(text, rows=None):
        return await handlers.edit_of(msg)(text,rows)
    await _resume(ctx,client,uid,show,action)


async def resume_join(ctx,client,uid,chat):
    """Each pending anime message is independent, including multiple entries by one user."""
    import handlers
    pending = _pending(ctx)
    for key, action in list(pending.items()):
        if action["until"] <= time.monotonic():
            pending.pop(key,None); continue
        if key[0] != uid or chat not in action["missing"]: continue
        missing = await handlers.missing_channels(ctx,client,uid,profile="anime")
        if pending.get(key) is not action: continue
        action["missing"]={c["chat"] for c in missing}
        if missing: continue
        pending.pop(key,None)
        async def show(text,rows=None):
            return await client.send_message(uid,text,parse_mode=handlers.HTML,reply_markup=handlers.kb(rows))
        try: await _resume(ctx,client,uid,show,action)
        except Exception: log.exception("could not resume anime entry")


async def episode_callback(ctx,client,cb,arg):
    import handlers
    uid,msg=cb.from_user.id,cb.message
    key=(msg.chat.id,msg.id)
    st=ctx.series_sessions.get(key)
    if not st or st.get("profile")!="anime" or st.get("owner")!=uid or st["until"]<=time.monotonic() or msg.chat.id!=uid:
        await cb.answer("This anime entry expired. Open the announcement again.",show_alert=True); return
    if arg=="close":
        ctx.series_sessions.pop(key,None); await msg.delete(); await cb.answer(); return
    if "first" in st:
        sid,season,first,last=(st[k] for k in ("sid","season","first","last"))
        action={"type":"anime_range","profile":"anime","sid":sid,"season":season,"first":first,"last":last}
        for prefix in ("rangepage:","rangeep:"):
            if arg.startswith(prefix) and arg[len(prefix):].isascii() and arg[len(prefix):].isdigit() and len(arg[len(prefix):])<=6:
                number=int(arg[len(prefix):])
                if prefix=="rangeep:":
                    if not first<=number<=last:
                        await cb.answer("Outside this episode range.",show_alert=True);return
                    action={"type":"anime_episode","profile":"anime","sid":sid,"season":season,"episode":number}
                if await require_join(ctx,client,uid,handlers.reply_to(msg),action):
                    await cb.answer("Join required anime channels first.");return
                if prefix=="rangeep:":await open_episode(ctx,handlers.reply_to(msg),uid,sid,season,number)
                else:await open_range(ctx,handlers.edit_of(msg),uid,sid,season,first,last,number)
                await cb.answer();return
        await cb.answer("Invalid range action.",show_alert=True);return
    if arg.startswith("page:") and arg[5:].isascii() and arg[5:].isdigit() and len(arg[5:])<=6:
        action={"type":"anime_episode","profile":"anime","sid":st["sid"],"season":st["season"],"episode":st["episode"]}
        if await require_join(ctx,client,uid,handlers.reply_to(msg),action):
            await cb.answer("Join the required anime channels first."); return
        import series_handlers
        text,rows=await series_handlers.episode_screen(ctx,st["sid"],st["season"],st["episode"],exact=True,exact_page=int(arg[5:]))
        await handlers.edit_of(msg)(text,rows)
        st["until"]=time.monotonic()+1800
        ctx.watch(msg.chat.id,msg.id,(await ctx.settings())["result_ttl_min"])
        await cb.answer(); return
    if not arg.startswith("file:"):
        await cb.answer("Invalid episode action.",show_alert=True); return
    action={"type":"anime_file","profile":"anime","uid":arg[5:],"sid":st["sid"],"season":st["season"],"episode":st["episode"]}
    if await require_join(ctx,client,uid,handlers.reply_to(msg),action):
        await cb.answer("Join the required anime channels first."); return
    await cb.answer("Sending file…")
    async def show(text, rows=None):
        # Do not replace the resolution menu when delivering a file.
        if not text.startswith("Thanks for joining"):
            return await handlers.reply_to(msg)(text,rows)
    await _resume(ctx,client,uid,show,action)
    st["until"]=time.monotonic()+1800
    ctx.watch(msg.chat.id,msg.id,(await ctx.settings())["result_ttl_min"])


# -------- persistent announcement configuration and queue --------
async def validate_destination(client, ref):
    if isinstance(ref,str):
        ref=ref.strip()
        if re.fullmatch(r"-?\d+",ref): ref=int(ref)
    try:
        chat=await client.get_chat(ref)
        if chat.type != ChatType.CHANNEL:
            raise ValueError("Choose a Telegram broadcast channel, not a group or private user.")
        me=await client.get_chat_member(chat.id,"me")
    except ValueError: raise
    except Exception as exc:
        raise ValueError("I cannot access that channel. Add this bot to the channel as an administrator, then use its numeric ID or @username.") from exc
    if me.status not in (ChatMemberStatus.ADMINISTRATOR,ChatMemberStatus.OWNER):
        raise ValueError("Make this bot a channel administrator first.")
    if me.status != ChatMemberStatus.OWNER and not getattr(getattr(me,"privileges",None),"can_post_messages",False):
        raise ValueError("Enable the bot's Post Messages administrator permission in the destination channel.")
    return {"channel":int(chat.id),"channel_title":str(chat.title or chat.id)[:150]}


def image_reference(photo):
    if not photo or not getattr(photo,"file_id",None):
        raise ValueError("Reply with an image sent as a Telegram photo, not as a file/document. Landscape, square and portrait photos are all accepted.")
    return photo.file_id


def _template_check(template):
    if len(template)>MAX_CAPTION: raise ValueError("Caption template is too long (maximum 1024 characters).")
    try:
        for _,field,spec,conv in string.Formatter().parse(template):
            if field is not None and (field not in FIELDS or spec or conv):
                raise ValueError("Use only these placeholders: " + ", ".join(sorted(FIELDS)))
    except ValueError: raise
    return template


def caption_for(title, season, episode, cfg, candidate, files=()):
    return render_caption(title, season, episode, cfg, candidate, files)


async def configure(ctx,client,sid,changes,existing=False):
    if not SID_RE.fullmatch(sid) or not await ctx.series_catalog.get_show(sid):
        raise ValueError("Show ID not found. Use /showinfo or search for the catalogue show ID.")
    async with ctx.anime_lock:
        all_cfg=await configs(ctx)
        if existing and sid not in all_cfg: raise ValueError("That show configuration was removed. Add it again first.")
        if sid not in all_cfg and len(all_cfg)>=MAX_SHOWS:
            raise ValueError(f"At most {MAX_SHOWS} configured shows; remove a finished show first.")
        c={**all_cfg.get(sid,{}),"enabled":all_cfg.get(sid,{}).get("enabled",False)}
        changes=dict(changes)
        if "destination" in changes:
            changes.update(await validate_destination(client,changes.pop("destination")))
        if "template" in changes: _template_check(changes["template"])
        # Switching on or changing a destination starts a fresh opt-in window.
        if changes.get("auto_publish") and not c.get("auto_publish"):
            changes["auto_since"] = time.time()
            changes["auto_update"] = True
        if changes.get("channel") and changes["channel"] != c.get("channel"):
            changes["auto_since"] = time.time()
        if changes.get("enabled") and not c.get("enabled"):
            changes["auto_since"] = time.time()
        c.update(changes)
        if c.get("enabled"):
            if not c.get("channel"): raise ValueError("Configure a destination channel before enabling.")
            # Recheck at activation; destination changes were already checked.
            if changes.get("enabled") and "channel" not in changes:
                c.update(await validate_destination(client,c["channel"]))
        all_cfg[sid]=c
        await ctx.set_setting("anime_announcements",all_cfg)
        return c


async def remove_config(ctx,sid):
    async with ctx.anime_lock:
        all_cfg=await configs(ctx); all_cfg.pop(sid,None)
        await ctx.set_setting("anime_announcements",all_cfg)


async def _queue(ctx,sid,season,episode,cfg,resolutions,manual=False,range_end=None):
    channel=cfg["channel"]
    key=key_for(sid,season,episode,channel) if not range_end else hashlib.sha256(f"range:{sid}:{season}:{episode}:{range_end}:{channel}".encode()).hexdigest()[:24]
    coll=_records(ctx)
    # Caller serializes configuration/queue edits. Existing terminal records are never reopened here.
    doc=await get_candidate(ctx,key)
    if doc:
        if doc["status"]=="pending":
            values=sorted(set(doc.get("resolutions",[]))|set(resolutions))[:20]
            if values!=doc.get("resolutions",[]):
                await coll.update_one({"_id":_id(key),"status":"pending"},{"$set":{"resolutions":values,"updated":time.time()}})
        if (not manual and doc["status"]=="sent" and cfg.get("auto_update")
                and doc.get("published_kind") and doc.get("caption_override") is None):
            await coll.update_one({"_id":_id(key),"status":"sent","message_id":doc.get("message_id")},
                {"$set":{"refresh_due":time.time()+EDIT_DELAY}})
        return key,False
    now=time.time()
    extra={"auto_due":now+AUTO_DELAY} if not manual and not range_end and cfg.get("auto_publish") and cfg.get("enabled") else {}
    if range_end:extra["range_end"]=range_end
    # Same existing cross-database identity reservation as catalogue additions.
    # Only take it when inserting a new record, never while talking to Telegram.
    async with ctx.series_catalog._catalogue_write():
        result=await coll.update_one({"_id":_id(key)},{"$setOnInsert":{"record_type":"anime_announcement","sid":sid,"season":season,
            "episode":episode,"channel":channel,"status":"pending","resolutions":sorted(set(resolutions))[:20],
            "manual":manual,"created":now,"updated":now,"revision":0,**extra}},upsert=True)
    return key,result.upserted_id is not None


async def queue_live(ctx,f):
    if not normal_episode(f): return None
    async with ctx.anime_lock:
        cfg=(await configs(ctx)).get(f.sid)
        if not cfg or not cfg.get("enabled") or not cfg.get("channel"): return None
        return await _queue(ctx,f.sid,f.season,f.episodes[0],cfg,[f.resolution or "unknown"])


async def queue_manual(ctx,sid,season,episode):
    encode_anime(sid,season,episode)
    async with ctx.anime_lock:
        cfg=(await configs(ctx)).get(sid)
        if not cfg or not cfg.get("channel"): raise ValueError("Configure this show's destination first.")
        files=await exact_files(ctx,sid,season,episode)
        if not files: raise ValueError("No exact playable episode with that show ID, stored season and episode.")
        return await _queue(ctx,sid,season,episode,cfg,[f.resolution or "unknown" for f in files],True)


async def queue_range(ctx,sid,season,first,last):
    encode_anime_range(sid,season,first,last)
    async with ctx.anime_lock:
        cfg=(await configs(ctx)).get(sid)
        if not cfg or not cfg.get("channel"):raise ValueError("Configure this show's destination first.")
        files,present=await range_files(ctx,sid,season,first,last)
        missing=sorted(set(range(first,last+1))-present)
        if missing:
            from episode_queries import compact
            raise ValueError("Range not fully indexed. Missing: "+compact(missing)[:240])
        return await _queue(ctx,sid,season,first,cfg,[f.resolution or "unknown" for f in files],True,range_end=last)


def readiness_issues(ctx,doc,cfg,photo):
    issues=[]
    if not cfg.get("enabled"): issues.append("Announcements are disabled for this show. Enable it in Show settings.")
    if cfg.get("channel")!=doc["channel"]: issues.append("The candidate destination does not match the show configuration. Use Change destination or queue the episode for the current channel.")
    if not ctx.bot_username: issues.append("The bot username is unavailable; reopen the preview after startup.")
    return issues


async def proposal(ctx,key):
    doc=await get_candidate(ctx,key)
    if not doc: raise ValueError("Announcement not found.")
    cfg=(await configs(ctx)).get(doc["sid"],{})
    show=await ctx.series_catalog.get_show(doc["sid"])
    if not show: raise ValueError("The show is no longer indexed.")
    if doc.get("range_end"):
        files,present=await range_files(ctx,doc["sid"],doc["season"],doc["episode"],doc["range_end"])
        if len(present)!=doc["range_end"]-doc["episode"]+1:raise ValueError("The catch-up range no longer has complete indexed coverage.")
    else:files=await exact_files(ctx,doc["sid"],doc["season"],doc["episode"])
    if not files:
        raise ValueError("The exact episode is no longer indexed.")
    from series_parse import VIDEO_EXTS
    videos=[f for f in files if (f.ext or "").casefold() in VIDEO_EXTS]
    cap=caption_for(show.get("title") or doc["sid"],doc["season"],doc["episode"],cfg,doc,videos)
    username=(ctx.bot_username or "").lstrip("@")
    if not username: raise ValueError("The bot username is unavailable; reopen the preview after startup.")
    url=f"https://t.me/{username}?start="+(encode_anime_range(doc["sid"],doc["season"],doc["episode"],doc["range_end"]) if doc.get("range_end") else encode_anime(doc["sid"],doc["season"],doc["episode"]))
    photo=doc.get("image_override") or cfg.get("image")
    if not photo:
        from series_metadata import match
        from artwork import image_url
        photo=image_url(doc["sid"],match(show))
    ready=not readiness_issues(ctx,doc,cfg,photo)
    token=hashlib.sha256(json.dumps([doc["revision"],doc["channel"],photo,cap,url,ready],ensure_ascii=False).encode()).hexdigest()[:12]
    return doc,cfg,cap,url,photo,ready,token


async def publish(ctx,client,key,token,automatic=False):
    import handlers
    async with ctx.anime_lock:
        doc,cfg,cap,url,photo,ready,current=await proposal(ctx,key)
        if doc["status"]!="pending": raise ValueError("This announcement is not pending. It will not be sent again.")
        if automatic and not auto_allowed(doc,cfg,time.time()): raise ValueError("Automatic publication is no longer eligible.")
        if not ready: raise ValueError(" ".join(readiness_issues(ctx,doc,cfg,photo)))
        if token!=current: raise ValueError("The preview changed. Open it again before sending.")
    # Channel checks and send RPC do not hold the indexing/configuration lock.
    await validate_destination(client,doc["channel"])
    async with ctx.anime_lock:
        doc,cfg,cap,url,photo,ready,current=await proposal(ctx,key)
        if doc["status"]!="pending" or not ready or token!=current:
            raise ValueError("The announcement changed. Open a new preview before sending.")
        if automatic and not auto_allowed(doc,cfg,time.time()): raise ValueError("Automatic publication is no longer eligible.")
        if automatic and not await verified_release(ctx,doc): raise ValueError("No verified recent release date.")
        # Durable uncertainty barrier before any network send. If persistence fails, do not send.
        r=await _records(ctx).update_one({"_id":_id(key),"status":"pending","revision":doc["revision"]},
            {"$set":{"status":"review","updated":time.time(),"attempted":time.time(),"review_reason":"Send started; outcome not yet recorded"}})
        if not r.matched_count: raise ValueError("Another action already changed this announcement.")
        ctx.anime_sending.add(key)
    mid=None
    try:
        kwargs={"parse_mode":handlers.HTML,"reply_markup":handlers.kb([[Btn(announcement_label(doc),url=url)]])}
        send=client.send_photo(doc["channel"],photo,caption=cap,**kwargs) if photo else client.send_message(doc["channel"],cap,disable_web_page_preview=True,**kwargs)
        sent=await asyncio.wait_for(send,timeout=40)
        if not getattr(sent,"id",None): raise RuntimeError("Telegram returned no message ID")
        mid=int(sent.id); at=time.time()
        r=await _records(ctx).update_one({"_id":_id(key),"status":"review","revision":doc["revision"]},
            {"$set":{"status":"sent","message_id":mid,"sent_at":at,"updated":at,"review_reason":"","published_kind":"photo" if photo else "text",
                     "published_plain":plain_caption(cap),"published_url":url,
                     **({"refresh_due":at+EDIT_DELAY} if cfg.get("auto_update") and not doc.get("range_end") and doc.get("caption_override") is None else {})},
             "$unset":{"auto_due":""}})
        if not r.matched_count: raise RuntimeError("Publication record changed")
        return mid
    except Exception as exc:
        log.exception("announcement %s channel=%s returned_message_id=%s may have been sent; review destination before retry",key,doc["channel"],mid)
        detail=f" Telegram returned message ID {mid}; recording it failed." if mid is not None else ""
        raise ValueError("Send outcome requires review."+detail+" Check the destination channel before doing anything else; the bot will not retry automatically.") from exc
    finally:
        ctx.anime_sending.discard(key)


async def change_status(ctx,key,action,revision=None):
    async with ctx.anime_lock:
        doc=await get_candidate(ctx,key)
        if not doc: raise ValueError("Announcement not found.")
        if key in ctx.anime_sending: raise ValueError("Publication is still in progress. Reopen the queue shortly.")
        if revision is not None and doc["revision"]!=revision: raise ValueError("This action expired. Open a new preview.")
        allowed={"cancel":("pending","cancelled"),"reannounce":("sent","pending"),"retry":("review","pending"),"restore":("cancelled","pending"),"mark":("review","sent")}
        before,after=allowed[action]
        if doc["status"]!=before: raise ValueError("That action no longer applies.")
        changes={"status":after,"updated":time.time(),"revision":doc["revision"]+1}
        if action=="mark":
            changes["review_reason"]="Administrator confirmed publication; message ID and original send time may be unknown"
            changes["confirmed_at"]=time.time()
        if after=="pending":
            changes.update({"previous_message_id":doc.get("message_id"),"previous_sent_at":doc.get("sent_at"),"message_id":None,"sent_at":None,"review_reason":""})
        await _records(ctx).update_one({"_id":_id(key),"status":before,"revision":doc["revision"]},{"$set":changes,"$unset":{"auto_due":"","refresh_due":"","published_kind":"","published_plain":"","published_url":""}})


async def edit_candidate(ctx,key,field,value):
    async with ctx.anime_lock:
        d=await get_candidate(ctx,key)
        if not d or d["status"]!="pending": raise ValueError("Only pending candidates can be edited.")
        await _records(ctx).update_one({"_id":_id(key),"status":"pending","revision":d["revision"]},
            {"$set":{field:value,"updated":time.time(),"revision":d["revision"]+1}})


async def move_candidate(ctx,client,key,ref):
    """Move one pending candidate and the show's future destination. Never resend history."""
    dest=await validate_destination(client,ref)
    async with ctx.anime_lock:
        d=await get_candidate(ctx,key)
        if not d or d["status"]!="pending": raise ValueError("Only pending candidates can move.")
        if dest["channel"]==d["channel"]: raise ValueError("Choose a different destination channel.")
        all_cfg=await configs(ctx)
        if d["sid"] not in all_cfg: raise ValueError("That show configuration was removed. Add it again first.")
        if d.get("range_end"):
            files,present=await range_files(ctx,d["sid"],d["season"],d["episode"],d["range_end"])
            if len(present)!=d["range_end"]-d["episode"]+1:raise ValueError("Catch-up range no longer fully indexed.")
        else:files=await exact_files(ctx,d["sid"],d["season"],d["episode"])
        if not files: raise ValueError("The episode is no longer indexed.")
        c={**all_cfg[d["sid"]],**dest,"auto_since":time.time()}
        new,created=await _queue(ctx,d["sid"],d["season"],d["episode"],c,[f.resolution or "unknown" for f in files],True,range_end=d.get("range_end"))
        if created:
            overrides={k:d[k] for k in ("caption_override","image_override") if k in d}
            if overrides:
                await _records(ctx).update_one({"_id":_id(new),"status":"pending"},{"$set":overrides})
        # If destination already has a sent/review/cancelled record, keep that state.
        all_cfg[d["sid"]]=c
        await ctx.set_setting("anime_announcements",all_cfg)
        await _records(ctx).update_one({"_id":_id(key),"status":"pending","revision":d["revision"]},{"$set":{
            "status":"cancelled","updated":time.time(),"revision":d["revision"]+1,"moved_to":new}})
        return new


async def verified_schedule_rows(ctx,sid,data):
    from series_metadata import match, registry
    from schedule_identity import binding_matches
    show=await ctx.series_catalog.get_show(sid)
    meta=match(show)
    tid=(meta or {}).get("tmdb")
    if not tid and sid not in registry():
        b=(data.get("bindings") or {}).get(sid)
        if b and binding_matches(show,b,b.get("tmdb")): tid=b.get("tmdb")
    if not tid: return []
    return [e for row in data.get("shows",[]) if row.get("tmdb")==tid for e in row.get("episodes",[])]


async def verified_release(ctx,doc,data=None):
    """Require exact recent provider episode evidence, not a guessed release time."""
    from digest_v18 import snapshot
    from release_schedule import local_now, date_value
    from datetime import timedelta
    if data is None: data=[await snapshot(ctx,"anime_schedule"),await snapshot(ctx)]
    elif isinstance(data,dict):data=[data]
    today=local_now().date()
    rows=[e for cache in data if cache for e in await verified_schedule_rows(ctx,doc["sid"],cache)]
    for e in rows:
        day=date_value(e.get("air_date"))
        if (day and today-timedelta(days=7)<=day<=today and
                (e.get("season"),e.get("episode"))==(doc["season"],doc["episode"])):
            return True
    return False


def discovery_briefing(data,now=None):
    """Rank current releases globally by TMDB popularity, not local indexing."""
    from release_schedule import is_anime, local_now, date_value, priority_key
    from datetime import timedelta
    today=local_now(now).date()
    avail={(r["tmdb"],r["season"],r["episode"]):r for r in data.get("availability",[])}
    lines=["<b>Vesta · Anime release briefing</b>","Japanese animation airing within ±7 days · ranked by TMDB popularity. Availability as of refresh; dates are not release times."]
    for show in sorted(data.get("shows",[]),key=priority_key):
        if not is_anime(show):continue
        episodes=[]
        for e in show.get("episodes",[]):
            day=date_value(e.get("air_date"))
            if not day or not today-timedelta(days=7)<=day<=today+timedelta(days=7):continue
            r=avail.get((show["tmdb"],e["season"],e["episode"]),{})
            status="indexed" if r.get("status")=="available" else "upcoming" if day>today else "identity review" if not r.get("sid") else "due / awaiting"
            episodes.append(f"S{e['season']:02d}E{e['episode']:02d} · {day.strftime('%d %b')} · {status}")
        if not episodes:continue
        line=f"<b>{escape(show['title'])}</b>\n"+escape(" | ".join(episodes[:4]))
        if len(episodes)>4:line+=f" · +{len(episodes)-4} more"
        if len("\n".join(lines))+len(line)>3500:break
        lines.append(line)
        if len(lines)>=22:break
    if len(lines)==2:lines.append("No dated anime releases in the current refresh.")
    return "\n\n".join(lines)


async def daily_anime_briefing(ctx,client,data,now=None):
    from digest_v18 import collection
    from pymongo.errors import DuplicateKeyError
    from release_schedule import local_now
    now=local_now(now)
    if now.hour<8 or not data:return
    if not (await ctx.settings()).get("anime_daily_briefing",True):return
    col=collection(ctx);key="anime_briefing:"+now.date().isoformat()
    if await col.find_one({"_id":key}):return
    try:await col.insert_one({"_id":key,"status":"pending","created":time.time()})
    except DuplicateKeyError:return
    from handlers import notify_admins
    await notify_admins(ctx,client,discovery_briefing(data,now))
    await col.update_one({"_id":key},{"$set":{"status":"attempted"}})


async def upload_briefing(ctx,client,uid):
    """Private on-demand view of tracked shows using the existing schedule cache."""
    from digest_v18 import snapshot
    from release_schedule import local_now, date_value
    from datetime import timedelta
    from series_parse import VIDEO_EXTS
    anime_data=await snapshot(ctx,"anime_schedule")
    if anime_data:await _send(ctx,client,uid,discovery_briefing(anime_data))
    else:await _send(ctx,client,uid,"<b>Anime discovery briefing</b>\nNo fresh anime-specific schedule yet. Check after the external refresh.")
    data=anime_data or await snapshot(ctx)
    if not data:return
    today=local_now().date(); missing=[]; upcoming=[]; available=[]; unknown=[]
    for sid,c in (await configs(ctx)).items():
        if not c.get("enabled"): continue
        show=await ctx.series_catalog.get_show(sid)
        title=(show or {}).get("title",sid)
        items=await verified_schedule_rows(ctx,sid,data)
        if not items:
            unknown.append(escape(title)); continue
        slots={}
        for e in items:
            day=date_value(e.get("air_date")); season=e.get("season"); episode=e.get("episode")
            if not day or not today-timedelta(days=7)<=day<=today+timedelta(days=7): continue
            if season not in slots:
                slots[season]={n for f in await ctx.series_catalog.show_files(sid,season) if
                    (f.ext or "").casefold() in VIDEO_EXTS and episode_version(f, f.episodes[0] if f.episodes else -1)
                    for n in f.episodes}
            line=f"{escape(title)} · S{season:02d}E{episode:02d} · {day.isoformat()}"
            if episode in slots[season]: available.append((day,line))
            elif day>today: upcoming.append((day,line))
            else: missing.append((day,line))
    lines=["<b>Tracked anime upload status</b>","Configured, enabled shows only. TMDB dates are not release times; catalogue presence is checked now."]
    for title,rows in (("Due / awaiting files",missing),("Upcoming episodes",upcoming),("Already indexed",available)):
        lines.append(f"\n<b>{title} ({len(rows)})</b>")
        lines.extend(line for _,line in sorted(rows)[:25])
        if not rows: lines.append("None")
    if unknown:
        lines.append("\n<b>No verified schedule in current refresh</b>")
        lines.extend(unknown[:30])
    # Separate bounded messages so all groups remain visible.
    chunk=""
    for line in lines:
        if len(chunk)+len(line)>3600:
            await _send(ctx,client,uid,chunk); chunk=""
        chunk+=("\n" if chunk else "")+line
    if chunk: await _send(ctx,client,uid,chunk)


async def refresh_publication(ctx,client,key):
    """Edit only a post this version of the bot recorded. Never resend an edit."""
    import handlers
    async with ctx.anime_lock:
        d=await get_candidate(ctx,key)
        if not d or key in ctx.anime_sending: return
        c=(await configs(ctx)).get(d["sid"],{})
        if not update_allowed(d,c,time.time()): return
        ctx.anime_sending.add(key)
    filt={"_id":d["_id"],"status":"sent","message_id":d["message_id"],"revision":d["revision"]}
    due={**filt,"refresh_due":d["refresh_due"]}
    try:
        _,_,cap,url,_,ready,_=await proposal(ctx,key)
        if not ready or url!=d.get("published_url"):
            raise ValueError("Destination or episode link changed; review the existing post.")
        plain=plain_caption(cap)
        if plain != d["published_plain"]:
            await validate_destination(client,d["channel"])
            msg=await asyncio.wait_for(client.get_messages(d["channel"],d["message_id"]),timeout=25)
            content=getattr(msg,"caption",None) if d["published_kind"]=="photo" else getattr(msg,"text",None)
            if not msg or getattr(msg,"empty",False) or str(content or "")!=d["published_plain"]:
                raise ValueError("Post not found or manually edited; automatic edit held.")
            # Do not change manually configured inline buttons.
            rows=getattr(getattr(msg,"reply_markup",None),"inline_keyboard",None)
            if not rows or len(rows)!=1 or len(rows[0])!=1 or getattr(rows[0][0],"url",None)!=url:
                raise ValueError("Post buttons changed; automatic edit held.")
            async with ctx.anime_lock:
                latest=await get_candidate(ctx,key)
                cfg=(await configs(ctx)).get(d["sid"],{})
                if not latest or latest.get("message_id")!=d["message_id"] or not update_allowed(latest,cfg,time.time()):
                    return
                # The current publication may have changed while checking Telegram.
                if latest.get("published_plain")!=d["published_plain"]: return
            kwargs={"parse_mode":handlers.HTML,"reply_markup":msg.reply_markup}
            if d["published_kind"]=="photo":
                edit=client.edit_message_caption(d["channel"],d["message_id"],caption=cap,**kwargs)
            else:
                edit=client.edit_message_text(d["channel"],d["message_id"],text=cap,disable_web_page_preview=True,**kwargs)
            await asyncio.wait_for(edit,timeout=40)
            await _records(ctx).update_one(filt,{"$set":{"published_plain":plain,"updated":time.time()}})
        # If another file arrived during the edit, its newly scheduled due is preserved.
        await _records(ctx).update_one(due,{"$unset":{"refresh_due":"","refresh_error":""}})
    except Exception as exc:
        log.warning("anime publication edit held %s: %s",key,exc)
        await _records(ctx).update_one(due,{"$set":{"refresh_error":"Live update held: check the original message in the destination channel."},"$unset":{"refresh_due":""}})
    finally:
        ctx.anime_sending.discard(key)


async def automation_once(ctx,client):
    if (not getattr(ctx,"ready",False) or getattr(ctx,"shutting_down",False)
            or getattr(ctx,"maintenance",None) or getattr(ctx,"startup_migration_pending",False)
            or getattr(ctx,"reservation_blocked",None) or not getattr(ctx,"write_ok",False)
            or getattr(ctx,"index_job",None)):
        return
    cs=await configs(ctx); now=time.time()
    auto=[sid for sid,c in cs.items() if c.get("enabled") and c.get("auto_publish")]
    live=[sid for sid,c in cs.items() if c.get("enabled") and c.get("auto_update")]
    coll=_records(ctx)
    if auto:
        from digest_v18 import snapshot
        data=[await snapshot(ctx,"anime_schedule"),await snapshot(ctx)]
        cursor=coll.find({"record_type":"anime_announcement","sid":{"$in":auto},"status":"pending",
                         "auto_due":{"$lte":now}}).sort("auto_due",1).limit(12)
        for d in [row async for row in cursor]:
            if getattr(ctx,"shutting_down",False) or getattr(ctx,"maintenance",None): return
            key=d["_id"][6:]
            cfg=(await configs(ctx)).get(d["sid"],{})
            error=None
            if not auto_allowed(d,cfg,now):
                error="Automatic publication no longer eligible; manual approval remains available."
            elif not await verified_release(ctx,d,data):
                error="No verified recent TMDB episode date. Review before sending."
            else:
                try:
                    _,_,_,_,_,_,token=await proposal(ctx,key)
                    await publish(ctx,client,key,token,automatic=True)
                except Exception as exc:
                    log.warning("automatic publication held %s: %s",key,exc)
                    error="Automatic publication held; inspect the preview or publication review before sending."
            if error:
                await coll.update_one({"_id":d["_id"],"status":"pending","revision":d["revision"],"auto_due":d["auto_due"]},
                    {"$set":{"auto_error":error},"$unset":{"auto_due":""}})
    if live:
        cursor=coll.find({"record_type":"anime_announcement","sid":{"$in":live},"status":"sent",
                          "refresh_due":{"$lte":now}}).sort("refresh_due",1).limit(20)
        for d in [row async for row in cursor]:
            if getattr(ctx,"shutting_down",False) or getattr(ctx,"maintenance",None): return
            if not update_allowed(d,(await configs(ctx)).get(d["sid"],{}),now):
                await coll.update_one({"_id":d["_id"],"status":"sent","refresh_due":d["refresh_due"]},{"$unset":{"refresh_due":""}})
                continue
            await refresh_publication(ctx,client,d["_id"][6:])


async def automation_job(ctx,client):
    while not getattr(ctx,"shutting_down",False):
        await asyncio.sleep(30)
        try: await automation_once(ctx,client)
        except Exception: log.exception("anime automation tick failed")


# -------- mobile admin interface --------
async def _send(ctx,client,uid,text,rows=None,photo=None):
    import handlers
    if photo:
        return await client.send_photo(uid,photo,caption=text,parse_mode=handlers.HTML,reply_markup=handlers.kb(rows))
    return await client.send_message(uid,text,parse_mode=handlers.HTML,reply_markup=handlers.kb(rows),disable_web_page_preview=True)


async def panel(ctx,client,uid):
    cs=await configs(ctx)
    rows=[]
    for sid,c in sorted(cs.items()):
        show=await ctx.series_catalog.get_show(sid)
        title=(show or {}).get("title",sid)
        rows.append([Btn(("🟢 " if c.get("enabled") else "⚪ ")+title[:45],f"an:show:{sid}")])
    rows += [[Btn("Add show","an:add"),Btn("Announcement queue","an:queue:0")],
             [Btn("Upload briefing","an:briefing"),Btn("Publication history","an:history:0")],[Btn("Close","an:close")]]
    await _send(ctx,client,uid,"<b>Anime announcements</b>\nManual approval by default. Enable automatic posting separately for each show.\nAnime join channels: <code>/forcesub anime list</code>",rows)


async def show_panel(ctx,client,uid,sid):
    c=(await configs(ctx)).get(sid)
    if c is None: raise ValueError("That show is not configured.")
    show=await ctx.series_catalog.get_show(sid)
    title=(show or {}).get("title",sid)
    text=(f"<b>{escape(title)}</b>\nID: <code>{sid}</code>\nEnabled: {'Yes' if c.get('enabled') else 'No'}\n"
          f"Channel: {escape(c.get('channel_title','Not set'))} ({c.get('channel','—')})\nImage: {'Custom photo' if c.get('image') else 'Verified TMDB artwork or text'}\nAutomatic posting: {'30 minutes' if c.get('auto_publish') else 'Off'}\nLive variants: {'On' if c.get('auto_update') else 'Off'}\n"
          f"Template: {escape((c.get('template') or DEFAULT_TEMPLATE)[:350])}\n"
          f"Cour: {escape(c.get('cour') or '—')}\nArc: {escape(c.get('arc') or '—')}\nDescription: {escape(c.get('description') or '—')}")
    rows=[[Btn("Destination",f"an:dest:{sid}"),Btn("Image",f"an:image:{sid}")],
          [Btn("Caption template",f"an:template:{sid}"),Btn("Description",f"an:description:{sid}")],
          [Btn("Cour",f"an:cour:{sid}"),Btn("Arc",f"an:arc:{sid}")],
          [Btn("Disable" if c.get("enabled") else "Enable",f"an:toggle:{sid}"),Btn("Queue episode",f"an:manual:{sid}")],
          [Btn("Catch-up range",f"an:catchup:{sid}")],
          [Btn("Auto-post: "+("On" if c.get("auto_publish") else "Off"),f"an:auto:{sid}"),Btn("Live variants: "+("On" if c.get("auto_update") else "Off"),f"an:live:{sid}")],
          [Btn("Remove configuration",f"an:removeask:{sid}"),Btn("Back","an:home")]]
    await _send(ctx,client,uid,text,rows)


async def queue_panel(ctx,client,uid,page=0,history=False):
    page=max(0,min(10000,page))
    states=["sent","cancelled"] if history else ["pending","review"]
    # Bounded pages, no catalogue scan. Record type namespaces the shared collection.
    cur=_records(ctx).find({"record_type":"anime_announcement","status":{"$in":states}}).sort("updated",-1).skip(page*10).limit(11)
    docs=[d async for d in cur]
    rows=[]
    for d in docs[:10]:
        show=await ctx.series_catalog.get_show(d["sid"])
        title=(show or {}).get("title",d["sid"])
        rows.append([Btn(f"{d['status'].upper()} · {title[:25]} S{d['season']} {announcement_label(d)}"[:64],f"an:preview:{d['_id'][6:]}")])
    nav=[]; mode="history" if history else "queue"
    if page: nav.append(Btn("‹ Previous",f"an:{mode}:{page-1}"))
    if len(docs)>10: nav.append(Btn("Next ›",f"an:{mode}:{page+1}"))
    if nav: rows.append(nav)
    rows.append([Btn("Back","an:home")])
    await _send(ctx,client,uid,f"<b>{'Publication history' if history else 'Announcement queue'}</b> · Page {page+1}\n"+("Choose an episode." if docs else "Nothing here yet."),rows)


async def preview(ctx,client,uid,key):
    d=await get_candidate(ctx,key)
    if not d: raise ValueError("Announcement not found.")
    c=(await configs(ctx)).get(d["sid"],{})
    summary=(f"<b>Announcement preview</b>\nStatus: {escape(d['status'])}\nDestination: <code>{d['channel']}</code>"
             f" {escape(c.get('channel_title','') if c.get('channel')==d['channel'] else '(old destination)')}\n"
             f"Indexed qualities: {escape(', '.join(d.get('resolutions',[])))}")
    if d.get("status")=="pending" and d.get("auto_due"):
        summary+="\nAuto-post due: "+datetime.fromtimestamp(d["auto_due"],timezone.utc).isoformat(timespec="minutes")
    for field in ("auto_error","refresh_error"):
        if d.get(field): summary+="\n"+escape(str(d[field]))
    if d.get("message_id"): summary+=f"\nPublished message ID: <code>{d['message_id']}</code>"
    if d.get("sent_at"): summary+="\nPublished: "+datetime.fromtimestamp(d["sent_at"],timezone.utc).isoformat(timespec="seconds")
    if d["status"]=="review": summary+="\n⚠ Check the destination manually. The prior send may have succeeded."
    rows=[]
    if d["status"]=="pending":
        rows.extend([[Btn("Edit caption",f"an:cap:{key}"),Btn("Change image",f"an:pic:{key}")],
                     [Btn("Change destination",f"an:move:{key}"),Btn("Cancel candidate",f"an:cancel:{key}:{d['revision']}")]])
    elif d["status"]=="review":
        rows.append([Btn("Mark published",f"an:markask:{key}"),Btn("Review and retry",f"an:retryask:{key}")])
    elif d["status"]=="sent": rows.append([Btn("Reannounce",f"an:reannounceask:{key}")])
    elif d["status"]=="cancelled": rows.append([Btn("Restore",f"an:restoreask:{key}")])
    rows.append([Btn("Show settings",f"an:show:{d['sid']}"),Btn("Queue","an:queue:0")])
    try:
        d,c,cap,url,photo,ready,token=await proposal(ctx,key)
        summary+=f"\nExact link: {escape(url)}"
        if d["status"]=="pending":
            if ready: rows.insert(0,[Btn("Send announcement",f"an:send:{key}:{token}")])
            else: summary+="\nNot ready:\n"+"\n".join("• "+escape(issue) for issue in readiness_issues(ctx,d,c,photo))
        if photo:
            try: await _send(ctx,client,uid,cap,[[Btn(announcement_label(d),url=url)]],photo=photo)
            except Exception:
                summary+="\nImage preview failed. Replace the image before sending."
                rows=[r for r in rows if not any((b.data or "").startswith("an:send:") for b in r)]
                await _send(ctx,client,uid,cap,[[Btn(announcement_label(d),url=url)]])
        else:
            await _send(ctx,client,uid,cap,[[Btn(announcement_label(d),url=url)]])
    except ValueError as exc: summary+="\n"+escape(str(exc))
    await _send(ctx,client,uid,summary,rows)


PROMPTS={"add":"Reply with the show title or its catalogue show ID (12 hexadecimal characters). You can choose the matching show from the catalogue.",
         "dest":"Forward a message from the destination channel, or reply with its channel ID or @username.",
         "image":"Reply with a Telegram photo (any orientation). Send it as a photo, not a file.","template":"Reply with a plain caption template. Available placeholders: {title}, {season}, {episode}, {episode_line}, {cour}, {arc}, {description}, {quality}, {audio}. Send 'reset' for the default.",
         "cour":"Reply with the cour text, or 'reset' to clear.","arc":"Reply with the arc text, or 'reset' to clear.",
         "description":"Reply with a short description, or 'reset' to clear.","manual":"Reply with stored season and episode separated by a space, e.g. 2 6. Use 0 for an unnumbered/absolute season.",
         "catchup":"Reply with stored season, first and last episode, e.g. 1 24 68. Use 0 for absolute numbering. A complete indexed range is required.",
         "cap":"Reply with the complete plain-text caption (1024 characters maximum), or 'reset' for the show template.",
         "pic":"Reply with a Telegram photo (any orientation) for this candidate only. Send it as a photo, not a file.",
         "move":"Forward a message from a different destination channel, or reply with its channel ID or @username. This changes the show's destination and queues this episode there; the old candidate is cancelled."}


async def prompt(ctx,client,uid,action,target=""):
    from pyrogram import types
    import handlers
    kw={"parse_mode":handlers.HTML}
    if hasattr(types,"ForceReply"): kw["reply_markup"]=types.ForceReply(selective=True)
    sent=await client.send_message(uid,escape(PROMPTS[action])+"\nReply to this message (or reply 'cancel').",**kw)
    now=time.monotonic()
    ctx.anime_prompts={k:v for k,v in ctx.anime_prompts.items() if v["until"]>now}
    if len(ctx.anime_prompts)>=100: ctx.anime_prompts.pop(next(iter(ctx.anime_prompts)))
    ctx.anime_prompts[(uid,sent.id)]={"action":action,"target":target,"until":now+900}


async def admin_reply(ctx,client,m):
    if not ctx.is_admin(m.from_user.id) or m.chat.type!=ChatType.PRIVATE: return False
    reply=getattr(m,"reply_to_message",None)
    key=(m.from_user.id,getattr(reply,"id",None) or getattr(m,"reply_to_message_id",None))
    p=getattr(ctx,"anime_prompts",{}).get(key)
    forwarded=forward_channel(m)
    if not p and forwarded is not None:
        choices=[(k,v) for k,v in ctx.anime_prompts.items()
                 if k[0]==m.from_user.id and v["action"] in ("dest","move") and v["until"]>time.monotonic()]
        if len(choices)==1: key,p=choices[0]
    if not p: return False
    uid=m.from_user.id
    if p["until"]<=time.monotonic():
        ctx.anime_prompts.pop(key,None); await m.reply_text("Anime setup prompt expired. Reopen /anime."); return True
    text=(getattr(m,"text",None) or "").strip(); act,target=p["action"],p["target"]
    if text.lower()=="cancel":
        ctx.anime_prompts.pop(key,None); await m.reply_text("Cancelled."); return True
    try:
        if act=="add":
            target=text.lower()
            if not SID_RE.fullmatch(target):
                if not text: raise ValueError("Reply with a title or show ID.")
                hits=await ctx.series_catalog.search_shows(text[:100],limit=10)
                if not hits: raise ValueError("No matching show. Try another title or its show ID.")
                rows=[[Btn((str(h.get("title",h["_id"]))+ (f" ({h['year']})" if h.get("year") else ""))[:45]+" · "+h["_id"],f"an:pick:{h['_id']}")] for h in hits]
                rows.append([Btn("Back","an:home")])
                ctx.anime_prompts.pop(key,None)
                await _send(ctx,client,uid,"Select the exact catalogue identity:",rows)
                return True
            await configure(ctx,client,target,{})
        elif act=="dest": await configure(ctx,client,target,{"destination":forwarded if forwarded is not None else text},existing=True)
        elif act=="image": await configure(ctx,client,target,{"image":image_reference(getattr(m,"photo",None))},existing=True)
        elif act in ("template","description","cour","arc"):
            if not text: raise ValueError("Send text as a reply.")
            if len(text)>(1024 if act=="template" else 300): raise ValueError("Text is too long.")
            await configure(ctx,client,target,{act:"" if text.lower()=="reset" else text},existing=True)
        elif act=="manual":
            bits=text.split()
            if len(bits)!=2 or not all(x.isascii() and x.isdigit() for x in bits): raise ValueError("Send season and episode, e.g. 2 6.")
            target,_=await queue_manual(ctx,target,int(bits[0]),int(bits[1]))
        elif act=="catchup":
            bits=text.split()
            if len(bits)!=3 or not all(x.isascii() and x.isdigit() for x in bits):raise ValueError("Send season, first and last: 1 24 68.")
            target,_=await queue_range(ctx,target,*map(int,bits))
        elif act=="cap":
            if not text or len(text.encode("utf-16-le"))//2>MAX_CAPTION: raise ValueError("Send 1–1024 caption characters.")
            await edit_candidate(ctx,target,"caption_override",None if text.lower()=="reset" else text)
        elif act=="pic": await edit_candidate(ctx,target,"image_override",image_reference(getattr(m,"photo",None)))
        elif act=="move": target=await move_candidate(ctx,client,target,forwarded if forwarded is not None else text)
        ctx.anime_prompts.pop(key,None)
        if act in ("manual","catchup","cap","pic","move"): await preview(ctx,client,uid,target)
        else: await show_panel(ctx,client,uid,target)
    except ValueError as exc: await m.reply_text(str(exc))
    return True


async def admin_command(ctx,client,m,args):
    if not ctx.is_admin(m.from_user.id) or m.chat.type!=ChatType.PRIVATE:
        await m.reply_text("Open the bot privately as an administrator to manage anime announcements."); return
    uid=m.from_user.id
    try:
        if not args: await panel(ctx,client,uid)
        elif args[0]=="queue" and len(args)==4:
            key,_=await queue_manual(ctx,args[1],int(args[2]),int(args[3])); await preview(ctx,client,uid,key)
        elif args[0]=="queue" and len(args)==1: await queue_panel(ctx,client,uid)
        elif args[0]=="add" and len(args)==2:
            await configure(ctx,client,args[1],{}); await show_panel(ctx,client,uid,args[1])
        elif args[0]=="catchup" and len(args)==5:
            key,_=await queue_range(ctx,args[1],*map(int,args[2:])); await preview(ctx,client,uid,key)
        elif args[0]=="history": await queue_panel(ctx,client,uid,history=True)
        elif args[0]=="briefing": await upload_briefing(ctx,client,uid)
        else: await m.reply_text("/anime — management\n/anime add SID\n/anime queue SID SEASON EPISODE\n/anime queue\n/anime history\n/anime briefing\n/anime catchup SID SEASON FIRST LAST")
    except ValueError as exc: await m.reply_text(str(exc))


async def callback(ctx,client,cb,head,arg):
    if head=="ae": return await episode_callback(ctx,client,cb,arg)
    if head=="afj": return await joined(ctx,client,cb)
    uid=cb.from_user.id
    if not ctx.is_admin(uid) or cb.message.chat.type!=ChatType.PRIVATE or cb.message.chat.id!=uid:
        await cb.answer("Admins only, in private chat.",show_alert=True); return
    act,_,target=arg.partition(":")
    await cb.answer()
    try:
        if act=="close": await cb.message.delete()
        elif act=="home": await panel(ctx,client,uid)
        elif act=="briefing": await upload_briefing(ctx,client,uid)
        elif act=="show": await show_panel(ctx,client,uid,target)
        elif act=="pick":
            await configure(ctx,client,target,{})
            await show_panel(ctx,client,uid,target)
        elif act in ("queue","history"): await queue_panel(ctx,client,uid,int(target),act=="history")
        elif act=="preview": await preview(ctx,client,uid,target)
        elif act in PROMPTS: await prompt(ctx,client,uid,act,target)
        elif act=="toggle":
            c=(await configs(ctx)).get(target)
            if c is None: raise ValueError("Configuration no longer exists.")
            await configure(ctx,client,target,{"enabled":not c.get("enabled")},existing=True); await show_panel(ctx,client,uid,target)
        elif act in ("auto","live"):
            c=(await configs(ctx)).get(target)
            if c is None: raise ValueError("Configuration no longer exists.")
            field="auto_publish" if act=="auto" else "auto_update"
            if act=="auto" and not c.get(field):
                if not c.get("enabled") or not c.get("channel"): raise ValueError("Enable the show and configure its destination first.")
                await _send(ctx,client,uid,"Enable automatic posting for newly indexed episodes only? The first live version starts a 30-minute timer. Only a verified recent release is posted automatically; other episodes stay in review. Later variants update the same message.",[[Btn("Enable automatic posting",f"an:autoconfirm:{target}"),Btn("Back",f"an:show:{target}")]])
            else:
                await configure(ctx,client,target,{field:not c.get(field)},existing=True)
                await show_panel(ctx,client,uid,target)
        elif act=="autoconfirm":
            c=(await configs(ctx)).get(target)
            if not c or not c.get("enabled") or not c.get("channel"): raise ValueError("Enable the show and configure its destination first.")
            await configure(ctx,client,target,{"auto_publish":True},existing=True)
            await show_panel(ctx,client,uid,target)
        elif act=="removeask":
            await _send(ctx,client,uid,"Remove this announcement configuration? Catalogue records stay untouched.",[[Btn("Confirm remove",f"an:remove:{target}"),Btn("Back","an:home")]])
        elif act=="remove": await remove_config(ctx,target); await panel(ctx,client,uid)
        elif act=="send":
            key,_,token=target.partition(":")
            mid=await publish(ctx,client,key,token)
            await _send(ctx,client,uid,f"Announcement published. Message ID: <code>{mid}</code>",[[Btn("Queue","an:queue:0")]])
        elif act.endswith("ask") and act[:-3] in ("mark","retry","reannounce","restore"):
            verb=act[:-3]
            d=await get_candidate(ctx,target)
            if not d: raise ValueError("Announcement not found.")
            warning={"mark":"Confirm you found the published post in its channel. This records it as sent without resending.","retry":"Check the channel first. Retry may duplicate a post if Telegram accepted the previous send. This only reopens the candidate; you must approve a new preview.","reannounce":"Deliberately allow another publication of this episode? A fresh preview and send approval are still required.","restore":"Restore this cancelled candidate to the queue?"}[verb]
            await _send(ctx,client,uid,warning,[[Btn("Confirm",f"an:{verb}:{target}:{d['revision']}"),Btn("Back",f"an:preview:{target}")]])
        elif act in ("cancel","mark","retry","reannounce","restore"):
            key,_,rev=target.partition(":")
            if not rev.isdigit(): raise ValueError("This action expired. Open a new preview.")
            await change_status(ctx,key,act,int(rev)); await preview(ctx,client,uid,key)
        else: raise ValueError("Unknown anime action. Reopen /anime.")
    except ValueError as exc: await _send(ctx,client,uid,escape(str(exc)),[[Btn("Back","an:home")]])
    except Exception:
        log.exception("anime admin action failed")
        await _send(ctx,client,uid,"Anime action failed. Check the queue before retrying.",[[Btn("Queue","an:queue:0")]])
