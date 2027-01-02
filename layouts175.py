"""Narrow filename layouts established by the two-cluster catalogue audit.

Rules are anchored to a distinctive format, not a global word blacklist.
No I/O. Unknown layouts continue through the existing parser.
"""
from __future__ import annotations
import re
from dataclasses import dataclass

SEP = r'[ ._-]+'
VIDEO = r'\.(?:mkv|mp4|avi|flv|webm|mov|ts)(?:\.(?:mkv|mp4|avi))?$'
NEW_RULES = frozenset({'numbered_eng_sub','fanszz_double','thai_finale','episode_title_family',
    'british_series','advance_bravely_export','contextual_promo','explicit_episode_range',
    'lettered_episode','absolute_known_title','glued_episode_quality','reversed_season_episode','av_anime_episode',
    'itou_collection','scums_wish_upload','number_of_total','thai_episode_first','repeated_episode_labels','dp_episode_title','audited_export_prefix','video_dimensions','wwf_dated_export','mst3k_episode_film_year'})
# These are safe for moving numbering only in the precise layouts below.
SKIP_RULES = NEW_RULES - {'contextual_promo','episode_title_family','wwf_dated_export','video_dimensions','mst3k_episode_film_year'}
PATTERN = r'(?i)(?:^\d{1,4}[ ._-]+ENG[ ._-]*SUB|^\[\w+\]\s*E\d+\s+E\d+|@THLakorn|^Bob[ ._-]+Ross[ ._-]+|Class[ ._-]+of[ ._-]+the[ ._-]+Titans|Red[ ._-]+Shoe[ ._-]+Diaries|Ozark|Bandish[ ._-]+Bandits|Hamish[ ._-]+Macbeth|(?:My[ ._-]+Family|There[ ._-]+She[ ._-]+Goes|Our[ ._-]+Girl)|English[ ._-]+subtitles[ ._-]+Advance|^Watch[ ._-]+Latest|^Weekly[ ._-]+Reliv|^Latest[ ._-]+|^Video[ ._-]+|Lordshiptv|drakor[._ ]id|\bS\d+E\d+[a-d](?=[ ._-])|\bS\d+E\d+(?:2160|1080|720|540|480|360)p|\b(?:Dragon[ ._-]+Ball[ ._-]+Z|Running[ ._-]+Man|Monster|Black[ ._-]+Bullet)[ ._-]+\d+|^YEMIN\d+|Itou[ ._-]+Junji|^@ADrama_Lovers[._ -]+EP\d+|\d+[ ._-]+of[ ._-]+\d+|^\[ΛV\]|^\[MV\]|^\w{1,20}[._ -]+hls[-_]\d+|^IMG[_-]\d+|^video[_-]\d{4}-\d{2}-\d{2}|^\[TH\]|\bE\d+\.?(?:END|FINALE)\b)'
PATTERN += r'|^MST3K[ ._-]+S\d{1,2}E\d{1,4}[ ._-]+|^WWF[ ._-]+Monday[ ._-]+Night[ ._-]+Raw[ ._-]+[0-9]{2}[ ._-]+[0-9]{2}[ ._-]+[0-9]{2}|[ ._-]Season[ ._-]+\d{1,2}[ ._-]+Episode[ ._-]+\d{1,4}[ ._-]+S\d{1,2}E\d{1,4}|^Copy[ ._-]+of[ ._-]+|^None[ ._-]+WWE[ ._-]+|^Chutti[ ._-]+TVDRAGON[ ._-]+BALL[ ._-]+Z|^@ADrama_Lovers[ ._-]+S\d{1,2}EP?\d{1,4}[ ._-]+D[ ._-]+P[ ._-]+2021|(?:1920|1440|1280|3840)[ ._-]*[x×][ ._-]*(?:1080|720|2160)(?=[ ._-])'
PATTERN += r'|^Toonworld4all[ ._-]+|^Tamil[ ._-]+Cartoons[ ._-]+Rare[ ._-]+|^Chutti[ ._-]+TV[ ._-]+|^@Irfan[ ._-]+Ali[ ._-]+786[ ._-]+|Netflix[ ._-]+seriesbu|@Fanszz(?:EX)?\s+CV|~\s*(?:CV|CheekY)\s*~'

@dataclass(frozen=True)
class Layout:
    title: str
    season: int
    episodes: tuple[int,...]
    rule: str
    year: int|None=None
    part: int|None=None
    ep_title: str=''
    subtitle: bool=False
    # Only rules with full raw title evidence can be used without a catalogue match.
    require_parent: bool=False


def stem(name):
    return re.sub(VIDEO,'',name,flags=re.I)

def clean(s):
    return re.sub(r'\s+',' ',s.replace('_',' ').replace('.',' ')).strip(' -–—:|,')

def title_year(s):
    s=clean(s)
    m=re.search(r'\s*\(?(19\d{2}|20\d{2})\)?$',s)
    return (s[:m.start()].strip(' -()'),int(m[1])) if m and s[:m.start()].strip() else (s,None)

def opaque(name):
    return bool(re.fullmatch(r'(?i)(?:(?:[a-z]{1,12}\d{1,4}|\d{1,4})[._ -]+hls[-_]\d+|(?:IMG|VID|DSC|MOV)[_-]\d{8}[_-]\d{6}(?:[_-]\d+)?|video[_-]\d{4}-\d{2}-\d{2}[_-]\d{2}-\d{2}-\d{2})',stem(name)))

def parse_layout(name):
    if not re.search(VIDEO,name,re.I): return None
    s=stem(name).strip()
    def out(t,season,eps,rule,**kw):
        t,y=title_year(t)
        if not t or len(t)>110 or not re.search(r'[^\W\d_]',t): return None
        if not eps or any(not 0<=e<=9999 for e in eps): return None
        return Layout(t,int(season),tuple(eps),rule,year=kw.pop('year',y),**kw)
    # This exact MST3K episode layout contains the featured film's release
    # year after its episode title. It is not the television show's year.
    m=re.fullmatch(r'(?i)MST3K[ ._-]+S(\d{1,2})E(\d{1,4})[ ._-]+(.+?)\s*\((?:19|20)\d{2}\)',s)
    if m and 0<=int(m[1])<=13 and (int(m[2])>0 or int(m[1])==0):
        return out('MST3K',int(m[1]),[int(m[2])],'mst3k_episode_film_year',require_parent=True,ep_title=clean(s[m.start(3):]))
    # Duplicate season/episode labels in an observed television export.
    # Require the two explicit labels to agree; the words between them are
    # metadata, not a second show identity.
    m=re.match(r'(?i)^(.+?)(?:[ ._-]+S(\d{1,2}))?[ ._-]+Season[ ._-]+(\d{1,2})[ ._-]+Episode[ ._-]+(\d{1,4})[ ._-]+S(\d{1,2})E(\d{1,4})(?=[ ._-]|$)',s)
    if m and int(m[3])==int(m[5]) and int(m[4])==int(m[6]) and (m[2] is None or int(m[2])==int(m[3])):
        return out(m[1],m[3],[int(m[4])],'repeated_episode_labels')
    # The uploader puts the season/episode before D.P.'s title/year and
    # appends the episode name. Only this observed production is recognized.
    m=re.match(r'(?i)^@ADrama_Lovers[ ._-]+S(\d{1,2})EP?(\d{1,4})[ ._-]+D[ ._-]+P[ ._-]+2021[ ._-]+(.+?)[ ._-]+(?:\d{3,4}p|[xh]26[45]|HDTV|WEB[ ._-]?DL)(?=[ ._-]|$)',s)
    if m:
        return out('D.P.',m[1],[int(m[2])],'dp_episode_title',year=2021,ep_title=clean(m[3]),require_parent=True)
    # Exact reviewed export/uploader conventions; ordinary title words and
    # abbreviations are never global promo tokens. Keep a unique live parent.
    m=re.fullmatch(r'(?i)S(\d{1,2})[ ._-]*E(\d{1,4})[ ._-]+(.+?)[ ._-]+Netflix[ ._-]+seriesbu',s)
    if m: return out(m[3],m[1],[int(m[2])],'contextual_promo',require_parent=True)
    m=re.match(r'(?i)^(?:Toonworld4all|Tamil[ ._-]+Cartoons[ ._-]+Rare|Chutti[ ._-]+TV|@Irfan[ ._-]+Ali[ ._-]+786)[ ._-]+(.+?)[ ._-]+S(\d{1,2})[ ._-]*E(\d{1,4})(?=[ ._-]|$)',s)
    if m and len(re.findall(r'(?i)S\d{1,2}[ ._-]*E\d{1,4}',s))==1 and not re.search(r'(?i)S\d{1,2}[ ._-]*E\d{1,4}[ ._-]*(?:[-–]\s*\d|E\d|to[ ._-]+\d)',s):
        return out(m[1],m[2],[int(m[3])],'contextual_promo',require_parent=True)
    m=re.fullmatch(r'(?i)\[(?:KR|CH|JP|TH|THL|CN|TW|YDF|VAR)\]\s*E(\d{1,4})[ ._-]+(.+?)\s+(?:@Fanszz(?:EX)?\s+(?:~\s*(?:CV|CheekY)\s*~|CV)|~\s*CheekY\s*~)',s)
    if m and not re.search(r'(?i)(?:^E\d+\b|\b(?:END|FINALE|SPECIAL|PART)\b|\d{3,4}p|[xh]26[45])',m[2]):
        return out(m[2],0,[int(m[1])],'contextual_promo',require_parent=True)
    # Initial list position can disagree with explicit episode marker.
    m=re.match(r'(?i)^\d{1,4}'+SEP+r'ENG[ ._-]*SUB'+SEP+r'(.+?)'+SEP+r'EP[ ._-]*0*(\d{1,4})(?=[ ._-]|$)',s)
    if m: return out(m[1],0,[int(m[2])],'numbered_eng_sub',subtitle=True)
    m=re.fullmatch(r'(?i)\[(?:KR|CH|TH|CN|JP|TW|VAR)\]\s*E0*(\d{1,4})[ ._-]+E0*(\d{1,4})[ ._-]+(.+?)\s+@(?:Fanszz(?:EX)?|Kpopella)\s*',s)
    if m and int(m[2])==int(m[1])+1:
        t=re.sub(r'(?i)\s*\(?(?:FINALE|END)\)?$','',m[3]).strip()
        return out(t,0,[int(m[1]),int(m[2])],'fanszz_double')
    m=re.fullmatch(r'(?i)\[TH\]\s*E0*(\d{1,4})[ ._-]+(.+?)\s+@THLakorn\s*',s)
    if m and not re.search(r'(?i)(?:^|[ ._-])(?:\d{3,4}p|[xh]26[45]|HEVC|WEB|HDTV|BluRay|CV|MS|MY)(?=[ ._-]|$)',m[2]):
        t=m[2]; old=t
        # Only explicit uppercase completion markers in the observed upload
        # convention, not ordinary title words like "The End".
        t=re.sub(r'^END[ ._-]+(?!(?:OF|GAME)\b)', '', t)
        t=re.sub(r'\s+END(?=\s+(?:19|20)\d{2}$|$)', '', t) if not re.search(r'(?i)\b(?:the|platinum|dead) end$',t) else t
        return out(t,0,[int(m[1])],'thai_finale' if t!=old else 'thai_episode_first')
    # Specific recurring export families. The season and episode come from
    # explicit markers, NOT from the episode title or download format ID.
    m=re.fullmatch(r'(?i)Bob Ross\s*[-–]\s*(.+?)\s*\(Season\s+(\d{1,2})\s+Episode\s+(\d{1,3})\)',s)
    if m: return out('The Joy of Painting',m[2],[int(m[3])],'episode_title_family',ep_title=m[1])
    m=re.match(r'(?i)^(Class[ ._-]+of[ ._-]+the[ ._-]+Titans|Superbook)[ ._-]+(.+?)[ ._-]+(?:S(\d{1,2})[ ._-]*E(\d{1,3})|Season[ ._-]+(\d{1,2})[ ._-]+Episode[ ._-]+(\d{1,3}))(?=[ ._-]|$)',s)
    if m: return out(m[1],m[3] or m[5],[int(m[4] or m[6])],'episode_title_family',ep_title=clean(m[2]),require_parent=True)
    m=re.match(r'(?i)^S(\d{1,2})[ ._-]*EP?(\d{1,3})[ ._-]+(Red[ ._-]+Shoe[ ._-]+Diaries)[ ._-]+(.+?)\s*@raremoviesHD$',s)
    if m: return out(m[3],m[1],[int(m[2])],'episode_title_family',ep_title=clean(m[4]))
    m=re.fullmatch(r'(?i)\[S(\d{1,2})[ ._-]*Ep(\d{1,3})\]\s*(Ozark|Bandish Bandits)\s*[-–]\s*(.+)',s)
    if m: return out(m[3],m[1],[int(m[2])],'episode_title_family',ep_title=m[4],require_parent=True)
    m=re.match(r'(?i)^(My[ ._-]+Family|There[ ._-]+She[ ._-]+Goes|Our[ ._-]+Girl)[ ,._-]+Series[ ._-]+(\d{1,2})[ ,._-]+0*(\d{1,3})(?=[ ._-]|$)(.*)',s)
    if m:
        ep=int(m[3]); tail=clean(m[4]); explicit=re.match(r'(?i)^Episode\s+(\d+)',tail)
        if explicit and int(explicit[1])!=ep: return None
        return out(m[1],m[2],[ep],'british_series',require_parent=True)
    m=re.fullmatch(r'(?i)[_. -]*English[_. -]+subtitles[_. -]+Advance[_. -]+Bravely[_. -]+盛势[_. -]+0*(\d{1,3})\.(?:134|135|136|137|244)',s)
    if m: return out('Advance Bravely',0,[int(m[1])],'advance_bravely_export',subtitle=True)
    m=re.match(r'(?i)^(?:Watch[ ._-]+Latest|Latest)[ ._-]+(.+?)[ ._-]+Episode[ ._-]+(\d{1,4})[ ._-]+Online(?:[ ._-]|$)',s)
    if m: return out(m[1],0,[int(m[2])],'contextual_promo',require_parent=True)
    # Weekly compilations are not necessarily full episodes. Hold for review.
    m=re.match(r'(?i)^Video[ ._-]+(.+?)[ ._-]+[-–]?[ ._-]*Episode[ ._-]+(\d{1,4})(?:\s*\(REPLACE\))?(?:[ ._-]|$)',s)
    if m: return out(m[1],0,[int(m[2])],'contextual_promo',require_parent=True)
    m=re.match(r'(?i)^(.+?)[ ._-]+Lordshiptv[ ._-]+S(\d{1,2})E(\d{1,4})(?=[ ._-]|$)',s)
    if m: return out(m[1],m[2],[int(m[3])],'contextual_promo',require_parent=True)
    m=re.match(r'(?i)^drakor[._ ]id[._ ](?:360|480|540|720)p[._ ](?:\d{3,6}[._ ])?(.+?)[._ ](?:E|Episode)[._ ]*0*(\d{1,4})(?=[._ ]|$)',s)
    if m: return out(m[1],0,[int(m[2])],'contextual_promo',require_parent=True)
    m=re.match(r'(?i)^(.+?)[ ._-]+Episodes?[ ._-]+(\d{1,4})[ ._-]+(?:to|through)[ ._-]+(\d{1,4})(?=[ ._-]|$)',s)
    if m and not re.match(r'(?i)^Weekly[ ._-]+Reliv',s) and 0<int(m[3])-int(m[2])<=30:
        return out(m[1],0,range(int(m[2]),int(m[3])+1),'explicit_episode_range',require_parent=True)
    # Require exactly one season+episode marker: crossovers must not be moved.
    markers=re.findall(r'(?i)S\d{1,2}[ ._-]*E\d{1,4}',s)
    m=re.match(r'(?i)^(.+?)[ ._-]+S(\d{1,2})[ ._-]*E(\d{1,4})([a-d])(?=[ ._-]|$)(.*)',s)
    if m and len(markers)==1:
        return out(m[1],m[2],[int(m[3])],'lettered_episode',part=ord(m[4].lower())-96,require_parent=True)
    # Explicit known anime/long-running series; generic numeric titles are not inferred.
    m=re.match(r'(?i)^(Dragon[ ._-]+Ball[ ._-]+Z|Running[ ._-]+Man|Monster|Black[ ._-]+Bullet)[ ._-]+0*(\d{1,4})(?=[ ._-]|$)(.*)',s)
    if m and 0<int(m[2])<1900 and not re.match(r'(?i)^(?:19|20)\d{2}$',m[2]) and not re.search(r'(?i)\b(?:movie|special|ova|oad|collection|part)\b',clean(m[3])):
        return out(m[1],0,[int(m[2])],'absolute_known_title',require_parent=True)
    m=re.fullmatch(r'(?i)YEMIN0*(\d{1,4})',s)
    if m and 0<int(m[1])<1900: return out('Yemin',0,[int(m[1])],'absolute_known_title',require_parent=True)
    m=re.match(r'(?i)^(.+?)[ ._-]+S(\d{1,2})[ ._-]*E(\d{1,3}?)(2160|1440|1080|720|576|540|480|360)p(?=[ ._-]|$)',s)
    if m: return out(m[1],m[2],[int(m[3])],'glued_episode_quality',require_parent=True)
    # Verified AV uploader convention: the episode AND season are explicit,
    # and two trailing bracketed fields delimit the entire show title.
    # Unlike the older loose layout, a new show does not require a parent.
    # Reject conflicting markers and bonus/compilation labels.
    m=re.fullmatch(r'(?i)\[ΛV\]\s*Ep-(\d{1,3})\s+S(\d{1,2})\s+([^\[\]@]+?)\s+\[(?:Sub|Dub|Dual)\]\s+\[(?:360|480|540|720|1080|2160)p\]',s)
    if m and int(m[1])>0 and int(m[2])>0 and not re.search(r'(?i)\b(?:S\d+|E(?:p)?[- ]*\d+|Season\s+\d+|Episode\s+\d+|Movie|OVA|OAD|Special|Trailer|Preview|Batch|Complete|Part\s+\d+)\b',m[3]):
        t=clean(m[3])
        if t.casefold()=='dragon ball beerus':
            t='Dragon Ball Super: Beerus'
        return out(t,m[2],[int(m[1])],'av_anime_episode')
    m=re.match(r'(?i)^\[ΛV\]\s*Ep[- ._]*0*(\d{1,3})[ ._-]+S(\d{1,2})[ ._-]+([^\[]+)',s)
    if m: return out(m[3],m[2],[int(m[1])],'reversed_season_episode',require_parent=True)
    m=re.fullmatch(r'(?i)\[Anime Time\]\s*Itou Junji Collection\s*-\s*0*(\d{1,3})',s)
    if m: return out('Itou Junji Collection',0,[int(m[1])],'itou_collection')
    m=re.fullmatch(r"(?i)@ADrama_Lovers[._ -]+EP0*(\d{1,3})[._ -]+Scums[._ -]+Wish[._ -]+2017[._ -]+.*",s)
    if m: return out("Scum's Wish",0,[int(m[1])],'scums_wish_upload',year=2017)
    # Number of total, only where an explicit non-abbreviated parent is verified later.
    m=re.match(r'(?i)^@findccbot\s+(TL OF BL)\s+(\d{1,3})\s+of\s+(\d{1,3})(?=\s|$)',s)
    if m and 0<int(m[2])<=int(m[3]) and int(m[3])==50:
        return out(m[1],0,[int(m[2])],'number_of_total',require_parent=True)
    return None
