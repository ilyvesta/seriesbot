import json,hashlib
from collections import defaultdict
from pathlib import Path
from fragment_repair import load_registry
raw=Path("review/preserve.json").read_bytes()
assert hashlib.sha256(raw).hexdigest()=="28561351da3685ae1abe806ea7d7cb690f638760dc6a6b5eda5722c97b086ce3"
data=json.loads(raw);groups=defaultdict(list)
assert len(data)==720
for r in data:
    assert r["tier"]=="preserve" and r["kind"]=="move"
    b=r["before"];a=r["after_fields"]
    assert (a["season"],a["episodes"],a["absolute"])==(b["season"],b["episodes"],b.get("absolute",False))
    groups[r["source_sid"]].append({"before":b,"before_sha256":r["before_sha256"],"after_fields":{k:a[k] for k in ("sid","show","year","dupe_key")}})
assert len(groups)==719
path=Path("fragment-repairs.json")
path.write_text(json.dumps({"schema":1,"groups":[{"source_sid":s,"rows":v} for s,v in sorted(groups.items())]},ensure_ascii=False,separators=(",",":"))+"\n",encoding="utf-8")
g,fp=load_registry()
print("REGISTRY_VERIFIED",len(g),sum(len(x["rows"]) for x in g),path.stat().st_size,fp)
