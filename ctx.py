"""Shared runtime state passed to every handler."""
from __future__ import annotations

import logging
import time
import asyncio
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass, field

from config import Config
from index import FilmIndex
from store import FileRec

log = logging.getLogger("seriesbot")


LAGOS = timezone(timedelta(hours=1))      # Africa/Lagos has no daylight saving, so a fixed +1 is exact


def lagos_now() -> datetime:
    return datetime.now(LAGOS)


def lagos_day(back: int = 0) -> str:
    return (lagos_now().date() - timedelta(days=back)).isoformat()


class Stats:
    """Counts events in memory; the background job writes the changes to one small document per day."""

    def __init__(self) -> None:
        self.pending: dict[str, dict[str, int]] = {}

    def add(self, key: str, n: int = 1) -> None:
        d = self.pending.setdefault(lagos_day(), {})
        d[key] = d.get(key, 0) + n

    def peek(self, day: str) -> dict[str, int]:
        return dict(self.pending.get(day, {}))

    def drain(self) -> dict[str, dict[str, int]]:
        out, self.pending = self.pending, {}
        return out


@dataclass
class Session:
    owner: int
    query: str
    kind: str                                   # result kind from the index
    hits: list[tuple[str, str, int]]            # (film id, label, file count)
    corrected: bool = False
    year: int | None = None
    year_relaxed: bool = False
    page: int = 0
    film: tuple[str, str, int | None] | None = None   # (fid, title, year) being viewed
    variants: list[FileRec] = field(default_factory=list)
    vpage: int = 0
    qkey: str = ""
    header: str | None = None                   # set for Discover lists
    back: str | None = None                     # callback of the "back" button for lists
    mode: str = ""                              # "remove" while an admin is choosing a file to delete
    group: bool = False                         # in groups anyone may tap the results, not just the searcher
    seen: set = field(default_factory=set)      # films already shown by Surprise me / Shuffle in this session
    pick_order: list = field(default_factory=list)   # this viewer's random order of the hand-picked list
    shuffle: str | None = None                  # "picks" or "wl" while Surprise me / Shuffle is showing a film
    reqs: list = field(default_factory=list)    # request keys listed on the My list page
    note: str = ""                              # one-off line shown above the next film page


class Sessions:
    """Remembers what each results message was showing, so buttons can stay tiny."""

    def __init__(self, cap: int = 4000) -> None:
        self._d: OrderedDict[tuple[int, int], Session] = OrderedDict()
        self._cap = cap

    def put(self, chat: int, msg: int, s: Session) -> None:
        self._d[(chat, msg)] = s
        self._d.move_to_end((chat, msg))
        while len(self._d) > self._cap:
            self._d.popitem(last=False)

    def get(self, chat: int, msg: int) -> Session | None:
        return self._d.get((chat, msg))

    def drop(self, chat: int, msg: int) -> None:
        self._d.pop((chat, msg), None)


class Ctx:
    def __init__(self, cfg: Config, store, index: FilmIndex) -> None:
        self.cfg, self.store, self.index = cfg, store, index
        self.sessions = Sessions()
        self.ready = False
        self.load_error: str | None = None
        self.bot_username = ""
        self.bot_id = None
        self.banned: set[int] = set()
        self.index_job: dict | None = None
        self.audit_job: dict | None = None
        self.series_catalog = None
        self.updates_seen = 0
        self.catchup_due: dict = {}      # channel -> monotonic time its catch-up scan is due (30 min after the last auto-indexed post)
        self.catchup_range: dict = {}    # channel -> [lowest, highest] message id seen in the current burst
        self.seen_ids: dict = {}         # channel -> highest message id the bot has handled
        self.pending_admin_reply: dict = {}     # admin id -> {key, at}: the next private message goes to that request's requesters
        self.index_queue: asyncio.Queue = asyncio.Queue(maxsize=5000)   # channel posts waiting to be indexed
        self.index_active = False
        self.index_batch_id = None
        self.index_error = None
        self.startup_migration_pending = False
        self.startup_migration_error = None
        self.reservation_blocked = None
        self.shutting_down = False
        self.index_recovery_pending = 0
        self.index_recovery_check_error = False
        self.index_recovery_lock = asyncio.Lock()
        self.index_unrecorded = {}  # channel -> range not yet journalled due to DB outage
        self.index_alert_at = None
        self.index_catchup_errors = set()
        self.last_update = 0.0
        self.write_ok: bool | None = None
        self.write_ms = 0
        self.series_pending_requests: dict[int, str] = {}
        self.pending_series_merge: dict[int, dict] = {}
        self.pending_targeted_reparse: dict[int, dict] = {}
        self.pending_curated: dict[int, dict] = {}
        self.series_sessions: dict[tuple[int,int], dict] = {}
        self.anime_pending: dict = {}
        self.anime_prompts: dict = {}
        self.anime_lock = asyncio.Lock()
        self.anime_sending: set[str] = set()
        self.force_sub_lock = asyncio.Lock()
        # Short callback tokens keep Telegram callback_data below its 64-byte limit
        # even when a release group has an unusually long name.
        self.series_encoder_tokens: dict[str, tuple[str | None, float]] = {}
        self.stats = Stats()
        self.seen_day: tuple[str, set[int]] = ("", set())
        self.search_pending: dict[int, int] = {}
        self.wl_cache: dict[int, list[str]] = {}
        self.expiry: dict[tuple[int, int], float] = {}
        self.join_requested: set[tuple[int, int]] = set()     # pending join requests count as joined
        self.join_ok: dict[tuple[int, int], float] = {}        # (user, channel) -> until when "joined" is trusted
        self.pending: dict[int, dict] = {}                     # user -> what they were doing when asked to join
        self.pending_dedupe: list | None = None
        self.pending_purge: list | None = None
        self.identity_scan: dict | None = None     # last /identities scan (in memory only; lost on restart)
        self.maintenance: str | None = None        # one heavy maintenance operation at a time
        self.maintenance_stop = asyncio.Event()    # requested stop; jobs stop at a safe batch boundary
        self.top_cache: tuple[float, list] | None = None
        self._settings: tuple[float, dict] | None = None
        self._last_search: dict[int, float] = {}
        self._warned: set[str] = set()
        self.pending_stars_amount: set[int] = set()
        self.pending_donation_replies: dict[int, str] = {}
        self.pending_claim_days: dict[int, str] = {}
        self.pending_claim_bypass: set[int] = set()
        self.pending_donation_contact: dict[int, str] = {}
        self.pending_digest_channel: set[int] = set()
        self.pending_digest_shows: dict[int, dict] = {}
        self.pending_parser_rule: dict[int, dict] = {}
        self.media_inspector = None

    def is_admin(self, uid: int) -> bool:
        return uid in self.cfg.admins

    async def is_supporter(self, uid: int) -> bool:
        """Whether this Telegram user has an active supporter period."""
        if uid <= 0:
            return False
        user = await self.store.get_user(uid) or {}
        expiry = user.get("su")
        return bool(expiry and expiry >= lagos_day())

    async def has_clean_files(self, uid: int) -> bool:
        """Whether this user has an active benefit that removes the standard file footer."""
        if uid <= 0:
            return False
        user = await self.store.get_user(uid) or {}
        today = lagos_day()
        return bool(user.get("su") and user["su"] >= today and user.get("cf") and user["cf"] >= today)

    async def has_join_bypass(self, uid: int) -> bool:
        """Only contributors whose qualifying bypass period is still active skip force-join."""
        if uid <= 0:
            return False
        user = await self.store.get_user(uid)
        today = lagos_day()
        return bool(user.get("su") and user["su"] >= today and user.get("jb") and user["jb"] >= today)

    async def settings(self) -> dict:
        now = time.monotonic()
        if self._settings is None or now - self._settings[0] > 30:
            self._settings = (now, await self.store.settings())
            try:
                from parser_rules import set_active_parser_rules
                set_active_parser_rules(self._settings[1].get("parser_rules"))
            except Exception:
                pass
        return self._settings[1]

    async def set_setting(self, key: str, value) -> None:
        await self.store.set_setting(key, value)
        self._settings = None
        if key == "parser_rules":
            try:
                from parser_rules import set_active_parser_rules
                set_active_parser_rules(value)
            except Exception:
                pass

    def throttled(self, uid: int, gap: float = 1.0) -> bool:
        now = time.monotonic()
        if now - self._last_search.get(uid, 0.0) < gap:
            return True
        self._last_search[uid] = now
        if len(self._last_search) > 20000:
            self._last_search.clear()
        return False

    def watch(self, chat: int, msg: int, minutes: int) -> None:
        """Delete this bot message `minutes` from now (pushed back whenever the user taps it)."""
        if minutes:
            self.expiry[(chat, msg)] = time.monotonic() + minutes * 60

    def due(self) -> list[tuple[int, int]]:
        now = time.monotonic()
        gone = [k for k, t in self.expiry.items() if t <= now]
        for k in gone:
            del self.expiry[k]
            self.sessions.drop(*k)
        return gone

    JOIN_CACHE_SECONDS = 300
    PENDING_SECONDS = 300
    MAX_FORCE_SUB = 4

    def joined_recently(self, uid: int, chat: int) -> bool:
        return self.join_ok.get((uid, chat), 0) > time.monotonic()

    def mark_joined(self, uid: int, chat: int) -> None:
        """Only "joined" is ever remembered, never "not joined", so joining takes effect at once."""
        if len(self.join_ok) > 50000:
            self.join_ok.clear()
        self.join_ok[(uid, chat)] = time.monotonic() + self.JOIN_CACHE_SECONDS

    async def note_join_request(self, uid: int, chat: int) -> None:
        """A pending join request is enough to use the bot: remember it (and keep it across restarts)."""
        self.mark_joined(uid, chat)
        self.join_requested.add((uid, chat))
        db = getattr(self.store, "db", None)
        if db is not None:
            try:
                await db["join_requests"].update_one({"_id": f"{chat}:{uid}"}, {"$set": {"uid": uid, "chat": chat, "at": time.time()}}, upsert=True)
            except Exception:
                log.warning("could not save join request", exc_info=True)

    async def has_join_request(self, uid: int, chat: int) -> bool:
        if (uid, chat) in self.join_requested:
            return True
        db = getattr(self.store, "db", None)
        if db is None:
            return False
        try:
            return await db["join_requests"].find_one({"_id": f"{chat}:{uid}"}, {"_id": 1}) is not None
        except Exception:
            return False

    def set_pending(self, uid: int, action: dict, missing: set[int]) -> None:
        if len(self.pending) > 5000:
            self.pending.clear()
        self.pending[uid] = {**action, "missing": set(missing), "until": time.monotonic() + self.PENDING_SECONDS}

    def get_pending(self, uid: int) -> dict | None:
        p = self.pending.get(uid)
        if p and p["until"] < time.monotonic():
            del self.pending[uid]
            return None
        return p

    async def subs(self, profile="general") -> list[dict]:
        """Force-join channels, [{chat, link, title}]. Moves the old single setting across on first use."""
        s = await self.settings()
        if profile == "anime":
            return list(s.get("anime_force_subs") or [])
        if profile != "general":
            raise ValueError("Unknown force-join profile")
        subs = list(s.get("force_subs") or [])
        old = s.get("force_sub")
        if old:
            if not any(c["chat"] == old["chat"] for c in subs):
                subs.append(old)
            await self.set_setting("force_subs", subs)
            await self.set_setting("force_sub", None)
        return subs

    async def track_user(self, uid: int) -> None:
        """Record that this person was active today: at most one database write per person per day."""
        day = lagos_day()
        if self.seen_day[0] != day:
            self.seen_day = (day, set())
        if uid in self.seen_day[1]:
            return
        self.seen_day[1].add(uid)
        new, first_today = await self.store.touch_user(uid, day)
        if new:
            self.stats.add("n")
        if first_today:
            self.stats.add("u")

    def count_search(self, uid: int) -> None:
        self.stats.add("s")
        self.search_pending[uid] = self.search_pending.get(uid, 0) + 1

    async def flush_stats(self) -> None:
        for day, deltas in self.stats.drain().items():
            await self.store.stats_add(day, deltas)
        pending, self.search_pending = self.search_pending, {}
        if pending:
            await self.store.add_search_counts(pending)

    async def watchlist(self, uid: int) -> list[str]:
        if uid not in self.wl_cache:
            if len(self.wl_cache) > 5000:
                self.wl_cache.clear()
            self.wl_cache[uid] = list((await self.store.get_user(uid)).get("wl", []))
        return self.wl_cache[uid]

    async def save_watchlist(self, uid: int, ids: list[str]) -> None:
        self.wl_cache[uid] = ids
        await self.store.set_watchlist(uid, ids)

    @staticmethod
    def cap_for(user: dict) -> int:
        su = user.get("su")
        return 50 if su and su >= lagos_day() else 20

    async def watchlist_cap(self, uid: int) -> int:
        return self.cap_for(await self.store.get_user(uid))

    def first_time(self, key: str) -> bool:
        """True only once per process for this key (stops alert spam)."""
        if key in self._warned:
            return False
        self._warned.add(key)
        return True

    def deep_link(self, uid: str) -> str:
        return f"https://t.me/{self.bot_username}?start=f_{uid}"
