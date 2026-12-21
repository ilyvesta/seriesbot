"""Read-only live guard preflight; never creates preview state or takes a write reservation."""
import asyncio,os,sys,json
from pathlib import Path
from collections import Counter
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from series_catalog import MongoSeriesCatalog
from mst3k_repair import build_registry,guarded
async def main():
    clients=[]
    try:
        for k,db in [('SERIES_MONGO_URI','SERIES_DB'),('SERIES_MONGO_URI_2','SERIES_DB_2')]:
            clients.append((AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,timeoutMS=30000),os.environ.get(db) or os.environ.get('SERIES_DB') or 'seriesbot'))
        p,s=[c[n] for c,n in clients]
        db=FederatedDB(p,s);cat=MongoSeriesCatalog(db)
        async def settings():return await db.settings.find_one({'_id':'main'},{'custom_promos':1,'parser_rules':1,'manual_title_overrides':1}) or {}
        ctx=SimpleNamespace(series_catalog=cat,settings=settings,maintenance_stop=asyncio.Event())
        groups,_,held=await build_registry(ctx)
        counts=Counter(held);accepted=0;files=0
        for g in groups:
            why,_=await guarded(ctx,g)
            if why:counts[why]+=len(g['rows'])
            else:accepted+=1;files+=len(g['rows'])
        print('MST3K_PREFLIGHT',json.dumps({'guarded_groups':accepted,'guarded_files':files,'held_files':dict(counts),'catalogue_writes':0}),flush=True)
    finally:
        for c,_ in clients:await c.close()
if __name__=='__main__':asyncio.run(main())
