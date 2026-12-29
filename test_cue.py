import asyncio
import io
import unittest
from types import SimpleNamespace as N
from unittest.mock import AsyncMock, patch

from cue_game import choose, ordered, outcome, pool, render, streaks
from cue_runtime import Cue, access, config, current_day

def catalogue():
    metadata, art = {}, {}
    for i in range(1,21):
        sid=str(i)
        metadata[sid]={"tmdb":i,"title":f"Series {i}","premiere_year":2010+i%10,
                       "genres":["Drama","Crime"] if i%2 else ["Drama"],"language":"en",
                       "votes":1500+i,"trend_rank":i if i<=5 else None}
        art[sid]={"tmdb":i,"backdrop":f"/image{i}.jpg"}
    return metadata,art

class SelectionTests(unittest.TestCase):
    def test_eligibility_and_identity(self):
        m,b=catalogue()
        b["1"]["tmdb"]=99
        b["2"]["backdrop"]="/../title.jpg"
        m["3"]["votes"]=1
        self.assertEqual(len(pool(m,b)),17)

    def test_three_distinct_questions_and_stable_order(self):
        shows=pool(*catalogue())
        seen=[]
        for n in range(1,4):
            q=choose("2026-12-29",shows,seen,n)
            self.assertNotIn(q["answer"],seen)
            self.assertEqual(len({r["id"] for r in q["options"]}),4)
            self.assertEqual(q,choose("2026-12-29",shows,seen,n))
            self.assertEqual(ordered(q,"2026-12-29",n,42),ordered(q,"2026-12-29",n,42))
            i=next(i for i,r in enumerate(ordered(q,"2026-12-29",n,42)) if r["id"]==q["answer"])
            self.assertEqual([outcome(q,"2026-12-29",n,42,i,stage)[1] for stage in range(3)],[100,70,40])
            self.assertEqual(outcome(q,"2026-12-29",n,42,None,0)[1],0)
            seen.append(q["answer"])

    def test_render_is_cropped_and_metadata_free(self):
        from PIL import Image
        img=Image.new("RGB",(800,400))
        img.paste("red",(0,0,200,400));img.paste("blue",(600,0,800,400))
        buf=io.BytesIO();img.save(buf,format="JPEG",comment=b"Secret title")
        first=Image.open(io.BytesIO(render(buf.getvalue(),0)))
        final=Image.open(io.BytesIO(render(buf.getvalue(),2)))
        self.assertLess(first.width,final.width)
        self.assertNotIn("comment",first.info)
        self.assertNotIn("exif",final.info)

    def test_streaks(self):
        rows=[{"day":"2026-12-28","round":1,"points":100},{"day":"2026-12-29","round":1,"points":0},
              {"day":"2026-12-29","round":2,"points":70}]
        self.assertEqual(streaks(rows,"2026-12-29"),(2,1))
        self.assertEqual(streaks(rows,"2026-12-31"),(0,0))

class Collection:
    def __init__(self):
        self.docs={}
    async def find_one(self,q,*args):
        return next((dict(r) for r in self.docs.values() if all(r.get(k)==v for k,v in q.items())),None)
    def find(self,q,*args):
        async def gen():
            for r in self.docs.values():
                if all(r.get(k)==v for k,v in q.items()):
                    yield dict(r)
        return gen()
    async def insert_one(self,row):
        from pymongo.errors import DuplicateKeyError
        if row["_id"] in self.docs:
            raise DuplicateKeyError("duplicate")
        self.docs[row["_id"]]=dict(row)
    async def update_one(self,q,changes):
        row=await self.find_one(q)
        if not row:
            return N(modified_count=0)
        self.docs[row["_id"]].update(changes["$set"])
        return N(modified_count=1)
    async def create_index(self,*args):
        return None

class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ctx=N(store=N(db=N(cue_days=Collection(),cue_attempts=Collection(),cue_players=Collection())),
                   cfg=N(admins={1},bot_token="test-token"),banned={3},settings=AsyncMock(return_value={}))
        self.game=Cue(self.ctx)
        self.day=current_day()
        self.question=choose(self.day,pool(*catalogue()))
        self.index=str(next(i for i,r in enumerate(ordered(self.question,self.day,1,1)) if r["id"]==self.question["answer"]))

    async def test_private_default(self):
        self.assertEqual(await config(self.ctx),(False,False,19))
        self.assertTrue(access(self.ctx,1,(True,False,19)))
        self.assertFalse(access(self.ctx,2,(True,False,19)))
        self.assertFalse(access(self.ctx,3,(True,True,19)))

    async def test_hint_persists_and_stale_button_cannot_score(self):
        g=self.game
        self.assertEqual(g.current(await g.today(1,self.day)),(1,0))
        self.assertEqual((await g.action(1,self.day,1,0,"hint",self.question))["stage"],1)
        self.assertIsNone(await g.action(1,self.day,1,0,self.index,self.question))
        results=await asyncio.gather(*(g.action(1,self.day,1,1,self.index,self.question) for _ in range(2)))
        self.assertEqual(sum(r is not None for r in results),1)
        self.assertEqual(next(r for r in results if r)["points"],70)
        self.assertEqual(g.current(await g.today(1,self.day)),(2,0))
        self.assertEqual(len(g.attempts.docs),1)

    async def test_pass_three_and_finish(self):
        g=self.game
        for n in range(1,4):
            self.assertEqual((await g.action(1,self.day,n,0,"pass",self.question))["points"],0)
        self.assertEqual(g.current(await g.today(1,self.day)),(None,0))
        self.assertIsNone(await g.action(1,self.day,3,0,"pass",self.question))
        self.assertEqual((await g.stats(1,self.day))[1:],(1,0))

    async def test_opt_in_only(self):
        g=self.game
        await g.subscription(1,False)
        self.assertFalse(g.players.docs)
        await g.subscription(1,True)
        self.assertTrue(g.players.docs[1]["subscribed"])
        await g.subscription(1,False)
        self.assertFalse(g.players.docs[1]["subscribed"])

if __name__=="__main__":
    unittest.main()
