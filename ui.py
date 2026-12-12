"""Everything the user sees: plain functions that return (html_text, button_rows).
No Telegram imports here, so it's all unit-testable. Callback data stays well
under Telegram's 64-byte limit."""
from __future__ import annotations

from dataclasses import dataclass
import re
from html import escape
from html.parser import HTMLParser

from parse import button_label, detail_lines, human_size
from payload import encode_search

PAGE_FILMS = 6
PAGE_VARIANTS = 8


@dataclass(frozen=True)
class Btn:
    text: str
    data: str | None = None
    url: str | None = None


Rows = list[list[Btn]]

DEFAULT_WELCOME = (
    "<b>Welcome, {name}.</b>\n\n"
    "Search the series library by sending a show title. Choose a season, then a quality profile and encoder. "
    "The bot can send one episode or assemble a season batch.\n\n"
    "<b>How it works</b>\n"
    "1. Send a series title.\n"
    "2. Choose a season and quality profile (resolution, codec and audio).\n"
    "3. Select an episode or send all available episodes in that profile.\n\n"
    "Files are delivered privately. Save them elsewhere before the auto-delete timer expires; the current setting is {ttl}.")

DEFAULT_ABOUT = (
    "<b>About the series library</b>\n\n"
    "Search indexed shows, compare episode versions by resolution, codec, audio and encoder, or send a season batch.\n\n"
    "Files are copied from the bot's database channels and sent to your private chat. Save them elsewhere before "
    "the configured auto-delete timer expires.")

HELP = (
    "<b>How it works</b>\n\n"
    "<b>Searching</b>\n"
    "Send a series title. The search accepts partial titles and ignores differences in punctuation and casing.\n\n"
    "<b>Choosing episodes</b>\n"
    "Choose a season, then a profile by resolution, codec and audio. The encoder list shows episode coverage. "
    "Send one episode or send all available episodes in a batch of up to 100 files.\n"
    "• <b>x265</b> files are smaller, but some built-in players can't play them. VLC or MX Player usually works.\n"
    "• <b>Dubbed</b> means the original audio may not be included.\n"
    "• Subtitle files are listed separately and never mixed into Send all.\n\n"
    "<b>Getting files</b>\n"
    "Files are sent privately and may auto-delete after {ttl}. Save them elsewhere if you want to keep them.\n\n"
    "<b>Something wrong?</b>\n"
    "Use <b>Report a problem</b> under a file. Request missing series or episodes from the result screen.")

WARMING = "Waking up, give me a minute and send that again."
EXPIRED = "That search expired. Send the name again."
NOT_YOURS = "That's someone else's search. Send the name yourself."
EMPTY_QUERY = "Send a series title (letters or numbers, not just symbols)."
BANNED = "You can't use this bot."

REASONS = [("l", "Wrong language"), ("d", "Dubbed, not original"), ("a", "No sound / out of sync"),
           ("f", "Wrong film"), ("p", "Won't play"), ("q", "Bad quality"),
           ("s", "Subtitle problem"), ("o", "Something else")]
REASON_NAMES = dict(REASONS)


def fill(text: str, **vals) -> str:
    for k, v in vals.items():
        text = text.replace("{" + k + "}", str(v))
    return text


def pages_of(n: int, size: int) -> int:
    return max(1, -(-n // size))


def pager(page: int, pages: int, prefix: str) -> list[Btn]:
    if pages <= 1:
        return []
    row: list[Btn] = []
    if page > 0:
        row += [Btn("«", f"{prefix}:0"), Btn("‹", f"{prefix}:{page - 1}")]
    row.append(Btn(f"{page + 1}/{pages}", "noop"))
    if page < pages - 1:
        row += [Btn("›", f"{prefix}:{page + 1}"), Btn("»", f"{prefix}:{pages - 1}")]
    return row


def home_screen(s: dict, name: str, films: int, files: int | None = None, username: str = "") -> tuple[str, Rows]:
    ad=s.get("autodelete_min",0)
    text = fill(s.get("welcome") or DEFAULT_WELCOME, name=escape(name or "there"), mins=ad or "never",
                ttl=f"{ad} minutes" if ad else "never", films=f"{films:,}", series=f"{films:,}")
    if not s.get("welcome"):
        text=f"<b>Welcome to SeriesBot, {escape(name or 'there')}.</b>\n\nDiscover, search and follow your favourite series.\n<b>{films:,} series</b>"+(f" · <b>{files:,} indexed files</b>" if files is not None else "")+"\n\nSend a title, season, episode or episode range. Files are delivered privately."
    if s.get("welcome") and "{series}" not in s["welcome"] and "{films}" not in s["welcome"] and len(text)<700:
        text+=f"\n\n<b>{films:,} series</b>"+(f" · <b>{files:,} indexed files</b>" if files is not None else "")
    rows: Rows = [[Btn("🔍 Search series", "ss:searchprompt")],
                  [Btn("🔥 Trending", "ss:discover:trending"), Btn("🆕 Recently added", "ss:discover:new")],
                  [Btn("🎲 Surprise me", "ss:surprise"),Btn("🔖 Watchlist", "ml")],
                  [Btn("⚙️ Preferences","ss:prefs:menu")],
                  [Btn("Discover","dc"),Btn("How it works","nav:help"),Btn("About","nav:about")],
                  [Btn("💛 Support / Donate", "nav:donate"), Btn("🌟 Supporters Wall", "dn:wall")]]
    film_bot = (s.get("film_bot") or "EricRohmerBot").lstrip("@")
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", film_bot):
        rows.append([Btn("🎬 Switch to FilmBot", url=f"https://t.me/{film_bot}")])
    username=username.lstrip("@")
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}",username):
        rows.append([Btn("➕ Add me to your group",url=f"https://t.me/{username}?startgroup=true")])
    links = [Btn(label, url=url) for label, url in s.get("links", [])]
    for i in range(0, len(links), 2):
        rows.append(links[i:i + 2])
    return text, rows


def help_screen(s: dict) -> tuple[str, Rows]:
    ad=s.get("autodelete_min",0)
    return fill(s.get("help") or HELP, mins=ad or "never", ttl=f"{ad} minutes" if ad else "never"), [[Btn("‹ Home", "nav:home")]]


def about_screen(s: dict, films: int) -> tuple[str, Rows]:
    return (fill(s.get("about") or DEFAULT_ABOUT, films=f"{films:,}", series=f"{films:,}", mins=s["autodelete_min"] or "never"),
            [[Btn("‹ Home", "nav:home")]])


def discover_screen(s: dict) -> tuple[str, Rows]:
    rows: Rows = []
    if s.get("picks"):
        rows.append([Btn(s["picks_name"], "dl:pick"), Btn("Surprise me", "sur")])
    rows += [[Btn("Popular this week", "dl:pop")], [Btn("Recently added", "dl:new")],
             [Btn("‹ Home", "nav:home"), Btn("Close", "dx")]]
    return "<b>Discover</b>\nBrowse instead of searching.", rows


def _notes(corrected: bool, query: str, year_relaxed: bool, year: int | None) -> str:
    out = ""
    if corrected:
        out += f"Showing results for <b>{escape(query)}</b>.\n"
    if year_relaxed and year:
        out += f"Nothing from {year}, showing other years.\n"
    return out


def results_screen(hits: list[tuple[str, str, int]], page: int, query: str, corrected: bool = False,
                   year_relaxed: bool = False, year: int | None = None, suggest: bool = False,
                   header: str | None = None, back: Btn | None = None, requestable: bool = True,
                   series_group: str | None = None, is_supporter: bool = False, user_name: str = "") -> tuple[str, Rows]:
    """hits: (film id, label, number of files)."""
    pages = pages_of(len(hits), PAGE_FILMS)
    page = min(max(page, 0), pages - 1)
    if header:
        head = f"<b>{escape(header)}</b>\n"
    else:
        head = ("<b>Did you mean one of these?</b>\n" if suggest else
                f"<b>{len(hits)} film{'s' if len(hits) != 1 else ''}</b> for “{escape(query)}”\n")
    badge = f"👤 <b>{escape(user_name)}</b> [⭐ Supporter]\n\n" if (is_supporter and user_name) else ""
    text = badge + _notes(corrected and not suggest and not header, query, year_relaxed, year) + head
    rows: Rows = []
    if series_group:
        rows.append([Btn("Click here for our series group", url=series_group)])
    for fid, label, n in hits[page * PAGE_FILMS:(page + 1) * PAGE_FILMS]:
        rows.append([Btn(f"{label}  ·  {n}" if n > 1 else label, f"f:{fid}")])
    if pager(page, pages, "r"):
        rows.append(pager(page, pages, "r"))
    if back:
        rows.append([back])
    elif requestable:
        rows.append([Btn("Not here? Request it", "rq")])
    return text, rows


def film_screen(title: str, year: int | None, variants: list, page: int, can_back: bool,
                is_admin: bool = False, fid: str = "", note: str = "", mode: str = "",
                picked: bool = False, watch: bool | None = None, shuffle: str | None = None,
                series_group: str | None = None, is_supporter: bool = False, user_name: str = "") -> tuple[str, Rows]:
    """variants: FileRec-like objects, best first. One full-width button per version.
    mode 'remove' = admin picking a file to delete."""
    pages = pages_of(len(variants), PAGE_VARIANTS)
    page = min(max(page, 0), pages - 1)
    name = f"<b>{escape(title)}</b>" + (f" ({year})" if year else "")
    n = len(variants)
    shown = list(range(page * PAGE_VARIANTS, min(n, (page + 1) * PAGE_VARIANTS)))
    lines = []
    if is_supporter and user_name:
        lines.append(f"👤 <b>{escape(user_name)}</b> [⭐ Supporter]\n")
    lines.extend([f"{note}{name}", f"{n} version{'s' if n != 1 else ''}", ""])
    if mode == "remove":
        lines.append("<b>Tap the file to remove.</b>")
    else:
        if any(variants[i].codec == "x265" for i in shown):
            lines.append("<i>x265 files may need VLC or MX Player on some phones and players.</i>")
        lines.append("Tap a version to receive it.")
    text = "\n".join(lines)
    pick = "rd" if mode == "remove" else "s"
    rows: Rows = []
    if series_group:
        rows.append([Btn("Click here for our series group", url=series_group)])
    rows += [[Btn(button_label(variants[i].res, variants[i].src, variants[i].codec, variants[i].size,
                               variants[i].langs, variants[i].tags, variants[i].ext, variants[i].grp) or "File",
                   f"{pick}:{i}")] for i in shown]
    if pager(page, pages, "v"):
        rows.append(pager(page, pages, "v"))
    nav: list[Btn] = []
    if mode == "remove":
        nav.append(Btn("Cancel", f"v:{page}"))
    else:
        if watch is not None and fid:
            rows.append([Btn("Remove from watchlist" if watch else "Add to watchlist", f"wl:{fid}")])
        if can_back:
            nav.append(Btn("‹ Back", "b"))
        if shuffle:
            nav.append(Btn("Another one", "sur" if shuffle == "picks" else "ml:s"))
        if is_admin and fid:
            nav += [Btn("Remove a file", "rm"), Btn("Unpick" if picked else "Hand-pick", f"pk:{fid}")]
    if nav:
        rows.append(nav)
    return text, rows


def confirm_remove_screen(rec, label_lines: tuple[str, str], page: int) -> tuple[str, Rows]:
    l1, l2 = label_lines
    text = f"Remove this file from the database?\n\n{escape(l1)}\n{escape(l2)}\n\nThe post in your channel stays untouched."
    return text, [[Btn("Yes, remove", f"rmy:{rec.uid}"), Btn("Cancel", f"v:{page}")]]


def not_found_screen(query: str, series_bot: str | None = None) -> tuple[str, Rows]:
    text = (f"Couldn't find “{escape(query)}”.\n"
            "Check the spelling and try again, or request it and I'll message you when it's added.")
    rows: Rows = [[Btn("Request this film", "rq")]]
    if series_bot:
        rows.append([Btn("Open the series bot", url=f"https://t.me/{series_bot}?start={encode_search(query)}")])
    return text, rows


def series_redirect_screen(query: str, series_target: str, is_group: bool = False) -> tuple[str, Rows]:
    if is_group and series_target.startswith("http"):
        return (f"“{escape(query)}” looks like a series. Join our series group below:",
                [[Btn("Click here for our series group", url=series_target)]])
    payload = encode_search(query)
    url = f"https://t.me/{series_target}" + (f"?start={payload}" if payload else "")
    return (f"“{escape(query)}” looks like a series. Open the series bot to search @{escape(series_target)} may have it.",
            [[Btn("Open the series bot", url=url)]])


def join_screen(missing: list[dict], still: bool = False) -> tuple[str, Rows]:
    """missing: the channels this person still has to join (each {title, link}). One button per channel."""
    many = len(missing) != 1
    if still:
        text = "You still need to join " + ("these channels" if many else "this channel") + ", then tap <b>I've joined</b>."
    else:
        text = "To get your file, tap Join on " + ("these channels" if many else "this channel") + " first, then tap <b>I've joined</b>."
    rows: Rows = [[Btn(f"Join {c['title']}"[:40], url=c["link"])] for c in missing]
    rows.append([Btn("I've joined", "fsok")])
    return text, rows


def caption(title: str, year: int | None, rec, minutes: int, footer: str | None = None) -> str:
    raw_name = getattr(rec, "name", "") or title
    cap = f"<code>{escape(raw_name)}</code>"
    if minutes:
        cap += f"\n\n<i>Deletes in {minutes} min. Forward it to Saved Messages and download it there.</i>"
    if footer:
        cap += f"\n{footer}"
    return cap


def report_rows(uid: str) -> Rows:
    rows: Rows = []
    for i in range(0, len(REASONS), 2):
        rows.append([Btn(label, f"rr:{code}:{uid}") for code, label in REASONS[i:i + 2]])
    rows.append([Btn("Cancel", f"rr:x:{uid}")])
    return rows


def settings_screen(s: dict, info: dict | None = None) -> tuple[str, Rows]:
    info = info or {}
    ad, fs = s["autodelete_min"], s.get("force_subs") or []
    stars = s.get("stars_enabled", True)
    survey = s.get("survey_active", True)
    sg = s.get("series_group") or "none"
    sb = s.get("series_bot") or "none"
    gttl = s.get("group_result_ttl_min", 7)
    cap = s.get("caption_transfer", True)
    curated = list(s.get("curated_lists") or [])
    if not curated and s.get("series_picks"):
        curated = [{"id": "picks", "name": s.get("series_picks_name") or "Editor picks", "sids": list(s.get("series_picks") or [])}]
    curated_shows = sum(len(x.get("sids") or ()) for x in curated)
    d_shows = list(s.get("series_digest_shows") or ())
    d_ch = s.get("series_digest_channel_title") or s.get("series_digest_channel") or "not set"
    d_on = "on" if s.get("series_digest_enabled") else "off"
    lines = ["<b>Settings</b>", "",
             "<b>Delivery</b>",
             f"Files delete after: {'never' if not ad else f'{ad} min'}",
             f"Search results delete after: {s['result_ttl_min']} min in private, {gttl} min in groups",
             f"Source caption goes with the file: {'on' if cap else 'off'}  (links, @handles and promo lines removed)",
             f"Protect content: {'on' if s['protect'] else 'off'}  (no forwarding)", "",
             "<b>Shows</b>",
             f"Curated Discover lists: {len(curated)} list(s) · {curated_shows} show(s)  ·  /curated",
             f"Daily updates (1 PM Lagos): {d_on}  ·  channel: {escape(str(d_ch))}  ·  manual shows: {len(d_shows)}  ·  /seriesdigest", "",
             "<b>Groups and joining</b>",
             f"Answer in groups: {'on' if s.get('groups', True) else 'off'}  ·  /groupsettings",
             f"Force-join: {f'{len(fs)} channel(s)' if fs else 'off'}  ·  /forcesub list",
             f"Pending join request counts as joined: always  ·  auto-approve: {'on' if s.get('auto_approve') else 'off'}",
             f"Series group: {sg}  ·  Series bot: @{sb.lstrip('@') if sb != 'none' else 'none'}", "",
             "<b>Extras</b>",
             f"Telegram Stars: {'on' if stars else 'off'}  ·  Survey: {'on' if survey else 'off'}  ·  /donorsettings"]
    if info:
        lines += ["", "<b>Catalogue</b>"]
        lines += info.get("lines", [])
    lines += ["", "<b>Tools</b> /parserrules /locktitle /skipped /skipruns /singleshows /fixtitles /fixpromoshows /wwemerge /reparse /reparsefind /reparse skipped /mergeshow /dbsize /dbswitch /skippedexport /images /preview &lt;page&gt;"]
    text = "\n".join(lines)
    return text, [
        [Btn(f"Files TTL: {'never' if not ad else f'{ad}m'}", "st:ad"), Btn(f"Private results: {s['result_ttl_min']}m", "st:rt")],
        [Btn(f"Group results: {gttl}m", "st:grt"), Btn(f"Caption transfer: {'ON' if cap else 'OFF'}", "st:ct")],
        [Btn(f"Protect: {'ON' if s['protect'] else 'OFF'}", "st:pc"), Btn(f"Groups: {'ON' if s.get('groups', True) else 'OFF'}", "st:gr")],
        [Btn(f"Stars: {'ON' if stars else 'OFF'}", "st:stars"), Btn(f"Survey: {'ON' if survey else 'OFF'}", "st:sv")],
        [Btn("🌟 Hand-picked", "st:curated"), Btn("📢 Daily Updates", "st:sdigest")],
        [Btn("🧩 Parser Rules", "st:prules"), Btn("👥 Group Settings", "st:to_groups")],
        [Btn(f"Auto-Approve: {'ON' if s.get('auto_approve') else 'OFF'}", "st:ap")]
    ]


def series_digest_settings_screen(s: dict) -> tuple[str, Rows]:
    ch = s.get("series_digest_channel")
    ch_title = s.get("series_digest_channel_title") or (str(ch) if ch else None)
    last_cut = s.get("series_digest_last_cutoff")
    manual_shows = list(s.get("series_digest_shows") or ())
    post = s.get("series_digest_post") or {}
    from datetime import datetime, timedelta, timezone
    lagos = timezone(timedelta(hours=1))
    fmt = lambda ts: datetime.fromtimestamp(float(ts), tz=lagos).strftime("%b %d, %H:%M")
    try:
        cap = max(1, min(30, int(s.get("series_digest_cap") or 15)))
    except (TypeError, ValueError):
        cap = 15
    glink = s.get("series_digest_group_link")
    glink = "https://t.me/+qercqJgiAyVmNTc0" if glink is None else str(glink).strip()
    footer = s.get("series_digest_footer")
    if footer is None:
        footer = "📺 Tap any title to copy, then search in our Series Group" if glink else "📺 Daily Series Updates"
    else:
        footer = str(footer)
    ch_line = f"{escape(str(ch_title))} (<code>{ch}</code>)" if ch else "<i>Not configured</i>"
    mode_line = (f"<b>One-tap copy → Group</b> (<a href=\"{escape(glink, quote=True)}\">link</a>)"
                 if glink else "<b>Bot DM deep links</b>")
    lines = [
        "<b>Vesta · Series Digest Control Centre</b>",
        "",
        f"Update channel: {ch_line}",
        f"Publishing: <b>{'enabled' if s.get('series_digest_enabled') else 'disabled'}</b>",
        f"Covered up to: <b>{escape(fmt(last_cut)) if last_cut else 'nothing yet'}</b> (Lagos)",
        f"Last post: <b>{escape(fmt(post.get('sent_at'))) if post.get('sent_at') else 'none yet'}</b>",
        f"Shows per digest: <b>{cap}</b> · Destination: {mode_line}",
        f"Footer: <b>{escape(footer) if footer.strip() else 'none'}</b>",
        f"Tracked shows: <b>{len(manual_shows)}</b> · TMDB airing discovery",
        f"Automatic deadline: <b>{'1 PM Lagos' if s.get('series_digest_deadline',True) else 'off'}</b>",
        f"Schedule and admin briefing: <b>{'on' if s.get('series_schedule_enabled',True) else 'off'}</b>",
        "",
        "Preview &amp; send before 1 PM, or let the deadline publish the popularity-ranked digest automatically. Drop or swap shows as needed. "
        "Scheduled episodes are included only when newly available; manual picks retain legacy rules.",
        "After posting, Edit last post adds new episodes; only indexed files count as available.",
    ]
    rows = [
        [Btn("📝 Preview & send digest", "sdg:prev")],
        [Btn("Publishing: "+("on" if s.get("series_digest_enabled") else "off"),"sdg:tog")],
        [Btn("Missing releases", "sdg:missing"), Btn("Expected / upcoming", "sdg:upcoming")],
        [Btn("Weekly calendar", "sdg:calendar"), Btn("Schedule on/off", "sdg:schedule")],
        [Btn("1 PM auto-send on/off", "sdg:deadline")],
    ]
    if post.get("message_id"):
        rows.append([Btn("✏️ Edit last post", "sdg:edit")])
    rows += [
        [Btn(f"🔢 Shows per digest: {cap}", "sdg:cap"), Btn("🔗 Group link", "sdg:glink")],
        [Btn("🔖 Footer text", "sdg:footer"), Btn("📢 Set Update Channel", "sdg:setch")],
        [Btn("🧪 Send Test Post", "sdg:test"), Btn(f"📺 Digest Shows ({len(manual_shows)})", "sdg:shows:0")],
        [Btn("‹ Settings", "st:refresh"), Btn("Close", "dx")],
    ]
    return "\n".join(lines), rows


def group_settings_screen(s: dict) -> tuple[str, Rows]:
    from group_search import miss_mode
    from artwork import image_style
    mode=miss_mode(s)
    text = (
        "<b>Group Settings</b>\n\n"
        f"Group Replies: <b>{'ON' if s.get('groups', True) else 'OFF'}</b>\n"
        f"Mention Only: <b>{'ON' if s.get('group_mention_only', False) else 'OFF'}</b>\n"
        f"Missing titles: <b>{mode.title()}</b>\n"
        f"Group Metadata: <b>{'ON' if s.get('group_metadata_enabled', True) else 'OFF'}</b>\n"
        f"Group Images: <b>{'ON' if s.get('group_images_enabled', True) else 'OFF'}</b>\n"
        f"Group artwork: <b>{image_style(s,True).title()}</b> · private: <b>{image_style(s).title()}</b>\n"
        f"Group reactions: <b>{'ON' if s.get('group_reactions',False) else 'OFF'}</b>\n"
        f"Private search reactions: <b>{'ON' if s.get('private_reactions',False) else 'OFF'}</b>\n"
        f"Hide near-duplicates: <b>{'ON' if s.get('hide_near_duplicates',False) else 'OFF'}</b>\n"
        f"Max Query Length: <b>{s.get('group_max_len', 60)} chars</b>\n"
        f"Series Group: <b>{escape(s.get('series_group') or 'Not set')}</b>\n\n"
        "To set series group: <code>/setseriesgroup https://t.me/...</code>"
    )
    rows = [
        [Btn(f"Replies: {'ON' if s.get('groups', True) else 'OFF'}", "gst:grp"),
         Btn(f"Mention-Only: {'ON' if s.get('group_mention_only', False) else 'OFF'}", "gst:men")],
        [Btn(f"Misses: {mode.title()}", "gst:sil"),
         Btn(f"Max Len: {s.get('group_max_len', 60)}", "gst:len")],
        [Btn(f"Metadata: {'ON' if s.get('group_metadata_enabled', True) else 'OFF'}", "gst:meta"),
         Btn(f"Images: {'ON' if s.get('group_images_enabled', True) else 'OFF'}", "gst:img")],
        [Btn(f"Group art: {image_style(s,True).title()}", "gst:style"), Btn(f"Private art: {image_style(s).title()}", "gst:privateart")],
        [Btn(f"Group reactions: {'ON' if s.get('group_reactions',False) else 'OFF'}", "gst:react"), Btn(f"Hide duplicates: {'ON' if s.get('hide_near_duplicates',False) else 'OFF'}", "gst:dupes")],
        [Btn(f"Private reactions: {'ON' if s.get('private_reactions',False) else 'OFF'}", "gst:privreact")],
        [Btn("‹ Settings", "st:refresh"), Btn("Close", "dx")]
    ]
    return text, rows


CUSTOMIZE = (
    "<b>Customize</b>\n\n"
    "<code>/setwelcome</code>  reply to a message to use it as the welcome text. "
    "You can use {name}, {mins}, and {series} (the old {films} placeholder also works).\n"
    "<code>/setabout</code>  same, for the About page.\n"
    "<code>/sethelp</code>  same, for the Help page (<code>/sethelp reset</code> restores default).\n"
    "<code>/setimage</code>  send a photo with this as its caption, or reply to a photo. "
    "Shown on the welcome screen. <code>/clearimage</code> removes it.\n"
    "<code>/setlinks</code>  reply to a message with one button per line: <code>Label | https://link</code>. "
    "<code>/clearlinks</code> removes them.\n"
    "<code>/setfooter</code>  text added under every file (reply to a message, or <code>/setfooter off</code>).\n"
    "<code>/setpicks Name</code>  rename the hand-picked list.\n"
    "<code>/preview</code>  see the welcome screen as users do.\n\n"
    "Add films to the hand-picked list with the <b>Hand-pick</b> button on any film page.")


SKIP_KINDS = {"u": ("unreadable", "Unreadable titles", "Files whose name gave no readable title."),
              "s": ("series", "Series", "Media whose filename does not identify a series show, season, and episode."),
              "l": ("lookalike", "Look-alikes", "Same film and exactly the same size as a copy already saved. The first copy is kept.")}
SKIP_PAGE = 8


def post_link(ch: int, mid: int) -> str | None:
    s = str(ch)
    return f"https://t.me/c/{s[4:]}/{mid}" if s.startswith("-100") and mid else None


def skipped_menu(counts: dict[str, int]) -> tuple[str, Rows]:
    text = "<b>Skipped files</b>\nFiles the bot saw but did not add. Tap a list to check them. Records are kept until you process or remove them."
    rows = [[Btn(f"{label} ({counts[kind]:,})", f"sk:{code}:0")] for code, (kind, label, _) in SKIP_KINDS.items()]
    return text, rows


def skip_list_screen(code: str, entries: list[dict], page: int, total: int) -> tuple[str, Rows]:
    """entries: {name, size, ch, mid, kept_name, kept_ch, kept_mid, kept_gone} for this page."""
    kind, label, blurb = SKIP_KINDS[code]
    pages = pages_of(total, SKIP_PAGE)
    page = min(max(page, 0), pages - 1)
    head = f"<b>{label}</b>  ({total:,})\n{blurb}\n"
    body: list[str] = []
    for i, e in enumerate(entries, start=page * SKIP_PAGE + 1):
        link = post_link(e["ch"], e["mid"])
        line = f"\n{i}. <code>{escape((e['name'] or '(no name)')[:55])}</code>"
        if e.get("size"):
            line += f" · {human_size(e['size'])}"
        if link:
            line += f'\n    <a href="{link}">open post</a>'
        else:
            line += f"\n    chat {e['ch']}, message {e['mid']}"
        if kind == "lookalike":
            if e.get("kept_gone"):
                line += "\n    kept copy has since been removed"
            else:
                klink = post_link(e.get("kept_ch", 0), e.get("kept_mid", 0))
                line += f"\n    kept: <code>{escape((e.get('kept_name') or '?')[:45])}</code>"
                if klink:
                    line += f' <a href="{klink}">open</a>'
        body.append(line)
    text = head
    for b in body:
        if len(text) + len(b) > 3800:
            text += "\n…"
            break
        text += b
    if not body:
        text += "\nNothing here."
    rows: Rows = []
    if pager(page, pages, f"sk:{code}"):
        rows.append(pager(page, pages, f"sk:{code}"))
    rows.append([Btn("Send full list (.txt)", f"skt:{code}")])
    rows.append([Btn("‹ Back", "sk:m")])
    return text, rows


MYLIST_PAGE = 6


def mylist_screen(films: list[tuple[str, str]], page: int, cap: int, requests: list[str], searches: int,
                  badge: str = "") -> tuple[str, Rows]:
    """films: (film id, label) of the watchlist; requests: the person's open request texts."""
    pages = pages_of(len(films), MYLIST_PAGE)
    page = min(max(page, 0), pages - 1)
    lines = [f"<b>My list</b>{badge}", "", f"<b>Watchlist</b>  ({len(films)} of {cap})"]
    lines.append("Tap a film to open it." if films else "Nothing saved yet. Open any film and tap Add to watchlist.")
    if requests:
        lines += ["", "<b>Your requests</b>"] + [f"• {escape(t)}" for t in requests]
        lines.append("I'll message you here when they're added.")
    lines += ["", f"You've searched {searches:,} time{'s' if searches != 1 else ''}."]
    rows: Rows = []
    for fid, label in films[page * MYLIST_PAGE:(page + 1) * MYLIST_PAGE]:
        rows.append([Btn(label[:40], f"f:{fid}"), Btn("Remove", f"ml:r:{fid}")])
    if pager(page, pages, "ml:p"):
        rows.append(pager(page, pages, "ml:p"))
    if films:
        rows.append([Btn("Shuffle", "ml:s")])
    for i, t in enumerate(requests):
        rows.append([Btn(f"Cancel request: {t[:24]}", f"ml:c:{i}")])
    rows.append([Btn("‹ Home", "nav:home")])
    return "\n".join(lines), rows


def daily_summary(day: str, d: dict, open_requests: list[dict], extra: list[str] | None = None) -> str:
    lines = [f"<b>Yesterday ({day})</b>",
             f"Active users: {d.get('u', 0):,}  (new: {d.get('n', 0):,})",
             f"Searches: {d.get('s', 0):,}  (no result: {d.get('m', 0):,})",
             f"Files sent: {d.get('f', 0):,}",
             f"New requests: {d.get('r', 0):,}",
             f"Problem reports: {d.get('p', 0):,}",
             f"Telegram Stars: {d.get('stars', 0):,} Stars across {d.get('payments', 0):,} payment(s)"]
    lines += extra or []
    if open_requests:
        lines += ["", "<b>Open requests</b>"] + [f"• <code>{escape(r['text'])}</code>  ({len(r['users'])})" for r in open_requests[:5]]
    return "\n".join(lines)


_OK_TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "a", "code", "pre", "blockquote"}


class _Clean(HTMLParser):
    """Keeps only the tags Telegram understands, closes anything left open, drops everything else."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.stack: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag not in _OK_TAGS:
            return
        if tag == "a":
            href = dict(attrs).get("href") or ""
            if not re.match(r"(?i)^(https?://|tg://|mailto:)", href):
                return
            self.out.append(f'<a href="{escape(href, quote=True)}">')
        else:
            self.out.append(f"<{tag}>")
        self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in self.stack:
            while self.stack:
                t = self.stack.pop()
                self.out.append(f"</{t}>")
                if t == tag:
                    break

    def handle_data(self, data):
        self.out.append(escape(data, quote=False))

    def close(self):
        super().close()
        while self.stack:
            self.out.append(f"</{self.stack.pop()}>")


def safe_html(text: str) -> str:
    """Admin-written text (welcome, about, footer): links, bold, italic and the like survive; anything
    Telegram can't show is removed and unclosed tags are closed, so a page can never break."""
    p = _Clean()
    p.feed(text or "")
    p.close()
    return "".join(p.out)


# ---------------------------------------------------------------- donate & perks
def contact_link(s: dict, fallback_user_id: int | None = None) -> str | None:
    """Where the Donate page's Contact button points: the /setcontact value, else the first admin's account."""
    raw = str(s.get("donate_contact") or "").strip()
    if raw:
        if raw.lower().startswith(("http://", "https://", "tg://")):
            return raw
        name = raw.lstrip("@").strip()
        if name:
            return f"https://t.me/{name}"
    return f"tg://user?id={int(fallback_user_id)}" if fallback_user_id else None


def donate_screen(s: dict, methods: list[dict], wall: list[str], contact_url: str | None = None) -> tuple[str, Rows]:
    text = (
        "<b>Thank you for supporting Exivum.</b>\n\n"
        "Hosting the bot, maintaining its database and expanding the series library all cost money. "
        "Contributions help keep the service running and make room for a larger, better-maintained collection.\n\n"
        "Depending on the amount and type of support, available benefits may include priority series requests, custom multi-title requests, a larger watchlist, "
        "a supporter badge, extended file availability, file messages without the standard footer, and—at the qualifying level—"
        "bypassing force-join requirements. Not every contribution includes every benefit.\n\n"
        "Thank you for considering a contribution, whatever amount is comfortable for you."
    )
    rows: Rows = []
    if s.get("stars_enabled", True):
        rows.append([Btn("⭐ Support with Telegram Stars", "dn:stars")])
    for i, m in enumerate(methods):
        title = m.get("title") or f"Method {i+1}"
        m_type = m.get("type", "")
        icon = "🏦 " if m_type == "bank" else ("🪙 " if m_type == "crypto" else "💳 ")
        rows.append([Btn(f"{icon}{title}", f"dn:m:{i}")])
    rows.append([Btn(f"🌟 Supporters Wall ({len(wall)})", "dn:wall")])
    rows.append([Btn("🧾 My donation claim", "dn:myclaim")])
    if contact_url:
        rows.append([Btn("💬 Contact me to donate another way", url=contact_url)])
    rows.append([Btn("‹ Home", "nav:home")])
    return text, rows


def _copyable_details(details: str) -> str:
    """Render each payment detail's value in Telegram's tap-to-copy monospace style."""
    lines = []
    for raw in (details or "").splitlines():
        line = raw.strip()
        if not line:
            lines.append("")
            continue
        if ":" in line:
            label, value = line.split(":", 1)
            value = value.strip()
            lines.append(f"<b>{escape(label.strip())}:</b> <code>{escape(value)}</code>" if value else f"<b>{escape(label.strip())}:</b>")
        else:
            lines.append(f"<code>{escape(line)}</code>")
    return "\n".join(lines)


def donate_method_screen(m: dict, method_index: int | None = None, uid: int | None = None) -> tuple[str, Rows]:
    title = m.get("title", "Donation Method")
    m_type = m.get("type", "")
    details = m.get("details", "")
    warn = ""
    if m_type == "crypto" and "BEP20" in details.upper():
        warn = "\n\n⚠️ <b>IMPORTANT:</b> Send via Binance Smart Chain (BEP20) only! Sending via any other network may result in permanent loss."
    user_id = f"\n\n<b>Your Telegram ID (tap to copy):</b> <code>{uid}</code>" if uid is not None else ""
    text = (
        f"<b>{escape(title)}</b>\n\n"
        f"{_copyable_details(details)}{warn}{user_id}\n\n"
        "After paying, tap the button below and send your receipt, transaction screenshot or reference. "
        "Your Telegram ID is shown above for your reference, but you do not need to send it separately; the bot attaches it to your claim automatically. "
        "You can contact the admin about the claim using the message button after you submit it."
    )
    claim_action = f"dn:claimidx:{method_index}" if method_index is not None else f"dn:claim:{m.get('title', 'donation')[:20]}"
    rows: Rows = [
        [Btn("✅ I've Donated (Submit Receipt)", claim_action)],
        [Btn("‹ All Methods", "dn:start")]
    ]
    return text, rows


def claim_admin_rows(cid: str) -> Rows:
    return [
        [Btn("Basic (30d)", f"clm:30:{cid}"), Btn("Full (60d)", f"clm:60:{cid}"), Btn("Full (90d)", f"clm:90:{cid}")],
        [Btn("✍️ Approve · custom days", f"clm:custom:{cid}")],
        [Btn("⭐ Approve + join bypass", f"clm:bypass:{cid}"), Btn("↩ Reply to donor", f"clm:reply:{cid}")],
        [Btn("❌ Decline", f"clm:dec:{cid}")]
    ]


def stars_screen(uid: int | None = None) -> tuple[str, Rows]:
    user_id = f"\n\n<b>Your Telegram ID (tap to copy):</b> <code>{uid}</code>" if uid is not None else ""
    text = (
        "⭐ <b>Support Exivum with Telegram Stars</b>\n\n"
        "Contributions help pay for hosting, database capacity and adding more series. Thank you for helping keep the library available.\n\n"
        "Choose one of the suggested amounts or enter your own amount. Your Telegram ID is shown below in case you need it when contacting the admin."
        f"{user_id}"
    )
    rows: Rows = [
        [Btn("⭐ 50 Stars", "dn:st:50"), Btn("⭐ 100 Stars", "dn:st:100")],
        [Btn("⭐ 250 Stars", "dn:st:250"), Btn("⭐ 500 Stars", "dn:st:500")],
        [Btn("✍️ Custom amount", "dn:stcustom")],
        [Btn("‹ Back", "dn:start")]
    ]
    return text, rows

def wall_screen(wall: list[str], page: int = 0) -> tuple[str, Rows]:
    page = max(0, min(page, pages_of(len(wall), 10) - 1))
    text = "🌟 <b>Supporters Wall</b>\n\nThank you to everyone supporting the library. These supporters have chosen to be recognised publicly.\n\n"
    if not wall:
        text += "<i>No supporters listed yet.</i>"
    else:
        text += "\n".join(f"• {escape(str(name)[:60])}" for name in wall[page*10:(page+1)*10])
    rows: Rows = pager(page, pages_of(len(wall), 10), "dn:wallpage")
    rows += [[Btn("Feature my name", "wall:opt:yes"), Btn("Remove my name", "wall:opt:no")],
             [Btn("‹ Back to Donate", "dn:start"), Btn("Home", "nav:home")]]
    return text, rows


# ---------------------------------------------------------------- demographics survey
SURVEY_COUNTRIES = [
    "India", "Nigeria", "Pakistan", "South Africa", "Indonesia", "Bangladesh", "Ghana"
]

ALL_COUNTRIES = [
    "Algeria", "Argentina", "Australia", "Bangladesh", "Brazil", "Canada", "Chile", "China", "Colombia",
    "Egypt", "Ethiopia", "France", "Germany", "Ghana", "India", "Indonesia", "Italy", "Jamaica", "Japan",
    "Kenya", "Malaysia", "Mexico", "Morocco", "Netherlands", "New Zealand", "Nigeria", "Pakistan",
    "Philippines", "Poland", "Russia", "Saudi Arabia", "Singapore", "South Africa", "South Korea", "Spain",
    "Tanzania", "Turkey", "Uganda", "Ukraine", "United Arab Emirates", "United Kingdom", "United States",
    "Vietnam", "Zimbabwe"
]


def survey_screen(step: int, extra: str = "") -> tuple[str, Rows]:
    if step == 0:
        text = (
            "📊 <b>Community Survey (1/4) — Gender</b>\n\n"
            "Help us understand our community to serve you better! Your answers are completely anonymous."
        )
        rows: Rows = [
            [Btn("Male", "sv:0:Male"), Btn("Female", "sv:0:Female")],
            [Btn("Prefer not to say", "sv:0:Prefer not to say")],
            [Btn("‹ Cancel", "nav:home")]
        ]
        return text, rows
    elif step == 1:
        text = "📊 <b>Community Survey (2/4) — Age Group</b>\n\nSelect your age range:"
        rows = [
            [Btn("Under 18", "sv:1:Under 18"), Btn("18–24", "sv:1:18-24")],
            [Btn("25–34", "sv:1:25-34"), Btn("35+", "sv:1:35+")],
            [Btn("Prefer not to say", "sv:1:Prefer not to say")]
        ]
        return text, rows
    elif step == 2:
        if extra.startswith("az:"):
            letter = extra.split("az:")[1].upper()
            cands = [c for c in ALL_COUNTRIES if c.upper().startswith(letter)]
            text = f"📊 <b>Community Survey (3/4) — Country ({letter})</b>\n\nSelect your country:"
            rows = []
            for i in range(0, len(cands), 2):
                pair = [Btn(c, f"sv:2:{c}") for c in cands[i:i + 2]]
                rows.append(pair)
            rows.append([Btn("‹ Common Countries", "sv:2:main")])
            return text, rows
        text = "📊 <b>Community Survey (3/4) — Country</b>\n\nWhere are you tuning in from?"
        rows = []
        for i in range(0, len(SURVEY_COUNTRIES), 2):
            rows.append([Btn(c, f"sv:2:{c}") for c in SURVEY_COUNTRIES[i:i + 2]])
        rows.append([Btn("🌍 Browse All Countries (A–Z)", "sv:2:az")])
        rows.append([Btn("Other / Prefer not to say", "sv:2:Other")])
        return text, rows
    elif step == 3:
        text = "📊 <b>Community Survey (4/4) — Discovery</b>\n\nHow did you discover Exivum?"
        rows = [
            [Btn("Telegram Search", "sv:3:Telegram Search")],
            [Btn("Friend / Word of Mouth", "sv:3:Friend")],
            [Btn("Telegram Channel / Group", "sv:3:Channel or Group")],
            [Btn("TikTok / Instagram / X", "sv:3:Social Media")],
            [Btn("Other", "sv:3:Other")]
        ]
        return text, rows
    else:
        text = (
            "✅ <b>Thank you for participating!</b>\n\n"
            "Your anonymous answers help us understand where to optimize server routes, what content to curate, "
            "and how to grow the series collection for you."
        )
        rows = [[Btn("‹ Home", "nav:home")]]
        return text, rows


def survey_az_buckets_screen() -> tuple[str, Rows]:
    text = "🌍 <b>Select Country First Letter:</b>"
    buckets = [
        ["A", "B", "C", "D"],
        ["E", "F", "G", "I"],
        ["J", "K", "M", "N"],
        ["P", "R", "S", "T"],
        ["U", "V", "Z"]
    ]
    rows: Rows = []
    for b_row in buckets:
        rows.append([Btn(letter, f"sv:2:az:{letter.lower()}") for letter in b_row])
    rows.append([Btn("‹ Back to Common Countries", "sv:2:main")])
    return text, rows


def survey_completed_screen() -> tuple[str, Rows]:
    text = (
        "✅ <b>Survey Already Completed</b>\n\n"
        "You have already shared your feedback! We record one submission per user to keep community statistics accurate.\n\n"
        "Thank you for helping us improve Exivum."
    )
    rows: Rows = [[Btn("‹ Home", "nav:home")]]
    return text, rows


def survey_closed_screen() -> tuple[str, Rows]:
    text = (
        "📊 <b>Community Survey Closed</b>\n\n"
        "The community survey is currently closed. Thank you for your interest!"
    )
    rows: Rows = [[Btn("‹ Home", "nav:home")]]
    return text, rows

