import unittest,json,tempfile
from pathlib import Path
from fragment_repair import load_registry,after_doc,digest
class RegistryTests(unittest.TestCase):
    def test_frozen_registry(self):
        groups,fp=load_registry()
        self.assertEqual(len(groups),719)
        self.assertEqual(sum(len(g["rows"]) for g in groups),720)
        for g in groups:
            for r in g["rows"]:
                b=r["before"];a=after_doc(r)
                self.assertEqual(digest(b),r["before_sha256"])
                self.assertEqual({k:v for k,v in b.items() if k not in r["after_fields"]},{k:v for k,v in a.items() if k not in r["after_fields"]})
    def test_tamper_rejected(self):
        obj=json.loads(Path("fragment-repairs.json").read_text())
        obj["groups"][0]["rows"][0]["before"]["name"]="tampered"
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"r.json";p.write_text(json.dumps(obj))
            with self.assertRaises(ValueError):load_registry(p)
    def test_numbering_change_rejected(self):
        obj=json.loads(Path("fragment-repairs.json").read_text())
        obj["groups"][0]["rows"][0]["after_fields"]["season"]=99
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"r.json";p.write_text(json.dumps(obj))
            with self.assertRaises(ValueError):load_registry(p)


import asyncio,copy
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch,AsyncMock
from fragment_repair import guard,preview,apply,STATE,PREFIX,after_doc
def matches(d,q):
    for k,v in q.items():
        x=d.get(k)
        if isinstance(v,dict):
            if "$in" in v and x not in v["$in"]:return False
            if "$ne" in v and x==v["$ne"]:return False
        elif isinstance(x,list):
            if v!=x and v not in x:return False
        elif x!=v:return False
    return True
class Cursor:
    def __init__(self,ds):self.ds=ds
    def limit(self,n):self.ds=self.ds[:n];return self
    def __aiter__(self):
        async def gen():
            for d in self.ds:yield copy.deepcopy(d)
        return gen()
class Col:
    def __init__(self,docs=()):self.docs={d["_id"]:copy.deepcopy(d) for d in docs}
    def find(self,q,p=None):
        return Cursor([d for d in self.docs.values() if matches(d,q)])
    async def find_one(self,q,p=None):
        return next((copy.deepcopy(d) for d in self.docs.values() if matches(d,q)),None)
    async def count_documents(self,q):return sum(matches(d,q) for d in self.docs.values())
    async def update_one(self,q,u,upsert=False):
        d=next((d for d in self.docs.values() if matches(d,q)),None)
        if d is None:
            if not upsert:return
            d={"_id":q["_id"],**copy.deepcopy(u.get("$setOnInsert",{}))}
            self.docs[d["_id"]]=d
        d.update(copy.deepcopy(u.get("$set",{})))
        for k,v in u.get("$inc",{}).items():d[k]=d.get(k,0)+v
class FakeCat:
    def __init__(self,g):
        b=g["rows"][0]["before"];a=g["rows"][0]["after_fields"]
        self.files=Col([r["before"] for r in g["rows"]]+[{"_id":"existing1","sid":a["sid"]},{"_id":"existing2","sid":a["sid"]}])
        self.shows=Col([{"_id":b["sid"],"title":b["show"],"year":b.get("year"),"count":len(g["rows"])},{"_id":a["sid"],"title":a["show"],"year":a["year"],"count":2}])
        self.maintenance_state=Col()
        self.aliases=Col();self.watch=Col();self.progress=Col();self.requests=Col();self.movies=Col()
        self.fail_recount=False
    @asynccontextmanager
    async def _catalogue_write(self,name):yield
    async def refresh_show_counts(self,ids):
        if self.fail_recount:
            self.fail_recount=False
            raise RuntimeError("simulated interruption")
        for s in ids:
            n=await self.files.count_documents({"sid":s})
            if n:self.shows.docs[s]["count"]=n
            else:self.shows.docs.pop(s,None)
class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.group=next(g for g in load_registry()[0] if len(g["rows"])==1)
        self.cat=FakeCat(self.group)
        self.ctx=SimpleNamespace(series_catalog=self.cat,settings=AsyncMock(return_value={}),maintenance_stop=asyncio.Event())
        self.p1=patch("fragment_repair.load_registry",return_value=([self.group],"test-registry"))
        self.p2=patch("fragment_repair.snapshot",new=AsyncMock(return_value=([],{},{},{},set())))
        self.p1.start();self.p2.start();self.addCleanup(self.p1.stop);self.addCleanup(self.p2.stop)
    async def test_preview_and_apply(self):
        p=await preview(self.ctx);self.assertEqual(p["planned"],1)
        r=self.group["rows"][0];self.assertEqual(await self.cat.files.find_one({"_id":r["before"]["_id"]}),r["before"])
        with self.assertRaises(ValueError):await apply(self.ctx,"wrong")
        p=await apply(self.ctx,p["token"])
        self.assertEqual((p["status"],p["applied"],p["held"]),("complete",1,0))
        self.assertEqual(await self.cat.files.find_one({"_id":r["before"]["_id"]}),after_doc(r))
        self.assertIsNone(await self.cat.shows.find_one({"_id":self.group["source_sid"]}))
        self.assertEqual(len([x for x in self.cat.maintenance_state.docs if x.startswith(PREFIX)]),1)
    async def test_resume_after_file_write(self):
        p=await preview(self.ctx);self.cat.fail_recount=True
        with self.assertRaises(RuntimeError):await apply(self.ctx,p["token"])
        self.assertTrue(self.cat.maintenance_state.docs[STATE]["pending"])
        r=self.group["rows"][0];self.assertEqual(await self.cat.files.find_one({"_id":r["before"]["_id"]}),after_doc(r))
        p=await apply(self.ctx,resume=True)
        self.assertEqual((p["status"],p["applied"],p["held"]),("complete",1,0))
    async def test_stale_after_preview(self):
        p=await preview(self.ctx);u=self.group["rows"][0]["before"]["_id"]
        self.cat.files.docs[u]["caption"]="changed"
        p=await apply(self.ctx,p["token"])
        self.assertEqual((p["applied"],p["held"]),(0,1))
        self.assertEqual(self.cat.files.docs[u]["sid"],self.group["source_sid"])
    async def test_user_reference_hold(self):
        self.cat.watch.docs["user"]={"_id":"user","sids":[self.group["source_sid"]]}
        p=await preview(self.ctx)
        self.assertEqual(p["planned"],0)
        self.assertEqual(p["preview_held"],{"user reference":1})
    async def test_new_source_child_hold(self):
        p=await preview(self.ctx)
        self.cat.files.docs["extra"]={"_id":"extra","sid":self.group["source_sid"]}
        p=await apply(self.ctx,p["token"])
        self.assertEqual((p["applied"],p["held"]),(0,1))
    async def test_manual_target_hold(self):
        self.cat.shows.docs[self.group["rows"][0]["after_fields"]["sid"]]["manual_title"]=True
        p=await preview(self.ctx);self.assertEqual(p["planned"],0)
    async def test_incoming_alias_hold(self):
        self.cat.aliases.docs["old"]={"_id":"old","sid":self.group["source_sid"]}
        p=await preview(self.ctx);self.assertEqual(p["planned"],0)
