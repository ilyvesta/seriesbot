"""Apply only journal-confirmed identity rekeys and add three exact production cards.
This script reads the catalogue, never writes MongoDB. No fuzzy title matching.
"""
import json,os,re,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.preview_year_consolidation import connect
from tools.identity_audit import TMDB
from normalize import normalize
VALID=re.compile(r"/[A-Za-z0-9_-]+\.(?:jpg|png|webp)",re.I)
TARGETS=(
 ("52b9baa5fc35","The Office (US)",2005,2316,"The Office",2005,"US","targeted179:office-us-partial:01"),
 ("63d010d5496c","The Office UK",None,2996,"The Office",2001,"GB","targeted179:office-generic-partial:01"),
 ("a9878dabd97e","Shameless US",2011,34307,"Shameless",2011,"US","targeted179:shameless-us-partial:01"),
)
def main():
    dbs=connect()
    base=Path("metadata-reconciliation")
    seed=json.loads((base/"series-metadata.json").read_text())
    rows=seed["entries"];art=json.loads((base/"backdrops.json").read_text())
    if len(rows) not in range(5000,5004):raise ValueError("Unexpected base bundle size")
    initial=dict(rows);initial_art=dict(art);tm=TMDB(os.environ["TMDB_READ_TOKEN"],12)
    seen={v["tmdb"]:k for k,v in rows.items()};added=[]
    for sid,title,year,tid,provider,py,country,journal in TARGETS:
        j=dbs[1].series_maintenance.find_one({"_id":journal})
        if not j or j.get("status")!="complete":raise RuntimeError("Targeted repair is not complete")
        live=[d for db in dbs if (d:=db.series_shows.find_one({"_id":sid}))]
        if len(live)!=1 or live[0].get("title")!=title or live[0].get("year")!=year or live[0].get("manual_title"):raise RuntimeError("Live target changed")
        if sid in rows:
            if rows[sid]["tmdb"]!=tid or rows[sid]["title"]!=title or rows[sid]["year"]!=year:raise RuntimeError("Existing targeted card conflicts")
            continue
        if tid in seen:raise RuntimeError("TMDB identity bound to another catalogue ID")
        v=tm.get(f"tv/{tid}",{"language":"en-US"})
        if v.get("id")!=tid or normalize(v.get("name"))!=normalize(provider) or str(v.get("first_air_date") or "")[:4]!=str(py) or country not in (v.get("origin_country") or []):raise RuntimeError("Verified provider production changed")
        poster=v.get("poster_path")
        if not isinstance(poster,str) or not VALID.fullmatch(poster):raise RuntimeError("Target lacks valid poster")
        rows[sid]={"title":title,"year":year,"premiere_year":py,"tmdb":tid,"poster":poster,"rating":round(float(v.get("vote_average") or 0),1),"votes":int(v.get("vote_count") or 0),"overview":str(v.get("overview") or "")[:550],"genres":[g["name"] for g in v.get("genres",[])][:4],"status":str(v.get("status") or "")[:50],"seasons":int(v.get("number_of_seasons") or 0),"countries":v.get("origin_country",[])[:4],"language":str(v.get("original_language") or "")[:10],"selection_source":"verified_targeted_repair"}
        backdrop=v.get("backdrop_path")
        if isinstance(backdrop,str) and VALID.fullmatch(backdrop):art[sid]={"tmdb":tid,"backdrop":backdrop}
        seen[tid]=sid;added.append(sid)
    if any(rows.get(k)!=v for k,v in initial.items()) or any(art.get(k)!=v for k,v in initial_art.items()):raise RuntimeError("Original metadata or artwork changed")
    if len(rows)!=5003 or len(set(v["tmdb"] for v in rows.values()))!=len(rows):raise RuntimeError("Expected 5003 unique cards")
    if any(k not in rows or rows[k]["tmdb"]!=v["tmdb"] for k,v in art.items()):raise RuntimeError("Artwork identity mismatch")
    out=Path("metadata")
    (out/"series-metadata.json").write_text(json.dumps(seed,ensure_ascii=False,separators=(",",":"))+"\n")
    (out/"backdrops.json").write_text(json.dumps(art,separators=(",",":"))+"\n")
    # Raise capacity only enough for the three exact audited cards, maintaining
    # the existing independent byte limits and loader validation.
    for path,old,new in (("series_metadata.py",'len(obj["entries"])>5000','len(obj["entries"])>5003'),("artwork.py","len(rows)>5000","len(rows)>5003")):
        p=out/path;s=p.read_text()
        if old in s:p.write_text(s.replace(old,new,1))
        elif new not in s:raise RuntimeError("Unexpected loader limit")
    summary={"base_cards":len(initial),"added":len(added),"total":len(rows),"backdrops":len(art),"targeted_tmdb_requests":tm.calls,"database_writes":0,"reconciliation":json.loads((base/"summary.json").read_text())}
    (out/"metadata-repair-summary.json").write_text(json.dumps(summary,indent=2))
    print("TARGETED_METADATA_COMPLETE",json.dumps({k:v for k,v in summary.items() if k!="reconciliation"}),flush=True)
if __name__=="__main__":main()
