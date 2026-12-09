import unittest,tempfile,json
from pathlib import Path
from unittest.mock import patch
from series_metadata import load,match,lines,poster
class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.sid="a"*12
        self.row={"title":"Example","year":2025,"tmdb":1,"premiere_year":2025,"poster":"/abc.jpg","overview":"<unsafe>","rating":8,"votes":20,"genres":["Drama"]}
    def test_load_and_match(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"seed.json";p.write_text(json.dumps({"schema":1,"entries":{self.sid:self.row}}))
            r=load(p)
            with patch("series_metadata.registry",return_value=r):
                self.assertEqual(match({"_id":self.sid,"title":"Example","year":2025}),self.row)
                self.assertIsNone(match({"_id":self.sid,"title":"Example","year":None}))
            self.assertIn("&lt;unsafe&gt;",lines(self.row))
            self.assertEqual(poster(self.row),"https://image.tmdb.org/t/p/w500/abc.jpg")
    def test_duplicate_production(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"seed.json";p.write_text(json.dumps({"schema":1,"entries":{self.sid:self.row,"b"*12:self.row}}))
            with self.assertRaises(ValueError):load(p)

from unittest.mock import AsyncMock
from types import SimpleNamespace
from series_metadata import decorate,SeriesCard
from handlers import reply_to,edit_of
class InlinePosterTests(unittest.IsolatedAsyncioTestCase):
    async def test_card_no_extra_button_and_preference(self):
        row={"title":"Example","year":2025,"premiere_year":2025,"poster":"/abc.jpg","overview":"Plot"}
        ctx=SimpleNamespace(series_catalog=SimpleNamespace(get_show=AsyncMock(return_value={"_id":"a"*12,"title":"Example","year":2025})))
        rows=[]
        with patch("series_metadata.enabled",AsyncMock(return_value=True)),patch("series_metadata.match",return_value=row):
            text,buttons=await decorate(ctx,"a"*12,1,"Example",rows)
            self.assertEqual(text.poster,"https://image.tmdb.org/t/p/w500/abc.jpg")
            self.assertIn("Plot",text)
            self.assertEqual(buttons,[])
        with patch("series_metadata.enabled",AsyncMock(return_value=False)):
            text,buttons=await decorate(ctx,"a"*12,1,"Example",rows)
            self.assertIsNone(text.poster)
            self.assertEqual(text,"Example")
    async def test_direct_photo_and_fallback(self):
        msg=SimpleNamespace(reply_photo=AsyncMock(return_value="photo"),reply_text=AsyncMock(return_value="text"))
        card=SeriesCard("Example","https://image.tmdb.org/t/p/w500/abc.jpg")
        self.assertEqual(await reply_to(msg)(card),"photo")
        msg.reply_text.assert_not_awaited()
        msg.reply_photo.side_effect=RuntimeError("offline")
        self.assertEqual(await reply_to(msg)(card),"text")
    async def test_remove_stale_photo(self):
        client=SimpleNamespace(send_message=AsyncMock(return_value="text"))
        msg=SimpleNamespace(photo=object(),chat=SimpleNamespace(id=1,type="private"),_client=client,delete=AsyncMock())
        self.assertEqual(await edit_of(msg)(SeriesCard("No metadata")),"text")
        msg.delete.assert_awaited_once()
