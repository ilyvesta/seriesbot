import unittest
from bson import BSON
from series_catalog import SeriesFile, duplicate_key, stored_dupe_key, logical_dupe_key, file_update, compact_file_doc, redundant_field

class StorageCompactionTests(unittest.TestCase):
    def record(self,**kw):
        return SeriesFile("uid","sid","Example",None,"episode",1,(1,),False,"",-100123,12,**kw)
    def test_roundtrip_preserves_defaults_and_saved_id(self):
        r=self.record(size=100, name="Example.S01E01.mkv", tg_file_id="cached")
        d=r.as_doc()
        self.assertEqual(SeriesFile.from_doc(d),r)
        for field in ("year","caption","languages","tags","absolute","special","adopted","manual_title","part"):
            self.assertNotIn(field,d)
        self.assertEqual(d["tg_file_id"],"cached")
        self.assertEqual(len(d["dupe_key"]),20)
        self.assertEqual(logical_dupe_key(BSON.encode(d) and BSON(BSON.encode(d)).decode()["dupe_key"]),duplicate_key(r))
    def test_preserve_meaningful_fields(self):
        r=self.record(size=100, resolution="720p",caption="Useful",languages=("en",),tags=("HDR",),special=True,special_label="OVA",adopted=True,manual_title=True,part=2)
        self.assertEqual(SeriesFile.from_doc(r.as_doc()),r)
    def test_update_never_clears_saved_reference(self):
        update=file_update(self.record(size=100))
        self.assertNotIn("tg_file_id",update["$set"])
        self.assertNotIn("tg_file_id",update["$unset"])
        self.assertIn("caption",update["$unset"])
        self.assertNotIn("caption",update["$set"])
    def test_only_exact_defaults_removed(self):
        original={"_id":"x","absolute":False,"caption":"","languages":[],"tags":["HDR"],"part":0,"unknown":None,"manual_title":True}
        self.assertEqual(compact_file_doc(original),{"_id":"x","tags":["HDR"],"part":0,"unknown":None,"manual_title":True})
        self.assertFalse(redundant_field("absolute",0))
    def test_legacy_hash_and_binary_key_same(self):
        k=duplicate_key(self.record(size=100))
        self.assertEqual(logical_dupe_key(k),logical_dupe_key(stored_dupe_key(k)))
        self.assertEqual(len(stored_dupe_key(k)),20)
        self.assertIsNone(stored_dupe_key(None))
