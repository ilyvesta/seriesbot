"""Reviewed anime franchise movie routing and resumable, source-verified migration.

Never uses fuzzy title matches, episode numbers as movie IDs, or Telegram deletes.
"""
from __future__ import annotations
import hashlib
import json
import logging
import re
import time
from pathlib import Path

log = logging.getLogger(__name__)

# Existing, verified anime parents; One Piece's 2023 live-action show is excluded.
PARENTS = {
    "One Piece": "b5aac3f7c27b", "Bungo Stray Dogs": "d97e54c05838",
    "Dragon Ball": "90f7213cc56c", "Dragon Ball Z": "da4ed54b93da",
    "Naruto": "20beed61f5d6", "Naruto Shippuden": "43bded963a19",
    "My Hero Academia": "32e78852a458", "Fairy Tail": "5f5409ffe109",
    "Bleach": "ea1761e93aa5", "The Seven Deadly Sins": "0c202b7c04a6",
    "Blue Lock": "f81d70b44145",
}
# ReZero movie-year-only identities must be resolved before rehoming.
TITLES = {t.casefold(): t for t in (*PARENTS, "ReZero")}
TITLE_RE = "|".join(re.escape(t) for t in sorted(TITLES, key=len, reverse=True))
VIDEO = re.compile(r"(?i)\.(mkv|mp4|avi|webm|mov|m4v)$")
NUMBERED = re.compile(r"(?i)^(?:\[?(?:AnimeRG|Judas)\]?\s+)?("+TITLE_RE+r")\s*[-–:]?\s+Movie\s+0*(\d{1,2})(?=\s|\[|$)(.*)$")
CONFLICT = re.compile(r"(?i)(?<![a-z0-9])(?:S\d{1,2}(?:\s*E\d{1,4})?|E\d{1,4}|Ep(?:isode)?\s*[- ]*\d+|Season\s+\d+|\d{1,2}x\d{1,4}|Movie\s*\d+|part\s+\d+|trailer|teaser|preview|featurette|sample|batch|collection|OVA|OAD)(?![a-z0-9])")
BLUE_LOCK = re.compile(r"(?i)^Blue Lock\s*[-–:]\s*Episode Nagi(?:\s*\[(?:\d{3,4}p|Sub|Dub|Dual|Dual Audio|Multi Audio)\])*\s*$")
SEVEN = re.compile(r"(?i)^Movie\s+0?1\s+The Seven Deadly Sins\s+Prisoners of the Sky(?:\s+(?:\d{3,4}p|Dual|Sub|Dub|Audio|x26[45]))*\s*$")


def read_movie(name):
    """Return explicit (franchise, movie number) without ever inferring an episode."""
    raw = str(name or "").strip()
    ext = VIDEO.search(raw)
    if not ext:
        return None
    stem = re.sub(r"\s+", " ", raw[:ext.start()].replace("_", " ").replace(".", " ")).strip()
    if BLUE_LOCK.fullmatch(stem):
        return ("Blue Lock", None)
    if SEVEN.fullmatch(stem):
        return ("The Seven Deadly Sins", 1)
    m = NUMBERED.fullmatch(stem)
    if not m or not 1 <= int(m[2]) <= 30 or CONFLICT.search(m[3]):
        return None
    # Only the observed trailing uploader convention is supported.
    if "@" in m[3] and not re.search(r"(?i)\s+@Anime Gallery\s*$", m[3]):
        return None
    return TITLES[m[1].casefold()], int(m[2])


def reviewed_names():
    return json.loads(Path(__file__).with_name("anime-movie-review-20270102.json").read_text())


def movie_key(channel, message_id):
    return hashlib.sha1(f"{int(channel)}:{int(message_id)}".encode()).hexdigest()[:18]


def movie_to_file(movie):
    """Keep old s_<unique-id> links and ordinary delivery/report buttons functional."""
    from series_catalog import SeriesFile
    data = movie.get("media_record")
    if not data or not movie.get("media_uid"):
        return None
    return SeriesFile.from_doc({**data, "_id": movie["media_uid"],
        "sid": movie["sid"], "kind": "movie", "season": 0, "episodes": [],
        "absolute": False, "special": False, "special_label": "", "part": None,
        "tg_file_id": movie.get("tg_file_id") or data.get("tg_file_id")})


async def link_payload(cat, payload, *, migrate=False):
    """Normal ingestion or exact repair. Archive before deletion, never delete a post.

    Returns linked/moved/known or a specific held reason. The same source key
    is used by the existing manual movie-link feature.
    """
    from series_catalog import SeriesFile
    from series_parse import _meta, parse_series
    name = str(payload.get("file_name") or "")
    candidate = read_movie(name)
    if not candidate:
        return "not_movie"
    title, number = candidate
    sid = PARENTS.get(title)
    if not sid:
        return "parent_review"
    uid, fid = payload.get("file_unique_id"), payload.get("file_id")
    if (payload.get("media_kind") not in ("document", "video") or
            not isinstance(uid, str) or not uid or not isinstance(fid, str) or not 0 < len(fid) <= 4096):
        return "media_review"
    ch, mid = int(payload["chat_id"]), int(payload["message_id"])
    caption = str(payload.get("caption") or "")
    # Explicitly conflicting episode metadata in the caption requires review.
    for line in caption.splitlines()[:6]:
        if read_movie(line.strip()) == candidate:
            continue
        cp = parse_series(line)
        if cp.kind in ("episode", "pack") and cp.explicit:
            return "caption_review"
    key = movie_key(ch, mid)
    async with cat._catalogue_write("franchise_movie"):
        parent = await cat.shows.find_one({"_id": sid})
        if (not parent or parent.get("title") != title or parent.get("year") is not None
                or parent.get("manual_title") or await cat.resolve_alias(sid) != sid):
            return "parent_review"
        rows = await cat.files.find({"_id": uid}).limit(2).to_list(2)
        if len(rows) > 1:
            return "file_conflict"
        old = rows[0] if rows else None
        existing = await cat.movies.find_one({"_id": key})
        if existing and (existing.get("sid") != sid or existing.get("media_uid", uid) != uid):
            return "movie_conflict"
        if old:
            if not migrate:
                return "existing_episode_review"
            # Match the actual source/UID and exact numbered movie-special evidence.
            if (old.get("name") != name or old.get("sid") != sid or
                    old.get("channel") != ch or old.get("message_id") != mid or
                    old.get("adopted") or old.get("manual_title") or old.get("part") or
                    old.get("kind") != "episode" or old.get("season", 0) != 0 or
                    not old.get("special") or number is None or
                    old.get("episodes") != [number] or
                    not re.fullmatch(r"(?i)Movie\s+0*"+str(number), str(old.get("special_label") or ""))):
                return "file_conflict"
            # A vanished or changed media ID is never used to remove a record.
            if old.get("size") and int(payload.get("file_size") or 0) != old["size"]:
                return "file_conflict"
        skip = await cat.skips.find_one({"_id": f"{ch}:{mid}"})
        if skip and (skip.get("name") != name or "repair_original" in skip or skip.get("category") == "lookalike"):
            return "skip_conflict"
        res, src, codec, langs, tags = _meta(name)
        media = SeriesFile(uid, sid, title, None, "movie", 0, (), False, "",
            ch, mid, int(payload.get("file_size") or 0), name, res, src, codec, tuple(langs),
            tags=tuple(tags), ext=VIDEO.search(name)[1].lower(), caption=caption[:1000],
            indexed_at=time.time_ns(), tg_file_id=fid)
        fields = {"sid": sid, "channel": ch, "message_id": mid, "name": name[:300],
                  "size": media.size, "media_uid": uid, "tg_file_id": fid,
                  "media_record": media.as_doc(), "movie_number": number}
        if old:
            fields["original_file"] = old
        await cat.movies.update_one({"_id": key}, {"$set": fields, "$setOnInsert": {"indexed_at": time.time()}}, upsert=True)
        archived = await cat.movies.find_one({"_id": key})
        if not archived or archived.get("media_uid") != uid or archived.get("sid") != sid:
            raise RuntimeError("Movie archive could not be verified")
        if old:
            if archived.get("original_file") != old:
                raise RuntimeError("Episode archive could not be verified")
            removed = await cat.files.delete_one({"_id": uid, "sid": sid, "name": name,
                "channel": ch, "message_id": mid, "special": True, "special_label": old["special_label"],
                "kind": "episode", "season": 0, "episodes": [number],
                "adopted": {"$ne": True}, "manual_title": {"$ne": True}})
            if not removed.deleted_count:
                raise RuntimeError("Movie archive saved but source record changed")
        # A retry after a partial run still restores the count; never remove a show.
        if archived.get("original_file"):
            n = await cat.files.count_documents({"sid": sid})
            await cat.shows.update_one({"_id": sid}, {"$set": {"count": n}})
        if skip:
            await cat.skips.delete_many({"_id": f"{ch}:{mid}", "name": name,
                "category": skip.get("category"), "repair_original": {"$exists": False}})
        cat.clear_cache()
        return "moved" if old else "known" if existing else "linked"


async def repair(ctx, client, progress, dry=False):
    """Bounded exact-name manifest; deduplicate source posts, then verify live media."""
    from handlers import _payload_of
    cat = ctx.series_catalog
    names = reviewed_names()
    query = {"name": {"$in": names}}
    candidates = {}
    for collection in (cat.files, cat.skips):
        async for d in collection.find(query, {"name":1, "channel":1, "message_id":1}):
            candidates.setdefault((d["channel"], d["message_id"]), set()).add(d["name"])
    # Include already migrated records so an interrupted recount can be retried.
    async for d in cat.movies.find(query, {"name":1, "channel":1, "message_id":1}):
        candidates.setdefault((d["channel"], d["message_id"]), set()).add(d["name"])
    results = {}
    def bump(k):
        results[k] = results.get(k, 0) + 1
    for (ch, mid), observed in sorted(candidates.items()):
        if ctx.maintenance_stop.is_set():
            break
        if len(observed) != 1:
            bump("source_conflict"); continue
        name = next(iter(observed))
        target = read_movie(name)
        if not target or target[0] not in PARENTS:
            bump("parent_review"); continue
        if ch not in ctx.cfg.file_channels:
            bump("channel_review"); continue
        if dry:
            bump("eligible"); continue
        try:
            m = await client.get_messages(ch, mid)
            if isinstance(m, list):
                m = next((x for x in m if getattr(x, "id", None) == mid), None)
            if (not m or getattr(m, "empty", False) or getattr(m, "id", None) != mid or
                    getattr(getattr(m, "chat", None), "id", None) != ch):
                bump("source_unavailable"); continue
            p = _payload_of(m)
            if not p or p.get("file_name") != name:
                bump("source_conflict"); continue
            bump(await link_payload(cat, p, migrate=True))
        except Exception:
            log.exception("Franchise movie recovery held a source")
            bump("source_error")
    status = "Preview" if dry else "Stopped" if ctx.maintenance_stop.is_set() else "Complete"
    text = f"Anime movie repair · {status}\nSource posts found: {len(candidates):,}\n"
    labels = {"eligible": "Eligible for live verification", "moved": "Moved from specials", "linked": "Newly linked", "known": "Already linked"}
    for k, n in sorted(results.items()):
        text += f"{labels.get(k, k.replace('_', ' ').capitalize())}: {n:,}\n"
    text += "No Telegram posts deleted." if not dry else "No catalogue writes. Run /reparse skipped movies to apply."
    await progress.edit_text(text)
    return results
