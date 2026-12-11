"""Repair reviewed high-demand release cohorts in priority order.

Provider evidence and complete pair snapshots are collected before each write
reservation. Large existing destination identities are not rewritten except
for their count, accumulated hits, and migration bookkeeping. No media deletion.
"""
import asyncio,hashlib,json,os,re,sys
from pathlib import Path
from collections import Counter,defaultdict
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from tools.preview_year_consolidation import connect
from tools.apply_release_pairs import snapshot,manifest,metadata_safe
from tools.apply_protected_years import POPULAR_COHORT_PAIRS,graph_candidate,apply_group
from tools.catalogue_graph_audit import EP,compact
from tools.apply_remaining_verified import compatible_caption
from tools.identity_audit import TMDB
from series_parse import parse_series
from series_catalog import _strip_custom_promos
from normalize import normalize

A=-1004363838987
GREY="bac004a7e815";ADV="70ec68b7cb25";OZ="55fabe70e50a"
OZARK=[
("edc1fb6fcef2",1,"Wartime",158070),
("0f6f7604b6f6",2,"Civil Union",158071),
("b390f8a61eef",3,"Kevin Cronin Was Here",158072),
("07d7fda1191b",4,"Boss Fight",158074),
("8bc33208d723",5,"It Came From Michoacán",158075),
("0b5b5aab25f8",6,"Su Casa Es Mi Casa",158076),
("e1cdaa5cab04",7,"In Case of Emergency",158077),
("f26f09952874",8,"BFF",158078),
("fbe6ffd851e3",9,"Fire Pink",158079),
("05fbf93966f9",10,"All In",158080),
]
SPECIALS=[
(555323,"Adventure Time Pilot"),(555324,"The Wand"),
(555325,"How an Idea Becomes Adventure Time"),(555326,"All's Well That Rats Swell"),
(555328,"Have You Seen the Muffin Mess"),(555329,"Sow, Do You Like Them Apples"),
(555330,"The Gift, that Reaps Giving"),(555331,"Good Jubies The Making of Bad Jubies"),
(555332,"Frog Seasons Spring"),(555333,"Frog Seasons Summer"),
(555334,"Frog Seasons Autumn"),(555336,"Frog Seasons Winter"),
(555337,"Frog Seasons Spring Again"),(555338,"Diamonds and Lemons"),
]
RULES={
"ccc30bae7534":("Abbott Elementary","Abbott Elementary","abbott"),
"fa64dffaf7aa":("Adventure Time With Finn And Jake","Adventure Time","adventure_pahes4"),
"2ec293876412":("Adventure Time","Adventure Time","adventure_named"),
"b889197abe2a":("Grey Anatomy","Greys Anatomy","grey_moviesverse"),
"c2f8e616921e":("Grey s Anatomy","Greys Anatomy","grey_pahe"),
"16c53e607433":("Succession","Succession","succession"),
"71dc78274387":("American Horror Story NYC","American Horror Story","ahs_nyc"),
**{a:("Ozark - "+label,"Ozark","ozark") for a,ep,label,mid in OZARK},
}
PATTERNS={
"grey_moviesverse":r"Grey\.Anatomy\.S(\d{2})E(\d{2})[.-]720p\.English\.Esubs\.MoviesVerse\.net\.mkv",
"grey_pahe":r"Grey\.s\.Anatomy\.S(\d{2})E(\d{2})\.720p\.WEB-HD\.x265\.10Bit-Pahe\.in\.mkv",
"adventure_pahes4":r"Adventure_Time_With_Finn_And_Jake_S(\d{2})E(\d{2})_720p_BluRay_x264_Pahe_in\.mkv",
"adventure_named":r"Adventure_Time_2008_S(\d{2})E(\d{2})_.+\.mkv",
"succession":r"Succession\.2021\.S(\d{2})E(\d{2})\.YouthTrendx\.mkv",
"ahs_nyc":r"American\.Horror\.Story\.NYC\.S(\d{2})E(\d{2})\.720p\.HDTV\.x265-MiNX\.mkv",
"ozark":r"\[S(\d+)\.Ep(\d+)\] Ozark - .+\.mkv",
}

def slots(f):
    eps=f.get("episodes") or []
    if len(eps)!=1 or type(f.get("season")) is not int or type(eps[0]) is not int:return None
    return f["season"],eps[0]

def ordinary(f):
    return bool(slots(f) and f.get("kind")=="episode" and not any(f.get(k) for k in ("adopted","manual_title","special","absolute","part")) and str(f.get("ext") or "").casefold().lstrip(".") in ("mkv","mp4") and int(f.get("size") or 0)>1024*1024)

def tail(f):
    n=f.get("name") or ""
    m=EP.search(n)
    return normalize(n[m.end():]) if m else ""

def title_in_tail(f,label):
    label=normalize(label)
    t=tail(f)
    return bool(label and (t==label or t.startswith(label+" ")))

def target_named(dst,show,provider,tm):
    wanted=compact(show);found=set()
    for f in dst:
        if not ordinary(f):continue
        s,e=slots(f)
        if s<=0 or s not in provider["seasons"]:continue
        name=f.get("name") or ""
        m=EP.search(name)
        if not m or not compact(name[:m.start()]).startswith(wanted):continue
        expected=tm.season(provider["id"],s).get(e)
        if expected and title_in_tail(f,expected[0]):found.add((s,e))
    return found

def valid_caption(f,promos):
    cap=f.get("caption") or ""
    if not cap or normalize(cap)==normalize(f.get("name")):return True
    p=parse_series(_strip_custom_promos(f.get("name") or "",promos))
    return compatible_caption(f,p,promos)

def provider_details(tm,tid,year,title):
    p=tm.get(f"tv/{tid}",{"language":"en-US"})
    if p.get("id")!=tid or str(p.get("first_air_date") or "")[:4]!=str(year) or compact(title) not in {compact(p.get("name")),compact(p.get("original_name"))}:
        raise ValueError("provider_identity_changed")
    return {"id":tid,"seasons":{s["season_number"]:s for s in p.get("seasons",[]) if s.get("season_number",0)>0}}

def check_source(a,rule,src,dst,provider,tm,promos):
    n=len(src);tid=provider["id"];named=set();seasons=defaultdict(set);ordinary_named=defaultdict(set)
    for f in src:
        if not ordinary(f) or not valid_caption(f,promos):raise ValueError("protected_or_caption_conflict")
        s,e=slots(f);name=f.get("name") or ""
        if rule=="abbott":
            expected={(1,3):"Abbott.Elementary.2021.S01E03.Netflix_seriesbu.mkv",(4,20):"Abbott Elementary (2021) S04E20- Ava Fest- Tokyo Drift -.mp4"}
            if expected.get((s,e))!=name:raise ValueError("abbott_filename_changed")
        else:
            m=re.fullmatch(PATTERNS[rule],name,re.I)
            if not m or (int(m[1]),int(m[2]))!=(s,e):raise ValueError("reviewed_filename_or_slot_changed")
        if e in seasons[s]:raise ValueError("duplicate_source_slot")
        seasons[s].add(e)
        if s==0 and rule=="adventure_named":
            if not 1<=e<=14:raise ValueError("special_slot_changed")
            mid,label=SPECIALS[e-1]
            if int(f["channel"])!=A or f["message_id"]!=mid or not title_in_tail(f,label):raise ValueError("reviewed_special_changed")
            # Preserve this release's existing special numbering. These are
            # exact individually reviewed filenames from the same source set.
            named.add((s,e));continue
        if s not in provider["seasons"]:raise ValueError("provider_season_missing")
        eps=tm.season(tid,s)
        if rule=="grey_moviesverse" and s==11 and e in (24,25):
            # Same files as named Pahe episodes in the canonical identity;
            # this release counts the double episode as two slots instead.
            # Preserve source release numbering; do not infer a global renumber.
            mid,size,label={24:(213948,276392044,"Time Stops"),25:(213949,263230214,"You're My Home")}[e]
            if int(f["channel"])!=A or f["message_id"]!=mid or f["size"]!=size or eps.get(e-1,("", ""))[0]!=normalize(label):
                raise ValueError("grey_numbering_variant_changed")
            matches=[g for g in dst if ordinary(g) and slots(g)==(11,e-1) and g.get("size")==size and str(g.get("ext")).casefold()==str(f.get("ext")).casefold() and title_in_tail(g,label)]
            if not matches:raise ValueError("grey_numbering_anchor_changed")
            named.add((s,e))
            continue
        if e not in eps:raise ValueError("provider_slot_missing")
        if title_in_tail(f,eps[e][0]):
            named.add((s,e));ordinary_named[s].add(e)
        if rule=="ozark":
            row=next(x for x in OZARK if x[0]==a)
            _,ep,label,mid=row
            if (s,e)!=(3,ep) or name!=f"[S3.Ep{ep}] Ozark - {label}.mkv" or int(f["channel"])!=A or f["message_id"]!=mid or normalize(label)!=eps[e][0]:
                raise ValueError("ozark_exact_title_or_upload_changed")
            named.add((s,e))
        elif rule=="succession":
            if (s,e)!=(3,8) or eps[e][1]!="2021":raise ValueError("succession_air_year_changed")
            named.add((s,e))
        elif rule=="ahs_nyc":
            if s!=11 or e not in (5,6) or "nyc" not in normalize(provider["seasons"][11].get("name")):raise ValueError("ahs_season_name_changed")
            named.add((s,e))
        elif rule=="adventure_pahes4":
            if s!=4 or int(f["channel"])!=A or f["message_id"]!=149501+e:raise ValueError("adventure_upload_run_changed")
    if sum(map(len,seasons.values()))!=n:raise ValueError("source_slot_count_changed")
    if rule in ("grey_moviesverse","grey_pahe"):
        expected={11:set(range(1,26))-{23},**{s:set(range(1,k+1)) for s,k in ((12,24),(13,24),(14,24),(15,25),(16,21))}} if rule=="grey_moviesverse" else {1:set(range(1,10)),2:set(range(1,28))}
        if dict(seasons)!=expected:raise ValueError("grey_release_set_changed")
        # Exact byte size, episode slot and extension across two independent
        # catalogue identities. Require the reviewed full-season anchors.
        sig=lambda f:(slots(f),int(f.get("size") or 0),str(f.get("ext") or "").casefold().lstrip("."))
        target={sig(f) for f in dst if ordinary(f) and compact(f.get("name")).startswith("greysanatomy")}
        matched={slots(f) for f in src if sig(f) in target}
        if len(matched)<(40 if rule=="grey_moviesverse" else 25):raise ValueError("grey_release_matches_changed")
        named|=matched
    elif rule=="adventure_named":
        expected={0:set(range(1,15)),**{s:set(range(1,27)) for s in range(1,5)},5:set(range(1,53))}
        if dict(seasons)!=expected or any(int(f["channel"])!=A for f in src):raise ValueError("adventure_release_set_changed")
        for s in range(1,6):
            # The same release may contain a punctuation or numbering variant.
            # Require strong independent named anchors in every regular season.
            if len(ordinary_named[s])<0.75*len(seasons[s]):raise ValueError("adventure_named_anchors_insufficient")
    elif rule=="adventure_pahes4":
        if dict(seasons)!={4:set(range(1,27))}:raise ValueError("adventure_season_incomplete")
        anchors={149501:(3,26),149528:(5,1)}
        for mid,slot in anchors.items():
            matches=[f for f in dst if int(f["channel"])==A and f["message_id"]==mid and slots(f)==slot]
            if len(matches)!=1 or not title_in_tail(matches[0],tm.season(tid,slot[0])[slot[1]][0]) or "pahe" not in normalize(matches[0]["name"]):
                raise ValueError("adventure_neighbor_anchor_changed")
        named|={(4,e) for e in seasons[4]}
    elif rule=="abbott":
        if dict(seasons)!={1:{3},4:{20}} or (4,20) not in named:raise ValueError("abbott_named_anchor_changed")
        # Both records explicitly carry the verified premiere year and title.
        named|={(1,3)}
    if len(named)<min(2,n):raise ValueError("source_anchor_insufficient")
    return named

def plan_pair(a,b,tm,provider_cache,seed,art,promos,manual):
    dbs=connect()
    try:
        expected=POPULAR_COHORT_PAIRS[(a,b)]
        n,sy,ty,yr,tid,bound=expected
        st,tt,rule=RULES[a]
        state=dbs[1].series_maintenance.find_one({"_id":"graphmerge179:"+a},{"status":1,"target":1,"moved":1})
        if state:
            if state.get("status")=="complete" and state.get("target")==b and not any(db.series_shows.find_one({"_id":a},{"_id":1}) for db in dbs):return "already_complete",None
            raise RuntimeError("Existing migration journal requires explicit recovery: "+a)
        x=snapshot(dbs,a,b)
        if not x:return "snapshot_changed",None
        by,files=x
        if (by[a]["title"],by[b]["title"],by[a].get("year"),by[b].get("year"),by[a]["count"])!=(st,tt,sy,ty,n):return "reviewed_identity_changed",None
        if by[b]["count"]>bound or manual&{a,b}:return "bound_or_manual_hold",None
        if not metadata_safe(seed,art,a,b,tid):return "metadata_owner_hold",None
        if tid not in provider_cache:provider_cache[tid]=provider_details(tm,tid,yr,tt)
        provider=provider_cache[tid]
        src=[f for _,f in files if f["sid"]==a]
        dst=[f for _,f in files if f["sid"]==b]
        if any(f.get("year")!=sy for f in src):return "source_record_year_changed",None
        source_anchors=check_source(a,rule,src,dst,provider,tm,promos)
        target_anchors=target_named(dst,tt,provider,tm)
        if len(target_anchors)<2:return "target_named_anchors_insufficient",None
        m=manifest(a,b,tid,files,"graph_verified_v1")
        m.update(source_title=st,target_title=tt,source_year=sy,target_year=ty,target_files=by[b]["count"],premiere_year=yr,
                 method="reviewed_popular_cohort",source_covered=n,source_anchor_slots=len(source_anchors),
                 target_anchor_slots=len(target_anchors),source_individual_matches=len(source_anchors),rule=rule)
        if not graph_candidate(m):raise RuntimeError("Manifest guard mismatch")
        return "verified",m
    except ValueError as e:return str(e),None
    finally:
        for db in dbs:db.client.close()

async def main():
    seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
    art=json.loads(Path("metadata/backdrops.json").read_text())
    dbs0=connect()
    try:
        cfg=[db.settings.find_one({"_id":"main"},{"series_promos":1,"manual_title_overrides":1}) or {} for db in dbs0]
    finally:
        for db in dbs0:db.client.close()
    promos={x for c in cfg for x in c.get("series_promos",[])}
    manual={x for c in cfg for x in (c.get("manual_title_overrides") or {})}
    tm=TMDB(os.environ["TMDB_READ_TOKEN"],500)
    provider_cache={}
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    out=Path("popular-repair");out.mkdir(exist_ok=True)
    frozen=[];results=[];counts=Counter();moved=0
    print("POPULAR_REPAIR_PLAN",len(POPULAR_COHORT_PAIRS),sum(x[0] for x in POPULAR_COHORT_PAIRS.values()),flush=True)
    try:
        fdb=FederatedDB(*dbs)
        for a,b in POPULAR_COHORT_PAIRS:
            try:status,r=await asyncio.to_thread(plan_pair,a,b,tm,provider_cache,seed,art,promos,manual)
            except RuntimeError:raise
            except Exception as e:status="provider_or_read_error_"+type(e).__name__;r=None
            n=0
            if r:
                frozen.append(r)
                (out/"frozen-manifests.json").write_text(json.dumps(frozen,ensure_ascii=False,indent=2))
                print("POPULAR_COHORT_READY",a,b,r["rule"],r["source_files"],r["source_anchor_slots"],r["target_anchor_slots"],flush=True)
                fp=hashlib.sha256(json.dumps(r,sort_keys=True,separators=(",",":")).encode()).hexdigest()
                status,n=await apply_group(fdb,dbs,r,fp,False)
                if status=="applied":
                    if any([await db.series_files.count_documents({"sid":a}) for db in dbs]):raise RuntimeError("Source files remain")
                    if any([await db.series_shows.find_one({"_id":a}) for db in dbs]):raise RuntimeError("Source show remains")
                    live=[d for db in dbs if (d:=await db.series_shows.find_one({"_id":b},{"count":1}))]
                    if len(live)!=1 or live[0]["count"]!=sum([await db.series_files.count_documents({"sid":b}) for db in dbs]):raise RuntimeError("Destination count mismatch")
                    moved+=n
                await asyncio.sleep(3)
            counts[status]+=1
            result={"source":a,"target":b,"show":RULES[a][1],"status":status,"files":n}
            results.append(result)
            (out/"results.json").write_text(json.dumps(results,indent=2))
            print("POPULAR_COHORT_RESULT",json.dumps(result),flush=True)
        print("POPULAR_REPAIR_COMPLETE",json.dumps({"statuses":dict(counts),"migrated":moved,"provider_requests":tm.calls,"media_deleted":0}),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=="__main__":asyncio.run(main())
