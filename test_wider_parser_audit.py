import unittest
from series_parse import parse_series
from normalize import normalize

class WiderParserAuditTests(unittest.TestCase):
    def test_duplicate_labels_require_agreement(self):
        for raw,title,season,ep in [
            ("Udaariyaan_Season_01_Episode_581_S01E581_1080p25_0fps_2661.mkv","Udaariyaan",1,581),
            ("Sasural_Simar_Ka_S02_Season_02_Episode_561_S02E561_1080p25_0fps.mkv","Sasural Simar Ka",2,561),
            ("Saavi_Ki_Savaari_Season_01_Episode_102_S01E102_272p25_0fps_319.mp4","Saavi Ki Savaari",1,102),
            ("Parineetii_Season_01_Episode_279_S01E279_1080p25_0fps_2688.mkv","Parineetii",1,279),
        ]:
            p=parse_series(raw)
            self.assertEqual((normalize(p.show),p.season,p.episodes),(normalize(title),season,(ep,)))
        for raw in ["Example_Season_01_Episode_581_S01E582_1080p.mkv","Example_S02_Season_01_Episode_581_S01E581_1080p.mkv"]:
            self.assertEqual(parse_series(raw).hint,"conflicting_episode_labels")
    def test_export_prefix_preserves_number_and_requires_parent(self):
        for raw,title,eps in [
            ("Tamil_Cartoons_Rare Avatar S1 E01-10.mp4","Avatar",tuple(range(1,11))),
            ("Chutti_TVDRAGON BALL Z S1 E073.mp4","Dragon Ball Z",(73,)),
            ("Copy_of_Udaariyaan_S01E549_New_Episode_24_hours_before_TV_360p_VOOT.mkv","Udaariyaan",(549,)),
            ("Copy of Ben 10 Omniverse - S03E03 - Tummy Trouble-CTK TOONS-.mkv","Ben 10 Omniverse",(3,)),
        ]:
            p=parse_series(raw)
            self.assertEqual((normalize(p.show),p.episodes),(normalize(title),eps))
            self.assertIn("parent_required",p.rule_hits)
        self.assertEqual(parse_series("Copy S01E01 720p.mkv").show,"Copy")
    def test_dimensions_and_wrestling_dates_not_episode_indices(self):
        p=parse_series("Example.S01E03.1920x1080.x264.mkv")
        self.assertEqual((p.show,p.season,p.episodes,p.resolution),("Example",1,(3,),"1080p"))
        p=parse_series("SPACE_WARRIOR_BALDIOS_THE_MOVIE_BD_1920_x_1080_x264_FLAC_part001.mkv")
        self.assertEqual(p.kind,"none")
        p=parse_series("SPACE_WARRIOR_BALDIOS_TV_01_BD_1440_x_1080_x264_FLAC_part001.mkv")
        self.assertNotIn(1080,p.episodes)
        p=parse_series("WWF_Monday_Night_Raw_01_03_94_HD.mp4")
        self.assertEqual((p.show,p.season,p.episodes),("WWE",1994,(103,)))
        self.assertEqual(parse_series("WWF_Monday_Night_Raw_01_04_94_HD.mp4").kind,"none")
    def test_title_first_and_episode_first(self):
        p=parse_series("@ADrama_Lovers_S01EP01_D_P_2021_A_Man_Holding_Flowers_720p_x264.mkv")
        self.assertEqual((normalize(p.show),p.year,p.season,p.episodes),("d p",2021,1,(1,)))
        self.assertEqual(p.ep_title,"A Man Holding Flowers")
        self.assertIn("parent_required",p.rule_hits)
        p=parse_series("None WWE_Rivals_S02E01_Hulk_Hogan_vs_Andre_the_Giant_LQ.mp4")
        self.assertEqual((p.show,p.season,p.episodes),("WWE",2,(1,)))
    def test_second_cluster_layouts(self):
        p=parse_series("Our Girl Series 1 - 01. Episode 1 720p WEB-DL HEVC H265 BONE.mp4")
        self.assertEqual((p.show,p.season,p.episodes),("Our Girl",1,(1,)))
        p=parse_series("MST3K S00E01 Invaders from the Deep (1981).mp4")
        self.assertEqual((p.show,p.year,p.season,p.episodes),("MST3K",None,0,(1,)))
        self.assertEqual(p.ep_title,"Invaders from the Deep (1981)")
        self.assertEqual(parse_series("S00E01_Championsheeps_The_Relay_720p_AMZN_WEB_DL_x265_Ghost.mkv").hint,"episode_title_only")

    def test_mst3k_regular_episode_film_year_is_not_show_year(self):
        for raw,season,episode in [
            ('MST3K S07E06 Laserblast (1978).mp4',7,6),
            ('MST3K S02E06 Ring of Terror (1961).mp4',2,6),
            ('MST3K S09E02 The Phantom Planet (1961).mp4',9,2),
            ('MST3K S10E09 Hamlet (1961).mp4',10,9),
            ('MST3K S13E01 Example (1997).mp4',13,1),
        ]:
            with self.subTest(raw=raw):
                p=parse_series(raw)
                self.assertEqual((p.show,p.year,p.season,p.episodes),('MST3K',None,season,(episode,)))
                self.assertIn('mst3k_episode_film_year',p.rule_hits)
                self.assertIn('parent_required',p.rule_hits)
        p=parse_series('MST3K The Return S01E01 Example (2017).mp4')
        self.assertNotIn('mst3k_episode_film_year',p.rule_hits)
        p=parse_series('Example S07E06 Laserblast (1978).mp4')
        self.assertNotIn('mst3k_episode_film_year',p.rule_hits)
