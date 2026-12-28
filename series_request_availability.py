"""Read-only, exact series request assessment, shared by submission and polling.

A title or season existing does not prove that a requested episode or version
is present. Unknown, ambiguous and partial requests remain open.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from normalize import normalize, core_key
from episode_queries import expand
from group_search import normalize_quality
from series_catalog import SUB_EXTS, VIDEO_EXTS

LANGS = {x:x for x in ("english hindi tamil telugu malayalam kannada japanese korean chinese "
                      "mandarin french spanish portuguese german italian arabic russian turkish "
                      "bengali urdu punjabi hausa yoruba igbo pidgin thai indonesian vietnamese").split()}
LANGS.update(eng="english",hin="hindi",jpn="japanese",kor="korean",fra="french",fre="french",spa="spanish",mandarin="chinese")
CODECS = {"x264":"x264","h264":"x264","h 264":"x264","avc":"x264",
          "x265":"x265","h265":"x265","h 265":"x265","hevc":"x265","av1":"av1"}
SOURCES = {"web dl":"webdl","webdl":"webdl","web rip":"webrip","webrip":"webrip",
           "blu ray":"bluray","bluray":"bluray","bdrip":"bdrip","brrip":"brrip",
           "hdrip":"hdrip","hdtv":"hdtv","dvdrip":"dvdrip","remux":"remux"}
TAGS = {"dub":"dubbed","dubbed":"dubbed","dual audio":"dual audio","multi audio":"multi audio",
        "hdr":"hdr","10bit":"10 bit","10 bit":"10 bit","extended":"extended","uncut":"uncut"}
SUBS = {"subtitle","subtitles","sub","subs","srt","ass","ssa","vtt","esub","esubs"}
CONTAINERS = VIDEO_EXTS
QUALITY = r"(?:240p|360p|480p|540p|576p|720p|1080p|1440p|2160p|4k|uhd)"
YEAR_END = re.compile(r"(?:\s*\(((?:19|20)\d{2})\)|\s+((?:19|20)\d{2}))$")
PAREN_YEAR = re.compile(r"\((?:19|20)\d{2}\)")
ISSUE = re.compile(r"\b(?:wont|cant|cannot|doesnt|does not|not) (?:download|play|open|send|work|load|available)|\b(?:broken|corrupt(?:ed)?|wrong (?:show|episode|audio|language|file)|no (?:audio|sound|subtitles)|out of sync|incomplete|smaller|larger|under \d+|over \d+|\d+\s*(?:mb|gb)|file size|original audio|uncensored|clean audio|no watermark)\b")

def _phrase(x):
    return r"[ ._-]+".join(re.escape(t) for t in x.split())
SUFFIX = re.compile(r"(?i)(?<![\w])(?:" + "|".join(
    [QUALITY]+[_phrase(x) for x in sorted(set(LANGS)|set(CODECS)|set(SOURCES)|set(TAGS)|SUBS|CONTAINERS|{"with","audio","version","quality"},key=len,reverse=True)]
) + r")\s*$")
# Full-match the suffix, including the complete range. Never take just its first
# episode or silently truncate a malformed range.
EP = r"\d{1,4}(?:\s*[-–—]\s*E?\d{1,4})?(?:\s*,\s*E?\d{1,4}(?:\s*[-–—]\s*E?\d{1,4})?)*"
COMBINED = [
    re.compile(r"(?i)(?:^|[\s._-])S(\d{1,4})[\s._-]*E(?:P)?[\s._-]*("+EP+r")\s*$"),
    re.compile(r"(?i)(?:^|[\s._-])season[\s._-]*(\d{1,4})[\s,._-]*(?:episodes?|eps?|e)[\s._-]*("+EP+r")\s*$"),
    re.compile(r"(?i)(?:^|[\s._-])(\d{1,4})x("+EP+r")\s*$"),
]
SEASON = re.compile(r"(?i)(?:^|[\s._-])(?:season|szn|s)[\s._-]*(\d{1,4})\s*$")
EPISODE = re.compile(r"(?i)(?:^|[\s._-])(?:episodes?|eps?|ep|e|#)[\s._-]*("+EP+r")\s*$")
BARE = re.compile(r"(?:^|[\s._-])(\d{1,4})\s*$")
PACK_PROOF = re.compile(r"\b(?:complete(?: season| series)?|full season|all episodes|season pack)\b")
SCOPE_LIKE = re.compile(r"(?i)\b(?:s\d{1,4}e\d|season\s*\d|episode\s*\d|s\d{1,4}\s*[-–—]|cour\s*\d|part\s*\d)")

@dataclass
class Spec:
    title: str
    year: int | None = None
    season: int | None = None
    episodes: tuple[int,...] = ()
    resolution: str | None = None
    codec: str | None = None
    source: str | None = None
    languages: set[str] = field(default_factory=set)
    tags: set[str] = field(default_factory=set)
    subtitles: bool = False
    formats: set[str] = field(default_factory=set)
    manual: bool = False
    explicit: bool = False
    @property
    def specific(self):
        return bool(self.resolution or self.codec or self.source or self.languages or self.tags
                    or self.subtitles or self.formats or self.manual)
    @property
    def scope(self):
        return self.season is not None or bool(self.episodes)

@dataclass
class Decision:
    state: str  # available | choose | allow | partial | unready
    spec: Spec
    shows: list[dict] = field(default_factory=list)
    season: int | None = None  # presentation season for links
    reason: str = ""

def _suffix(text):
    tokens=[]
    while (m:=SUFFIX.search(text)):
        prefix=text[:m.start()].rstrip(" ._-")
        if not prefix:
            break
        tokens.insert(0,normalize(m.group()))
        text=prefix
    return text,tokens

def _year(text):
    if (m:=YEAR_END.search(text)) and text[:m.start()].strip():
        prefix=text[:m.start()].rstrip()
        if m.group(2) and re.search(r"(?i)(?:^|[\s._-])(?:season|szn|episodes?|eps?|ep|e|s|#)$",prefix):
            return text,None
        return prefix,int(m.group(1) or m.group(2))
    return text,None

def parse_request(text, *, bare=False, literal_scope=False):
    raw=str(text or "").strip()
    head,sep,tail=raw.partition(" — ")
    # Treat an em dash introducing an episode range as part of the scope.
    if sep and re.match(r"(?i)^E?\d{1,4}(?:\s|$|,)",tail):
        head,sep,tail=raw,"",""
    if sep and normalize(tail) in {"please","thanks","thank you","request","series","show","any","anything","send it","add it"}:
        sep,tail="",""
    spec=Spec("", explicit=bool(sep), manual=bool(ISSUE.search(normalize(raw))))
    tokens=[]
    if sep:
        rem,ts=_suffix("request "+tail)
        if normalize(rem)!="request":
            spec.manual=True
        elif not ts:
            spec.manual=True
        tokens+=ts
    # A trailing explicitly written year may follow a selection.
    head,year=_year(head)
    head,ts=_suffix(head)
    tokens+=ts
    if year is None:
        head,year=_year(head)
    for pat in COMBINED:
        m=pat.search(head)
        if m:
            spec.season=int(m[1])
            try:spec.episodes=expand(m[2])
            except ValueError:spec.manual=True
            head=head[:m.start()].strip(" ._-")
            break
    else:
        m=EPISODE.search(head)
        if m:
            try:spec.episodes=expand(m[1])
            except ValueError:spec.manual=True
            head=head[:m.start()].strip(" ._-")
        else:
            m=SEASON.search(head)
            if m:spec.season=int(m[1]);head=head[:m.start()].strip(" ._-")
            elif bare and (m:=BARE.search(head)) and head[:m.start()].strip() and 0<int(m[1])<=9999 and not 1900<=int(m[1])<=2099:
                spec.episodes=(int(m[1]),);head=head[:m.start()].strip(" ._-")
    head,y=_year(head) if year is None or re.search(r"\(\d{4}\)\s*$",head) else (head,None)
    if not (literal_scope and spec.scope) and y is None:
        head,ts=_suffix(head);tokens+=ts
        if year is None:head,y=_year(head)
    if year and y and year!=y:spec.manual=True
    spec.year=year or y
    spec.title=core_key(normalize(head))
    # Unrecognized or malformed multi-season/episode structures are manual,
    # even if a title fragment happens to match a catalogue row.
    if SCOPE_LIKE.search(head):spec.manual=True
    for t in tokens:
        if re.fullmatch(QUALITY,t):
            q=normalize_quality(t)
            if spec.resolution and spec.resolution!=q:spec.manual=True
            spec.resolution=q
        elif t in CODECS:
            if spec.codec and spec.codec!=CODECS[t]:spec.manual=True
            spec.codec=CODECS[t]
        elif t in SOURCES:
            if spec.source and spec.source!=SOURCES[t]:spec.manual=True
            spec.source=SOURCES[t]
        elif t in LANGS:spec.languages.add(LANGS[t])
        elif t in TAGS:spec.tags.add(TAGS[t])
        elif t in SUBS:
            spec.subtitles=True
            if t in SUB_EXTS:spec.formats.add(t)
            if t in ("esub","esubs"):spec.languages.add("english")
        elif t in CONTAINERS:spec.formats.add(t)
    if spec.subtitles and ("audio" in tokens or "dubbed" in spec.tags or len(spec.languages)>1
                           or spec.formats & VIDEO_EXTS):spec.manual=True
    return spec

def row_matches(spec,r):
    name=str(r.get("name") or "")
    ext=str(r.get("ext") or (name.rsplit(".",1)[-1] if "." in name else "")).lower().lstrip(".")
    if ext not in (SUB_EXTS if spec.subtitles else VIDEO_EXTS):return False
    if r.get("special") or r.get("part") or r.get("kind") not in ("episode","pack"):return False
    if r.get("kind")=="episode" and not r.get("episodes") and not re.fullmatch(r"\d{4}-\d{2}-\d{2}",str(r.get("ep_title") or "")):return False
    if spec.episodes and re.fullmatch(r"\d{4}-\d{2}-\d{2}",str(r.get("ep_title") or "")):return False
    if re.search(r"\b(?:sample|trailer|teaser|featurette)\b",normalize(name)):return False
    if spec.formats and ext not in spec.formats:return False
    if spec.resolution and normalize_quality(r.get("resolution"))!=spec.resolution:return False
    if spec.codec and CODECS.get(normalize(r.get("codec")),normalize(r.get("codec")))!=spec.codec:return False
    if spec.source and SOURCES.get(normalize(r.get("source")),normalize(r.get("source")).replace(" ",""))!=spec.source:return False
    langs={LANGS.get(normalize(l),normalize(l)) for l in (r.get("languages") or ())}
    tags={TAGS.get(normalize(t),normalize(t)) for t in (r.get("tags") or ())}
    return spec.languages<=langs and spec.tags<=tags

def show_label(d):
    return str(d.get("title") or "Series")+(f" ({d['year']})" if d.get("year") else "")

def request_text(d,season=None,episodes=()):
    label=show_label(d)
    if season is not None:label+=f" Season {int(season)}"
    if episodes:
        if len(episodes)==1:label+=f" Episode {int(episodes[0])}"
        else:
            from episode_queries import compact
            label+=(" " if season is not None else " Episodes ")+(compact(episodes) if season is not None else compact(episodes).lstrip("E"))
    return label

async def assess(ctx,text,sid=None):
    spec=parse_request(text)
    catalog=getattr(ctx,"series_catalog",None)
    if not catalog or not getattr(ctx,"ready",False):return Decision("unready",spec)
    if spec.manual:return Decision("allow",spec,reason="specific version or unclear scope")
    literal_scope=parse_request(text,literal_scope=True) if spec.scope else spec
    if sid:
        target=await catalog.request_show(str(sid))
        if not target:
            resolved=await catalog.resolve_alias(str(sid))
            target=await catalog.request_show(resolved)
        if target and literal_scope.title==target.get("key") and not literal_scope.manual:
            spec=literal_scope
        shows=[target] if target and (spec.year is None or spec.year==target.get("year")) else []
    else:
        shows=[]
        # True literal titles such as 24, The 100, and The English win before
        # interpreting a final number or language word as a request attribute.
        if not PAREN_YEAR.search(text) and not spec.scope and not spec.resolution and not spec.codec and not spec.source and not spec.subtitles and not spec.formats and not spec.explicit:
            literal=await catalog.request_exact_shows(core_key(normalize(text)),None)
            if literal:
                spec=Spec(core_key(normalize(text)))
                shows=literal
        if not shows and literal_scope.title!=spec.title and not literal_scope.manual:
            shows=await catalog.request_exact_shows(literal_scope.title,literal_scope.year)
            if shows:spec=literal_scope
        if not shows:shows=await catalog.request_exact_shows(spec.title,spec.year)
        if not shows and not spec.scope:
            alternate=parse_request(text,bare=True)
            if alternate.scope and not alternate.manual:
                shows=await catalog.request_exact_shows(alternate.title,alternate.year)
                if shows:spec=alternate
        if not shows:
            clean=re.sub(r"^(?:please (?:add|upload|send)|can you (?:add|upload|send)|i (?:need|want)|please) +","",spec.title)
            clean=re.sub(r" +(please|thanks|thank you)$","",clean)
            if clean and clean!=spec.title:shows=await catalog.request_exact_shows(clean,spec.year)
    if not shows:return Decision("allow",spec,reason="no exact identity")
    if len(shows)!=1:return Decision("choose",spec,shows,reason="multiple exact identities")
    d=shows[0]; sid=str(d["_id"])
    season=spec.season
    raw_season=season
    if season is not None or spec.episodes:
        seasons=await catalog.request_seasons(sid)
        numbered={s for s in seasons if s>0}
        if season==1 and not numbered and 0 in seasons and await catalog.request_has_loose(sid):raw_season=0
        elif season is None:
            if len(seasons)!=1:return Decision("allow",spec,shows,reason="episode season unspecified")
            raw_season=next(iter(seasons))
            season=1 if raw_season==0 else raw_season
    records=await catalog.request_evidence(sid,raw_season,spec.episodes)
    usable=[r for r in records if row_matches(spec,r)]
    if spec.episodes:
        # A pack or subtitle-only record cannot prove a video episode.
        covered={n for r in usable if r.get("kind")=="episode" for n in (r.get("episodes") or ())}
        if set(spec.episodes)<=covered:return Decision("available",spec,shows,season)
        return Decision("partial" if covered & set(spec.episodes) else "allow",spec,shows,season,
                        "missing episode or requested version")
    if spec.season is not None:
        # A regular episode, or a loosely labelled batch, cannot establish a
        # whole season is present. Require an explicit complete-season pack.
        if any(r.get("kind")=="pack" and PACK_PROOF.search(normalize(r.get("name"))) for r in usable):
            return Decision("available",spec,shows,season)
        return Decision("partial" if usable else "allow",spec,shows,season,"complete season not proven")
    if usable:return Decision("available",spec,shows)
    return Decision("allow",spec,shows,reason="no supporting file evidence")

def links(decision,bot_username):
    """Return stable show/season/episode URLs without exposing a media ID."""
    from ui import Btn
    name=str(bot_username or "").lstrip("@")
    if not name:return []
    out=[]
    for d in decision.shows[:10]:
        sid=str(d["_id"])
        if not re.fullmatch(r"[a-f0-9]{12}",sid):continue
        payload=f"show_{sid}"
        if decision.state=="available" and decision.season is not None:
            ep=decision.spec.episodes
            choice=f"e{ep[0]}" if len(ep)==1 else "all"
            payload=f"ws_{sid}_{decision.season}_{choice}"
        out.append([Btn(show_label(d)[:60],url=f"https://t.me/{name}?start={payload}")])
    return out
