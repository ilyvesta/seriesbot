#!/usr/bin/env python3
"""Read-only catalogue + TMDB seed. No production requests or database writes.
Ranks are selection sources, never proof of identity."""
from collections import Counter,defaultdict
from pathlib import Path
import os,sys,json,re,math
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import MongoClient
from normalize import normalize
from tools.identity_audit import TMDB
from series_metadata import load

CAP=5000
QUOTAS={"trending":450,"historical":600,"popular":750,"local":900,"recent":300}
def main():
    clients=[MongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    tm=TMDB(os.environ["TMDB_READ_TOKEN"],22000)
    shows={};bytitle=defaultdict(list)
    for db in dbs:
        for d in db.series_shows.find({"count":{"$gt":0}},{"title":1,"year":1,"count":1,"hits":1,"updated":1,"last_added":1,"ts":1},batch_size=500):
            if d["_id"] in shows:raise RuntimeError("Duplicate catalogue SID")
            shows[d["_id"]]=d;bytitle[normalize(d["title"])].append(d)
    path=Path("series-metadata.json");original=load(path)
    if len(original)!=2000:raise RuntimeError("Unexpected original metadata seed")
    artwork_path=Path("backdrops.json");old_art=json.loads(artwork_path.read_text());art=dict(old_art)
    if any(k not in original or original[k]["tmdb"]!=v["tmdb"] for k,v in art.items()):raise RuntimeError("Artwork identity mismatch")
    out=dict(original);seen={v["tmdb"] for v in original.values()};attempted=set();search_cache={};counts=Counter();errors=Counter();trends={}
    def safe(fn):
        try:return fn()
        except (OSError,ValueError,KeyError,RuntimeError,TimeoutError) as exc:
            errors[type(exc).__name__]+=1
            if tm.calls>=tm.budget:raise
            return None
    def search(title):
        k=normalize(title)
        if k not in search_cache:
            # Existing TMDB.search returns None for overbroad or incomplete searches.
            search_cache[k]=safe(lambda:tm.search(title)) or []
        return search_cache[k]
    def year_of(m):
        y=str(m.get("first_air_date") or "")[:4]
        return int(y) if y.isdigit() and 1888<=int(y)<=2100 else None
    def choose(m):
        y=year_of(m);ident=m.get("id")
        if not y or type(ident) is not int or m.get("adult"):return None
        keys={normalize(m.get("name")),normalize(m.get("original_name"))}
        options={d["_id"]:d for k in keys if k for d in bytitle[k] if d.get("year") in (None,y)}
        # Prefer high-coverage catalogue entries, but do not infer that
        # ambiguous yearless entries belong to a popular production.
        for d in sorted(options.values(),key=lambda d:(-d.get("count",0),d.get("year")!=y,d["_id"])):
            if d["_id"] in out:continue
            matches=search(d["title"])
            eligible=[x for x in matches if not x.get("adult") and (d.get("year") is None or year_of(x)==d["year"])]
            if len(eligible)==1 and eligible[0]["id"]==ident:return d
        return None
    def scheme_ok(d,m):
        if d.get("year") is not None:return True
        # Presentation-only yearless mapping still excludes explicit numbered
        # seasons beyond the provider's known season count.
        seasons={int(s["season_number"]):int(s.get("episode_count",0)) for s in m.get("seasons",[]) if s.get("season_number",0)>0}
        for db in dbs:
            for v in db.series_files.aggregate([{"$match":{"sid":d["_id"],"kind":"episode","season":{"$gt":0},"special":{"$ne":True}}},{"$unwind":"$episodes"},{"$group":{"_id":"$season","max":{"$max":"$episodes"}}}]):
                if v["_id"] not in seasons or v["max"]>seasons[v["_id"]]:return False
        return True
    def add(m,source):
        ident=m.get("id")
        if not ident or ident in seen or ident in attempted or len(out)>=CAP:return False
        attempted.add(ident)
        d=choose(m)
        if not d:return False
        v=safe(lambda:tm.get(f"tv/{ident}",{"language":"en-US"}))
        if not v or v.get("id")!=ident or v.get("adult") or year_of(v)!=year_of(m) or normalize(d["title"]) not in {normalize(v.get("name")),normalize(v.get("original_name"))}:return False
        if not re.fullmatch(r"/[A-Za-z0-9_-]+\.(?:jpg|png|webp)",v.get("poster_path") or ""):return False
        if not scheme_ok(d,v):return False
        rating=float(v.get("vote_average") or 0)
        if not math.isfinite(rating):return False
        r={"title":d["title"],"year":d.get("year"),"premiere_year":year_of(v),"tmdb":ident,"poster":v["poster_path"],"rating":round(rating,1),"votes":int(v.get("vote_count") or 0),"overview":str(v.get("overview") or "")[:550],"genres":[g["name"] for g in v.get("genres",[])][:4],"status":str(v.get("status") or "")[:50],"seasons":int(v.get("number_of_seasons") or 0),"countries":v.get("origin_country",[])[:4],"language":str(v.get("original_language") or "")[:10],"selection_source":source}
        out[d["_id"]]=r;seen.add(ident);counts[source]+=1
        backdrop=v.get("backdrop_path")
        if isinstance(backdrop,str) and re.fullmatch(r"/[A-Za-z0-9_-]+\.(?:jpg|png|webp)",backdrop,re.I):art[d["_id"]]={"tmdb":ident,"backdrop":backdrop}
        if len(out)%100==0:print("SERIES_SEED_PROGRESS "+json.dumps({"verified":len(out),"sources":dict(counts),"tmdb_requests":tm.calls,"errors":dict(errors)}),flush=True)
        return True
    def pool(source,path,params,pages,quota):
        # Each page is bounded. Empty/missing pages are reported, not silently
        # replaced with invented rankings.
        rank=0
        for page in range(1,pages+1):
            if len(out)>=CAP or counts[source]>=quota or tm.calls>=tm.budget-20:break
            res=safe(lambda:tm.get(path,{"language":"en-US","page":page,**params}))
            if not res:break
            for m in res.get("results",[]):
                rank+=1
                if source=="trending":trends[m["id"]]=rank
                if counts[source]>=quota or len(out)>=CAP:break
                add(m,source)
            if page>=min(500,res.get("total_pages",1)):break
        print("SERIES_SEED_POOL "+json.dumps({"source":source,"selected":counts[source],"quota":quota,"ranked_seen":rank,"verified":len(out),"requests":tm.calls}),flush=True)
    # Reserve space for globally relevant picks before internal hit rankings.
    pool("trending","trending/tv/week",{},120,QUOTAS["trending"])
    # Vote volume is an explicit proxy for historical popularity, not rating.
    pool("historical","discover/tv",{"sort_by":"vote_count.desc","include_adult":"false"},400,QUOTAS["historical"])
    pool("popular","tv/popular",{},450,QUOTAS["popular"])
    ranked=sorted(shows.values(),key=lambda x:(-int(x.get("hits") or 0),-int(x.get("count") or 0),x["_id"]))
    def local(quota,source="local",ordered=None):
        for d in (ranked if ordered is None else ordered)[:15000]:
            if counts[source]>=quota or len(out)>=CAP or tm.calls>=tm.budget-20:break
            if d["_id"] in out:continue
            options=[m for m in search(d["title"]) if not m.get("adult") and (d.get("year") is None or year_of(m)==d["year"])]
            if len(options)==1:add(options[0],source)
    local(QUOTAS["local"])
    recent=sorted(shows.values(),key=lambda d:(str(d.get("last_added") or d.get("updated") or d.get("ts") or ""),d["_id"]),reverse=True)
    local(QUOTAS["recent"],"recent",recent)
    # Flexible quotas: redistribute only the shortfall to global ranking
    # pools, then local catalogue activity. Do not count duplicate TMDB IDs.
    if len(out)<CAP:pool("popular","tv/popular",{},350,CAP)
    if len(out)<CAP:pool("historical","discover/tv",{"sort_by":"vote_count.desc","include_adult":"false"},260,CAP)
    if len(out)<CAP:local(CAP)
    for k,r in out.items():
        if k not in original and r["tmdb"] in trends:r["trend_rank"]=trends[r["tmdb"]]
    if not out:raise RuntimeError("Empty seed")
    assert all(out.get(k)==v for k,v in original.items())
    assert all(art.get(k)==v for k,v in old_art.items())
    assert all(k in out and out[k]["tmdb"]==v["tmdb"] for k,v in art.items())
    artwork_path.write_text(json.dumps(art,separators=(",",":"))+"\n",encoding="utf-8")
    path.write_text(json.dumps({"schema":1,"entries":out},ensure_ascii=False,separators=(",",":"))+"\n",encoding="utf-8")
    verified=load(path)
    summary={"target":CAP,"original_retained":len(original),"added":len(verified)-len(original),"backdrops":len(art),"original_backdrops_retained":len(old_art),"verified":len(verified),"unique_tmdb":len(seen),"sources":dict(counts),"tmdb_requests":tm.calls,"errors":dict(errors),"bytes":path.stat().st_size,"complete":len(verified)==CAP,"database_writes":0}
    Path("series-seed-summary.json").write_text(json.dumps(summary,indent=2))
    print("SERIES_SEED_COMPLETE "+json.dumps(summary),flush=True)
    if len(verified)!=CAP:raise RuntimeError("Seed short of target; artifact retained for review, not published")
if __name__=="__main__":main()
