"""External SeriesBot schedule refresh. No Telegram connection.

Default is a read-only preview. --apply updates exactly one cache document
on the secondary series database; no catalogue, settings or publication writes.
"""
import argparse
import asyncio
import json
import os
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from bson import BSON
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from series_catalog import MongoSeriesCatalog
from series_handlers import get_digest_shows
from series_metadata import registry
from release_schedule import fetch_schedule,catalogue_status,local_now
from digest_v18 import collection

async def main(apply=False):
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=60000)
             for k in ("SERIES_MONGO_URI","SERIES_MONGO_URI_2")]
    dbs=[c[os.getenv(k) or os.getenv("SERIES_DB") or "seriesbot"] for c,k in zip(clients,("SERIES_DB","SERIES_DB_2"))]
    try:
        fdb=FederatedDB(*dbs)
        cat=MongoSeriesCatalog(fdb)
        settings=await fdb.settings.find_one({"_id":"main"}) or {}
        ctx=SimpleNamespace(store=SimpleNamespace(db=fdb),series_catalog=cat)
        reg=registry()
        if not reg:raise RuntimeError("Verified metadata seed unavailable")
        pinned=[]
        for item in get_digest_shows(settings):
            sid=await cat.resolve_alias(item["sid"])
            if sid in reg:pinned.append(reg[sid]["tmdb"])
        data=await fetch_schedule(pinned=pinned)
        if not data.get("shows") or not any(s["episodes"] for s in data["shows"]):
            raise RuntimeError("Empty schedule; previous cache retained")
        data["availability"]=await catalogue_status(ctx,data)
        data["reconciled_at"]=local_now().timestamp()
        encoded=BSON.encode({"_id":"schedule","data":data})
        if len(encoded)>1_000_000:raise RuntimeError("Schedule cache exceeds 1 MB budget")
        counts=Counter(r["status"] for r in data["availability"])
        summary={"shows":len(data["shows"]),"episodes":len(data["availability"]),"statuses":dict(counts),
                 "verified_episode_identities":sum(bool(r["sid"]) for r in data["availability"]),
                 "request_count":data["request_count"],"cache_bytes":len(encoded),"catalogue_writes":0,
                 "telegram_posts":0,"cache_written":False,
                 "top":[{"title":s["title"],"popularity":s["popularity"],"episodes":len(s["episodes"])} for s in data["shows"][:10]]}
        if apply:
            col=collection(ctx)
            # Abort if an older prototype created an independent cache on the first cluster.
            if await dbs[0]["series_digest_control"].find_one({"_id":"schedule"},{"_id":1}):
                raise RuntimeError("Conflicting primary cache; review before publishing")
            await col.update_one({"_id":"schedule"},{"$set":{"data":data}},upsert=True)
            actual=await col.find_one({"_id":"schedule"})
            if not actual or actual["data"]!=data:raise RuntimeError("Schedule cache readback mismatch")
            summary["cache_written"]=True
        out=Path("schedule-preview");out.mkdir(exist_ok=True)
        (out/"summary.json").write_text(json.dumps(summary,indent=2,ensure_ascii=False))
        (out/"schedule.json").write_text(json.dumps(data,ensure_ascii=False,separators=(",",":")))
        print("V18_EXTERNAL_SCHEDULE",json.dumps(summary,ensure_ascii=False),flush=True)
    finally:
        for c in clients:await c.close()

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--apply",action="store_true")
    asyncio.run(main(parser.parse_args().apply))
