"""Complete held spacing pairs using corroborated catalogue and provider episode evidence.
Target records (including existing text packs) are fingerprinted but never changed.
"""
import asyncio,os,sys,json,hashlib,re
from pathlib import Path
from collections import defaultdict,Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from multidb import FederatedDB
from tools.apply_protected_years import apply_group
from tools.apply_release_pairs import snapshot,manifest,metadata_safe,protected_file
from tools.spelling_identity_audit import provider_candidates,proof,compact
from tools.identity_audit import TMDB,verified_candidate
from tools.trinity_office_audit import production
from tools.apply_remaining_verified import compatible_caption
from series_catalog import _strip_custom_promos
from series_parse import parse_series
from normalize import normalize

PAIRS=[('171a57b7c179','46ba8865b2e6',61381,206,'Black-ish',2014),('f8ce17eb5de9','8f6fa7d8ddcd',13943,195,'Beavis and Butt-head',1993)]

def episode_label(name):
    m=re.search(r'(?i)(?<![a-z0-9])s\d{1,3}e\d{1,4}(?:[ ._+\-]*e\d{1,4})*[ ._-]+(.+?)\.(?:mp4|mkv|avi)$',name)
    if not m:return ''
    t=m[1]
    if re.search(r'(?i)(?:\d{3,4}p|x26[45]|webrip|bluray|hdtv|@)',t):return ''
    return compact(t)

# Audited spelling/truncation differences confined to the original 1993 show,
# exact season and episode slots, and the two known catalogue identities.
BEAVIS_TITLE_VARIANTS={
    (2,(20,)):("Babies R Us","Babes 'R' Us"),
    (4,(5,)):("They're Coming to Take Me Away Huh Huh","They're Coming to Take Me Away Huh"),
    (4,(8,)):("Lets Clean Up","Let's Clean It Up"),
    (4,(15,)):("Masame Blavatsky","Madame Blavatsky"),
    (4,(28,)):("VS the Vending Machine","Beavis and Butt head vs the Vending"),
    (5,(35,)):("Buttnicks","Buttniks"),
}
def beavis_title_match(se,eps,source,targets):
    if source and source in targets:return True
    pair=BEAVIS_TITLE_VARIANTS.get((se,eps))
    return bool(pair and source==compact(pair[0]) and compact(pair[1]) in targets)

def plan():
    dbs=__import__('tools.preview_year_consolidation',fromlist=['connect']).connect()
    tm=TMDB(os.environ['TMDB_READ_TOKEN'],200)
    seed=json.loads(Path('metadata/series-metadata.json').read_text())['entries']
    art=json.loads(Path('metadata/backdrops.json').read_text())
    try:
        cfg=[db.settings.find_one({'_id':'main'},{'series_promos':1}) or {} for db in dbs]
        promos={x for c in cfg for x in c.get('series_promos',[])}
        plans=[]
        for a,b,tid,count,title,year in PAIRS:
            s=snapshot(dbs,a,b)
            if not s:print('HELD_PAIR_HOLD',tid,'identity_changed',flush=True);continue
            by,files=s
            if by[a]['count']!=count or any(d.get('year') is not None for d in by.values()) or compact(by[a]['title'])!=compact(by[b]['title']) or not metadata_safe(seed,art,a,b,tid):
                print('HELD_PAIR_HOLD',tid,'metadata_or_identity_changed',flush=True);continue
            candidates=provider_candidates(tm,list(by.values()))
            if not candidates or any(not (v:=verified_candidate(d,proof(dbs,d),candidates,tm)) or v[0]['id']!=tid for d in by.values()):
                print('HELD_PAIR_HOLD',tid,'provider_evidence_changed',flush=True);continue
            # Two independently anchored productions were established by the
            # prior audit. For Black-ish, use TVmaze for different provider
            # season lengths as well, rather than inventing a mapping.
            prod=None
            if tid==61381:
                try:prod=production(tm,title,year,'US')
                except Exception as e:print('HELD_PAIR_HOLD',tid,'tvmaze_provider',type(e).__name__,flush=True);continue
                if prod['tmdb']!=tid:raise RuntimeError('Production changed')
            target_labels=defaultdict(set);target_slots=set()
            for _,f in files:
                if f['sid']!=b or protected_file(f):continue
                p=parse_series(_strip_custom_promos(f.get('name') or '',promos))
                se=f.get('season');eps=tuple(f.get('episodes') or [])
                if compact(p.show)!=compact(by[b]['title']) or p.kind!='episode' or (p.season,tuple(p.episodes))!=(se,eps) or p.special or p.part:continue
                target_slots.add((se,eps))
                if (label:=episode_label(f.get('name') or '')):target_labels[(se,eps)].add(label)
            holds=Counter();anchors=0
            for _,f in files:
                if f['sid']!=a:continue
                p=parse_series(_strip_custom_promos(f.get('name') or '',promos))
                se=f.get('season');eps=tuple(f.get('episodes') or [])
                if protected_file(f) or compact(p.show)!=compact(by[a]['title']) or p.kind!='episode' or (p.season,tuple(p.episodes))!=(se,eps) or not eps or p.special or p.part or p.absolute or (p.year and p.year!=year) or not compatible_caption(f,p,promos):
                    holds['source_file_conflict']+=1;continue
                if (se,eps) not in target_slots:
                    holds['no_target_slot']+=1;continue
                if tid==13943:
                    # Same episode title in both already-verified catalogue
                    # identities, including season zero and split segments.
                    lab=episode_label(f.get('name') or '')
                    if not beavis_title_match(se,eps,lab,target_labels[(se,eps)]):
                        holds['episode_title_disagreement']+=1;continue
                    anchors+=1
                else:
                    # Require a known slot from at least one independently
                    # identified provider plus the existing target release.
                    if not se or any(e not in tm.season(tid,se) and (se,e) not in prod['episodes'] for e in eps):
                        holds['provider_slot_unconfirmed']+=1;continue
                    for c in candidates:
                        if c['id']!=tid and any(e in tm.season(c['id'],se) for e in eps):
                            holds['competing_production_slot']+=1;break
                    else:anchors+=1
            if holds or anchors!=count:
                print('HELD_PAIR_HOLD',tid,json.dumps(dict(holds)),anchors,flush=True);continue
            plans.append(manifest(a,b,tid,files,'verified_spacing_candidate'))
            print('HELD_PAIR_READY',tid,anchors,flush=True)
        return plans
    finally:
        for db in dbs:db.client.close()

async def main():
    proposals=await asyncio.to_thread(plan)
    clients=[AsyncMongoClient(os.environ[k],serverSelectionTimeoutMS=15000,socketTimeoutMS=120000) for k in ('SERIES_MONGO_URI','SERIES_MONGO_URI_2')]
    dbs=[c[os.getenv(k) or os.getenv('SERIES_DB') or 'seriesbot'] for c,k in zip(clients,('SERIES_DB','SERIES_DB_2'))]
    try:
        fdb=FederatedDB(*dbs);counts=Counter()
        for r in proposals:
            fp=hashlib.sha256(json.dumps(r,sort_keys=True,separators=(',',':')).encode()).hexdigest()
            status,n=await apply_group(fdb,dbs,r,fp,False)
            counts[status]+=1
            print('HELD_PAIR_RESULT',r['source_sid'],r['target_sid'],status,n,flush=True)
            await asyncio.sleep(5)
        print('HELD_PAIR_COMPLETE',json.dumps(dict(counts)),flush=True)
    finally:
        for c in clients:await c.close()
if __name__=='__main__':asyncio.run(main())
