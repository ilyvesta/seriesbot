"""Federated whole-catalogue candidate graph; one batched release scan per shard.

Read only. Candidate generation uses title variants, exact yearless/dated names,
spacing, accents, one-edit spellings and contained/concatenated uploader affixes.
A pair's ranking is evidence, never permission to write or suppress results.
"""
import argparse,json,os,re,sys,unicodedata,hashlib
from pathlib import Path
from collections import defaultdict,Counter
from itertools import combinations
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.preview_year_consolidation import connect
from normalize import normalize

EP=re.compile(r'(?i)(?<![a-z0-9])s\d{1,3}[ ._-]*e\d{1,4}(?:(?:[ ._+\-]*e)\d{1,4})*')
TECH=re.compile(r'(?i)(?:^|[ ._(-])(?:\d{3,4}p|4k|x26[45]|h26[45]|hevc|web[ ._-]?(?:dl|rip)|blu[ ._-]?ray|hdtv|br|brrip|aac|ddp|nf|dsnp|internal|proper|remux|10bit|8bit|mkv|mp4)(?:[ ._)-]|$)')
GENERIC={'pilot','episode','special','finale','part','episode one','episode two','part one','part two'}
LOKI={"a5b23f338648","d00bb533731e","aab26bd0b450","1220cdabd945","5060d7f54530"}
def compact(s):
    return ''.join(c for c in unicodedata.normalize('NFKD',normalize(s)).casefold() if c.isalnum())
def stable(s):return int(hashlib.sha256(s.encode()).hexdigest()[:8],16)
def title_tail(name):
    m=EP.search(name or "")
    if not m:return ""
    t=re.sub(r'\.(?:mkv|mp4|avi|webm|mov)$','',name[m.end():],flags=re.I).strip(' ._-')
    t=TECH.split(t,maxsplit=1)[0];t=re.sub(r'\[[^\]]*\]|@\w+','',t)
    t=normalize(t)
    if len(t)<5 or t in GENERIC or re.fullmatch(r'(?:episode|part)?\s*\d+',t):return ""
    return t
def release(d):
    if d.get("adopted") or d.get("manual_title") or d.get("kind")!="episode" or d.get("special") or d.get("absolute") or d.get("part"):return None
    e=tuple(d.get("episodes") or []);s=d.get("season")
    if type(s) is not int or s<1 or not e or any(type(x) is not int or x<1 for x in e):return None
    size=int(d.get("size") or 0)
    ext=str(d.get("ext") or "").casefold().lstrip(".")
    if size<1024*1024 or ext not in ("mkv","mp4","avi","webm","mov"):return None
    q=(str(d.get("resolution") or ""),str(d.get("codec") or ""),str(d.get("source") or ""))
    tail=title_tail(d.get("name") or "")
    return (s,e,size,ext),q,tail
def compatible(a,b):
    return all(not x or not y or x==y for x,y in zip(a,b))
def load_shows(dbs):
    out={};bad=set()
    for db in dbs:
        for d in db.series_shows.find({},{"title":1,"year":1,"count":1,"manual_title":1},batch_size=1000):
            if d["_id"] in out:bad.add(d["_id"])
            if isinstance(d.get("title"),str) and d.get("count",0)>0:out[d["_id"]]=d
    for x in bad:out.pop(x,None)
    return out,len(bad)
def candidate_pairs(shows,seed):
    ix=defaultdict(list)
    for k,d in shows.items():
        x=compact(d["title"])
        if x:ix[x].append(k)
    edges=defaultdict(set);affixes=defaultdict(set);wide=0
    def add(a,b,kind):
        if a==b or (a in LOKI and b in LOKI):return
        if shows[a].get("count",0)>shows[b].get("count",0) or (shows[a]["count"]==shows[b]["count"] and a>b):a,b=b,a
        edges[(a,b)].add(kind)
    for x,ids in ix.items():
        if len(ids)<=30:
            for a,b in combinations(ids,2):add(a,b,"compact_title")
        else:wide+=1
    # Insertion, deletion, substitution candidates via shared delete keys.
    deleted=defaultdict(set)
    for x in ix:
        if 5<=len(x)<=90:
            for j in range(len(x)):deleted[x[:j]+x[j+1:]].add(x)
    for k,keys in deleted.items():
        if k in ix:keys.add(k)
        if len(keys)>25:wide+=1;continue
        for x,y in combinations(sorted(keys),2):
            if abs(len(x)-len(y))>1:continue
            if len(x)==len(y) and sum(a!=b for a,b in zip(x,y))!=1:continue
            if len(ix[x])*len(ix[y])>60:wide+=1;continue
            for a in ix[x]:
                for b in ix[y]:add(a,b,"one_edit")
    # Detect affixes even when concatenated, e.g. MzoneLoki.
    for x,ids in ix.items():
        if len(x)<7:continue
        for n in range(3,min(25,len(x)-3)):
            for base,aff,side in ((x[n:],x[:n],"prefix"),(x[:-n],x[-n:],"suffix")):
                if len(base)<4 or base not in ix or len(ids)*len(ix[base])>60:continue
                for a in ids:
                    for b in ix[base]:
                        if shows[a]["count"]<=max(shows[b]["count"],3):
                            add(a,b,"affix_"+side+":"+aff)
                            affixes[(side,aff)].add(base)
    return edges,affixes,wide
def read_evidence(dbs,ids,shows):
    sigs=defaultdict(lambda:defaultdict(list));names=defaultdict(set);seen=Counter();scanned=0
    ids=sorted(ids)
    for i in range(0,len(ids),250):
        for db in dbs:
            cursor=db.series_files.find({"sid":{"$in":ids[i:i+250]}},{"sid":1,"season":1,"episodes":1,"size":1,"ext":1,"kind":1,"resolution":1,"codec":1,"source":1,"name":1,"special":1,"absolute":1,"part":1,"adopted":1,"manual_title":1},batch_size=1000)
            for d in cursor:
                scanned+=1;a=d["sid"];seen[a]+=1
                # Bounded representative evidence per identity; never claim
                # exhaustiveness when a large identity was sampled.
                if seen[a]>1200:continue
                f=release(d)
                if not f:continue
                sig,q,tail=f
                if len(sigs[a][sig])<8:sigs[a][sig].append((q,tail))
                if tail:names[a].add((sig[0],sig[1],tail))
    return sigs,names,seen,scanned
def evaluate(a,b,kinds,shows,seed,sigs,names,seen,manual):
    x,y=shows[a],shows[b];shared=set(sigs[a])&set(sigs[b])
    verified=[]
    for key in shared:
        if any(compatible(q,r) and (not t or not u or t==u) for q,t in sigs[a][key] for r,u in sigs[b][key]):verified.append(key)
    slots={(s,e) for s,e,_,_ in verified}
    title_matches=names[a]&names[b]
    named_slots={(s,e) for s,e,_ in title_matches}
    ma,mb=seed.get(a,{}).get("tmdb"),seed.get(b,{}).get("tmdb")
    if x.get("manual_title") or y.get("manual_title") or a in manual or b in manual:status="manual_hold"
    elif ma and mb and ma!=mb:status="metadata_production_conflict"
    elif x.get("year") and y.get("year") and x["year"]!=y["year"]:status="different_year_review"
    elif len(slots)>=2:status="strong_release_candidate"
    elif len(named_slots)>=2:status="named_episode_candidate"
    elif verified and min(x["count"],y["count"])==1 and any(k.startswith("affix_") or k=="compact_title" for k in kinds):status="single_file_release_candidate"
    elif verified or named_slots:status="limited_evidence"
    else:status="no_release_evidence"
    return {"source":a,"target":b,"source_title":x["title"],"target_title":y["title"],"source_year":x.get("year"),"target_year":y.get("year"),"source_count":x["count"],"target_count":y["count"],"source_tmdb":ma,"target_tmdb":mb,"reasons":sorted(kinds),"status":status,"matched_release_fingerprints":len(verified),"matched_episode_slots":len(slots),"matched_named_slots":len(named_slots),"source_sampled":seen[a]>1200,"target_sampled":seen[b]>1200}
def main():
    p=argparse.ArgumentParser();p.add_argument("--shard",type=int,required=True);p.add_argument("--shards",type=int,default=4);args=p.parse_args()
    assert 0<=args.shard<args.shards
    dbs=connect()
    try:
        seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
        shows,bad=load_shows(dbs);edges,affixes,wide=candidate_pairs(shows,seed)
        selected=[(a,b,k) for (a,b),k in edges.items() if stable(a)%args.shards==args.shard]
        ids={x for a,b,_ in selected for x in (a,b)}
        manual={x for db in dbs for x in ((db.settings.find_one({"_id":"main"},{"manual_title_overrides":1}) or {}).get("manual_title_overrides") or {})}
        print("GRAPH_AUDIT_PLAN",json.dumps({"identities":len(shows),"duplicate_physical_ids":bad,"candidate_pairs_total":len(edges),"shard_pairs":len(selected),"file_identity_count":len(ids),"overlarge_candidate_buckets":wide}),flush=True)
        sigs,names,seen,scanned=read_evidence(dbs,ids,shows)
        results=[evaluate(a,b,k,shows,seed,sigs,names,seen,manual) for a,b,k in selected]
        ranks={"strong_release_candidate":0,"single_file_release_candidate":1,"named_episode_candidate":2,"limited_evidence":3}
        results.sort(key=lambda x:(ranks.get(x["status"],9),-x["matched_episode_slots"],-x["matched_named_slots"],-x["matched_release_fingerprints"],x["source"]))
        counts=Counter(x["status"] for x in results)
        # Rank recurring affix tokens by independently matched pairs, not raw
        # title frequency alone; these may later inform parser rules.
        evidence=defaultdict(set)
        for x in results:
            if x["status"] not in ("strong_release_candidate","single_file_release_candidate","named_episode_candidate"):continue
            for r in x["reasons"]:
                if r.startswith("affix_"):evidence[r].add((x["source"],x["target"]))
        affix_report=[{"reason":k,"matched_pairs":len(v)} for k,v in sorted(evidence.items(),key=lambda x:-len(x[1]))]
        summary={"shard":args.shard,"shards":args.shards,"identities":len(shows),"candidate_pairs_total":len(edges),"reviewed":len(results),"statuses":dict(counts),"file_records_read":scanned,"sample_limit_per_identity":1200,"database_writes":0,"overlarge_candidate_buckets":wide,"affix_evidence":affix_report}
        out=Path("graph-audit");out.mkdir(exist_ok=True)
        (out/"summary.json").write_text(json.dumps(summary,indent=2))
        (out/"ranked-candidates.json").write_text(json.dumps(results,ensure_ascii=False,indent=2))
        for x in [x for x in results if x["status"] in ranks][:30]:print("GRAPH_CANDIDATE",json.dumps(x,ensure_ascii=False),flush=True)
        print("GRAPH_AUDIT_COMPLETE",json.dumps(summary),flush=True)
    finally:
        for db in dbs:db.client.close()
if __name__=="__main__":main()
