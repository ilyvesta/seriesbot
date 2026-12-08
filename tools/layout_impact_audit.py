"""Read-only SeriesBot parser impact examination. No catalogue writes or Telegram calls."""
from collections import Counter, defaultdict
import os, re, sys, json, time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import MongoClient
from series_catalog import effective_promos, _strip_custom_promos, _resolve_parsed
from series_parse import parse_series
from normalize import normalize
from identity175 import LEADING

LAYOUTS = {
    "CDL": r"^CDL[._ -]+E\d+",
    "ADrama": r"^(?:is\s+)?@ADrama_Lovers[._ -]+EP?\d+",
    "region_E": r"^\[(?:KR|CH|CN|TH|JP|TW|PH|HK)\]\s*EP?\d+",
    "bare_SE": r"^\s*(?:S\s*\d{1,2}[ ._-]*E(?:P)?[ ._-]*\d{1,4}|\d{1,2}x\d{1,4})",
    "bare_E": r"^\s*E(?:P(?:ISODE)?)?[ ._-]*\d{1,4}",
    "other_bracket_E": r"^\s*(?:\[[^\]]{1,40}\]\s*)+(?:S\s*\d{1,2}[ ._-]*E(?:P)?[ ._-]*\d{1,4}|\d{1,2}x\d{1,4}|E(?:P(?:ISODE)?)?[ ._-]*\d{1,4})"
}
PAT = re.compile("|".join("(?P<"+k+">"+v+")" for k,v in LAYOUTS.items()),re.I)
FIELDS = {"name":1,"caption":1,"show":1,"year":1,"season":1,"episodes":1,"sid":1,"kind":1,"part":1,"special":1,"adopted":1,"manual_title":1,"category":1,"code":1}
def key(s): return normalize(s)
def outcome(p,d):
    if p.kind not in ("episode","pack") or not p.show: return "held:"+str(p.hint or "no_identity")
    if d.get("show") is None: return "parsed_skip_candidate"
    if key(p.show)!=key(d["show"]): return "different_title"
    if (p.season,tuple(p.episodes),p.kind,p.part,bool(p.special))!=(d.get("season",0),tuple(d.get("episodes") or []),d.get("kind","episode"),d.get("part"),bool(d.get("special"))): return "different_number_or_kind"
    if p.year and p.year!=d.get("year"): return "different_year"
    return "stored_identity_and_number_match"
def main():
    uris=[os.environ["SERIES_MONGO_URI"],os.environ["SERIES_MONGO_URI_2"]]
    names=[os.getenv("SERIES_DB") or "seriesbot",os.getenv("SERIES_DB_2") or os.getenv("SERIES_DB") or "seriesbot"]
    clients=[MongoClient(u,serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for u in uris]
    dbs=[c[n] for c,n in zip(clients,names)]
    settings=[d.settings.find_one({"_id":"main"},{"series_promos":1,"parser_rules":1}) for d in dbs]
    configs=[s for s in settings if s and s.get("series_promos") is not None]
    if not configs or any((s.get("series_promos"),s.get("parser_rules"))!=(configs[0].get("series_promos"),configs[0].get("parser_rules")) for s in configs):
        raise SystemExit("Missing or conflicting live parser settings")
    cfg=configs[0]; promos=effective_promos(cfg.get("series_promos") or []); rules=cfg.get("parser_rules")
    # This comparison deliberately does NOT propose a new production parser.
    # It measures the loss of evidence when generic promo stripping precedes the uploader-aware parser.
    counts=defaultdict(Counter); examples=defaultdict(list); seen=0
    query={"name":{"$regex":PAT.pattern,"$options":"i"}}
    # Mongo regex names use PCRE syntax; no named groups needed for query.
    query={"name":{"$regex":"(?:"+"|".join(LAYOUTS.values())+")","$options":"i"}}
    for db in dbs:
        for collection in ("series_files","series_skips"):
            for d in db[collection].find(query,FIELDS,batch_size=500):
                if collection=="series_skips" and d.get("category")=="lookalike": continue
                raw=d.get("name",""); match=PAT.match(raw)
                if not match: continue
                layout=match.lastgroup; group=collection+":"+layout
                cleaned=_strip_custom_promos(raw,promos)
                p,_=_resolve_parsed(raw,d.get("caption") or "",promos,rules=rules)
                direct=parse_series(raw,rules=rules)
                a,b=outcome(p,d),outcome(direct,d)
                c=counts[group]; c["rows"]+=1; c["current:"+a]+=1; c["raw:"+b]+=1
                if raw!=cleaned: c["promo_changed_name"]+=1
                if direct.uploader and not p.uploader: c["uploader_evidence_lost"]+=1
                if LEADING.match(cleaned) and not p.uploader and not p.from_caption: c["leading_without_uploader_or_caption"]+=1
                if a!=b:
                    c["different_outcome"]+=1
                    if len(examples[group])<8: examples[group].append({"name":raw,"stored":d.get("show"),"stored_ep":d.get("episodes"),"current":a,"raw":b,"current_title":p.show,"raw_title":direct.show,"raw_ep":direct.episodes})
                seen+=1
                if seen%10000==0: print("AUDIT_PROGRESS "+str(seen),flush=True)
    report={"rows":seen,"groups":{k:dict(v) for k,v in counts.items()},"examples":examples}
    Path("series-layout-audit.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    for k,v in sorted(counts.items()): print("AUDIT_GROUP "+k+" "+json.dumps(dict(v),sort_keys=True),flush=True)
    print("AUDIT_COMPLETE "+str(seen)+" rows. No database writes.",flush=True)
if __name__=="__main__": main()
