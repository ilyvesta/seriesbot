"""Read-only late-year audit: require a competing dated production, not a year token alone."""
import json,re,sys,os
from collections import Counter,defaultdict
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.preview_year_consolidation import connect
from tools.identity_audit import TMDB
from tools.apply_popular_cohorts import slots,provider_details,title_in_tail
from series_catalog import show_id
from normalize import normalize
YEAR=re.compile(r"(?i)S\d{1,2}[ ._-]*E\d{1,4}[ ._-]+((?:19|20)\d{2})(?=[ ._-]|$)")
def main():
    dbs=connect();out=[];counts=Counter()
    seed=json.loads(Path("metadata/series-metadata.json").read_text())["entries"]
    try:
        for db in dbs:
            for f in db.series_files.find({"year":None,"name":{"$regex":YEAR.pattern}},{"sid":1,"show":1,"name":1,"season":1,"episodes":1,"kind":1,"ext":1,"channel":1,"message_id":1,"adopted":1,"manual_title":1,"part":1,"special":1}):
                m=YEAR.search(f.get("name") or "")
                if not m:continue
                year=int(m[1]);title=f.get("show") or "";a=f["sid"];b=show_id(title,year)
                existing=[d for x in dbs if (d:=x.series_shows.find_one({"_id":b},{"title":1,"year":1,"count":1,"manual_title":1}))]
                old=seed.get(a) or {};new=seed.get(b) or {};state="unresolved"
                if a==b:state="identity_conflict"
                elif any(f.get(k) for k in ("adopted","manual_title","part","special")):state="protected"
                elif len(existing)==1 and existing[0].get("year")==year and normalize(existing[0].get("title"))==normalize(title) and new.get("tmdb") and new.get("premiere_year")==year and old.get("tmdb")!=new["tmdb"] and slots(f):state="dated_production_candidate"
                elif old.get("tmdb") and old.get("premiere_year")==year:state="existing_production_year"
                elif old.get("tmdb"):state="possible_season_release_year"
                counts[state]+=1
                out.append({"source_sid":a,"target_sid":b,"title":title,"year":year,"name":f["name"],"slot":slots(f),"channel":int(f["channel"]),"message_id":f["message_id"],"status":state,"source_tmdb":old.get("tmdb"),"target_tmdb":new.get("tmdb")})
        p=Path("late-year-audit");p.mkdir(exist_ok=True);(p/"records.json").write_text(json.dumps(out,ensure_ascii=False,indent=2))
        groups=Counter((r["title"],r["source_sid"],r["target_sid"],r["year"]) for r in out if r["status"]=="dated_production_candidate")
        print("LATE_YEAR_AUDIT",json.dumps(dict(counts)),flush=True)
        print("LATE_YEAR_COHORTS",json.dumps([[list(k),n] for k,n in groups.most_common(40)]),flush=True)
    finally:
        for db in dbs:db.client.close()
if __name__=="__main__":main()
