#!/usr/bin/env python3
"""Second-stage read-only singleton evidence audit. No repair writes.
Parent hints are search seeds, never sufficient for a file move.
TVmaze data: https://www.tvmaze.com/api (CC BY-SA); TMDB episode metadata.
"""
from collections import Counter, defaultdict
from pathlib import Path
import json, os, re, sys, time, urllib.request, urllib.parse, urllib.error
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import MongoClient
from normalize import normalize, core_key
from tools.identity_audit import TMDB, episode_evidence
from tools.singleton_audit import leading, LEAD, TECH, chunks, LOCAL_ALIASES
from series_parse import parse_series

# Reviewed reverse-title seeds; every file still requires its own metadata match.
# Language is a metadata lookup hint, not a change to the file's language.
A=-1004363838987; B=-1002019316808; C=-1002351756007
HINTS=[
(A,8619,8673,"The Boondocks","en-US"),(A,10327,10362,"Rick and Morty","en-US"),
(A,19486,19577,"Orange Is the New Black","es-ES"),(A,19580,19589,"Motherland: Fort Salem","en-US"),
(A,19590,19632,"Wynonna Earp","es-ES"),(A,19637,19685,"Orphan Black","es-ES"),
(A,19686,19709,"Sense8","es-ES"),(A,19716,19789,"Lost Girl","en-US"),
(A,21036,21057,"The World at War","en-US"),(A,88452,88549,"M*A*S*H","en-US"),
(A,100292,101502,"Kenan & Kel","en-US"),(A,162211,162252,"Lost in Space","en-US"),
(A,172697,172774,"Prison Break","en-US"),(A,341819,341876,"Chilly Willy","en-US"),
(A,362857,362859,"Kiff","en-US"),(A,363260,363274,"Kiff","en-US"),
(A,364088,364096,"Hailey's On It!","en-US"),(A,373985,374403,"Batwheels","en-US"),
(A,378524,378596,"Digby Dragon","en-US"),(A,378899,378936,"Breadwinners","en-US"),
(A,378940,379057,"Taz-Mania","en-US"),(A,379060,379087,"Bugs Bunny Builders","en-US"),
(A,379096,379134,"Breadwinners","en-US"),(A,380502,380542,"Kamp Koral: SpongeBob's Under Years","en-US"),
(A,380573,380589,"Bunsen Is a Beast","en-US"),(A,380644,380661,"The Patrick Star Show","en-US"),
(A,381162,381271,"Dino Ranch","en-US"),(A,381895,381970,"Planet Sheen","en-US"),
(A,381973,381999,"Insectibles","en-US"),(A,384012,384020,"Hailey's On It!","en-US"),
(A,384025,384157,"Marvel's Spidey and His Amazing Friends","en-US"),
(A,384160,384208,"Firebuds","en-US"),(A,384370,384483,"The Casagrandes","en-US"),
(C,2832,2837,"Bank Under Siege","en-US"),(C,3394,3398,"Beyond Goodbye","en-US"),
(C,61195,61228,"Trauma","fr-FR"),(C,61339,61348,"Trauma","fr-FR"),
(B,918173,918178,"Mugilan","en-US"),(B,942766,942774,"Severance","en-US"),
(B,954390,954400,"Police Squad!","en-US"),(B,958331,958336,"Akudama Drive","en-US"),
(B,967265,967425,"Parks and Recreation","en-US"),(B,968342,968386,"Shaun the Sheep","en-US"),
(B,971253,971315,"MacGyver","en-US"),(B,990798,991314,"The Simpsons","en-US"),
(B,1025954,1025965,"Tom and Jerry Tales","en-US"),
]
ALIASES={**LOCAL_ALIASES,"M*A*S*H":["MASH","M A S H"],"Kenan & Kel":["Kenan and Kel"],
"Marvel's Spidey and His Amazing Friends":["Spidey And His Amazing Friends","Marvels Spidey and His Amazing Friends"],
"Hailey's On It!":["Haileys On It"],"Taz-Mania":["Taz Mania"],"Police Squad!":["Police Squad"]}
VIDEO={"mkv","mp4","avi","webm","mov","m4v","mpg","mpeg","wmv","3gp","ts","flv"}
NONMEDIA={"txt","nfo","db","eac3","flac"}
def key(s): return core_key(normalize(s))
def load(name): return json.loads(Path("prior",name+".json").read_text(encoding="utf-8"))
def write(name,data):
    Path("singleton-stage2",name+".json").write_text(json.dumps(data,ensure_ascii=False,indent=2,default=str),encoding="utf-8")
def stable(d,old,shows):
    s=shows.get(old["sid"])
    return bool(s and s.get("count")==1 and not s.get("manual_title") and
        d and d.get("sid")==old["sid"] and d.get("name")==old["filename"] and
        d.get("season")==old["season"] and d.get("episodes")==old["episodes"] and
        not d.get("adopted") and not d.get("manual_title"))
def eligible(d):
    return (str(d.get("ext") or "").lower() in VIDEO and d.get("kind")=="episode" and
        not d.get("part") and not d.get("special") and len(d.get("episodes",[]))==1)
def tail(d):
    p=leading(d)
    if not p: return None
    # For bilingual filenames, match the Latin-language title independently;
    # never transliterate or delete arbitrary words.
    if re.search(r"[\u0400-\u04ff]",d["name"]) and re.search(r"[A-Za-z]",d["name"]):
        raw=d["name"]; m=LEAD.match(raw)
        if m:
            a=re.split(r"[\u0400-\u04ff]",raw[m.end():],maxsplit=1)[0]
            a=TECH.split(a,maxsplit=1)[0]
            a=normalize(a)
            if len(a)>=5: return p[0],p[1],a
    return p

class Metadata:
    def __init__(self):
        self.tm=TMDB(os.environ["TMDB_READ_TOKEN"],1800)
        self.tv_calls=0; self.errors=Counter(); self.cache={}; self.local={}; self.search_cache={}
    def tv(self,path):
        if self.tv_calls>=500: raise RuntimeError("TVmaze budget exhausted")
        self.tv_calls+=1; time.sleep(.6)
        req=urllib.request.Request("https://api.tvmaze.com/"+path,headers={"User-Agent":"Exivum singleton audit/2.0"})
        with urllib.request.urlopen(req,timeout=15) as r:
            raw=r.read(8*1024*1024+1)
        if len(raw)>8*1024*1024: raise ValueError("TVmaze response too large")
        return json.loads(raw)
    def safe(self,fn):
        try: return fn()
        except urllib.error.HTTPError as e:
            self.errors["http_"+str(e.code)]+=1
            if e.code==429: time.sleep(10)
            return None
        except (urllib.error.URLError,TimeoutError,RuntimeError,ValueError,KeyError) as e:
            self.errors[type(e).__name__]+=1
            return None
    def search(self,t):
        if t in self.search_cache: return self.search_cache[t]
        # No fuzzy search result may identify a production by itself.
        names=[t]+ALIASES.get(t,[])
        found={}
        for n in names:
            rows=self.safe(lambda:self.tm.search(n)) or []
            for x in rows: found[x["id"]]=x
        self.search_cache[t]=list(found.values()) if len(found)<=4 else []
        return self.search_cache[t]
    def episodes(self,t,lang,seasons=None,include_tv=True):
        # Keep distinct provider/production keys. Do not combine competing remakes.
        k=(t,lang,tuple(sorted(seasons or [])),include_tv)
        if k in self.cache:return self.cache[k]
        result={}
        for c in self.search(t):
            ident=c["id"]; y=str(c.get("first_air_date") or "")[:4]
            if ident not in self.local:
                self.local[ident]=self.safe(lambda:self.tm.get("tv/"+str(ident),{"language":"en-US"})) or {}
            details=self.local[ident]
            available=[s["season_number"] for s in details.get("seasons",[]) if 1<=s.get("season_number",0)<=60]
            ss=sorted(set(seasons or available[:12]) & set(available)) if available else sorted(seasons or [])
            episodes=[]
            for s in ss:
                for language in list(dict.fromkeys([lang,"en-US"])):
                    r=self.safe(lambda:self.tm.get(f"tv/{ident}/season/{s}",{"language":language}))
                    for e in (r or {}).get("episodes",[]):
                        if e.get("episode_number") and normalize(e.get("name")):
                            episodes.append((s,e["episode_number"],normalize(e["name"]),str(e.get("air_date") or "")[:4],e["name"]))
            result[("tmdb",ident)]={"year":y,"name":c.get("name"),"episodes":episodes}
        if include_tv:
            res=self.safe(lambda:self.tv("search/shows?q="+urllib.parse.quote(t))) or []
            names={normalize(x) for x in [t]+ALIASES.get(t,[])}
            matches=[r["show"] for r in res if normalize(r["show"]["name"]) in names]
            if len(matches)<=4:
                for c in matches:
                    ident=c["id"]; eps=self.safe(lambda:self.tv(f"shows/{ident}/episodes")) or []
                    result[("tvmaze",ident)]={"year":str(c.get("premiered") or "")[:4],"name":c["name"],"episodes":[(e["season"],e["number"],normalize(e.get("name")),str(e.get("airdate") or "")[:4],e.get("name","")) for e in eps if e.get("number") and e.get("season",0)>0 and (not seasons or e["season"] in seasons)]}
        self.cache[k]=result
        return result

def main():
    uris=[os.environ["SERIES_MONGO_URI"],os.environ["SERIES_MONGO_URI_2"]]
    names=[os.getenv("SERIES_DB") or "seriesbot",os.getenv("SERIES_DB_2") or os.getenv("SERIES_DB") or "seriesbot"]
    clients=[MongoClient(u,serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for u in uris]
    dbs=[c[n] for c,n in zip(clients,names)]
    old={d["uid"]:d for d in load("singletons")}; old_exact={d["uid"]:d for d in load("exact-episode-candidates")}
    runs=load("runs"); shows={}; live=defaultdict(list)
    for db in dbs:
        for d in db.series_shows.find({},{"title":1,"key":1,"year":1,"count":1,"manual_title":1},batch_size=500):
            if d["_id"] in shows: raise RuntimeError("duplicate show identity")
            shows[d["_id"]]=d
        for uids in chunks(list(old)):
            for d in db.series_files.find({"_id":{"$in":uids}},batch_size=400): live[d["_id"]].append(d)
    good={u:ds[0] for u,ds in live.items() if len(ds)==1 and stable(ds[0],old[u],shows)}
    bykey=defaultdict(list)
    for s in shows.values(): bykey[key(s["title"])].append(s)
    def parents(t):
        return {s["_id"]:s for name in [t]+ALIASES.get(t,[]) for s in bykey[key(name)] if s.get("count",0)>1 and not s.get("manual_title")}
    # Revalidate both source and destination and document a compact immutable evidence snapshot.
    retained=[x for uid,x in old_exact.items() if uid in good and x["candidate_parent_sid"] in shows and shows[x["candidate_parent_sid"]].get("count",0)>1 and not shows[x["candidate_parent_sid"]].get("manual_title") and shows[x["candidate_parent_sid"]].get("year")==x["destination_year"]]
    print("STAGE2_SNAPSHOT "+json.dumps({"old_singletons":len(old),"stable":len(good),"old_exact_still_structurally_valid":len(retained)}),flush=True)
    md=Metadata(); report=[]; dest_cache={}; run_files=set(); run_hint_files=set(); source_matches=defaultdict(list)
    def dest_evidence(p,metadata,season):
        k=(p["_id"],metadata["name"],metadata["year"],season)
        if k in dest_cache:return dest_cache[k]
        wanted={(s,e,t) for s,e,t,_,_ in metadata["episodes"]}
        proof=set(); schemes=Counter()
        for db in dbs:
            query={"sid":p["_id"],"kind":"episode"}
            if season: query["season"]={"$in":[0,season]}
            for d in db.series_files.find(query,{"name":1,"season":1,"episodes":1,"year":1}).limit(80):
                n=d.get("name","")
                if LEAD.match(n): continue
                q=parse_series(n)
                if q.kind!="episode" or key(q.show)!=key(p["title"]) or tuple(q.episodes)!=tuple(d.get("episodes",[])):continue
                schemes[d.get("season",0)]+=1
                ev=episode_evidence(d,p["title"],p.get("year"))
                if ev and ev in wanted: proof.add(ev)
        answer={"exact_title_number_examples":len(proof),"title_first_scheme_counts":dict(schemes),"dated_destination":bool(p.get("year") and str(p["year"])==metadata["year"])}
        dest_cache[k]=answer
        return answer
    # Reuse prior run hints and add new independently researched parent seeds.
    # Only researched hints plus previously corroborated parents are used here.
    for i,r in enumerate(runs):
        run_files.update(r["files"])
        hints=[(t,l) for ch,a,b,t,l in HINTS if r["channel"]==ch and a<=r["first"]<=r["last"]<=b]
        hints += [(x["title"],"en-US") for x in r.get("absolute_parent_evidence",[])]
        hints += [(old_exact[u]["parent"],"en-US") for u in r["files"] if u in old_exact]
        hints=list(dict.fromkeys(hints))
        if not hints: continue
        run_hint_files.update(r["files"])
        per=defaultdict(list); season=r["season"]
        for t,lang in hints:
            if md.tm.calls>=1750: break
            options=md.episodes(t,lang,{season} if season>0 else None)
            if not options: continue
            for (provider,ident),m in options.items():
                allmatches=[]
                for uid in r["files"]:
                    d=good.get(uid)
                    if not d or not eligible(d):continue
                    parsed=tail(d)
                    if not parsed:continue
                    se,ep,et=parsed
                    if len(et)<5 or d["episodes"]!=[ep] or d["season"]!=se:continue
                    # S00 is special metadata, not bare absolute numbering.
                    if se==0 and re.match(r"^\s*S0+E",d["name"],re.I):continue
                    for s,e,official,air,raw in m["episodes"]:
                        if et==official and (not se or se==s):
                            allmatches.append((uid,s,e,ep,et,air,"exact"))
                        elif not se and any(et==normalize(seg) for seg in re.split(r"\s*/\s*|\s+\|\s+",raw) if seg):
                            allmatches.append((uid,s,e,ep,et,air,"segment"))
                # Require >=2 distinct singleton episode titles, not duplicates of the same title.
                if len({x[4] for x in allmatches})<2:continue
                for uid,s,e,ep,et,air,kind in set(allmatches):
                    candidates=[p for p in parents(t).values() if not p.get("year") or str(p["year"])==m["year"]]
                    # Keep missing parent and competing editions as research, never mint a destination here.
                    if len(candidates)==1:
                        p=candidates[0]; evidence=dest_evidence(p,m,s)
                        per[uid].append({"parent":t,"provider":provider,"provider_id":ident,"premiere_year":m["year"],"season":s,"official_episode":e,"stored_episode":ep,"match_kind":kind,"title":et,"target_sid":p["_id"],"target_title":p["title"],"target_year":p.get("year"),"target_evidence":evidence})
                    else:
                        per[uid].append({"parent":t,"provider":provider,"provider_id":ident,"premiere_year":m["year"],"season":s,"official_episode":e,"stored_episode":ep,"match_kind":kind,"title":et,"target_sid":None,"destination_candidates":[p["_id"] for p in candidates]})
        for uid,ev in per.items():source_matches[uid].extend(ev)
        if (i+1)%20==0:print("STAGE2_RUN_PROGRESS "+json.dumps({"runs":i+1,"matched_files":len(source_matches),"tmdb":md.tm.calls,"tvmaze":md.tv_calls}),flush=True)
    # Classify each UID once. Provider disagreement, production ambiguity and
    # numbering conversions must not be silently resolved by popularity.
    for uid,ev in source_matches.items():
        d=good[uid]
        productions={(x["target_sid"],x["premiere_year"],key(x["parent"])) for x in ev}
        numbers={(x["season"],x["official_episode"]) for x in ev}
        exact=[x for x in ev if x["match_kind"]=="exact" and x["official_episode"]==x["stored_episode"]]
        if len(productions)!=1: status="competing_parent_or_production"
        elif not ev[0]["target_sid"]:status="parent_identified_destination_missing_or_ambiguous"
        elif not d["season"]:status="absolute_numbering_review"
        elif len(numbers)!=1 or not exact:status="episode_number_or_segment_review"
        elif not any(x.get("target_evidence",{}).get("dated_destination") or x.get("target_evidence",{}).get("exact_title_number_examples",0)>=2 for x in exact):status="destination_production_needs_confirmation"
        else: status="strong_source_and_destination_evidence"
        report.append({"uid":uid,"source_sid":d["sid"],"name":d["name"],"stored_season":d["season"],"stored_episodes":d["episodes"],"status":status,"evidence":ev})
    # Same-title candidates: use source/target exact filename episode evidence
    # and production year; no automatic merge merely from title equality.
    title_report=[]
    for i,(uid,o) in enumerate((x for x in old.items() if len(x[1]["same_title_candidates"])==1)):
        d=good.get(uid); p=shows.get(o["same_title_candidates"][0])
        if not d or not p or p.get("manual_title") or p.get("count",0)<2 or not eligible(d):continue
        if md.tm.calls>=1750:break
        t=p["title"]; season=d.get("season",0); ep=d["episodes"][0]
        options=md.episodes(t,"en-US",{season} if 1<=season<=60 else None,include_tv=False) if 1<=season<=60 else {}
        matches=[]
        ev=episode_evidence(d,o["title"],o.get("year"))
        for (provider,ident),m in options.items():
            if not ev:continue
            matched=[e for e in m["episodes"] if e[:3]==ev]
            if not matched:continue
            y=o.get("year")
            if y and str(y)!=m["year"] and not any(e[3]==str(y) for e in matched):continue
            if p.get("year") and str(p["year"])!=m["year"]:continue
            proof=dest_evidence(p,m,season)
            if proof["dated_destination"] or proof["exact_title_number_examples"]>=2:
                matches.append({"tmdb_id":ident,"episode_title":ev[2],"premiere_year":m["year"],"target_evidence":proof})
        status="strong_source_and_destination_evidence" if len(matches)==1 else "review_only"
        title_report.append({"uid":uid,"source_sid":o["sid"],"target_sid":p["_id"],"source_title":o["title"],"target_title":p["title"],"status":status,"matches":matches})
        if (i+1)%25==0:print("STAGE2_TITLE_PROGRESS "+json.dumps({"checked":i+1,"strong":sum(x["status"].startswith("strong") for x in title_report),"tmdb":md.tm.calls}),flush=True)
    nonmedia=[{"uid":u,"sid":d["sid"],"name":d["name"],"ext":d["ext"]} for u,d in good.items() if str(d.get("ext","")).lower() in NONMEDIA and d["name"].rsplit(".",1)[-1].lower()==str(d["ext"]).lower()]
    cnt=Counter(x["status"] for x in report)
    strong={x["uid"] for x in report+title_report if x["status"].startswith("strong")}
    previous={x["uid"] for x in retained}
    # Counts are investigation grades, not a write-approved manifest.
    summary={"snapshot":len(old),"stable":len(good),"previous_exact_still_structurally_valid":len(previous),"runs_with_researched_hints":sum(any(u in run_hint_files for u in r["files"]) for r in runs),"files_with_researched_hints":len(run_hint_files),"files_with_metadata_matches":len(report),"run_match_status":dict(cnt),"same_title_checked":len(title_report),"same_title_strong":sum(x["status"].startswith("strong") for x in title_report),"new_strong_unique":len(strong-previous),"union_previous_and_strong":len(strong|previous),"nonmedia_filename_and_extension":len(nonmedia),"tmdb_requests":md.tm.calls,"tvmaze_requests":md.tv_calls,"errors":dict(md.errors),"new_strong_by_parent":dict(Counter(next((x["evidence"][0]["parent"] for x in report if x["uid"]==u),"same title") for u in strong-previous))}
    Path("singleton-stage2").mkdir(exist_ok=True)
    for name,data in [("summary",summary),("run-evidence",report),("same-title-evidence",title_report),("retained-stage1",retained),("nonmedia-review",nonmedia)]:write(name,data)
    print("STAGE2_COMPLETE "+json.dumps(summary),flush=True)
if __name__=="__main__":main()
