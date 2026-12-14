import unittest
from types import SimpleNamespace as N
from unittest.mock import AsyncMock,patch
from multidb import FederatedCollection
from media_audit import check_capacity,run,checkpoint_key

class QuotaAndRequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_replace_existing_secondary(self):
        p=N(replace_one=AsyncMock(return_value=N(matched_count=0)))
        s=N(replace_one=AsyncMock(return_value=N(matched_count=1)))
        db=N(primary={"requests":p},secondary={"requests":s})
        col=FederatedCollection(db,"requests")
        result=await col.replace_one({"_id":"request"},{"open":True},upsert=True)
        self.assertEqual(result.matched_count,1)
        s.replace_one.assert_awaited_once_with({"_id":"request"},{"open":True},upsert=False)
    async def test_new_request_routes_active(self):
        p=N(replace_one=AsyncMock(return_value=N(matched_count=0)),find_one=AsyncMock(return_value=None))
        s=N(replace_one=AsyncMock(return_value=N(matched_count=0)),find_one=AsyncMock(return_value=None))
        db=N(primary={"requests":p},secondary={"requests":s})
        col=FederatedCollection(db,"requests")
        async def active(fn):return await fn(s)
        col._active_write=active
        await col.replace_one({"_id":"new"},{"open":True},upsert=True)
        self.assertEqual(s.replace_one.await_count,2)
        s.replace_one.assert_awaited_with({"_id":"new"},{"open":True},upsert=True)
    async def test_quota_independent(self):
        p=N(database=N(command=AsyncMock(return_value={"dataSize":350319044,"indexSize":129945600})))
        s=N(database=N(command=AsyncMock(return_value={"dataSize":161377382,"indexSize":46440448})))
        self.assertEqual(await check_capacity([p,s]),[1])
    async def test_blocked_primary_checkpoint_never_advances(self):
        class Cursor:
            def limit(self,n):return self
            async def __aiter__(self):
                for r in []:yield r
        p=N(database=N(command=AsyncMock(return_value={"dataSize":481000000})),find=lambda *a:Cursor())
        s=N(database=N(command=AsyncMock(return_value={"dataSize":208000000})),find=lambda *a:Cursor())
        settings={}
        async def set_setting(k,v):settings[k]=v
        ctx=N(store=N(settings=AsyncMock(return_value=settings),set_setting=set_setting),media_audit_stop=False)
        client=N(get_chat=AsyncMock(return_value=N(id=-1001)),get_chat_member=AsyncMock(return_value=N(status="administrator")))
        status=N(edit_text=AsyncMock())
        with patch("media_audit.target",return_value=([p,s],"channel","message_id","sid",None)),patch("media_audit.asyncio.sleep",new=AsyncMock()):
            await run(ctx,client,status,-1001,1,400)
        self.assertEqual(settings[checkpoint_key(-1001,0)],1)
        self.assertEqual(settings[checkpoint_key(-1001,1)],401)
        self.assertIn("paused/partial",status.edit_text.call_args.args[0])
        with patch("media_audit.target",return_value=([p,s],"channel","message_id","sid",None)),patch("media_audit.asyncio.sleep",new=AsyncMock()):
            p.database.command.return_value={"dataSize":200000000}
            await run(ctx,client,status,-1001,1,400,resume=True)
        self.assertEqual(settings[checkpoint_key(-1001,0)],401)
        self.assertIn("complete",status.edit_text.call_args.args[0])
