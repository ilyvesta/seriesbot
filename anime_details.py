"""Evidence-only episode labels and opt-in publication timing.

Kept separate from Telegram/MongoDB for deterministic tests. File metadata is
catalogue evidence, not a verified audio-stream inspection.
"""
import re
from html import escape, unescape
from string import Formatter

AUTO_DELAY = 30 * 60
EDIT_DELAY = 60
DEFAULT_TEMPLATE = "{title}\n━━━━━━━━━━━━\n◈ {episode_line}"
LEGACY_TEMPLATE = "{title}\n\n{episode_line}\n\nThe latest episode is now available."
FIELDS = {"title", "season", "episode", "episode_line", "cour", "arc", "description", "quality", "audio"}
RES = {240, 360, 480, 540, 576, 720, 1080, 1440, 2160}
TAGS = {"esub": "Sub", "subbed": "Sub", "multi sub": "Multi-sub",
        "dubbed": "Dub", "dual audio": "Dual audio", "multi audio": "Multi-audio",
        "vostfr": "French sub"}
LANG = r"english|japanese|hindi|korean|chinese|french|spanish|tamil|telugu|portuguese|german|italian|russian|arabic"
LANG_LABEL = {x:x.title() for x in LANG.split("|")}


def details(files):
    qualities, audio = set(), set()
    for f in files:
        res = str(getattr(f, "resolution", "") or "").lower()
        if res == "4k":
            res = "2160p"
        m = re.fullmatch(r"(\d{3,4})p", res)
        if m and int(m[1]) in RES:
            qualities.add(int(m[1]))
        tags = {str(t).lower().strip() for t in getattr(f, "tags", ())}
        labels = {TAGS[t] for t in tags if t in TAGS}
        for t in tags:
            m = re.fullmatch(r"sub:(" + LANG + r")", t)
            if m: labels.add(LANG_LABEL[m[1]] + " sub")
        # Prefer explicit language/edition pairings; a naked language code
        # can refer to either an audio track or subtitles.
        source = re.sub(r"[._-]+", " ", str(getattr(f, "name", "") or ""))
        for m in re.finditer(r"\b(" + LANG + r")\s+(audio|dub(?:bed)?|subs?|subbed|subtitles?)\b", source, re.I):
            kind = m[2].lower()
            label = "dub" if kind.startswith("dub") else "audio" if kind == "audio" else "sub"
            labels.add(LANG_LABEL[m[1].lower()] + " " + label)
        if re.search(r"\besubs?\b", source,re.I): labels.add("English sub")
        audio.update(labels)
    if any(x.endswith(" sub") for x in audio): audio.discard("Sub")
    if any(x.endswith(" dub") for x in audio): audio.discard("Dub")
    return " · ".join(f"{x}p" for x in sorted(qualities)), " · ".join(sorted(audio))


def plain_caption(html):
    return unescape(re.sub(r"</?b>", "", html))


def render_caption(title, season, episode, cfg, candidate, files=()):
    quality, audio = details(files)
    last=candidate.get("range_end")
    if last:
        quality=audio=""  # variant lists must not imply uniform availability across a range
        ep_line=(f"Season {season} · " if season else "")+f"Episodes {episode:02d}–{last:02d}"
    else:
        ep_line = (f"Season {season} · " if season > 1 else "") + f"Episode {episode:02d}"
    values = {"title": str(title), "season": str(season) if season else "",
              "episode": (f"{episode:02d}–{last:02d}" if last else f"{episode:02d}"), "episode_line": ep_line,
              "cour": cfg.get("cour") or "", "arc": cfg.get("arc") or "",
              "description": cfg.get("description") or "", "quality": quality, "audio": audio}
    if candidate.get("caption_override") is not None:
        result = escape(candidate["caption_override"]).strip()
    elif cfg.get("template"):
        chunks = []
        for literal, field, spec, conv in Formatter().parse(cfg["template"]):
            chunks.append(escape(literal))
            if field is not None:
                if field not in FIELDS or spec or conv:
                    raise ValueError("Invalid caption placeholder.")
                value = escape(values[field])
                chunks.append("<b>" + value + "</b>" if field == "title" else value)
        result = "".join(chunks).strip()
    else:
        rows = [f"<b>{escape(values['title'])}</b>", "━━━━━━━━━━━━", f"◈ {escape(ep_line)}"]
        for label, key in (("♪ Audio", "audio"), ("▣ Quality", "quality"), ("◇ Arc", "arc"), ("◇ Cour", "cour")):
            if values[key]: rows.append(f"{label} · {escape(values[key])}")
        if values["description"]: rows.append(escape(values["description"]))
        result = "\n".join(rows)
    if not result or len(plain_caption(result).encode("utf-16-le")) // 2 > 1024:
        raise ValueError("Caption must contain 1–1024 Telegram characters.")
    return result


def auto_allowed(doc, cfg, now):
    return bool(cfg.get("enabled") and cfg.get("auto_publish") and cfg.get("channel") == doc.get("channel")
                and doc.get("status") == "pending" and not doc.get("manual") and not doc.get("attempted")
                and doc.get("created", 0) >= cfg.get("auto_since", float("inf"))
                and doc.get("auto_due", float("inf")) <= now)


def update_allowed(doc, cfg, now):
    return bool(cfg.get("enabled") and cfg.get("auto_update") and cfg.get("channel") == doc.get("channel")
                and doc.get("status") == "sent" and not doc.get("range_end") and doc.get("message_id")
                and doc.get("published_kind") in ("text", "photo") and doc.get("published_plain")
                and doc.get("caption_override") is None and doc.get("refresh_due", float("inf")) <= now)


def forward_channel(message):
    chat = getattr(message, "forward_from_chat", None) or getattr(getattr(message, "forward_origin", None), "chat", None)
    kind = getattr(chat, "type", None)
    return getattr(chat, "id", None) if getattr(kind, "value", kind) == "channel" else None
