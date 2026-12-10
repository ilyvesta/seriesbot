import unittest
from types import SimpleNamespace as N
from unittest.mock import AsyncMock,patch
from series_handlers import _missing_series
from series_metadata import decorate
class HandlerFlows(unittest.IsolatedAsyncioTestCase):
    async def test_series_miss_is_bound_to_message_and_owner(self):
        counts={}
        def add(k,n=1):counts[k]=counts.get(k,0)+n
        ctx=N(stats=N(add=add),settings=AsyncMock(return_value={"group_miss_mode":"smart"}),store=N(add_miss=AsyncMock()),series_sessions={},watch=lambda *a:None)
        show=AsyncMock(return_value=N(chat=N(id=-1),id=2,photo=None))
        with patch("series_handlers._result_ttl",AsyncMock(return_value=7)):
            await _missing_series(ctx,show,1,"thank you","thank you",True)
            show.assert_not_awaited()
            await _missing_series(ctx,show,1,"Example S01E07","Example S01E07",True)
            show.assert_awaited_once()
        self.assertEqual(ctx.series_sessions[(-1,2)]["request"],"Example S01E07")
        self.assertEqual(ctx.series_sessions[(-1,2)]["owner"],1)
        self.assertEqual(counts["group_ignored_miss"],1)
    async def test_group_images_do_not_change_private_cards(self):
        settings={"group_metadata_enabled":True,"group_images_enabled":False,"private_image_style":"banner"}
        ctx=N(settings=AsyncMock(return_value=settings),series_catalog=N(get_show=AsyncMock(return_value={}),user_stats_col=N(find_one=AsyncMock(return_value={}))))
        row={"title":"Example","year":2025,"premiere_year":2025,"poster":"/p.jpg","tmdb":7,"overview":"Plot"}
        with patch("series_metadata.match",return_value=row),patch("artwork.registry",return_value={"id":{"tmdb":7,"backdrop":"/b.jpg"}}):
            private,_=await decorate(ctx,"id",1,"Example",[],False)
            group,_=await decorate(ctx,"id",1,"Example",[],True)
            self.assertTrue(private.poster.endswith("/w780/b.jpg"))
            self.assertIsNone(group.poster)
            self.assertIn("Plot",group)
            settings["group_metadata_enabled"]=False
            group,_=await decorate(ctx,"id",1,"Example",[],True)
            self.assertEqual(group,"Example")
