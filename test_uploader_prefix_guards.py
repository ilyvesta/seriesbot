import unittest
from series_parse import parse_series
from normalize import normalize

class UploaderPrefixGuards(unittest.TestCase):
    def test_known_prefixes_preserve_episode(self):
        for raw,title in [
            ("@FBM_Tamil.Example.S01E01.720p.mkv","Example"),
            ("@R_A_R_B_G_Example_S01E01_720p.mkv","Example"),
            ("R_A_R_B_G_Example_S01E01_720p.mkv","Example"),
            ("@BM_Links_Example_Show_S01E01_720p.mkv","Example Show"),
            ("@Cinema_Beacon_Example_Show_S01E01_720p.mkv","Example Show"),
            ("@Tamil_Example_S01E01_720p.mkv","Example"),
            ("Tamil Show S01E01 720p.mkv","Tamil Show"),
        ]:
            with self.subTest(raw=raw):
                p=parse_series(raw)
                self.assertEqual((normalize(p.show),p.season,p.episodes),(normalize(title),1,(1,)))
    def test_spaced_release_group_suffix(self):
        p=parse_series("Example.S01E01.720p-R_A_R_B_G.mkv")
        self.assertEqual((p.show,p.season,p.episodes,p.group),("Example",1,(1,),"RARBG"))
