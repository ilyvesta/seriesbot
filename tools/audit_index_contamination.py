"""Catalogue-wide read-only audit of recurring index contamination."""
import json,sys
from pathlib import Path
from collections import Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.preview_year_consolidation import connect
from series_parse import NON_INDEXABLE_EXTS
def main():
    dbs=connect();out={}
    try:
        # All shards independently, retain full per-show counts rather than
        # silently sampling the most popular titles only.
        nonvideo=Counter();late_year=Counter()
        for db in dbs:
            for d in db.series_files.aggregate([
                {"$match":{"ext":{"$in":sorted(set(NON_INDEXABLE_EXTS)|{x.upper() for x in NON_INDEXABLE_EXTS})}}},
                {"$group":{"_id":{"sid":"$sid","ext":"$ext","kind":"$kind"},"n":{"$sum":1}}}
            ],allowDiskUse=True):
                k=d["_id"];nonvideo[(k.get("sid"),k.get("ext"),k.get("kind"))]+=d["n"]
            for d in db.series_files.aggregate([
                {"$match":{"year":None,"name":{"$regex":r"(?i)S\d{1,2}[ ._-]*E\d{1,4}[ ._-]+(?:19|20)\d{2}(?:[ ._-]|$)"}}},
                {"$group":{"_id":"$sid","n":{"$sum":1},"sample":{"$first":"$name"}}}
            ],allowDiskUse=True):
                late_year[d["_id"]]+=d["n"]
        out["nonvideo"]=[{"sid":k[0],"ext":k[1],"kind":k[2],"count":n} for k,n in nonvideo.most_common()]
        out["year_after_episode"]=[{"sid":k,"count":n} for k,n in late_year.most_common()]
        print("CONTAMINATION_AUDIT",json.dumps({"nonvideo_records":sum(nonvideo.values()),"nonvideo_identities":len({k[0] for k in nonvideo}),"late_year_candidates":sum(late_year.values()),"late_year_identities":len(late_year),"writes":0}),flush=True)
        print("CONTAMINATION_TOP",json.dumps({"nonvideo":out["nonvideo"][:25],"late_year":out["year_after_episode"][:25]}),flush=True)
        p=Path("contamination-audit");p.mkdir(exist_ok=True);(p/"records.json").write_text(json.dumps(out,ensure_ascii=False,indent=2))
    finally:
        for db in dbs:db.client.close()
if __name__=="__main__":main()
