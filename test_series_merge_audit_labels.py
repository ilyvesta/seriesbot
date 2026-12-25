import unittest
from tools.series_merge_audit import explicit_episode_label, full_label_matches

class EpisodeEvidenceTests(unittest.TestCase):
    def test_complete_label(self):
        b={'kind':'episode','season':2,'episodes':[13],'name':'S02E13 - The Story of Gangstalicious Part 2.mkv'}
        self.assertEqual(explicit_episode_label(b),'The Story of Gangstalicious Part 2')
        self.assertTrue(full_label_matches(explicit_episode_label(b),'The Story of Gangstalicious: Part 2'))
        self.assertFalse(full_label_matches(explicit_episode_label(b),'The Story of Gangstalicious'))
    def test_verified_number_and_release_tags(self):
        b={'kind':'episode','season':1,'episodes':[9],'name':'Pluribus_2025_S01E09_La_Chica_o_El_Mundo_480p_WEB_DL_x264_200MB.mkv'}
        self.assertEqual(explicit_episode_label(b),'La_Chica_o_El_Mundo')
        self.assertEqual(explicit_episode_label(dict(b,episodes=[8])),'')
        self.assertEqual(explicit_episode_label(dict(b,episodes=[9,10])),'')
        self.assertEqual(explicit_episode_label(dict(b, name='S01E09E10 Dual episode.mkv')),'')
    def test_punctuation_and_article(self):
        self.assertTrue(full_label_matches('Moe.N.a.Lisa',"Moe'N'a Lisa"))
        self.assertTrue(full_label_matches('Bonfire of the Manatees','The Bonfire of the Manatees'))
        self.assertFalse(full_label_matches('Flame','Flame\'s End'))
        self.assertFalse(full_label_matches('Episode 2','Episode 3'))
