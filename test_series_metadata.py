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
