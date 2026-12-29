"""Private-pilot-first Telegram game. No catalogue writes or video access."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from datetime import datetime
from html import escape
import hashlib
import hmac
import io
import logging
from zoneinfo import ZoneInfo

from cue_game import POINTS, ROUNDS, PATH, choose, ordered, outcome, pool, render, streaks, week_start

log = logging.getLogger(__name__)
LAGOS = ZoneInfo("Africa/Lagos")
MAX_IMAGE = 2_000_000


def current_day():
    return datetime.now(LAGOS).date().isoformat()


async def config(ctx):
    s = await ctx.settings()
    try:
        hour = max(0, min(23, int(s.get("cue_hour", 19))))
    except (ValueError, TypeError):
        hour = 19
    return bool(s.get("cue_enabled", False)), bool(s.get("cue_public", False)), hour


def access(ctx, uid, cfg):
    return cfg[0] and uid not in ctx.banned and (cfg[1] or uid in ctx.cfg.admins)


async def refresh_commands(client, ctx):
    from pyrogram.types import BotCommand
    enabled, public, _ = await config(ctx)
    entries = [("start","Home"), ("discover","Discover"), ("mylist","Watchlist")]
    if enabled and public:
        entries += [("play","Play Cue"), ("play_stats","Cue stats"), ("rank","Cue leaderboard")]
    entries += [("donate","Support"), ("supporters","Supporters"), ("request","Supporter requests"),
                ("donationclaim","My donations"), ("survey","Survey"), ("help","Help"), ("about","About"), ("credits","Credits")]
    await client.set_bot_commands([BotCommand(*item) for item in entries])


class Cue:
    def __init__(self, ctx):
        self.ctx = ctx
        db = ctx.store.db
        self.days, self.attempts, self.players = db.cue_days, db.cue_attempts, db.cue_players
        self.lock = asyncio.Lock()
        self.photo_lock = asyncio.Lock()
        self.setup_lock = asyncio.Lock()
        self.images = OrderedDict()
        self.prepared = False

    async def setup(self):
        async with self.setup_lock:
            if not self.prepared:
                await self.attempts.create_index([("uid",1),("day",-1)])
                await self.attempts.create_index([("day",1),("done",1)])
                await self.players.create_index([("subscribed",1),("last_notice_day",1)])
                self.prepared = True

    async def raw(self, path):
        import aiohttp
        if not PATH.fullmatch(path):
            raise ValueError("Invalid image")
        async with self.photo_lock:
            if path in self.images:
                self.images.move_to_end(path)
                return self.images[path]
            timeout = aiohttp.ClientTimeout(total=12)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get("https://image.tmdb.org/t/p/w780"+path, allow_redirects=False) as response:
                    if response.status != 200 or not response.headers.get("Content-Type","").startswith("image/"):
                        raise ValueError("Artwork unavailable")
                    chunks = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        chunks.extend(chunk)
                        if len(chunks) > MAX_IMAGE:
                            raise ValueError("Artwork too large")
            raw = bytes(chunks)
            # Check decoding before publishing a daily board.
            await asyncio.to_thread(render, raw, 0)
            self.images[path] = raw
            while len(self.images) > 6:
                self.images.popitem(last=False)
            return raw

    async def board(self, day):
        from pymongo.errors import DuplicateKeyError
        old = await self.days.find_one({"_id": day})
        if old:
            return old
        async with self.lock:
            old = await self.days.find_one({"_id": day})
            if old:
                return old
            from series_metadata import registry
            from artwork import registry as art
            shows = pool(registry(), art())
            past = [r async for r in self.days.find({"_id":{"$lt":day}},{"questions.answer":1}).sort("_id",-1).limit(90)]
            recent = [q["answer"] for r in past for q in r.get("questions",[])]
            questions = []
            failed = set()
            for number in range(1, ROUNDS+1):
                for attempt in range(5):
                    candidates = [r for r in shows if r["id"] not in failed and r["id"] not in {q["answer"] for q in questions}]
                    question = choose(day,candidates,recent,number)
                    try:
                        await self.raw(question["path"])
                    except Exception:
                        failed.add(question["answer"])
                        continue
                    questions.append(question)
                    recent.append(question["answer"])
                    break
                else:
                    raise RuntimeError("No usable clue artwork")
            doc = {"_id":day,"questions":questions}
            try:
                await self.days.insert_one(doc)
            except DuplicateKeyError:
                return await self.days.find_one({"_id":day})
            return doc

    async def today(self, uid, day):
        return [r async for r in self.attempts.find({"uid":uid,"day":day})]

    @staticmethod
    def current(rows):
        done = {r["round"] for r in rows if r.get("done")}
        number = next((n for n in range(1,ROUNDS+1) if n not in done),None)
        stage = next((r["stage"] for r in rows if r["round"] == number),0)
        return number,stage

    def alias(self, uid):
        token = str(self.ctx.cfg.bot_token).encode()
        return "Player " + hmac.new(token,str(uid).encode(),hashlib.sha256).hexdigest()[:6].upper()

    async def action(self, uid, day, number, stage, action, question):
        """One persistent attempt per user/round; old buttons cannot score twice."""
        from pymongo.errors import DuplicateKeyError
        async with self.lock:
            if day != current_day() or self.current(await self.today(uid,day)) != (number,stage):
                return None
            key = f"{uid}:{day}:{number}"
            current = await self.attempts.find_one({"_id":key})
            if action == "hint":
                if stage >= len(POINTS)-1:
                    return None
                changes = {"stage":stage+1,"done":False}
            else:
                pick,points = outcome(question,day,number,uid,None if action=="pass" else int(action),stage)
                changes = {"stage":stage,"done":True,"points":points,"picked":pick,"alias":self.alias(uid)}
            if current:
                result = await self.attempts.update_one({"_id":key,"stage":stage,"done":False},{"$set":changes})
                if not result.modified_count:
                    return None
            else:
                try:
                    await self.attempts.insert_one({"_id":key,"uid":uid,"day":day,"round":number,**changes})
                except DuplicateKeyError:
                    return None
            return changes

    async def stats(self, uid, day):
        rows = [r async for r in self.attempts.find({"uid":uid,"done":True},{"day":1,"round":1,"points":1})]
        daily = [r for r in rows if r["day"] == day]
        played,wins = streaks(rows,day)
        return daily,played,wins

    async def stats_text(self, uid, day):
        daily,played,wins = await self.stats(uid,day)
        return (f"<b>Cue · Your stats</b>\nToday: {len(daily)}/{ROUNDS} · {sum(r['points']>0 for r in daily)} correct"
                f"\nPoints: {sum(r['points'] for r in daily)}\nPlay streak: {played} days\nWin streak: {wins} rounds")

    async def rank(self, uid, day):
        cursor = await self.attempts.aggregate([
            {"$match":{"day":{"$gte":week_start(day),"$lte":day},"done":True,"points":{"$gt":0}}},
            {"$group":{"_id":"$uid","points":{"$sum":"$points"},"alias":{"$first":"$alias"}}},
            {"$sort":{"points":-1,"alias":1}},{"$limit":10}])
        rows = [r async for r in cursor]
        return "<b>Cue · Weekly leaderboard</b>\n" + ("\n".join(
            f"{i}. {'You' if r['_id']==uid else escape(r['alias'])} — {r['points']}"
            for i,r in enumerate(rows,1)) if rows else "No scores yet this week.")

    async def subscription(self, uid, on):
        from pymongo.errors import DuplicateKeyError
        async with self.lock:
            old=await self.players.find_one({"_id":uid})
            if old:
                if bool(old.get("subscribed")) != on:
                    await self.players.update_one({"_id":uid},{"$set":{"subscribed":on}})
            elif on:
                try:
                    await self.players.insert_one({"_id":uid,"subscribed":True})
                except DuplicateKeyError:
                    await self.players.update_one({"_id":uid},{"$set":{"subscribed":True}})

    async def menu(self, uid):
        from pyrogram.types import InlineKeyboardButton as B, InlineKeyboardMarkup as K
        p=await self.players.find_one({"_id":uid}) or {}
        return K([[B("Stats",callback_data="cue:stats"),B("Rank",callback_data="cue:rank")],
                  [B("Stop reminders" if p.get("subscribed") else "Daily reminder",callback_data="cue:off" if p.get("subscribed") else "cue:on")],
                  [B("Credits",callback_data="cue:credits")]])

    def buttons(self, uid, day, number, stage, question):
        from pyrogram.types import InlineKeyboardButton as B, InlineKeyboardMarkup as K
        base=f"cue:r:{day}:{number}:{stage}:"
        rows=[[B(f"{r['title'][:46]} ({r['year']})",callback_data=base+str(i))]
              for i,r in enumerate(ordered(question,day,number,uid))]
        extra=[]
        if stage<len(POINTS)-1:
            extra.append(B("Reveal more",callback_data=base+"hint"))
        extra.append(B("Pass",callback_data=base+"pass"))
        return K(rows+[extra])

    async def show(self, client, uid, day=None):
        from pyrogram.enums import ParseMode
        day=day or current_day()
        number,stage=self.current(await self.today(uid,day))
        if number is None:
            daily,played,wins=await self.stats(uid,day)
            return await client.send_message(uid,
                f"<b>You're done for today!</b>\n{sum(r['points']>0 for r in daily)}/3 correct · {sum(r['points'] for r in daily)} points\n"
                f"Play streak: {played} days\nWin streak: {wins} rounds\n\nCome back tomorrow.",
                parse_mode=ParseMode.HTML,reply_markup=await self.menu(uid))
        question=(await self.board(day))["questions"][number-1]
        raw=await self.raw(question["path"])
        image=io.BytesIO(await asyncio.to_thread(render,raw,stage))
        image.name="cue.jpg"
        return await client.send_photo(uid,image,caption=f"<b>Cue · {number}/{ROUNDS}</b>\nWhich series is this? · {POINTS[stage]} points",
            parse_mode=ParseMode.HTML,reply_markup=self.buttons(uid,day,number,stage,question))

    async def run(self, client):
        from pyrogram.types import InlineKeyboardButton as B, InlineKeyboardMarkup as K
        while True:
            try:
                cfg=await config(self.ctx)
                if cfg[0] and self.ctx.ready:
                    await self.setup()
                    now=datetime.now(LAGOS)
                    if now.hour>=cfg[2]:
                        day=now.date().isoformat()
                        criteria={"subscribed":True,"last_notice_day":{"$ne":day}}
                        if not cfg[1]:
                            criteria["_id"]={"$in":list(self.ctx.cfg.admins)}
                        async for p in self.players.find(criteria,{"_id":1}).limit(25):
                            uid=p["_id"]
                            if not access(self.ctx,uid,cfg):
                                await self.players.update_one({"_id":uid},{"$set":{"subscribed":False}})
                                continue
                            claim=await self.players.update_one({"_id":uid,"subscribed":True,"last_notice_day":{"$ne":day}},{"$set":{"last_notice_day":day}})
                            if claim.modified_count and self.current(await self.today(uid,day))[0] is not None:
                                try:
                                    await client.send_message(uid,"Today's Cue is ready.",reply_markup=K([[B("Play",callback_data="cue:play")],[B("Stop reminders",callback_data="cue:off")]]))
                                except Exception:
                                    log.debug("Cue reminder was not delivered")
                                await asyncio.sleep(.3)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("Cue reminder cycle unavailable",exc_info=True)
            await asyncio.sleep(60)


def register(client,ctx):
    from pyrogram import filters
    from pyrogram.enums import ParseMode
    from pyrogram.handlers import MessageHandler, CallbackQueryHandler
    game=Cue(ctx)

    async def command(client,message):
        if not message.from_user:
            return
        uid=message.from_user.id
        cmd=message.command[0].lower()
        try:
            cfg=await config(ctx)
            if cmd=="playadmin":
                if uid not in ctx.cfg.admins:
                    return
                args=message.command[1:]
                if args and args[0] in ("on","off","private","public"):
                    await ctx.set_setting("cue_enabled" if args[0] in ("on","off") else "cue_public",args[0] in ("on","public"))
                    cfg=await config(ctx)
                    try:
                        await refresh_commands(client,ctx)
                    except Exception:
                        log.warning("Cue command menu update failed")
                elif len(args)==2 and args[0]=="time" and args[1].isdigit() and 0<=int(args[1])<=23:
                    await ctx.set_setting("cue_hour",int(args[1]))
                    cfg=await config(ctx)
                return await message.reply_text(f"Cue: {'on' if cfg[0] else 'off'} · {'public' if cfg[1] else 'private'} · {cfg[2]:02d}:00 Lagos.\n/playadmin on | off | private | public | time 19")
            if not access(ctx,uid,cfg):
                return await message.reply_text("Cue isn't available yet.")
            if not ctx.ready:
                return await message.reply_text("Try again in a moment.")
            await game.setup()
            if cmd=="play":
                await game.show(client,uid)
            elif cmd=="play_stats":
                await message.reply_text(await game.stats_text(uid,current_day()),parse_mode=ParseMode.HTML,reply_markup=await game.menu(uid))
            elif cmd=="rank":
                await message.reply_text(await game.rank(uid,current_day()),parse_mode=ParseMode.HTML,reply_markup=await game.menu(uid))
            else:
                on=cmd=="play_on"
                await game.subscription(uid,on)
                await message.reply_text(f"Daily reminder set for {cfg[2]:02d}:00 Lagos time." if on else "Daily reminders stopped.")
        except Exception:
            log.warning("Cue command unavailable",exc_info=True)
            await message.reply_text("Cue is temporarily unavailable. Try again later.")

    async def callback(client,query):
        uid=query.from_user.id
        try:
            cfg=await config(ctx)
            if not access(ctx,uid,cfg) or not query.message or query.message.chat.id!=uid:
                return await query.answer("Cue isn't available here.",show_alert=True)
            if not ctx.ready:
                return await query.answer("Try again in a moment.",show_alert=True)
            action=query.data.split(":")
            day=current_day()
            if action[1]=="r" and len(action)==6:
                _,_,d,n,s,choice=action
                if d!=day or n not in ("1","2","3") or s not in ("0","1","2") or choice not in ("0","1","2","3","hint","pass"):
                    return await query.answer("This round has expired. Use /play.",show_alert=True)
                number,stage=int(n),int(s)
                if game.current(await game.today(uid,day))!=(number,stage):
                    return await query.answer("This clue is already closed. Use /play.",show_alert=True)
                question=(await game.board(day))["questions"][number-1]
                result=await game.action(uid,day,number,stage,choice,question)
                if result is None:
                    return await query.answer("This clue is already closed. Use /play.",show_alert=True)
                await query.answer()
                if choice=="hint":
                    try:
                        await query.message.edit_reply_markup(reply_markup=None)
                    except Exception:
                        pass
                else:
                    answer=next(r for r in question["options"] if r["id"]==question["answer"])
                    line=f"Correct! +{result['points']} points" if result["points"] else ("Passed" if choice=="pass" else "Not quite")
                    try:
                        await query.message.edit_caption(f"<b>{line}</b>\n{escape(answer['title'])} ({answer['year']})",reply_markup=None,parse_mode=ParseMode.HTML)
                    except Exception:
                        pass
                await game.show(client,uid,day)
            elif action[1]=="play":
                await query.answer()
                await game.show(client,uid)
            elif action[1] in ("stats","rank"):
                await query.answer()
                text=await (game.stats_text(uid,day) if action[1]=="stats" else game.rank(uid,day))
                await client.send_message(uid,text,parse_mode=ParseMode.HTML,reply_markup=await game.menu(uid))
            elif action[1] in ("on","off"):
                on=action[1]=="on"
                await game.subscription(uid,on)
                await query.answer(f"Daily reminder {'enabled' if on else 'disabled'}.",show_alert=True)
            elif action[1]=="credits":
                from ui import credits_screen
                from handlers import kb
                await query.answer()
                text,rows=credits_screen()
                text += '\n\nTMDB logo: Travis Bell, <a href="https://commons.wikimedia.org/wiki/File:Tmdb.new.logo.svg">source</a> · <a href="https://creativecommons.org/licenses/by-sa/4.0/">CC BY-SA 4.0</a> (rasterized).'
                try:
                    await client.send_photo(uid,"https://thumb.wikimedia.org/wikipedia/commons/thumb/8/89/Tmdb.new.logo.svg/330px-Tmdb.new.logo.svg.png",
                                            caption=text,parse_mode=ParseMode.HTML,reply_markup=kb(rows))
                except Exception:
                    await client.send_message(uid,text,parse_mode=ParseMode.HTML,reply_markup=kb(rows),disable_web_page_preview=True)
            else:
                await query.answer("Unknown action.",show_alert=True)
        except Exception:
            log.warning("Cue callback unavailable",exc_info=True)
            try:
                await query.answer("Cue is temporarily unavailable. Use /play.",show_alert=True)
            except Exception:
                pass

    client.add_handler(MessageHandler(command,filters.private & filters.command(["play","play_stats","rank","play_on","play_off","playadmin"])))
    client.add_handler(CallbackQueryHandler(callback,filters.regex(r"^cue:")))
    return game
