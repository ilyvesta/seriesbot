"""Series filename parser.

One pass, in a fixed order:
  1. strip the extension, promo text, hash codes and [Group] tags
  2. find the season/episode marker (S01E05, S1 - 24, 1x05, Ep 5, " - 112" ...)
  3. everything before the marker is the title; everything after is metadata

Anything this cannot read confidently returns kind="none" so the file is
skipped (and can be re-checked later) instead of becoming a wrong show.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace

from normalize import normalize as _fold
from parser_rules import (custom_suffix_words, find_numbering_rule, get_active_parser_rules,
                          is_protected_title, match_pattern_rules, normalize_parser_rules)
from registries import (LEGACY_SSEE_TITLES, NUMBER_FIRST_GROUPS, TITLE_CORRECTIONS, US_DATE_CUES,
                        deobfuscate_programme, number_first_pattern, strip_leading_handle, strip_uploader_prefix,
                        DECORATED_PROGRAMME, PROGRAMME_WEEKDAYS, SRV_ABBREVIATION,
                        WWE_NEEDS_WORD, WWE_PPV, WWE_PROGRAMME, WWE_SHOW)

VIDEO_EXTS = {"mkv", "mp4", "avi", "mov", "wmv", "flv", "webm", "m4v", "mpg", "mpeg", "3gp", "ts", "vob", "divx"}
SUB_EXTS = {"srt", "ass", "ssa", "vtt", "sub"}
_KNOWN_EXTS = VIDEO_EXTS | SUB_EXTS | {"idx", "zip", "rar", "7z", "nfo", "txt"}

_RES_SET = {2160, 1440, 1080, 720, 576, 540, 480, 360, 240}
_SOURCES = {"webdl": "WEB-DL", "web": "WEB", "webrip": "WEBRip", "bluray": "BluRay", "bd": "BluRay",
            "bdrip": "BDRip", "brrip": "BRRip", "hdrip": "HDRip", "hdtv": "HDTV", "dvdrip": "DVDRip",
            "remux": "Remux"}
_CODECS = {"x264": "x264", "h264": "x264", "avc": "x264", "x265": "x265", "h265": "x265",
           "hevc": "x265", "xvid": "XviD", "divx": "XviD"}
_LANGS = {"english": "English", "eng": "English", "hindi": "Hindi", "hin": "Hindi", "french": "French",
          "spanish": "Spanish", "korean": "Korean", "japanese": "Japanese", "jpn": "Japanese",
          "chinese": "Chinese", "tamil": "Tamil", "telugu": "Telugu", "german": "German",
          "italian": "Italian", "russian": "Russian", "arabic": "Arabic", "portuguese": "Portuguese"}
_TAGS = {"dual": "Dual Audio", "multi": "Multi Audio", "multiple": "Multi Sub", "esub": "ESub",
         "esubs": "ESub", "subbed": "ESub", "hdr": "HDR", "hdr10": "HDR", "10bit": "10-bit",
         "dubbed": "Dubbed", "dub": "Dubbed", "uncensored": "Uncensored"}
# Words that belong to release metadata, never to a title.
_TECH = (set(_SOURCES) | set(_CODECS) | set(_LANGS) | set(_TAGS) |
         {"aac", "ac3", "dts", "ddp5", "dd5", "ddp", "atmos", "flac", "opus", "uhd", "hd", "fhd", "sd",
          "4k", "proper", "repack", "extended", "unrated", "remastered", "audio", "subs", "sub",
          "subtitle", "subtitles", "dl", "rip", "mkv", "mp4", "avi", "webm", "batch", "dubs", "bit",
          "8bit", "nf", "amzn", "dsnp", "hmax", "atvp", "hulu", "cr", "sdr", "av1", "vostfr", "multisub",
          "wetv", "iqiyi", "viki", "hbomax", "5_1", "7_1", "2_0", "2_1"})   # streaming platforms & audio channels that appear in release names
_KNOWN_GROUPS = {"galaxyrg", "psa", "rarbg", "yify", "yts", "megusta", "pahe", "phun", "mkvking",
                 "subsplease", "erai-raws", "eraraws", "animerg", "horriblesubs",
                 "anime time", "animetime", "tigole", "qxr", "ntb", "ntg", "ion10", "cakes",
                 "dkb", "sallysubs", "bonkai77", "df68", "planetdizi", "pseudo"}

_PLATFORMS = {"wetv", "iqiyi", "iq", "viu", "netflix", "amazon", "amzn", "nf", "disney", "dsnp", "hulu", "hbo", "hmax",
              "atvp", "appletv", "youku", "viki", "kocowa", "tving", "wavve", "mxplayer", "zee5", "hotstar", "sonyliv",
              "jiocinema", "crunchyroll", "funimation", "hidive", "bilibili", "abema", "tubi", "peacock", "paramount",
              "max", "mubi", "sbs", "kbs", "mbc", "jtbc", "tvn", "ocn", "nhk"}
_PACK_CUE = re.compile(r"(?i)\b(?:complete\s+series|complete\s+season|complete|full\s+season|season\s+pack|full\s+series|batch|collection|all\s+episodes)\b")
_SEASON_RANGE = re.compile(r"(?i)(?:\bseasons?\s*\d{1,2}\s*[-–~]\s*\d{1,2}\b|(?<![A-Za-z0-9])S\s*0*\d{1,2}\s*[-–~]\s*S\s*0*\d{1,2}(?![A-Za-z0-9]))")
_PROMO_WORDS = re.compile(r"(?i)\b(?:join(?:\s+our)?(?:\s+channel)?|downloaded\s+from|uploaded\s+by|powered\s+by|subscribe(?:\s+to)?|channel\s*:)\s*(?:@\w+|t\.me/\S+|telegram\.me/\S+|(?:www\.)?[\w-]{3,}\.(?:com|net|org|xyz|io|cc|ng|tv|me)(?![A-Za-z0-9]))")
_PROMO_HANDLE = re.compile(r"@\w+")      # Telegram usernames: letters, digits, underscore - never dots
_PROMO_TOKEN = re.compile(r"(?i)(?:\bt\.me/\S+|\btelegram\.me/\S+|\bhttps?://\S+|\bwww\.[\w.-]+|(?<![A-Za-z0-9])[\w-]{3,}\.(?:com|net|org|xyz|io|cc|ng)(?![A-Za-z0-9]))")


def _strip_promo_tokens(text: str) -> str:
    """Remove @handles, links and site names.

    Order matters: handles go first (underscores belong to a handle), THEN underscores become spaces,
    THEN site names are matched. Matching a site name while underscores were still word characters let
    "Poldark_S01E08_720p_BLAXUP.COM" be swallowed whole as one 'domain'.
    """
    text = _PROMO_HANDLE.sub(" ", text)
    text = re.sub(r"(?<![A-Za-z0-9])([257])_([01])(?![A-Za-z0-9])", r"\1.\2", text)
    text = text.replace("_", " ")
    return _PROMO_TOKEN.sub(" ", text)


_HASH = re.compile(r"^[0-9A-Fa-f]{8}$")
_YEAR = re.compile(r"^(?:19|20)\d{2}$")
_RES_RE = re.compile(r"(?i)(?<![A-Za-z0-9])(2160|1440|1080|720|576|540|480|360|240)p(?![A-Za-z0-9])")
_BRACKET = re.compile(r"\[([^\]]*)\]|\(([^)]*)\)|\{([^}]*)\}")

# Season/episode markers, tried in this order.
_S_EP = re.compile(r"(?i)(?<![A-Za-z0-9])[ST]\s*0*(\d{1,2})\s*[ ._-]*E(?:P(?:ISODE)?)?\s*0*(\d{1,4})(?:v\d)?((?:\s*(?:-|–|&|\+|E|and)\s*E?\s*0*\d{1,4}(?:v\d)?)*)(?![A-Za-z0-9])")
_S_EP_TAIL = re.compile(r"(?i)(-|–|&|\+|E|and)\s*E?\s*0*(\d{1,4})")
_S_DASH_EP = re.compile(r"(?i)(?<![A-Za-z0-9])S\s*0*(\d{1,2})\s*[-–:]\s*(?:E(?:P(?:ISODE)?)?\s*)?0*(\d{1,4})(?:v\d)?(?:\s*[-–]\s*0*(\d{1,4}))?(?![A-Za-z0-9])")
_X_EP = re.compile(r"(?i)(?<![A-Za-z0-9])(\d{1,2})\s*[x×]\s*0*(\d{1,4})(?![A-Za-z0-9])")
_YEAR_X_EP = re.compile(r"(?i)(?<![A-Za-z0-9])((?:19|20)\d{2})\s*[x×]\s*0*(\d{1,3})(?![A-Za-z0-9])")   # "El Chavo 1973x16"
_S_S_TYPO = re.compile(r"(?i)(?<![A-Za-z0-9])S0*(\d{1,2})S0*(\d{1,3})(?![A-Za-z0-9])")                  # encoder typo "S01S01" for S01E01
_S_X_EP = re.compile(r"(?i)(?<![A-Za-z0-9])S0*(\d{1,2})X0*(\d{1,3})(?![A-Za-z0-9])")                    # "S03X02" (never "S01 x264")
_NUM_BEFORE_EP = re.compile(r"(?i)(?<![A-Za-z0-9])0*(\d{1,3})\s*(?:серия|серии|серія|episodes?|cap[ií]tulo)(?![A-Za-z0-9\u0400-\u04FF])")
_SCENE_SSEE = re.compile(r"(?i)^(?P<title>.+?)\s+0*(?P<s>\d{1,2})(?P<e>\d{2})\s+(?:hdtv|pdtv|dsr|ystv)(?![A-Za-z0-9])")  # house.of.lies.409.hdtv-lol
_SS_EP = re.compile(r"(?i)(?<![A-Za-z0-9])SS0*(\d{1,2})E0*(\d{1,3})(?![A-Za-z0-9])")                       # steven.universe.ss03e01
_S_DOT_EP = re.compile(r"(?i)(?<![A-Za-z0-9])S0*(\d{1,2})\.0*(\d{1,3})(?![A-Za-z0-9]|\.\d)\.?")                         # "S4.01. Attack On Titan", "S4.16 Attack On Titan"
_S_DASH_SPACE_EP = re.compile(r"(?i)(?<![A-Za-z0-9])S0*(\d{1,2})-\s+0*(\d{1,3})(?![A-Za-z0-9])")          # "S2- 5 Too Hot To Handle"
_FILE_PART = re.compile(r"(?i)[._ -]*(?:mp4|mkv|avi)?[._ -]*part[._ -]*(\d{1,6})(?:\.(?:mp4|mkv|avi))?$")   # ".mp4_PART_00001", " PART-2", ".part001"
_CAP_PART = re.compile(r"(?i)(cap[ií]tulo|capitulo)\s*0*(\d{1,3})\s*p(\d)(?![A-Za-z0-9])")                  # "capítulo 08p2" = chapter 8 part 2
_SEASON_NAMES = "seasons?|staffel|saison|temporada|stagione|seizoen|sezon|säsong|сезон|sæson|kausi"
_EP_NAMES = "episodes?|eps?|folge|épisode|episodio|episódio|capitulo|capítulo|cap|puntata|aflevering|bölüm|bolum|odcinek|avsnitt|серия|jakso"
_SEASON_WORD = re.compile(r"(?i)(?<![A-Za-z0-9])(?:%s)\.?\s*0*(\d{1,2})(?![A-Za-z0-9])" % _SEASON_NAMES)
_S_ONLY = re.compile(r"(?i)(?<![A-Za-z0-9])S\s*0*(\d{1,2})(?![A-Za-z0-9])")
_EP_WORD = re.compile(r"(?i)(?<![A-Za-z0-9])(?:%s|e)[-.]?\s*0*(\d{1,4})(?:v\d)?(?:(?:\s*[-–]\s*E?|E)\s*0*(\d{1,4}))?(?![A-Za-z0-9])" % _EP_NAMES)
_DATE_YMD = re.compile(r"(?<!\d)((?:19|20)\d{2})[ ._/-](0?[1-9]|1[0-2])[ ._/-](0?[1-9]|[12]\d|3[01])(?!\d)")
_DATE_DMY = re.compile(r"(?<!\d)(0?[1-9]|[12]\d|3[01])[ ._/-](0?[1-9]|1[0-2])[ ._/-]((?:19|20)\d{2})(?!\d)")
_HASH_EP = re.compile(r"(?<![A-Za-z0-9])#\s*0*(\d{1,4})(?![A-Za-z0-9])")
_SPECIAL = re.compile(r"(?i)(?<![A-Za-z0-9])(OVA|OAD|ONA|SPECIALS?|SP|EXTRAS?)\s*[-._ ]*0*(\d{1,3})(?:\s*[&+]\s*0*(\d{1,3}))?(?![A-Za-z0-9])")
_PART = re.compile(r"(?i)(?<![A-Za-z0-9])(Part|Cour)\s*0*(\d{1,2})(?![A-Za-z0-9])")
# "OVA 02" is handled by _SPECIAL; "00 [OVA]" / "00 OVA" (number first) here.
_SPECIAL_AFTER = re.compile(r"(?i)(?<![A-Za-z0-9])0*(\d{1,3})\s*[-._ ]*(OVA|OAD|ONA|SPECIALS?|SP)(?![A-Za-z0-9])")
_SPECIAL_BARE = re.compile(r"(?i)^(OVA|OAD|ONA|SPECIAL|SPECIALS|SP)$")
# Turkish: "32 Bölüm" (number BEFORE the word), optionally "5 Parça" / "Parça 5" (file part).
_TR_PART = r"(?:\s*[-–]?\s*(?:0*(\d{1,2})\.?\s*par[cç]a|par[cç]a\s*0*(\d{1,2}))(?![A-Za-z0-9]))?"
_TR_EP = re.compile(r"(?i)(?<![A-Za-z0-9])0*(\d{1,4})\.?\s*b[öo]l[üu]m(?![A-Za-z0-9])" + _TR_PART)
_MONTHS = {"january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7, "august": 8,
           "september": 9, "october": 10, "november": 11, "december": 12, "jan": 1, "feb": 2, "mar": 3,
           "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12}
_MONTH_RE = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DATE_TEXT_DMY = re.compile(r"(?i)(?<![A-Za-z0-9])(0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?[ ._,-]+(" + _MONTH_RE + r")[ ._,-]+((?:19|20)\d{2})(?!\d)")
_DATE_TEXT_MDY = re.compile(r"(?i)(?<![A-Za-z0-9])(" + _MONTH_RE + r")[ ._,-]+(0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?[ ._,-]+((?:19|20)\d{2})(?!\d)")
_DATE_MDY = re.compile(r"(?<!\d)(0?[1-9]|1[0-2])[ ._/-](0?[1-9]|[12]\d|3[01])[ ._/-]((?:19|20)\d{2})(?!\d)")
_LEGACY_CANDIDATE = re.compile(r"(?i)^(?P<title>[^\d]+?)[. ]+0*(?P<n>\d{3,4})(?=[. ]|$)")


@dataclass
class SeriesParsed:
    raw: str
    kind: str
    show: str = ""
    year: int | None = None
    season: int = 0
    episodes: tuple[int, ...] = ()
    absolute: bool = False
    ep_title: str = ""
    special: bool = False
    special_label: str = ""
    resolution: str | None = None
    source: str | None = None
    codec: str | None = None
    languages: tuple[str, ...] = ()
    group: str | None = None
    tags: tuple[str, ...] = ()
    ext: str | None = None
    part: int | None = None          # file part of one episode (Turkish "5 Parça"); NOT an episode
    hint: str = ""                   # non-empty on kind="none" results that need a human (e.g. manual_adoption_candidate)
    uploader: str | None = None      # known uploader identity removed from the filename
    explicit: bool = False           # an unambiguous S01E01 / 1x01 marker was found (so a short acronym title is trustworthy)
    from_caption: bool = False       # the result came from the post caption, not the filename
    rule_hits: tuple[str, ...] = ()  # parser rules that affected this parse (for dry-run previews and rule testing)

    @property
    def first(self): return self.episodes[0] if self.episodes else None
    @property
    def last(self): return self.episodes[-1] if self.episodes else None



GENERIC_MEDIA_NAMES = {"video", "vid", "document", "file", "audio", "photo", "img", "dsc", "pxl",
                       "screenshot", "recording", "untitled", "download", "new", "movie", "film"}

# Files that can never be an episode, even with S01E01 in the name (subtitles, audio, images, text).
NON_INDEXABLE_EXTS = frozenset("srt ass ssa sub vtt idx txt nfo flac mp3 aac m4a wav ogg opus jpg jpeg png gif pdf epub exe apk".split())


def is_generic_media_name(value: str) -> bool:
    """Recognise generic device/app filenames, allowing trailing release metadata."""
    text = str(value or "").strip()
    text = re.sub(r"(?i)\.[a-z0-9]{2,5}$", "", text)
    # Bracketed quality/codec labels are metadata, not part of the base name.
    text = re.sub(r"[\[({][^\])}]*[\])}]", " ", text)
    tokens = [t for t in re.split(r"[\s._-]+", text) if t]
    while tokens:
        token = tokens[-1].strip("[](){}.,")
        low = token.casefold()
        if (_RES_RE.fullmatch(token) or low in _TECH or _tok(low) in _TECH
                or low in _KNOWN_GROUPS or _tok(low) in _KNOWN_GROUPS
                or _tok(low) in _SOURCES or _tok(low) in _CODECS
                or re.fullmatch(r"(?:ddp?|aac|ac3|dts)\d?(?:\.\d)?", low)
                or re.fullmatch(r"\d+(?:\.\d+)?(?:kb|mb|gb|tb)", low)):
            tokens.pop()
            continue
        break
    base = " ".join(tokens).strip()
    return bool(re.fullmatch(r"(?i)(" + "|".join(re.escape(x) for x in sorted(GENERIC_MEDIA_NAMES)) + r")\s+\d+", base))

_KEEP_CAPS_MAX_LETTERS = 5
_SMALL = {"a", "an", "the", "and", "or", "of", "in", "on", "at", "to", "for", "vs", "with", "no"}


def _smart_case(title: str) -> str:
    """Fix ALL-CAPS and all-lowercase names; leave mixed case alone."""
    if title != title.lower() and title != title.upper():
        return title
    # Short all-caps titles are acronyms as released (NCIS, FBI, CSI, SWAT): keep them as typed.
    # Only an ALL-CAPS title qualifies (an all-lowercase "ncis" is still title-cased), and the
    # limit counts letters across the whole title, so longer shouty names (BLEACH, ALL OF US) are fixed.
    if title == title.upper() and len(re.findall(r"[^\W\d_]", title)) <= _KEEP_CAPS_MAX_LETTERS:
        return title
    out = []
    for i, w in enumerate(title.split()):
        lw = w.lower()
        out.append(lw if (i > 0 and lw in _SMALL) else "-".join(p[:1].upper() + p[1:].lower() for p in w.split("-")))
    return " ".join(out)


def strip_series_promos(value: str) -> str:
    """Remove channel ads (@handles, links, 'Join ...') from a filename or caption line."""
    text = (value or "").strip()
    text = _PROMO_WORDS.sub(" ", text)
    text = _strip_promo_tokens(text)
    text = re.sub(r"\(\s*\)|\[\s*\]|\{\s*\}", " ", text)
    return re.sub(r"\s+", " ", text).strip(" -–—|:,.")


def _tok(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _is_tech_token(t: str) -> bool:
    low = t.lower().strip("-–—.,")
    if not low: return True
    if _RES_RE.fullmatch(low) or low in _TECH or _tok(low) in _TECH or _tok(low) in _SOURCES or _tok(low) in _CODECS:
        return True
    if re.fullmatch(r"\d+(?:\.\d+)?(?:kb|mb|gb|tb)", low): return True
    if re.fullmatch(r"(?:ddp?|aac|ac3|dts)\d?(?:\.\d)?", low): return True
    if re.fullmatch(r"\d(?:\.\d)", low): return True        # 5.1 / 2.0 audio
    return False


def _nums(a, b=None):
    a = int(a)
    if b is None: return [a]
    b = int(b)
    return list(range(a, b + 1)) if a < b <= a + 12 else [a, b] if a != b else [a]


def _s_ep_numbers(first, tail) -> list[int]:
    """Episodes of an S01E01 marker: "-E03" is a range; "E01E02E03" / "&" / "+" are explicit lists."""
    seps = _S_EP_TAIL.findall(tail or "")
    if not seps:
        return [int(first)]
    if len(seps) == 1 and seps[0][0] in "-–":
        return _nums(first, seps[0][1])
    return sorted({int(first), *(int(n) for _, n in seps)})


def canonical_title(title: str) -> str:
    """Display-form correction from the registry; identity is unchanged (ids are normalised)."""
    return TITLE_CORRECTIONS.get(_fold(title), title)


def _find_date(text: str):
    """Broadcast date in the text -> (span, year, month, day) or None. Handles 2026.09.16, 31.01.2025,
    US 02.23.2022 (only for US programmes) and textual dates such as '2nd September 2024'."""
    import datetime as _dt
    cands = []
    m = _DATE_YMD.search(text)
    if m: cands.append((m, int(m.group(1)), int(m.group(2)), int(m.group(3))))
    m = _DATE_TEXT_DMY.search(text)
    if m: cands.append((m, int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1))))
    m = _DATE_TEXT_MDY.search(text)
    if m: cands.append((m, int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2))))
    us = bool(set(re.findall(r"[a-z]+", text.lower())) & US_DATE_CUES)
    weekday = next((wd for key, wd in PROGRAMME_WEEKDAYS if key in text.lower()), None)
    numeric = []
    d = _DATE_DMY.search(text)
    if d: numeric.append((d, int(d.group(3)), int(d.group(2)), int(d.group(1))))
    u = _DATE_MDY.search(text)
    if u: numeric.append((u, int(u.group(3)), int(u.group(1)), int(u.group(2))))
    if weekday is not None and len(numeric) == 2:
        # Both readings are valid dates (08.07.2024): the programme's air day decides (Raw is a Monday -> 8 July).
        ok = []
        for cand in numeric:
            try:
                if _dt.date(cand[1], cand[2], cand[3]).weekday() == weekday: ok.append(cand)
            except ValueError:
                pass
        if len(ok) == 1:
            numeric = ok
        elif us:
            numeric.reverse()
    elif us:
        numeric.reverse()                      # month-first wins for US programmes
    for m, y, mo, dd in cands + numeric:
        try:
            _dt.date(y, mo, dd)
        except ValueError:
            continue
        return m.span(), y, mo, dd
    return None


def _meta(text: str):
    res = None; source = None; codec = None; langs = []; tags = []
    rm = _RES_RE.search(text)
    if rm: res = rm.group(1) + "p"
    elif re.search(r"(?i)\b4k\b", text): res = "2160p"
    flat = re.sub(r"(?i)web[\s._-]?dl", "webdl", text)
    flat = re.sub(r"(?i)blu[\s._-]?ray", "bluray", flat)
    for w in re.split(r"[^A-Za-z0-9]+", flat):
        lw = w.lower()
        if not lw: continue
        if lw in _SOURCES and not source: source = _SOURCES[lw]
        elif lw in _CODECS and not codec: codec = _CODECS[lw]
        elif lw in _LANGS and _LANGS[lw] not in langs: langs.append(_LANGS[lw])
        elif lw in _TAGS and _TAGS[lw] not in tags: tags.append(_TAGS[lw])
    if re.search(r"(?i)multi(?:ple)?[\s._-]*sub", text):
        tags = [t for t in tags if t != "Multi Audio"]
        if "Multi Sub" not in tags: tags.append("Multi Sub")
    return res, source, codec, tuple(langs), tuple(tags[:3])


def _classify_bracket(inner: str, at_start: bool):
    """Return (kind, payload). kinds: drop, tag, tech, year, group, keep."""
    s = inner.strip()
    if not s: return "drop", None
    if _PROMO_HANDLE.search(s) or _PROMO_TOKEN.search(s) or _PROMO_WORDS.search(s): return "drop", None
    if _HASH.fullmatch(s) and re.search(r"\d", s) and re.search(r"[A-Fa-f]", s): return "drop", None
    if _YEAR.fullmatch(s): return "year", int(s)
    if _SPECIAL_BARE.fullmatch(s): return "tag", s.upper()
    m_s = re.fullmatch(r"(?i)S[-._\s]*0*(\d{1,2})", s)
    if m_s: return "tag", f"S{int(m_s.group(1)):02d}"
    m_e = re.fullmatch(r"(?i)E(?:P(?:ISODE)?)?[-._\s]*0*(\d{1,4})", s)
    if m_e: return "tag", f"E{int(m_e.group(1)):02d}"
    if re.fullmatch(r"(?i)(?:S[-._\s]*\d{1,2}.*|E(?:P(?:ISODE)?)?[-._\s]*\d{1,4}.*|\d{1,2}x\d{2,4}|\d{1,4}|(?:OVA|OAD|ONA|SP|SPECIAL)\s*\d{1,3}|(?:" + _SEASON_NAMES + r")\s*\d{1,2}.*|(?:" + _EP_NAMES + r")\s*\d{1,4}.*)", s):
        return "tag", s
    words = [w for w in re.split(r"[\s,._+/-]+", s) if w]
    if _RES_RE.search(s) or (words and all(_is_tech_token(w) or _tok(w) in ("multiple", "subtitle", "subtitles", "sub", "subs", "bd", "web", "dual", "audio") for w in words)):
        return "tech", s
    if any(_RES_RE.fullmatch(w) or _tok(w) in _TECH for w in words) and len(words) <= 6:
        return "tech", s
    if at_start: return "group", s
    if re.fullmatch(r"[A-Z]{2,4}", s): return "keep", s      # (US) / (UK) country tags
    return "drop", None


_DUAL_NUMBER_RE = re.compile(
    r"^(?P<prefix>[^\[\]()]+?)\s+0*(?P<n1>\d{1,4})\s*(?:\[\s*0*(?P<b2>\d{1,4})\s*\]|\(\s*0*(?P<p2>\d{1,4})\s*\))(?P<tail>.*)$"
)


def animerg_episode(name):
    """Uploader-specific underscore layout: show, padded episode, episode title.
    Exclude movies/specials/parts, years, and ambiguous numeric show names.
    """
    stem=re.sub(r"(?i)\.(?:mkv|mp4|avi|webm|ass|srt)$", "", str(name or ""))
    m=re.match(r"(?i)^AnimeRG_(?P<title>[^_]+(?:_[^_]+)*?)_(?P<ep>0\d{1,3}|[1-9]\d{2,3})(?:_(?P<tail>.*))?$",stem)
    if not m: return None
    title=m['title'].replace('_',' ').strip(); ep=int(m['ep']); tail=m['tail'] or ''
    if not 0<ep<1900 or not re.search(r'[A-Za-z]{2,}',title): return None
    if re.search(r'(?i)\b(?:movie|ova|oad|ona|special|part|season|film|s\d+|e\d+)\b|\d',title): return None
    if re.search(r'(?i)(?:^|_)(?:movie|ova|oad|ona|special|part\d*|complete|batch)(?:_|$)',tail): return None
    # A named episode may contain numbers. A second standalone number before
    # the title is ambiguous; do not reinterpret it as an episode title.
    if re.match(r'^\d+(?:_|$)',tail): return None
    return title,ep,tail


def bracketed_so_episode(name):
    """Candidate for a specific uploader bracket convention, not global
    bracket stripping. Require separate technical brackets and readable title.
    """
    m=re.fullmatch(r"(?i)\[SO\]\s*\[0*(\d{1,4})\s*[-–]\s*([^\[\]]+)\]\s*((?:\[[^\[\]]+\]\s*)+)\.(mkv|mp4|avi)",str(name or '').strip())
    if not m or not 0<int(m[1])<1900 or not _RES_RE.search(m[3]): return None
    title=m[2].strip()
    if not re.search(r'[^\W\d_]{3,}',title) or len(title)>110: return None
    if re.search(r'(?i)\b(?:movie|ova|oad|ona|special|part|season|episode)\b',title): return None
    return title,int(m[1]),m[3],m[4]


def _parse_series_legacy(raw: str, rules=None) -> SeriesParsed:
    raw = (raw or "").strip()
    rule_cfg = normalize_parser_rules(rules) if rules is not None else get_active_parser_rules()
    rule_hits: list[str] = []
    name = unicodedata.normalize("NFC", raw)
    # Only real document/audio/image extensions are excluded; subtitles and
    # season archives retain their existing catalogue behaviour.
    raw_ext = name.rsplit(".", 1)[-1].casefold() if "." in name else ""
    if raw_ext in NON_INDEXABLE_EXTS and raw_ext not in SUB_EXTS | {"idx"}:
        return SeriesParsed(raw=raw, kind="none", ext=raw_ext.upper(), hint="non_video_file")
    ar=animerg_episode(name)
    ar_title=''
    if ar:
        title,episode,tail=ar
        pieces=tail.split('_') if tail else []
        cut=next((i for i,w in enumerate(pieces) if _RES_RE.fullmatch(w) or _is_tech_token(w) or w.casefold() in _KNOWN_GROUPS),len(pieces))
        ar_title=' '.join(pieces[:cut]).strip()
        name=f'{title} E{episode} '+ ' '.join(pieces[cut:])
        if raw_ext in _KNOWN_EXTS: name+='.'+raw_ext
        rule_hits.append('animerg_numbered_episode')
    # SO brackets can contain individual episode titles too. Only the
    # observed repeated-title convention is parsed directly; other candidates
    # require corroboration through skipped-run recovery.
    so=bracketed_so_episode(name)
    if so and _fold(so[0])==_fold('Tales Of Wedding'):
        name=f'{so[0]} E{so[1]} {so[2]}.{so[3]}'
        rule_hits.append('so_bracketed_episode')
    # Opaque recorder/export names must not become fictional series.
    if re.fullmatch(r"(?i)(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(?:[._ -][a-z0-9]+)*\.(?:mkv|mp4|avi|webm)", name) or re.fullmatch(r"\d{10}[_-]\d+(?:\.[a-zA-Z0-9]+)?", name):
        return SeriesParsed(raw=raw, kind="none", hint="insufficient_title_information")
    name = re.sub(r"(?i)\.(mp4|mkv|avi)\1$", r".\1", name)
    # Actual frame dimensions are quality metadata, not absolute episodes.
    # Restrict rewriting to standard frame sizes followed by release metadata.
    dims=re.compile(r"(?i)(?<![A-Za-z0-9])(?:1920[ ._-]*[x×][ ._-]*1080|1440[ ._-]*[x×][ ._-]*1080|1280[ ._-]*[x×][ ._-]*720|3840[ ._-]*[x×][ ._-]*2160)(?=[ ._-]+(?:[xh]26[45]|HEVC|AV1|FLAC|AAC|BD|BluRay|WEB|HDTV)(?=[ ._-]|$))")
    if dims.search(name):
        name=dims.sub(lambda m: re.search(r"(1080|720|2160)$",m.group(0))[1]+"p",name)
        rule_hits.append("video_dimensions")
    # File-copy and distributor labels, only in an explicit season layout.
    # Preserve existing episode range, pack and part parsing by not rewriting
    # the numbering itself. Parent corroboration is required for these labels.
    if re.search(r"(?i)(?<![A-Za-z0-9])S\d{1,2}(?:[ ._-]*(?:E|EP)\d{1,4}|[ ._-]+)",name):
        prefix=re.match(r"(?i)^(?:(?:Copy[ ._-]+of|Tamil[ ._-]+Cartoons[ ._-]+Rare|Chutti[ ._-]+TV)[ ._-]+|Chutti[ ._-]+TV(?=DRAGON[ ._-]+BALL[ ._-]+Z))",name)
        if prefix:
            name=name[prefix.end():]; rule_hits.extend(("audited_export_prefix","parent_required"))
    wwf=re.match(r"(?i)^WWF[ ._-]+Monday[ ._-]+Night[ ._-]+Raw[ ._-]+(\d{2})[ ._-]+(\d{2})[ ._-]+(\d{2})(?=[ ._-])",name)
    if wwf and 93<=int(wwf[3])<=99:
        from datetime import date
        try: day=date(1900+int(wwf[3]),int(wwf[1]),int(wwf[2]))
        except ValueError: day=None
        if day and day.weekday()==0:
            name="WWE Monday Night Raw "+day.isoformat()+name[wwf.end():]
            rule_hits.append("wwf_dated_export")
        else:
            return SeriesParsed(raw=raw,kind="none",hint="ambiguous_wwf_date",ext=raw_ext.upper())
    # Literal missing-data placeholder in the observed WWE export only.
    if re.match(r"(?i)^None[ ._-]+WWE(?=[ ._-])",name):
        name=re.sub(r"(?i)^None[ ._-]+","",name); rule_hits.append("audited_export_prefix")
    # Split glued resolution/codec and Unicode multiplication codec spellings.
    name = re.sub(r"(?i)(?<![A-Za-z0-9])((?:2160|1440|1080|720|576|540|480|360|240)p)([xh]26[45])(?![A-Za-z0-9])", r"\1 \2", name)
    name = re.sub(r"(?<![A-Za-z0-9])×(26[45])(?![A-Za-z0-9])", r"x\1", name)
    # A known uploader preceded by accidental prose, not a global 'is' blacklist.
    name = re.sub(r"(?i)^is\s+(?=@ADrama_Lovers[._ -])", "", name)
    # Unix timestamp prefix, only if a readable title and explicit episode follow.
    tm_prefix = re.match(r"^(1[3-9]\d{8}|2[0-2]\d{8})[._ -]+(?P<rest>.+)$", name)
    if tm_prefix and (_S_EP.search(tm_prefix.group("rest")) or _EP_WORD.search(tm_prefix.group("rest"))) and re.search(r"[A-Za-z]{3,}", tm_prefix.group("rest")):
        name = tm_prefix.group("rest"); rule_hits.append("timestamp_prefix")
    # Export formats observed in the single-file-show audit. These are
    # deliberately anchored, not a generic removal of leading title numbers.
    if re.fullmatch(r"(?i)(?:(?:S0S|SND|MA)-[\w.]+\s+)?\d+(?:TAM)?[._ ]+hls[-_]\d+\.(?:mkv|mp4|avi)", name) or re.fullmatch(r"(?i)\d{2}\.\d{2}\.\d{4}[_ ]\d{2}\.\d{2}\.\d{2}[_ ]REC(?:\(\d+\))*\.mp4", name):
        return SeriesParsed(raw=raw, kind="none", hint="insufficient_title_information")
    lead_index = re.match(r"(?i)^\d{1,3}[._ -]+(?P<title>Pyaar[._ ]+Lafzon[._ ]+Mein[._ ]+Kahan|Gulperi[._ ]+en[._ ]+Español|En[._ ]+El[._ ]+Corazón[._ ]+De[._ ]+La[._ ]+Ciudad|Gokusen|My[._ ]+Babysitter'?s[._ ]+a[._ ]+Vampire)(?=[._ -])", name)
    if lead_index and (_S_EP.search(name) or _EP_WORD.search(name.replace("_", " "))):
        name = name[lead_index.start("title"):]; rule_hits.append("numbered_upload_prefix")
    # The Hamish Macbeth export stores a season at the end and an episode
    # index at the beginning. Preserve all other leading-number titles.
    hm_name = re.match(r"(?i)^0?(\d{1,2})\.\s+Hamish Macbeth-.+-S(\d{1,2})\.(avi|mkv|mp4)$", name)
    if hm_name and int(hm_name[1])>0 and int(hm_name[2])>0:
        name = f"Hamish Macbeth S{int(hm_name[2])}E{int(hm_name[1])}.{hm_name[3]}"
        rule_hits.append("numbered_hamish_macbeth")
    # Dated talk-show export: the number after the date is a list position,
    # not part of the show title; guests remain outside the identity.
    dt = re.match(r"(?i)^((?:19|20)\d{2})[._-](\d{2})[._-](\d{2})[._ ]+\d{1,2}[._ ]+(The[._ ]+Daily[._ ]+Show|Saturday[._ ]+Night[._ ]+Live|Last[._ ]+Week[._ ]+Tonight|Real[._ ]+Time|Jimmy[._ ]+Kimmel[._ ]+Live|Late[._ ]+Night[._ ]+Seth[._ ]+Meyers|The[._ ]+Late[._ ]+Late[._ ]+Show[._ ]+James[._ ]+Corden|The[._ ]+Late[._ ]+Show[._ ]+Stephen[._ ]+Colbert|The[._ ]+Tonight[._ ]+Show[._ ]+Jimmy[._ ]+Fallon)(?=[._ (]|$)", name)
    if dt:
        display = re.sub(r"[._]+", " ", dt[4])
        # Use the recognizable programme title only; do not infer guest identity.
        ext_dt = name.rsplit(".", 1)[-1]
        if ext_dt.casefold() in VIDEO_EXTS:
            name = f"{display} {dt[1]}-{dt[2]}-{dt[3]}.{ext_dt}"
            rule_hits.append("dated_programme_prefix")
    # Detect whether the original filename letters are ALL-UPPERCASE (used to avoid
    # mistaking all-caps filenames like "PLATINUM.END.S01E01" for an explicit END marker).
    raw_letters = re.findall(r"[A-Za-z]", re.sub(r"\.[A-Za-z0-9]{2,4}$", "", name))
    raw_all_upper = bool(raw_letters) and all(ch.isupper() for ch in raw_letters)
    ext = None
    m = re.search(r"\.([A-Za-z0-9]{2,4})$", name)
    if m and m.group(1).lower() in _KNOWN_EXTS:
        ext = m.group(1).upper(); name = name[:m.start()]
    tr_part = None; ab_label = None
    pf0 = _FILE_PART.search(name)
    if pf0 and re.search(r"[A-Za-z]{3,}", name[:pf0.start()]):      # "...Full.Gear_HD.mp4_PART_00001", "... PART-2", ".part001"
        digits = pf0.group(1)
        tr_part = int(digits) + (1 if len(digits) >= 5 else 0)       # 00000-based splitter output starts at part 0
        ab_label = f"Part {tr_part}"
        name = name[:pf0.start()]
    em_ = re.search(r"(?i)\.(mkv|mp4|avi|mov|wmv|flv|webm|m4v|mpg|mpeg)(?![A-Za-z0-9])", name)
    if em_ and em_.end() < len(name):            # "Show.S01E01.720p.mkv ▓▓ Join Group ▓▓" -> drop the trailer
        ext = em_.group(1).upper(); name = name[:em_.start()]
    # --- filename normalisation: uploader identity, obfuscation and number-first release groups.
    # This runs BEFORE promo stripping and episode extraction, because the generic @handle
    # remover would otherwise eat the title ("@Givenaway.Coroner.[S01E03]").
    uploader = "AnimeRG" if ar else ("SO" if "so_bracketed_episode" in rule_hits else None); group_hint = "AnimeRG" if ar else None; keep_year = False
    # Recognize a separated RARBG release-group suffix without treating the
    # individual letters as title or episode metadata.
    _rg = re.search(r"(?i)(?<![A-Za-z0-9])R[ ._-]+A[ ._-]+R[ ._-]+B[ ._-]+G(?=\s*[\])}]?\s*$)", name)
    if _rg and (_RES_RE.search(name[:_rg.start()]) or re.search(r"(?i)(?:x26[45]|h26[45]|hevc|bluray|web[ ._-]?(?:dl|rip))", name[:_rg.start()])):
        name = name[:_rg.start()] + "RARBG" + name[_rg.end():]
        group_hint = "RARBG"
    name, _up = strip_uploader_prefix(name)
    if _up:
        uploader = _up.name
        if _up.dotted:
            name = re.sub(r"(?<=[^\s.])\.(?=[^\s.])", " ", name)
    if uploader == "ADrama_Lovers":
        # Explicitly documented uploader's number-first Sketch releases.
        sk = re.match(r"(?i)^(?:END[._ -]+)?(?:E(?:P)?|)(\d{1,2})[._ -]+Sketch[._ -]+2018(?=[._ -]|$)", name)
        if sk:
            if name.upper().startswith("END") and rule_cfg.get("builtin_end", True): rule_hits.append("finale_end")
            name = f"Sketch (2018) E{int(sk.group(1))} " + name[sk.end():]
            rule_hits.append("uploader_sketch")
    name, _obf = deobfuscate_programme(name)
    if uploader == "ADL-DRAMA":                       # "E16.END.<title>.2009.540p.ADL-DRAMA™": END and the group tag are not title
        name = re.sub(r"(?i)(?<=\d)[._ ]END(?=[._ ])", " ", name)
        name = re.sub(r"(?i)[._ -]*ADL-DRAMA\W*$", "", name)
    # second extension left behind by uploaders: "show-s01e03.mkv.mkv"
    m2 = re.search(r"(?i)\.(mkv|mp4|avi|mov|webm|m4v|mpg)$", name)
    if m2:
        ext = ext or m2.group(1).upper(); name = name[:m2.start()]
    # slug-style names: "superman-and-louis-season-1-episode-3-720p"
    if " " not in name and "_" not in name and "." not in name and name.count("-") >= 3:
        name = name.replace("-", " ")
    # decorated one-line programme names (WWE) -> "<programme> DD.MM.YYYY"; the weekday later picks day/month order
    dm = DECORATED_PROGRAMME.match(name)
    if dm:
        name = f"{dm.group(1)} {dm.group(2)}.{dm.group(3)}.{dm.group(4)}"
    # "SRV28-2022_2" -> "Survivor 2022 28 Bölüm 2 Parça"
    sv = SRV_ABBREVIATION.match(name)
    if sv:
        name = f"Survivor {sv.group(2)} {int(sv.group(1))} Bölüm" + (f" {sv.group(3)} Parça" if sv.group(3) else "") + (f" {sv.group(4)}p" if sv.group(4) else "")
    # "=ENG_SUB=與君初相識_The_Blue_Whisper_I_01_迪麗熱巴": drop the =tag= and CJK words, keep the Latin title + number
    if name.startswith("="):
        name = re.sub(r"^=[^=]*=", "", name)
        name = re.sub(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+", " ", name)
        et = re.match(r"(?s)\s*(.+?)[_ ]+0*(\d{1,3})(?:[_ ].*)?$", name)         # drop cast/channel words after the number
        if et and re.search(r"[A-Za-z]{3,}", et.group(1)):
            name = f"{et.group(1).replace('_', ' ').strip()} - {int(et.group(2))}"
    # "capítulo 08p2" -> chapter 8, file part 2
    cp = _CAP_PART.search(name)
    if cp:
        name = name[:cp.start()] + f"Capitulo {int(cp.group(2))}" + name[cp.end():]
        tr_part = int(cp.group(3)); ab_label = f"Part {tr_part}"
    # French release "01_La_Sorciere_..._Saison": number first, season word LAST and without a number
    fr = re.match(r"(?is)^\s*0*(\d{1,3})[_ ](.+?)[_ ](?:Saison|Season|Staffel|Temporada|Stagione)\s*$", name)
    if fr and re.search(r"[A-Za-z]{3,}", fr.group(2)):
        name = f"{fr.group(2).replace('_', ' ')} - {int(fr.group(1))}"
    # "Ep-01 [480p] The Strongest Sage ..." : title AFTER the marker, accepted only with a resolution bracket
    vr = re.match(r"(?is)^\s*(?:\[[^\]]*\]\s*)?Ver[ _]+Cap[ií]tulo[ _]+0*(\d{1,3})[ _]+(.+?)[ _]+Online\b.*$", name)
    if vr:                                              # "[848x480] Ver Capitulo 28 Las Amazonas Online Gratis"
        name = f"{vr.group(2).replace('_', ' ').strip()} - {int(vr.group(1))}"
    pf = _FILE_PART.search(name)
    if pf and re.search(r"[A-Za-z]{3,}", name[:pf.start()]):      # "...Full.Gear_HD.mp4_PART_00001", "... PART-2", ".part001"
        digits = pf.group(1)
        tr_part = int(digits) + (1 if len(digits) >= 5 else 0)     # 00000-based splitter output starts at part 0
        ab_label = f"Part {tr_part}"
        name = name[:pf.start()]
    ep1 = re.match(r"(?is)^\s*(?:Ep|E|Episode)[-. ]?0*(\d{1,3})\s*(\[\s*\d{3,4}p\s*\])\s*(?P<t>[^\[\]]*[A-Za-z]{3,}[^\[\]]*)$", name)
    if ep1:
        name = f"{ep1.group('t').strip()} - {int(ep1.group(1))} {ep1.group(2)}"
    # Anime uploads that put the number first WITHOUT a group tag: "07 - Demon Slayer [1080p] [Sub] @Animax_Industry".
    # Only trusted when the name carries BOTH a resolution bracket and a language/sub bracket; a bare
    # "14 - Transformation" stays unidentified.
    _nb = re.match(r"(?is)^\s*0*(\d{1,4})\s*-\s*(?P<title>[^\[\]]*?[A-Za-z][^\[\]]*?)\s*(?P<tags>(?:\[[^\]]*\]\s*)+)(?:@\w+)?\s*$", name)
    if _nb and re.search(r"(?i)\b(?:2160|1440|1080|720|576|540|480|360)p\b", _nb.group("tags")) \
            and re.search(r"(?i)\[[^\]]*\b(?:sub|subs|dub|dubbed|dual|eng|english)\b[^\]]*\]", _nb.group("tags")):
        name = f"{_nb.group('title').strip()} - {int(_nb.group(1))} {_nb.group('tags').strip()}"
    _nf = number_first_pattern().match(name)
    if _nf:                                    # "[AI] 08 - Title" -> "Title - 8" (absolute number)
        group_hint = NUMBER_FIRST_GROUPS[_nf.group(1).lower()]
        name = f"{_nf.group(3)} - {int(_nf.group(2))}"
    # Older Turkish-drama uploads encode the episode number immediately before
    # a Telegram handle: "Esaret 1-@PlanetDizi.mkv" or
    # "Esaret 2 -@PlanetDizi.mkv". Preserve the number as an episode marker
    # before removing the handle, or the remaining bare number is ambiguous.
    # Telegram uploader captions sometimes append the literal word "telegram"
    # after the handle: "Emanet 232-@PlanetDizi telegram". Treat that as
    # distribution noise, while preserving the episode number before stripping
    # the handle itself.
    handle_episode = re.match(
        r"(?is)^(?P<title>.+?)\s+(?P<episode>0*\d{1,4})\s*[-–—|:,]\s*@(?P<handle>[A-Za-z0-9_.]+)(?:\s+telegram)?$",
        name,
    )
    if handle_episode and handle_episode.group("title").strip():
        name = f"{handle_episode.group('title').strip()} - {int(handle_episode.group('episode'))}"
    # Verified episode-first releases in the live catalogue. Require the
    # uploader and region tag together, not a generic leading E marker.
    if re.match(r"(?i)^\[(?:KR|TH|CN|JP|TW)\]\s*E(?:P)?[ ._-]*\d{1,4}(?=[ ._-])",name) and re.search(r"(?i)@Fanszz(?:EX)?(?![A-Za-z0-9_])",name):
        uploader = uploader or "Fanszz"
        rule_hits.append("fanszz_episode_first")
    if re.search(r"(?i)@Anime_Gallery(?![A-Za-z0-9_])",name) and re.search(r"(?i)\b(?:Movie|OVA|OAD|ONA)\s*[-– ]*\d{1,3}\b",name):
        uploader = uploader or "Anime_Gallery"
        rule_hits.append("anime_gallery_special")
    if re.search(r"(?i)@(THLakorn|Fanszz(?:EX)?)(?![A-Za-z0-9_])", name):
        name = re.sub(r"(?i)[._\s~]+(?:CV|MS|MY)[._\s~]*(?=(?:@(THLakorn|Fanszz(?:EX)?)(?![A-Za-z0-9_])|$))", " ", name)
    name = _PROMO_WORDS.sub(" ", name)
    # Some Asian-drama/anime uploaders prefix filenames as
    # "@Uploader.E01.Show.Title...". The generic @handle expression accepts
    # dots, so it would otherwise consume the episode marker and much of the
    # actual title (especially titles containing apostrophes). Preserve the
    # episode/title portion by removing only the leading uploader handle when
    # an episode marker immediately follows it.
    name = re.sub(
        r"(?i)^\s*@[^.\s]+(?=\.E(?:P(?:ISODE)?)?\d{1,4}\.)",
        "",
        name,
        count=1,
    )
    name = strip_leading_handle(name)
    name = _strip_promo_tokens(name)
    name = re.sub(r"(?i)(?<![A-Za-z0-9])WEB[ ._]DL(?![A-Za-z0-9])", "WEB-DL", name)
    # a known release group AFTER release metadata ("... 1080p x265 pseudo") is not part of the title or the number
    name = re.sub(r"(?i)((?:x26[45]|h26[45]|hevc|2160p|1080p|720p|576p|540p|480p|10bit|bluray|webrip|web-dl|hdtv|dvdrip|aac\d?)[\s._-]+)(?:"
                  + "|".join(re.escape(g) for g in sorted(_KNOWN_GROUPS, key=len, reverse=True)) + r")\s*$", r"\1", name)   # "WEB_DL" is one release token
    # Protect "S4.16." / "S4.16" episode markers before dot-to-space normalization turns them into "S4 16".
    # Guard against resolutions (S01.720p), codecs (S01.265), audio channels (S01.5.1), and years.
    def _keep_s_dot_ep(m):
        ep_num = int(m.group(2))
        if ep_num in _RES_SET or ep_num in (264, 265) or (1900 <= ep_num <= 2099):
            return m.group(0)
        return f"S{int(m.group(1)):02d}E{ep_num:02d} "
    name = re.sub(r"(?i)(?<![A-Za-z0-9])S0*(\d{1,2})\.0*(\d{1,3})(?![A-Za-z0-9]|\.\d)\s*\.?\s*", _keep_s_dot_ep, name)
    # Dots as word separators ("Show.Name.S01E01.720p") but not in "Mr. Robot S01E01" or "5.1"/"2.0" audio.
    if len(re.findall(r"(?<=[A-Za-z0-9])\.(?=[A-Za-z0-9])", name)) >= 2:
        def _dot_sep(m):
            i = m.start()
            if i > 0 and i + 1 < len(name) and name[i - 1] in "257" and name[i + 1] in "01":
                prev_ok = (i == 1 or not name[i - 2].isalnum())
                next_ok = (i + 2 == len(name) or not name[i + 2].isalnum())
                if prev_ok and next_ok:
                    return "."
            return " "
        name = re.sub(r"(?<=[A-Za-z0-9])\.(?=[A-Za-z0-9])", _dot_sep, name)

    # --- custom admin pattern rules (non-regex templates saved in /parserrules) ---
    pmatch = match_pattern_rules(name, rule_cfg)
    if pmatch:
        res_p, src_p, cod_p, langs_p, tags_p = _meta(name)
        show_p = canonical_title(_smart_case(pmatch["show"]))
        return SeriesParsed(
            raw=raw, kind="episode", show=show_p, year=pmatch.get("year"),
            season=int(pmatch.get("season") or 0), episodes=tuple(pmatch["episodes"]),
            absolute=(int(pmatch.get("season") or 0) == 0), resolution=res_p, source=src_p,
            codec=cod_p, languages=langs_p, tags=tags_p, ext=ext, uploader=uploader,
            rule_hits=(f"pattern:{pmatch['rule_id']}",),
        )

    # --- Beyblade-style dual-number detection BEFORE brackets become "- N2" ---
    # e.g. "beyblade 330 [132] let the games begin" or "beyblade 319 (121) one for all"
    # Never triggers when an explicit S01E01/Season/Episode marker exists, when either number
    # is a release year (e.g. "Mob Psycho 100 (2016)"), or when "<prefix> <n1>" is a protected
    # numbered title (e.g. "Mob Psycho 100 [05]").
    if not (_S_EP.search(name) or _X_EP.search(name) or _SEASON_WORD.search(name) or _EP_WORD.search(name)):
        dm_dual = _DUAL_NUMBER_RE.match(name.strip())
        if dm_dual:
            d_pref = dm_dual.group("prefix").strip(" -–—:|,._")
            n1 = int(dm_dual.group("n1"))
            n2 = int(dm_dual.group("b2") or dm_dual.group("p2"))
            d_tail = dm_dual.group("tail") or ""
            pref_words = re.findall(r"[A-Za-z]{2,}", d_pref)
            bad_pref = re.search(r"(?i)\b(?:season|episode|ep|part|cour|vol|volume)\s*$", d_pref)
            if (pref_words and not bad_pref
                    and n1 > 0 and n2 > 0
                    and n1 not in _RES_SET and n1 not in (264, 265)
                    and not (1900 <= n1 <= 2099)
                    and n2 not in _RES_SET and n2 not in (264, 265)
                    and not (1900 <= n2 <= 2099)
                    and not is_protected_title(f"{d_pref} {n1}", rule_cfg)):
                num_rule = find_numbering_rule(d_pref, rule_cfg)
                if num_rule:
                    chosen = n1 if num_rule.get("pick") == "first" else n2
                    show_name = canonical_title(_smart_case(str(num_rule.get("show") or d_pref)))
                    res_d, src_d, cod_d, langs_d, tags_d = _meta(d_tail)
                    return SeriesParsed(
                        raw=raw, kind="episode", show=show_name, year=None, season=0,
                        episodes=(chosen,), absolute=True, resolution=res_d, source=src_d,
                        codec=cod_d, languages=langs_d, tags=tags_d, ext=ext, uploader=uploader,
                        rule_hits=(f"dual_number_rule:{num_rule['id']}",),
                    )
                # Do NOT silently guess between n1 and n2 or invent "Beyblade 330" / "Beyblade 319".
                return SeriesParsed(
                    raw=raw, kind="none", show=canonical_title(_smart_case(d_pref)),
                    ep_title=f"{n1} / {n2}", hint="ambiguous_dual_number", ext=ext,
                    uploader=uploader, rule_hits=("dual_number_ambiguous",),
                )

    # --- brackets: classify, extract, and remove ---------------------------------
    year = None; group = None; tech_parts = []; pieces = []; last = 0; first_text = None
    custom_sufs_cf = {w.casefold() for w in custom_suffix_words(rule_cfg)}
    for bm in _BRACKET.finditer(name):
        pieces.append(name[last:bm.start()])
        inner = next(g for g in bm.groups() if g is not None)
        inner_s = inner.strip()
        inner_cf = inner_s.casefold()
        at_start = not "".join(pieces).strip()
        if not at_start and (
            (rule_cfg.get("builtin_end", True) and inner_cf == "end")
            or (rule_cfg.get("builtin_finale", True) and inner_cf in ("finale", "season finale", "series finale"))
            or (inner_cf in custom_sufs_cf)
        ):
            if inner_cf == "end":
                rule_hits.append("finale_end")
            elif "finale" in inner_cf:
                rule_hits.append("finale_word")
            else:
                rule_hits.append(f"custom_suffix:{inner_s}")
            pieces.append(" ")
            last = bm.end()
            continue
        kind, payload = _classify_bracket(inner, at_start)
        if kind == "tag": pieces.append(f" - {payload} " if re.fullmatch(r"\d{1,4}", payload) else f" {payload} ")
        elif kind == "keep": pieces.append(f" ({payload}) ")
        elif kind == "year":
            year = year or payload; pieces.append(" ")
        elif kind == "tech": tech_parts.append(payload); pieces.append(" ")
        elif kind == "group":
            if group is None and len(payload) <= 30: group = payload.strip()
            pieces.append(" ")
        else: pieces.append(" ")
        last = bm.end()
    pieces.append(name[last:])
    text = re.sub(r"\s+", " ", "".join(pieces)).strip()

    # Leading unbracketed release group from the known list ("Judas Naruto - S01E24").
    low = text.lower()
    for g in sorted(_KNOWN_GROUPS, key=len, reverse=True):
        if low.startswith(g + " ") or low.startswith(g + " -"):
            group = group or text[:len(g)]
            text = text[len(g):].lstrip(" -–—:|"); low = text.lower(); break

    # --- locate the season / episode marker ------------------------------------
    season = None; episodes: list[int] = []; spans = []
    absolute = False; special = False; special_label = ""; part_label = ""

    def take(match, s, eps):
        nonlocal season, episodes
        season = s; episodes = eps; spans.append(match.span())

    mm = _S_EP.search(text)
    if mm: take(mm, int(mm.group(1)), _s_ep_numbers(mm.group(2), mm.group(3)))
    if not episodes:
        mm = _S_DASH_EP.search(text)
        if mm and int(mm.group(2)) not in _RES_SET and not (1900 <= int(mm.group(2)) <= 2099) \
                and not re.match(r"(?i)\s*S\s*\d{1,2}\s*[-–]\s*S", mm.group(0)):
            take(mm, int(mm.group(1)), _nums(mm.group(2), mm.group(3)))
    if not episodes:
        mm = _X_EP.search(text)
        if mm and int(mm.group(1)) < 100 and int(mm.group(2)) not in _RES_SET and int(mm.group(2)) not in (264, 265):
            take(mm, int(mm.group(1)), [int(mm.group(2))])
    if not episodes:
        mm = _YEAR_X_EP.search(text)
        if mm: take(mm, int(mm.group(1)), [int(mm.group(2))])
    if not episodes:
        mm = _S_S_TYPO.search(text)
        if mm: take(mm, int(mm.group(1)), [int(mm.group(2))])
    if not episodes:
        mm = _S_X_EP.search(text)
        if mm and int(mm.group(2)) not in (264, 265):          # S01X265 is a codec, not an episode
            take(mm, int(mm.group(1)), [int(mm.group(2))])
    if not episodes:
        mm = _SS_EP.search(text)
        if mm: take(mm, int(mm.group(1)), [int(mm.group(2))])
    if not episodes:
        mm = _S_DOT_EP.search(text)
        if mm and int(mm.group(2)) not in _RES_SET and int(mm.group(2)) not in (264, 265):
            take(mm, int(mm.group(1)), [int(mm.group(2))])
    if not episodes:
        mm = _S_DASH_SPACE_EP.search(text)
        if mm and int(mm.group(2)) not in _RES_SET: take(mm, int(mm.group(1)), [int(mm.group(2))])
    if not episodes:
        sm = _SCENE_SSEE.match(text)                           # TV-capture sources only (hdtv/pdtv/dsr): 409 = S04E09
        if sm and 1 <= int(sm.group("s")) <= 30 and int(sm.group("e")) >= 1:
            compact = int(sm.group("s") + sm.group("e"))
            if 1900 <= compact <= 2099:
                return SeriesParsed(raw=raw, kind="none", show=canonical_title(_smart_case(sm.group("title").strip())),
                                    year=compact, ext=ext, hint="year_collision")
            season = int(sm.group("s")); episodes = [int(sm.group("e"))]; spans.append((sm.end("title"), sm.end()))
    if not episodes:
        tm = _TR_EP.search(text)               # "Kalp Yarası 32 Bölüm [5 Parça]"
        if tm:
            episodes = [int(tm.group(1))]; spans.append(tm.span()); keep_year = True
            pn = tm.group(2) or tm.group(3)
            tr_part = int(pn) if pn else None
    if not episodes:
        nb = _NUM_BEFORE_EP.search(text)                       # "Дочери Гюнеш 1 серия", "Call My Agent 8 episode"
        if nb and (re.match(r"\s*[-.]?\s*\d", text[nb.end():]) or re.search(r"(?i)(?:%s)\.?\s*$" % _SEASON_NAMES, text[:nb.start()])):
            nb = None                                          # "Season 2 Episode 7": the 2 belongs to Season
        if nb and text[:nb.start()].strip(" -–—:|,._()"):
            episodes = [int(nb.group(1))]; spans.append(nb.span())
    if not episodes and not _SEASON_RANGE.search(text):
        sw = _SEASON_WORD.search(text)
        if sw:
            em = _EP_WORD.search(text, sw.end())
            if em:
                season = int(sw.group(1)); episodes = _nums(em.group(1), em.group(2)); spans += [sw.span(), em.span()]
            else:
                dm = re.match(r"\s*[-–:]\s*0*(\d{1,4})(?![A-Za-z0-9])", text[sw.end():])
                if dm and not re.match(r"\s*[-–]\s*\d{1,2}\s*[-–]", text[sw.end():]):
                    season = int(sw.group(1)); episodes = [int(dm.group(1))]
                    spans += [sw.span(), (sw.end(), sw.end() + dm.end())]
    if not episodes:
        sp = _SPECIAL.search(text)
        if sp:
            kw = sp.group(1).upper()
            kw = "SPECIAL" if kw.startswith("SPECIAL") else "EXTRA" if kw.startswith("EXTRA") else kw
            special = True; special_label = f"{kw} {int(sp.group(2)):02d}" + (f"&{int(sp.group(3)):02d}" if sp.group(3) else "")
            episodes = [int(sp.group(2))] + ([int(sp.group(3))] if sp.group(3) else []); spans.append(sp.span())
    if not episodes:
        sa = _SPECIAL_AFTER.search(text)       # "Show - 00 [OVA]": keep the special designation
        if sa:
            kw = sa.group(2).upper()
            kw = "SPECIAL" if kw.startswith("SPECIAL") else kw
            special = True; special_label = f"{kw} {int(sa.group(1)):02d}"
            episodes = [int(sa.group(1))]; spans.append(sa.span())
    if not episodes:
        mv = re.search(r"(?i)(?<![A-Za-z0-9])(?:movie|film|gekijouban)[\s._-]*0*(\d{1,2})(?![A-Za-z0-9])", text)
        if mv and text[:mv.start()].strip(" -–—:|,._()[]"):      # "One Piece - Movie 14": a movie of the show, listed with its specials
            special = True; special_label = f"Movie {int(mv.group(1)):02d}"
            episodes = [int(mv.group(1))]; spans.append(mv.span())
    if not episodes:
        em = _EP_WORD.search(text)
        if em:
            collision = (em.group(2) and not text[:em.start()].strip(" -–—:|,._()[]#")
                         and re.search(r"\s[-–]\s+\d+$", em.group(0))
                         and re.match(r"(?i)\s+(?:hours?|minutes?|days?|seconds?)\b", text[em.end():]))
            if collision:
                return SeriesParsed(raw=raw, kind="none", season=0, episodes=(int(em.group(1)),),
                                    ep_title=text[em.start(2):].strip(), ext=ext, hint="episode_title_only",
                                    rule_hits=("range_collision",))
            episodes = _nums(em.group(1), em.group(2)); spans.append(em.span())
    if not episodes:
        hm = _HASH_EP.search(text)
        if hm: episodes = [int(hm.group(1))]; spans.append(hm.span())
    date_label = ""
    if not episodes:
        found = _find_date(text)
        if found:
            span, y, mo, d = found
            season = y; episodes = [mo * 100 + d]; spans.append(span); date_label = f"{y}-{mo:02d}-{d:02d}"
    if not episodes and not _SEASON_RANGE.search(text) and not _PACK_CUE.search(text):
        # Legacy "SSEE" numbers (sabrina.412) are a catalogue correction, never a parser rule:
        # only titles in the explicit registry are held for /adopt; "One Piece 411" is unaffected.
        lm = _LEGACY_CANDIDATE.match(text)
        if lm and int(lm.group("n")) < 1000 and _fold(lm.group("title")) in LEGACY_SSEE_TITLES:
            return SeriesParsed(raw=raw, kind="none", show=canonical_title(_smart_case(lm.group("title").strip(" .-_"))),
                                episodes=(int(lm.group("n")),), absolute=True, hint="manual_adoption_candidate",
                                ext=ext, uploader=uploader)
    _season_or_part_spans = [m.span() for m in _SEASON_WORD.finditer(text)] + [m.span() for m in _PART.finditer(text)]
    def _in_season_or_part(a, b):
        return any(sa <= a and b <= sb for sa, sb in _season_or_part_spans)

    if not episodes and not _PACK_CUE.search(text) and not _SEASON_RANGE.search(text):
        # Anime releases commonly use a bare, zero-padded absolute number at
        # the end: "Bleach 048.mkv" / "One Piece 836".
        # a known release group after the number ("... 01 1080p x265 pseudo") must not hide a trailing episode number
        ttext = re.sub(r"(?i)(?:[\s._-]+(?:" + "|".join(re.escape(g) for g in _KNOWN_GROUPS) + r"))+\s*$", "", text)
        trailing=re.search(r"(?<![A-Za-z0-9])0*(\d{2,4})(?:\.(\d))?([ABab])?\s*$",ttext)
        generic_leftover={"video", "vid", "document", "file", "audio", "photo", "img", "dsc", "pxl", "screenshot", "recording", "untitled", "download", "new", "movie", "film"}
        leftover=re.sub(r"[ _-]+", " ", ttext[:trailing.start()].strip(" -–—:|,._")).strip().casefold() if trailing else ""
        season_prefix = bool(trailing and re.search(r"(?i)(?<![A-Za-z0-9])(?:%s|szn|part|cour)\.?\s*$" % _SEASON_NAMES, ttext[:trailing.start()]))
        if trailing and not season_prefix and leftover not in generic_leftover and leftover and not 1900<=int(trailing.group(1))<=2099 and not re.search(r"(?i)\b(?:movie|film)\b",ttext[:trailing.start()]):
            episodes=[int(trailing.group(1))]; absolute=True; spans.append(trailing.span())
            if trailing.group(2):               # "1004.5": a between-episodes special, kept apart from episode 1004
                special=True; special_label=f"Episode {int(trailing.group(1))}.{trailing.group(2)}"
            if trailing.group(3):               # "0492A"/"0492B": file parts of one episode
                tr_part=1 if trailing.group(3).upper()=="A" else 2; ab_label=f"Part {trailing.group(3).upper()}"
    if not episodes and not _PACK_CUE.search(text) and not _SEASON_RANGE.search(text):
        # Bare number: "Show - 112", "Show - 05 - Title", "Show 1145 720p".
        toks = [(t.group(0), t.start(), t.end()) for t in re.finditer(r"\S+", text)]
        for i, (tk, a, b) in enumerate(toks):
            if i == 0 or not re.fullmatch(r"0*\d{1,4}(?:v\d)?", tk): continue
            if _in_season_or_part(a, b): continue
            n = int(re.match(r"\d+", tk).group(0))
            if n == 0 or 1900 <= n <= 2099: continue
            prev = toks[i - 1][0]; rest = [t[0] for t in toks[i + 1:]]
            if re.fullmatch(r"(?i)(?:%s|szn|part|cour)\.?" % _SEASON_NAMES, prev): continue
            prev_dash = prev in ("-", "–", "—")
            if prev_dash:
                if i < 2: continue                       # nothing before the dash
            else:
                # a number glued to the title needs release metadata right after it
                if not rest or not all(_is_tech_token(r) for r in rest): continue
                if not any(_RES_RE.fullmatch(r.lower()) or _tok(r) in _TECH or _tok(r) in _SOURCES or _tok(r) in _CODECS for r in rest): continue
            episodes = [n]; absolute = True; spans.append((a, b))
            if prev_dash: spans.append((toks[i - 1][1], toks[i - 1][2]))
            break

    if tr_part is not None:
        part_label = ab_label or f"Part {tr_part}"
    pm = _PART.search(text)
    if pm and tr_part is None:
        part_label = f"{pm.group(1).title()} {int(pm.group(2))}"; spans.append(pm.span())
    if season is None:
        sw = _SEASON_WORD.search(text) or _S_ONLY.search(text)
        if sw:
            season = int(sw.group(1)); spans.append(sw.span())

    explicit_pack = bool(_PACK_CUE.search(text) or _SEASON_RANGE.search(text) or _PACK_CUE.search(" ".join(tech_parts)))
    if episodes:
        kind = "episode"; season = season or 0
    elif explicit_pack or season is not None:
        kind = "pack"; episodes = []
        sr = _SEASON_RANGE.search(text)
        if sr: spans.append(sr.span())
        if season is None:
            season = int(re.search(r"\d+", sr.group(0)).group(0)) if sr else 0
    else:
        return SeriesParsed(raw=raw, kind="none", ext=ext)

    # --- title: the first text segment left after the markers are cut out -------
    merged = []
    for a, b in sorted(set(spans)):
        if merged and a <= merged[-1][1]: merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else: merged.append((a, b))
    segs = []; pos = 0
    for a, b in merged:
        segs.append(text[pos:a]); pos = b
    segs.append(text[pos:])

    def clean_title(s):
        s = _SEASON_RANGE.sub(" ", s)
        if kind == "pack":
            s = _PACK_CUE.sub(" ", s)
        s = re.sub(r"(?i)\bseasons?\b", " ", s)
        s = _PART.sub(" ", s)
        kept = []
        for w in s.split():
            lw = w.lower().strip("-–—:,.")
            if lw in _LANGS or lw in _TAGS: kept.append(w); continue                # title words unless trailing (popped below)
            if _RES_RE.fullmatch(lw) or (lw in _TECH and lw not in _TITLE_SAFE) or lw in _KNOWN_GROUPS: continue
            if (_tok(lw) in _SOURCES or _tok(lw) in _CODECS) and lw not in _TITLE_SAFE: continue          # WEB-DL, x265, BluRay ...
            if re.fullmatch(r"(?i)S\d{1,2}", w): continue
            kept.append(w)
        while len(kept) > 1 and (kept[-1].lower().strip("-–—:,.") in _PLATFORMS or _is_tech_token(kept[-1]) and kept[-1].lower() not in _TITLE_SAFE):
            kept.pop()                                                        # "... Where Dreams Begin WeTV"
        t = re.sub(r"\s+", " ", " ".join(kept)).strip(" -–—:|,._+~")
        return re.sub(r"[^\w\s'’:;,.!&()?\-]", "", t).strip(" -–—:|,._+~")   # drop emoji / box-drawing symbols

    title = ""; title_seg = ""
    for sg in segs:
        t = clean_title(sg)
        if t and re.search(r"[^\W_]", t):             # any letter/digit, so Cyrillic/Greek/Arabic titles qualify
            title = t; title_seg = sg; break
    ym = re.search(r"(?<![A-Za-z0-9])((?:19|20)\d{2})$", title)
    year_stripped_from_title = False
    if ym and not keep_year and title[:ym.start()].strip(" -–—:|,."):
        year = year or int(ym.group(1)); title = title[:ym.start()].strip(" -–—:|,.")
        year_stripped_from_title = True

    # A leading END is a completion marker only on the episode-first side of
    # the marker.  Never strip the title-first "End ..." or protected names.
    if (rule_cfg.get("builtin_end", True) and merged and not text[:merged[0][0]].strip(" -–—:|,._()[]#")
            and title_seg is segs[-1] and re.match(r"^END[\s._-]+\S", title)
            and not raw_all_upper and not re.match(r"(?i)^END[\s._-]+(?:OF\b|GAME\b)", title)
            and not is_protected_title(title, rule_cfg)):
        title = re.sub(r"^END[\s._-]+", "", title, count=1)
        rule_hits.append("finale_end")
    # --- contextual finale / standalone suffix stripping ------------------------
    # Never strip from protected titles (e.g. "Platinum End"), never strip from the middle
    # of a title, and never reduce a title to empty. Context signals (leading episode marker,
    # trailing release metadata/year, or explicit uppercase END in a mixed-case filename)
    # ensure ordinary title words remain untouched.
    leading_marker = bool(merged and not text[:merged[0][0]].strip(" -–—:|,._()[]#") and title_seg is segs[-1] and len(segs) > 1)
    seg_after_title = title_seg[title_seg.find(title) + len(title):] if title and title in title_seg else ""
    had_trailing_meta = year_stripped_from_title or bool(
        re.search(r"(?i)\b(?:2160p|1440p|1080p|720p|576p|540p|480p|360p|x26[45]|h26[45]|hevc|web|web-dl|webrip|bluray|hdtv|nf|dsnp|amzn|atvp|hmax|hulu|wetv|iqiyi|viki|(?:19|20)\d{2})\b", seg_after_title)
    )
    custom_sufs = sorted(custom_suffix_words(rule_cfg), key=lambda w: -len(w.split()))
    changed_suf = True
    while changed_suf and title:
        changed_suf = False
        if is_protected_title(title, rule_cfg):
            break
        words = title.split()
        if len(words) < 2:
            break
        last_raw = words[-1].strip("-–—:,.")
        last_cf = last_raw.casefold()
        # 1. Built-in "Season Finale" / "Series Finale" / standalone "Finale"
        if rule_cfg.get("builtin_finale", True):
            if len(words) >= 3 and words[-2].strip("-–—:,.").casefold() in ("season", "series") and last_cf == "finale":
                if leading_marker or had_trailing_meta or not merged or seg_after_title.strip() or len(segs) > 1:
                    title = " ".join(words[:-2]).strip(" -–—:|,._")
                    rule_hits.append("finale_word")
                    changed_suf = True
                    continue
            if last_cf == "finale" or (last_raw == "FINAL" and (uploader or re.search(r"(?i)@(THLakorn|Fanszz(?:EX)?)(?![A-Za-z0-9_])", raw))):
                if leading_marker or had_trailing_meta or last_raw in ("FINALE", "Finale"):
                    title = " ".join(words[:-1]).strip(" -–—:|,._")
                    rule_hits.append("finale_word")
                    changed_suf = True
                    continue
        # 2. Built-in standalone "END" finale marker (contextual — never crude global blacklist)
        if rule_cfg.get("builtin_end", True) and last_cf == "end":
            explicit_upper_end = (last_raw == "END" and not raw_all_upper)
            if leading_marker or (explicit_upper_end and (had_trailing_meta or len(segs) > 1)):
                title = " ".join(words[:-1]).strip(" -–—:|,._")
                rule_hits.append("finale_end")
                changed_suf = True
                continue
        # 3. Admin-configured standalone trailing suffix rules
        for sw in custom_sufs:
            sw_parts = [p.casefold() for p in sw.split() if p]
            n_sw = len(sw_parts)
            if n_sw and len(words) > n_sw and [w.strip("-–—:,.").casefold() for w in words[-n_sw:]] == sw_parts:
                title = " ".join(words[:-n_sw]).strip(" -–—:|,._")
                rule_hits.append(f"custom_suffix:{sw}")
                changed_suf = True
                break
    # In a known uploader format WEB/WEB-D is truncated release metadata.
    if uploader in ("ADrama_Lovers", "DramaOST") and re.search(r"(?i)(?:\d{3,4}p|[xh]26[45])[^\[\]]*\bWEB(?:-D)?\s*$", name):
        title = re.sub(r"(?i)\s+WEB(?:-D)?$", "", title).strip()
        if rule_cfg.get("builtin_end", True) and not is_protected_title(title, rule_cfg):
            if re.search(r"\sEND$", title):
                title = title[:-4].strip(); rule_hits.append("finale_end")
    # Re-check trailing year in case stripping END/Finale exposed a trailing year
    ym2 = re.search(r"(?<![A-Za-z0-9])((?:19|20)\d{2})$", title)
    if ym2 and not keep_year and title[:ym2.start()].strip(" -–—:|,."):
        year = year or int(ym2.group(1)); title = title[:ym2.start()].strip(" -–—:|,.")
    # A generic media label must never become a catalogue title, regardless
    # of which episode-number rule recognised the adjacent number.
    if title.casefold() in GENERIC_MEDIA_NAMES:
        return SeriesParsed(raw=raw, kind="none", ext=ext)
    # "Ep-02 Ex-Girlfriend and Girlfriend": when the marker comes FIRST, the words after it are as likely to be an
    # episode title as a show. Only trust them with extra evidence (a release year, or a known uploader convention).
    if merged and not text[:merged[0][0]].strip(" -–—:|,._()[]#") and title_seg is segs[-1] and len(segs) > 1 \
            and not year and not uploader and not group_hint:
        # Evidence that the words after a leading marker are the SHOW: a release year, a leading release-group
        # tag ("[TIF]", "[YDF]"), a resolution token ("... 480p"), or an explicit Season+Episode tag ("[S-1][Ep-8]").
        ym0 = re.search(r"(?<![A-Za-z0-9])(?:19|20)\d{2}(?![A-Za-z0-9])", text)
        lead_group = re.match(r"\s*\[[A-Za-z0-9_-]{2,8}\]", raw)
        has_bracketed_sep = bool(
            season and season > 0 and _S_EP.search(text)
            and re.match(r"^\s*\[", raw)
            and re.search(r"\[[^\]]+\]\s*$", re.sub(r"\.[A-Za-z0-9]{2,4}$", "", raw.strip()))
        )
        if not (ym0 or lead_group or _RES_RE.search(raw) or has_bracketed_sep
                or (re.match(r"(?i)^E\d{1,4}[\s._-]+", text) and (not re.match(r"(?i)^E\d{1,4}\s*[-–—]", text) or re.match(r"(?i)^E\d{1,4}(?:[-–]\d+|\s*[-–]\s*E\d+)", text)) and re.search(r"[^\W\d_]", title))):
            return SeriesParsed(raw=raw, kind="none", ext=ext, season=int(season or 0), episodes=tuple(episodes), ep_title=title, hint="episode_title_only")
    if not title or len(title) > 110:
        return SeriesParsed(raw=raw, kind="none", ext=ext)

    # --- metadata from brackets + everything outside the title ------------------
    after = " ".join(s for s in segs if s is not title_seg)
    tail = title_seg.replace(title, " ", 1) if title in title_seg else ""
    res, source, codec, langs, tags = _meta(" ".join(tech_parts + [after, tail]))
    if not res or not codec:
        full_res, _, full_codec, _, _ = _meta(name)
        res = res or full_res; codec = codec or full_codec
    if not group:
        gm = re.search(r"(?:x26[45]|h26[45]|hevc|web[ .-]?dl|webrip|bluray|bdrip|hdtv|aac\d?|ddp\d?)[ ._-]*-\s*([A-Za-z0-9]{2,20})\s*$", after + " " + tail, re.I)
        if gm and not _is_tech_token(gm.group(1)): group = gm.group(1)
        else:
            for w in re.split(r"\s+", after + " " + tail):
                if w.lower().strip("-[]()") in _KNOWN_GROUPS: group = w.strip("-[]()"); break
    if group:
        group = group.strip(" -[](){}")
        if len(group) < 2 or _is_tech_token(group) or _YEAR.fullmatch(group) or re.fullmatch(r"\d+", group):
            group = None
    if not group and group_hint:
        group = group_hint
    if episodes == [0] and not special:                # episode 00 / S01E00 is an extra, not a first episode
        special = True; special_label = special_label or "Episode 00"
    explicit = bool(episodes) and bool(_S_EP.search(text) or _SS_EP.search(text) or _S_X_EP.search(text)
                                       or _S_S_TYPO.search(text) or _X_EP.search(text) or _YEAR_X_EP.search(text))
    show_final = canonical_title(_smart_case(title))
    ep_title_final = f"{date_label} {part_label}".strip() if (date_label and part_label) else (date_label or part_label)
    if ar_title and not ep_title_final: ep_title_final=ar_title
    if (date_label and WWE_PROGRAMME.match(show_final)) or re.match(r"(?i)^WWE\b", show_final):
        # Every WWE programme is an episode of ONE show: "WWE". The programme name rides in the episode title.
        programme = _smart_case(re.sub(r"(?i)^WWE\s*", "", show_final).strip() or "Event")
        programme = re.sub(r"(?i)^nxt", "NXT", programme)
        show_final = WWE_SHOW
        ep_title_final = f"{programme} {date_label}".strip() if date_label else (f"{programme} {part_label}".strip() if part_label else programme)
    return SeriesParsed(raw=raw, kind=kind, show=show_final, year=year, season=int(season or 0),
                        episodes=tuple(sorted(set(episodes))), absolute=absolute or bool(ar and not season), ep_title=ep_title_final, explicit=explicit,
                        special=special, special_label=special_label, resolution=res, source=source,
                        codec=codec, languages=langs, group=group, tags=tags, ext=ext,
                        part=tr_part, uploader=uploader, rule_hits=tuple(dict.fromkeys(rule_hits)))


# Observed Chinese-drama export: CDL-E01 My Dear Lady.mp4,
# CDL-S2E01 Well Intended Love.mp4, CDL-E02 Men with Sword S1.mp4.
# CDL is the uploader only in these anchored, episode-first conventions.
_CDL_PREFIX = re.compile(r"(?i)^\s*CDL(?:[-‐‑–—]\s*|\s+)(?:S0*(?P<s>\d{1,2})\s*)?E0*(?P<e>\d{1,4})(?=\s|\(END\)|$)")
_CDL_EXT = re.compile(r"(?i)\.(mp4|mkv|avi|webm|mov)$")
_CDL_TRAILING_SEASON = re.compile(r"(?i)\s+S0*(\d{1,2})\s*$")

def cdl_marker(raw: str):
    """Return exact explicit season, episode and title tail; never infer a season."""
    text=(raw or '').strip()
    ext=_CDL_EXT.search(text)
    stem=text[:ext.start()] if ext else text
    m=_CDL_PREFIX.match(stem)
    if not m or not 1 <= int(m['e']) <= 9999:
        return None
    title=stem[m.end():].strip()
    title=re.sub(r'(?i)^\(END\)\s*','',title)
    season=int(m['s'] or 0)
    tail=_CDL_TRAILING_SEASON.search(title)
    if tail:
        if m['s'] and season!=int(tail[1]):return None
        season=int(tail[1]);title=title[:tail.start()].strip()
    return season,int(m['e']),title,ext[1].upper() if ext else None

def cdl_episode(raw: str):
    """Exact observed layout; hold ambiguous titles instead of making a CDL identity."""
    marker=cdl_marker(raw)
    if not marker:return None
    season,episode,title,ext=marker
    if (not ext or not 1 <= len(title) <= 110 or not re.search(r"[^\W\d_]",title)
            or _fold(title) in ('cdl','video','unknown','episode','untitled','file')
            or re.search(r"(?i)(?:@|https?://|\b(?:S\d{1,2}[ ._-]*E\d{1,4}|E\d{1,4}|EP\d{1,4}|Episode\s*\d+|Part\s*\d+|Special|OVA|Complete|Batch)\b)",title)
            or _RES_RE.search(title) or re.search(r"(?i)\b(?:x26[45]|hevc|WEB[ ._-]*DL|WEBRip|HDTV|BluRay)\b",title)):
        return None
    year=None
    ym=re.search(r'\s+(?:\(((?:19|20)\d{2})\)|((?:19|20)\d{2}))$',title)
    if ym and re.search(r'[^\W\d_]',title[:ym.start()]):
        year=int(ym[1] or ym[2]);title=title[:ym.start()].strip()
    return SeriesParsed(raw=raw,kind='episode',show=canonical_title(_smart_case(title)),year=year,
                        season=season,episodes=(episode,),ext=ext,uploader='CDL',
                        explicit=bool(season),rule_hits=('cdl_episode_first',))

def cdl_number(raw: str):
    m=cdl_marker(raw)
    return m[1] if m else None

def parse_series(raw: str, rules=None) -> SeriesParsed:
    """Use audited layouts before the legacy parser. Parent-dependent layouts
    are marked and must be corroborated by the catalogue at ingestion/repair."""
    from layouts175 import parse_layout, opaque
    raw=(raw or '').strip()
    from franchise_movies import read_movie
    movie=read_movie(raw)
    if movie:
        return SeriesParsed(raw=raw,kind='none',show=movie[0],hint='franchise_movie',ext=raw.rsplit('.',1)[-1].upper())
    # This explicit uploader layout repeats the episode before the show name.
    # Strip it only when both episode labels agree, never for ordinary numeric titles.
    repeated_heroes=re.fullmatch(r'(?i)(@Tamilcartoontv1[ ]+)([0-9]{1,4})(dragonball[ ]+heroes[ ]+ep[ ]*([0-9]{1,4})\.(?:mkv|mp4|webm))',raw)
    if repeated_heroes and int(repeated_heroes[2])==int(repeated_heroes[4]) and int(repeated_heroes[4])>0:
        repaired=parse_series(repeated_heroes[1]+repeated_heroes[3],rules)
        if (repaired.kind=='episode' and _fold(repaired.show)=='dragonball heroes'
            and repaired.season==0 and repaired.episodes==(int(repeated_heroes[4]),)
            and repaired.year is None and not repaired.special and not repaired.part and not repaired.absolute):
            return replace(repaired,raw=raw,rule_hits=(*repaired.rule_hits,'dragonball_repeated_episode'))
    # Observed ADrama export: the number after the explicit year and before
    # the codec/HDTV tail is a quality label missing its p. Never remove a
    # bare number from an ordinary title. Re-use the normal parser on the
    # normalized filename and retain the exact unmodified raw filename.
    bare=re.fullmatch(r'(?i)(@?ADrama_Lovers?[ ._-]+EP0*(\d{1,4})[ ._-]+.+?[ ._-]+((?:19|20)\d{2})[ ._-]+)(2160|1440|1080|720|576|540|480|360|240)([ ._-]+x26[45][ ._-]+HDTV\.(?:mkv|mp4|avi))',raw)
    if bare:
        repaired=parse_series(bare[1]+bare[4]+'p'+bare[5],rules)
        if (repaired.kind=='episode' and repaired.season==0 and repaired.episodes==(int(bare[2]),)
            and repaired.year==int(bare[3]) and repaired.resolution==bare[4]+'p'
            and not repaired.special and not repaired.part and not repaired.absolute):
            return replace(repaired,raw=raw,rule_hits=(*repaired.rule_hits,'adrama_bare_resolution'))
    # Check the actual filename before any layout or caption can disguise it.
    ext=raw.rsplit('.',1)[-1].casefold() if '.' in raw else ''
    if ext in NON_INDEXABLE_EXTS and ext not in SUB_EXTS | {"idx"}:
        return SeriesParsed(raw=raw,kind='none',ext=ext.upper(),hint='non_video_file')
    if re.match(r'(?i)^\s*CDL(?:[-‐‑–—]\s*|\s+)(?:S\d+\s*)?E(?=\d|\s|$)',raw):
        return cdl_episode(raw) or SeriesParsed(raw=raw,kind='none',ext=ext.upper(),hint='cdl_title_review')
    if opaque(raw):
        return SeriesParsed(raw=raw,kind='none',hint='insufficient_title_information')
    if re.match(r'(?i)^Weekly[ ._-]+Reliv[ ._-]+',raw):
        return SeriesParsed(raw=raw,kind='none',hint='extras_or_featurette')
    if re.search(r'(?i)S\d{1,2}[ ._-]*E\d{1,4}[a-d](?=[ ._-])',raw) and len(re.findall(r'(?i)S\d{1,2}[ ._-]*E\d{1,4}',raw))>1 and sum(bool(re.search(p,raw,re.I)) for p in (r'Chicago[ ._-]+Fire',r'Chicago[ ._-]+PD',r'Law[ ._-]*&[ ._-]*Order'))>=2:
        return SeriesParsed(raw=raw,kind='none',hint='ambiguous_crossover')
    if re.match(r'(?i)^\s*\[MV\]',raw):
        return SeriesParsed(raw=raw,kind='none',hint='music_video')
    repeated=re.search(r'(?i)(?:[ ._-]+S(\d{1,2}))?[ ._-]+Season[ ._-]+(\d{1,2})[ ._-]+Episode[ ._-]+(\d{1,4})[ ._-]+S(\d{1,2})E(\d{1,4})(?=[ ._-]|$)',raw)
    if repeated and (int(repeated[2])!=int(repeated[4]) or int(repeated[3])!=int(repeated[5]) or repeated[1] is not None and int(repeated[1])!=int(repeated[2])):
        return SeriesParsed(raw=raw,kind='none',hint='conflicting_episode_labels',ext=ext.upper())
    if re.match(r'(?i)^S00E\d{1,4}[ ._-]+Championsheeps[ ._-]+',raw):
        return SeriesParsed(raw=raw,kind='none',hint='episode_title_only',ext=ext.upper())
    layout=parse_layout(raw)
    if layout:
        cfg=normalize_parser_rules(rules) if rules is not None else get_active_parser_rules()
        if is_protected_title(layout.title,cfg) or not cfg.get('builtin_end',True) and layout.rule=='thai_finale':
            return _parse_series_legacy(raw,rules)
        res,source,codec,langs,tags=_meta(raw)
        if layout.subtitle:
            langs=tuple(x for x in langs if x!='English')
            tags=tuple(dict.fromkeys((*tags,'ESub')))
        ext=raw.rsplit('.',1)[-1].upper()
        return SeriesParsed(raw=raw,kind='episode',show=canonical_title(_smart_case(layout.title)),year=layout.year,
            season=layout.season,episodes=layout.episodes,absolute=not layout.season,
            ep_title=layout.ep_title,part=layout.part,resolution=res,source=source,codec=codec,
            special=layout.rule=="mst3k_episode_film_year" and layout.episodes==(0,),
            special_label="Episode 00" if layout.rule=="mst3k_episode_film_year" and layout.episodes==(0,) else "",
            languages=langs,tags=tags,ext=ext,explicit=True,
            rule_hits=(layout.rule,)+(('finale_end',) if layout.rule=='thai_finale' else ())+(('parent_required',) if layout.require_parent else ()))
    parsed=_parse_series_legacy(raw,rules)
    if _fold(parsed.show) == 'cdl':
        return SeriesParsed(raw=raw,kind='none',ext=ext.upper(),hint='cdl_title_review')
    if 'video_dimensions' in parsed.rule_hits and not parsed.explicit and (not parsed.episodes or any(e in (1080,720,2160,1920,1440,1280,3840) for e in parsed.episodes)):
        return SeriesParsed(raw=raw,kind='none',ext=ext.upper(),hint='dimensions_not_episode')
    return parsed


# Technical words that are also ordinary title words (kept when they sit in a title).
_TITLE_SAFE = {"web", "multi", "dual", "hd", "sd", "cr", "bit", "audio", "sub", "subs", "rip", "dl", "batch", "dub", "dubs", "collection", "complete"}


_SURE_GROUPS = {"animerg", "subsplease", "eraraws", "horriblesubs", "galaxyrg", "rarbg", "yify", "yts"}


def strip_title_groups(title: str, promos=()) -> str:
    """Remove complete leading/trailing uploader phrases without eating title words."""
    words=(title or "").split()
    custom=[]
    for value in (promos or ()):
        parts=[_tok(x) for x in re.split(r"[\s._-]+",str(value).strip()) if _tok(x)]
        if parts: custom.append(parts)
    sure=[[g] for g in _SURE_GROUPS]
    changed=True
    while changed and len(words)>1:
        changed=False
        for parts in sorted(custom,key=lambda x:-len(x)):
            n=len(parts)
            if len(words)>n and [_tok(x) for x in words[:n]]==parts:
                words=words[n:]; changed=True; break
            if len(words)>n and [_tok(x) for x in words[-n:]]==parts:
                words=words[:-n]; changed=True; break
        if changed: continue
        for parts in sure:
            n=len(parts)
            if len(words)>n and [_tok(x) for x in words[:n]]==parts:
                words=words[n:]; changed=True; break
            if len(words)>n and [_tok(x) for x in words[-n:]]==parts:
                words=words[:-n]; changed=True; break
    return " ".join(words)


# --------------------------------------------------------------------------------------------
# Caption enrichment: the caption often holds what a (length-limited) filename lost.
# --------------------------------------------------------------------------------------------
_LANG_WORD = "|".join(sorted({re.escape(k) for k in _LANGS if len(k) > 3}, key=len, reverse=True))
_LANG_LIST = re.compile(r"(?i)(?<![A-Za-z])((?:%s)(?:\s*(?:[,+&/|]|-|and)\s*(?:%s))*)(?![A-Za-z])" % (_LANG_WORD, _LANG_WORD))
_AUDIO_LABEL = re.compile(r"(?i)\b(?:audio|audios|language|languages|lang)\s*[:=\-–]\s*([^\n\r]{2,80})")
_SUB_LABEL = re.compile(r"(?i)\b(?:sub|subs|subtitle|subtitles|esubs?)\s*[:=\-–]?\s*$")
_ENCODER_LABEL = re.compile(r"(?i)\b(?:encoder|encoded\s+by|encode\s+by|release\s+group|ripped\s+by|group)\s*[:=\-–]\s*@?([A-Za-z0-9][A-Za-z0-9._-]{1,24})")


def _clean_caption(caption: str) -> str:
    text = _PROMO_WORDS.sub(" ", caption or "")
    text = _strip_promo_tokens(text)
    return re.sub(r"[ \t]+", " ", text).strip()


def caption_languages(caption: str) -> tuple:
    """Audio languages a caption clearly states. A language word counts only when it is in an
    'Audio: ...' label, in a list of 2+ languages, or alone inside brackets - never when it is
    just part of a title ('French Kiss'), and never when it follows a 'Subs' label."""
    found: list = []

    def add_from(chunk: str):
        for w in re.split(r"[^A-Za-z]+", chunk):
            lw = w.lower()
            if lw in _LANGS and len(lw) > 3 and _LANGS[lw] not in found:
                found.append(_LANGS[lw])

    for m in _AUDIO_LABEL.finditer(caption or ""):
        add_from(m.group(1))
    for m in _LANG_LIST.finditer(caption or ""):
        chunk = m.group(1)
        if len([w for w in re.split(r"[^A-Za-z]+", chunk) if w.lower() in _LANGS]) < 2:
            continue
        if _SUB_LABEL.search((caption or "")[max(0, m.start() - 14):m.start()]):
            continue
        add_from(chunk)
    for m in re.finditer(r"[\[\(]\s*((?:%s))\s*[\]\)]" % _LANG_WORD, caption or "", re.I):
        if not _SUB_LABEL.search((caption or "")[max(0, m.start() - 14):m.start()]):
            add_from(m.group(1))
    return tuple(found[:5])


def _nk(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def enrich_from_caption(parsed: "SeriesParsed", name: str, caption: str) -> "SeriesParsed":
    """Fill what the filename lacks from the caption: resolution, source, codec, audio languages,
    tags and encoder, and repair a cut-off encoder or title (e.g. 'Megus' -> 'MeGusta').
    Season/episode/title are only taken from the caption when it describes the SAME file
    (same season and episode) and the filename title is a prefix of the caption's title."""
    if parsed.kind not in ("episode", "pack") or not (caption or "").strip():
        return parsed
    cap = _clean_caption(caption)
    if not cap:
        return parsed
    upd: dict = {}
    res, source, codec, _langs, tags = _meta(cap)
    if not parsed.resolution and res: upd["resolution"] = res
    if not parsed.source and source: upd["source"] = source
    if not parsed.codec and codec: upd["codec"] = codec
    cap_langs = caption_languages(cap)
    if cap_langs:
        merged = list(parsed.languages)
        for l in cap_langs:
            if l not in merged: merged.append(l)
        if tuple(merged) != tuple(parsed.languages): upd["languages"] = tuple(merged[:5])
    if tags:
        merged_t = list(parsed.tags)
        for t in tags:
            if t not in merged_t: merged_t.append(t)
        if tuple(merged_t[:4]) != tuple(parsed.tags): upd["tags"] = tuple(merged_t[:4])

    # Candidate descriptions of the same file: every caption line, and the whole caption.
    cands = [ln.strip() for ln in re.split(r"[\r\n]+", cap) if ln.strip()][:6]
    if len(cands) > 1: cands.append(" ".join(cands))
    same = None; conflicting_explicit = False
    for cand in cands:
        cp = parse_series(cand)
        if cp.kind not in ("episode", "pack") or not cp.show:
            continue
        a, b = _nk(parsed.show), _nk(cp.show)
        if not a or not b or not (a == b or b.startswith(a) or a.startswith(b)):
            if cp.explicit: conflicting_explicit = True
            continue
        if parsed.kind == "episode" and cp.kind == "episode":
            if (parsed.season != cp.season and parsed.season != 0 and cp.season != 0) or list(parsed.episodes) != list(cp.episodes):
                if cp.explicit: conflicting_explicit = True
                continue
        same = cp
        break
    if same is None and conflicting_explicit:
        # A clear filename wins; a clearly unrelated caption must not even
        # contribute resolution or codec metadata. Expose the conflict in diagnostics.
        from dataclasses import replace as _replace
        return _replace(parsed, rule_hits=tuple(dict.fromkeys((*parsed.rule_hits,"caption_conflict"))))
    if same is not None:
        if len(_nk(same.show)) > len(_nk(parsed.show)) and _nk(same.show).startswith(_nk(parsed.show)):
            upd["show"] = same.show                                # filename title was cut off
            if same.year and not parsed.year: upd["year"] = same.year
        if parsed.kind == "pack" and same.kind == "episode":      # filename was cut before the episode
            upd.update(kind="episode", season=same.season or parsed.season, episodes=same.episodes, absolute=same.absolute)
        for fld in ("resolution", "source", "codec"):
            if not getattr(parsed, fld) and getattr(same, fld) and fld not in upd: upd[fld] = getattr(same, fld)
        if not parsed.group and same.group: upd["group"] = same.group

    # Encoder cut off at the end of the filename ("...x265-Megus" vs caption "...-MeGusta").
    base = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", name or "")
    tail_m = re.search(r"(?:[-\[\(])([A-Za-z0-9]{3,})$", base)
    if tail_m and (re.fullmatch(r"(?i)[se]\d+(?:e\d+)?|\d+p?|x26[45]|h26[45]|hevc", tail_m.group(1))):
        tail_m = None
    group = upd.get("group", parsed.group)
    if tail_m:
        tail = tail_m.group(1)
        for tok in re.findall(r"[A-Za-z0-9]+", cap):
            if (len(tok) > len(tail) and tok.lower().startswith(tail.lower()) and not _is_tech_token(tok)
                    and not re.fullmatch(r"(?i)[se]\d+(?:e\d+)?|\d+p?", tok)):
                if group is None or group.lower() == tail.lower() or tail.lower().startswith(group.lower()):
                    upd["group"] = tok
                break
    if not upd.get("group", parsed.group):
        em = _ENCODER_LABEL.search(cap)
        if em and not _is_tech_token(em.group(1)) and not _YEAR.fullmatch(em.group(1)):
            upd["group"] = em.group(1)
    if not upd:
        return parsed
    from dataclasses import replace as _replace
    return _replace(parsed, **upd)
