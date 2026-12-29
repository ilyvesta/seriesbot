"""Cue: original daily series recognition challenge, independent of delivery."""
from __future__ import annotations

import hashlib
import random
import re
from datetime import date, timedelta
from io import BytesIO

from normalize import normalize

ROUNDS = 3
POINTS = (100, 70, 40)
PATH = re.compile(r"/[A-Za-z0-9_-]+\.(?:jpg|png|webp)", re.I)


def seed(*values):
    return int.from_bytes(hashlib.sha256(repr(values).encode()).digest()[:8], "big")


def pool(metadata, backdrops):
    """Only matched artwork and recognizable shows; no guesses at identity."""
    result = {}
    for sid, row in metadata.items():
        art = backdrops.get(sid, {})
        path = art.get("backdrop", "")
        if art.get("tmdb") != row.get("tmdb") or not PATH.fullmatch(path):
            continue
        votes = row.get("votes", 0) or 0
        trend = row.get("trend_rank") or 99999
        if votes < 500 and not (trend <= 100 and votes >= 100):
            continue
        title = str(row.get("title", "")).strip()
        if not title or len(title) > 90:
            continue
        result[row["tmdb"]] = {
            "id": row["tmdb"], "title": title, "year": row["premiere_year"],
            "genres": list(row.get("genres") or []), "language": row.get("language"),
            "votes": votes, "trend": trend, "path": path,
        }
    return sorted(result.values(), key=lambda r: r["id"])


def choose(day, shows, recent=(), number=1):
    rng = random.Random(seed(day, number, "cue"))
    prior = set(recent)
    available = [r for r in shows if r["id"] not in prior] or list(shows)
    if len(shows) < 4:
        raise ValueError("Not enough eligible shows")
    # Alternate current and established shows. Votes are recognition evidence,
    # not a claim about actual streaming viewership.
    recent_popular = [r for r in available if r["trend"] <= 100]
    established = [r for r in available if r["votes"] >= 1000]
    answer = rng.choice((recent_popular if number == 1 else established) or available)
    animated = "Animation" in answer["genres"]
    def affinity(r):
        same_genres = len(set(answer["genres"]) & set(r["genres"]))
        return same_genres * 5 + 5 * (("Animation" in r["genres"]) == animated) + 2 * (r["language"] == answer["language"]) - min(3, abs(r["year"] - answer["year"]) / 10)
    others = [r for r in shows if r["id"] != answer["id"] and normalize(r["title"]) != normalize(answer["title"])]
    others.sort(key=lambda r: (-affinity(r), r["id"]))
    near = others[:18]
    rng.shuffle(near)
    options = [answer]
    seen = {normalize(answer["title"])}
    for row in near + others:
        name = normalize(row["title"])
        if name not in seen:
            seen.add(name)
            options.append(row)
        if len(options) == 4:
            break
    if len(options) != 4:
        raise ValueError("Not enough distinct choices")
    return {"answer": answer["id"], "path": answer["path"],
            "options": [{k: r[k] for k in ("id", "title", "year")} for r in options]}


def ordered(question, day, number, uid):
    options = list(question["options"])
    random.Random(seed(day, number, uid, "options")).shuffle(options)
    return options


def outcome(question, day, number, uid, index, stage):
    if type(stage) is not int or not 0 <= stage < len(POINTS):
        raise ValueError("Invalid clue")
    if index is None:
        return None, 0
    if type(index) is not int or not 0 <= index < 4:
        raise ValueError("Invalid choice")
    picked = ordered(question, day, number, uid)[index]["id"]
    return picked, POINTS[stage] if picked == question["answer"] else 0


def render(raw, stage):
    """Re-encode artwork (no identity metadata); reveal progressively wider crops."""
    from PIL import Image, ImageOps
    if not 0 <= stage < len(POINTS):
        raise ValueError("Invalid clue")
    with Image.open(BytesIO(raw)) as src:
        if src.width * src.height > 8_000_000 or min(src.size) < 200:
            raise ValueError("Unsupported artwork")
        image = ImageOps.exif_transpose(src).convert("RGB")
        w, h = image.size
        ratio = (0.46, 0.72, 1.0)[stage]
        cw, ch = max(1, round(w * ratio)), max(1, round(h * ratio))
        image = image.crop(((w-cw)//2, (h-ch)//2, (w+cw)//2, (h+ch)//2))
        image.thumbnail((780, 600), Image.Resampling.LANCZOS)
        image.info.clear()  # Pillow may otherwise preserve JPEG comments.
        out = BytesIO()
        image.save(out, format="JPEG", quality=87, optimize=True)
        return out.getvalue()


def streaks(attempts, day):
    today = date.fromisoformat(day)
    days = {a["day"] for a in attempts}
    cursor = today if day in days else today - timedelta(days=1)
    played = 0
    while cursor.isoformat() in days:
        played += 1
        cursor -= timedelta(days=1)
    wins = 0
    previous = today
    for a in sorted(attempts, key=lambda a: (a["day"], a["round"]), reverse=True):
        d = date.fromisoformat(a["day"])
        if (previous - d).days > 1 or not a["points"]:
            break
        wins += 1
        previous = d
    return played, wins


def week_start(day):
    d = date.fromisoformat(day)
    return (d - timedelta(days=d.weekday())).isoformat()
