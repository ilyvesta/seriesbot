"""Exact, bounded episode selections shared by digest and search."""
import re
MAX_EPISODES=100
PIECE=r"E?\d{1,4}(?:\s*[-–—]\s*E?\d{1,4})?"
def expand(spec):
    out=set()
    for part in spec.split(","):
        m=re.fullmatch(r"\s*E?(\d{1,4})(?:\s*[-–—]\s*E?(\d{1,4}))?\s*",part,re.I)
        if not m:raise ValueError("Invalid episode selection")
        lo=int(m[1]);hi=int(m[2] or m[1])
        if not 1<=lo<=hi<=9999 or hi-lo+1>MAX_EPISODES:raise ValueError("Invalid or oversized episode range")
        out.update(range(lo,hi+1))
        if len(out)>MAX_EPISODES:raise ValueError("Select at most 100 episodes")
    return tuple(sorted(out))
def compact(nums):
    vals=sorted(set(nums))
    if not vals:return ""
    parts=[];lo=hi=vals[0]
    for n in vals[1:]:
        if n==hi+1:hi=n;continue
        parts.append(f"E{lo:02d}"+(f"-E{hi:02d}" if hi!=lo else ""));lo=hi=n
    parts.append(f"E{lo:02d}"+(f"-E{hi:02d}" if hi!=lo else ""))
    return ",".join(parts)
def parse_selection(query):
    """None for ordinary searches; error for malformed explicit ranges.
    An explicit year may precede the selection or follow it in parentheses."""
    q=re.sub(r"(?i)\b(?:2160p|1440p|1080p|720p|576p|480p|360p|240p|4k|x265|x264|hevc|avc)\b"," ",str(query)).strip()
    m=re.search(r"(?i)(?:^|[\s._])S(\d{1,2})[\s._-]*E(\d{1,4})(.*)$",q)
    if not m:return None
    tail=m[3].strip();year=None
    y=re.search(r"\s+\(((?:19|20)\d{2})\)\s*$",tail)
    if y:year=int(y[1]);tail=tail[:y.start()].strip()
    if not tail or tail[0] not in "-–—,":return None
    title=q[:m.start()].strip(" ._-")
    y=re.search(r"\s+\(((?:19|20)\d{2})\)$",title)
    if y:
        if year and year!=int(y[1]):raise ValueError("Conflicting years")
        year=int(y[1]);title=title[:y.start()].strip()
    if not title:raise ValueError("Include a series title")
    return title,int(m[1]),expand("E"+m[2]+tail),year
def bounded_summary(bits,limit=160):
    """Never truncate an episode number/range into a different valid number."""
    parts=[]
    for bit in bits:
        if len(bit)>limit:
            m=re.match(r"^(S\d{1,2}|Eps|\d{4}):",bit)
            bit=(m[1]+": Multiple episodes") if m else "Multiple updates"
        parts.append(bit)
    # Keep the latest complete parts; omitted detail must not imply missing
    # episodes. Numbered summaries can fall back to season-only safely.
    while len(" · ".join(parts))>limit and len(parts)>1:parts.pop(0)
    return " · ".join(parts)

def digest_suffix(summary):
    """Only emit precise, parseable selections. A complete pack wins."""
    options={}
    for part in str(summary or "").split(" · "):
        pack=re.fullmatch(r"S(\d{1,2}) Pack",part)
        if pack:options[int(pack[1])]=None;continue
        m=re.fullmatch(r"S(\d{1,2}): (.+)",part)
        if m:
            s=int(m[1])
            if s in options and options[s] is None:continue
            try:nums=expand(m[2]);options[s]=tuple(sorted(set(options.get(s,()))|set(nums)))
            except ValueError:options[s]=None
        else:
            m=re.fullmatch(r"Eps: (E\d{1,4})",part)
            if m and not options:options[-1]=expand(m[1])
    if not options:return ""
    s=max(options);nums=options[s]
    if s==-1:return compact(nums) if nums else ""
    suffix=compact(nums) if nums and len(nums)<=MAX_EPISODES else ""
    return f"S{s:02d}"+(suffix if len(suffix)<=80 else "")
