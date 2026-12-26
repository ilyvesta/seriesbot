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
from release_schedule import fetch_schedule,catalogue_status,local_now,TMDB,briefing_rows
from schedule_identity import expand_bindings
import aiohttp
from digest_v18 import collection

async def main(apply=False,anime_only=False):
    cache_key="anime_schedule" if anime_only else "schedule"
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
        for item in ([{"sid":sid} for sid,c in (settings.get("anime_announcements") or {}).items() if c.get("enabled")] if anime_only else get_digest_shows(settings)):
            sid=await cat.resolve_alias(item["sid"])
            if sid in reg:pinned.append(reg[sid]["tmdb"])
        data=await fetch_schedule(pinned=pinned,anime_only=anime_only)
        if not data.get("shows") or not any(s["episodes"] for s in data["shows"]):
            raise RuntimeError("Empty schedule; previous cache retained")
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            api=TMDB(session,os.environ["TMDB_READ_TOKEN"])
            data["bindings"],data["binding_summary"]=await asyncio.wait_for(expand_bindings(cat,data["shows"],reg,api),timeout=180)
            data["request_count"]+=api.calls
        data["availability"]=await catalogue_status(ctx,data)
        data["reconciled_at"]=local_now().timestamp()
        encoded=BSON.encode({"_id":cache_key,"data":data})
        if len(encoded)>1_000_000:raise RuntimeError("Schedule cache exceeds 1 MB budget")
        counts=Counter(r["status"] for r in data["availability"])
        summary={"shows":len(data["shows"]),"episodes":len(data["availability"]),"statuses":dict(counts),
                 "verified_episode_identities":sum(bool(r["sid"]) for r in data["availability"]),
                 "new_schedule_bindings":len(data["bindings"]),"binding_summary":data["binding_summary"],"request_count":data["request_count"],"cache_bytes":len(encoded),"catalogue_writes":0,
                 "telegram_posts":0,"cache_written":False,
                 "top":[{"title":s["title"],"popularity":s["popularity"],"episodes":len(s["episodes"])} for s in data["shows"][:10]]}
        if not anime_only:
            selected=briefing_rows(data,data["availability"])
            seen=set();summary["premieres"]=[]
            for row in selected:
                tid=row["tmdb"]
                if not row.get("premiere_episode") or tid in seen:continue
                seen.add(tid)
                items=[r for r in selected if r["tmdb"]==tid and r.get("premiere_episode")]
                summary["premieres"].append({"title":row["title"],"tmdb":tid,"verified":bool(row["sid"]),"episode_statuses":dict(Counter(r["status"] for r in items))})
                if len(seen)>=20:break
        if apply:
            col=collection(ctx)
            # Abort if an older prototype created an independent cache on the first cluster.
            if await dbs[0]["series_digest_control"].find_one({"_id":cache_key},{"_id":1}):
                raise RuntimeError("Conflicting primary cache; review before publishing")
            await col.update_one({"_id":cache_key},{"$set":{"data":data}},upsert=True)
            actual=await col.find_one({"_id":cache_key})
            if not actual or actual["data"]!=data:raise RuntimeError("Schedule cache readback mismatch")
            summary["cache_written"]=True
        # Exercise the deployed draft builder with the freshly reconciled cache.
        # No Telegram or database writes from the preview.
        from unittest.mock import patch,AsyncMock
        from series_handlers import build_digest_draft,format_digest_post,digest_footer,digest_group_link
        async def get_settings():return settings
        ctx.settings=get_settings
        ctx.store.settings=get_settings
        until=local_now().timestamp()
        since=float(settings.get("series_digest_last_cutoff") or until-86400)
        if not anime_only and since<until:
            with patch("digest_v18.snapshot",AsyncMock(return_value=data)):
                draft=await build_digest_draft(ctx,since,until)
            entries=[draft["entries"][sid] for sid in draft["order"]]
            assert all(float(entries[i].get("popularity",0))>=float(entries[i+1].get("popularity",0)) for i in range(len(entries)-1))
            summary["preview"]={"selected":len(entries),"scored":sum(bool(x.get("popularity")) for x in entries),"message_chars":len(format_digest_post(entries,"",digest_footer(settings),digest_group_link(settings))) if entries else 0,"titles":[e["title"] for e in entries]}
        out=Path("schedule-preview");out.mkdir(exist_ok=True)
        (out/"summary.json").write_text(json.dumps(summary,indent=2,ensure_ascii=False))
        (out/"schedule.json").write_text(json.dumps(data,ensure_ascii=False,separators=(",",":")))
        print("V18_EXTERNAL_SCHEDULE",json.dumps(summary,ensure_ascii=False),flush=True)
    finally:
        for c in clients:await c.close()

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--apply",action="store_true")
    parser.add_argument("--anime",action="store_true")
    args=parser.parse_args()
    asyncio.run(main(args.apply,args.anime))
