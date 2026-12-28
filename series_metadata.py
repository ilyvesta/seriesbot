"""Immutable, offline verified series metadata. Never changes catalogue IDs.
The seed is bounded and validated; no TMDB API credentials needed in production."""
from pathlib import Path
from functools import lru_cache
import json,re,logging,html
from normalize import normalize
from ui import Btn
log=logging.getLogger(__name__)
PATH=Path(__file__).with_name("series-metadata.json")
def load(path=PATH):
    if not path.exists():return {}
    if path.stat().st_size>8_000_000:raise ValueError("Metadata seed too large")
    obj=json.loads(path.read_text(encoding="utf-8"))
    if obj.get("schema")!=1 or not isinstance(obj.get("entries"),dict) or len(obj["entries"])>5003:raise ValueError("Invalid metadata seed")
    entries=obj["entries"];out={};seen=set()
    for sid,r in entries.items():
        if not re.fullmatch(r"[a-f0-9]{12}",sid) or not isinstance(r,dict):raise ValueError("Invalid metadata identity")
        if not isinstance(r.get("title"),str) or type(r.get("tmdb")) is not int or r["tmdb"]<=0 or r["tmdb"] in seen:raise ValueError("Invalid or repeated TMDB ID")
        if r.get("year") is not None and type(r["year"]) is not int:raise ValueError("Invalid year")
        if type(r.get("premiere_year")) is not int or not 1888<=r["premiere_year"]<=2100:raise ValueError("Invalid premiere")
        if not re.fullmatch(r"/[A-Za-z0-9_-]+\.(?:jpg|png|webp)",r.get("poster") or ""):raise ValueError("Invalid poster")
        if not isinstance(r.get("overview"),str) or len(r["overview"])>600:raise ValueError("Invalid overview")
        seen.add(r["tmdb"]);out[sid]=r
    return out
@lru_cache(maxsize=1)
def registry():
    try:return load()
    except (ValueError,OSError,TypeError) as e:
        log.error("Series metadata disabled: %s",e);return {}
def match(doc):
    if not doc:return None
    r=registry().get(doc.get("_id"))
    if r and normalize(r["title"])==normalize(doc.get("title")) and r["year"]==doc.get("year"):return r
    return None
async def enabled(ctx,uid,group=False):
    if group:return (await ctx.settings()).get('group_metadata_enabled',True)
    if uid is None:return True
    try:
        p=await ctx.series_catalog.user_stats_col.find_one({"uid":int(uid)},{"metadata_hidden":1}) or {}
        return not p.get("metadata_hidden")
    except Exception:return True
def poster(r):return "https://image.tmdb.org/t/p/w500"+r["poster"]
def lines(r,full=False,show_year=True):
    e=lambda x:html.escape(str(x or ""))
    vals=[str(r["premiere_year"])] if show_year else []
    if r.get("rating") and r.get("votes",0):vals.append(f"⭐ {float(r['rating']):.1f}/10 (TMDB)")
    if r.get("genres"):vals.append(", ".join(r["genres"][:3]))
    if r.get("status"):vals.append(r["status"])
    s=" · ".join(e(x) for x in vals)
    if full:
        extras=[]
        if r.get("seasons"):extras.append(f"{r['seasons']} seasons (TMDB)")
        if r.get("countries"):extras.append(", ".join(r["countries"]))
        if r.get("language"):extras.append("Original language: "+r["language"])
        if extras:s+="\n"+e(" · ".join(extras))
    if r.get("overview"):s+=("\n" if s else "")+e(r["overview"][:550 if full else 240])
    return s
class SeriesCard(str):
    """Text plus explicit image intent; existing two-value screen API stays intact."""
    def __new__(cls,text,photo=None,sid=None):
        obj=super().__new__(cls,text)
        obj.poster=photo
        obj.sid=sid
        return obj

async def decorate(ctx,sid,uid,text,rows,group=False):
    if not await enabled(ctx,uid,group):return SeriesCard(text,sid=sid),rows
    r=match(await ctx.series_catalog.get_show(sid))
    if not r:return SeriesCard(text,sid=sid),rows
    # Keep captions comfortably inside Telegram's 1024-character limit.
    addition="\n\n"+lines(r,show_year=f"({r['premiere_year']})" not in text.split("\n",1)[0])
    if len(text)+len(addition)<=850:text+=addition
    from artwork import image_url,image_style
    settings=await ctx.settings() if hasattr(ctx,"settings") else {}
    images=not group or settings.get("group_images_enabled",True)
    return SeriesCard(text,image_url(sid,r,image_style(settings,group)) if images and len(text)<=850 else None,sid=sid),rows
async def information(ctx,sid,uid,group=False):
    d=await ctx.series_catalog.get_show(sid);r=match(d)
    if not r or not await enabled(ctx,uid,group):return "Series information is unavailable.",[[Btn("‹ Back to series",f"ss:show:{sid}")]],None
    t=f"<b>{html.escape(d['title'])} ({r['premiere_year']})</b>\n"+lines(r,True,show_year=False)+"\n\nSeries information: TMDB."
    rows=[[Btn("View on TMDB",url=f"https://www.themoviedb.org/tv/{r['tmdb']}")],[Btn("‹ Back to series",f"ss:show:{sid}"),Btn("Close","ss:close")]]
    return t,rows,poster(r)
