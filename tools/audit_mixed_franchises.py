"""Read-only production audit of the two mixed franchises.
Corroborate releases by exact file signatures and competing provider episodes.
Never treat Netflix branding as production evidence.
"""
import os,sys,json
from pathlib import Path
from collections import defaultdict,Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.preview_year_consolidation import connect
from tools.identity_audit import TMDB
from tools.apply_popular_cohorts import slots,title_in_tail
PAIRS=[("b5aac3f7c27b","0c883b922f99",37854,111110),("c812582d69d9","ac6851be6b8f",246,82452)]
def main():
    dbs=connect();tm=TMDB(os.environ["TMDB_READ_TOKEN"],100)
    out=[]
    try:
        for a,b,old,new in PAIRS:
            src=[f for db in dbs for f in db.series_files.find({"sid":a,"season":{"$in":[1,2,3]}},{"name":1,"size":1,"ext":1,"season":1,"episodes":1,"channel":1,"message_id":1,"kind":1})]
            dst=[f for db in dbs for f in db.series_files.find({"sid":b},{"name":1,"size":1,"ext":1,"season":1,"episodes":1})]
            sig=lambda f:(slots(f),f.get("size"),str(f.get("ext")).lower())
            index=defaultdict(list)
            for g in dst:index[sig(g)].append(g["name"])
            op={s:tm.season(old,s) for s in (1,2,3)}
            np={s:tm.season(new,s) for s in (1,2,3)}
            counts=Counter()
            for f in src:
                slot=slots(f)
                if not slot:status="non_single_episode"
                else:
                    s,e=slot;nn=np[s].get(e);oo=op[s].get(e)
                    nm=bool(nn and title_in_tail(f,nn[0]));om=bool(oo and title_in_tail(f,oo[0]))
                    status="competing_named" if nm and om else "live_action_named" if nm else "animation_named" if om else "exact_target_size_slot" if index[sig(f)] else "unresolved"
                counts[status]+=1
                out.append({"source":a,"target":b,"channel":int(f["channel"]),"message_id":f["message_id"],"name":f["name"],"slot":slot,"status":status,"matching_target_names":index[sig(f)][:5]})
            print("FRANCHISE_AUDIT",a,b,json.dumps(dict(counts)),flush=True)
        p=Path("franchise-audit");p.mkdir(exist_ok=True);(p/"records.json").write_text(json.dumps(out,ensure_ascii=False,indent=2))
    finally:
        for db in dbs:db.client.close()
if __name__=="__main__":main()
