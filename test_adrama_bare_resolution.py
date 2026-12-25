import unittest
from series_parse import parse_series

class ADramaBareResolutionTest(unittest.TestCase):
    def test_moonshine_all_episode_variants(self):
        for quality,codec in [('540','x264'),('720','x265')]:
            for n in range(1,17):
                group='@ADrama_Lover.' if n<=4 else '@ADrama_Lovers-'
                finale='END.' if n==16 else ''
                name=f'{group}EP{n:02d}.{finale}MoonShine.2021.{quality}.{codec}.HDTV.mkv'
                p=parse_series(name)
                self.assertEqual((p.show.casefold(),p.year,p.season,p.episodes,p.resolution,p.raw),('moonshine',2021,0,(n,),quality+'p',name))
                self.assertIn('adrama_bare_resolution',p.rule_hits)
    def test_legitimate_numbers_not_caught(self):
        for name in ['Room 540 S01E01.720p.mkv','@ADrama_Lovers-EP01.Show.2021.720p.x265.HDTV.mkv','@ADrama_Lovers-EP01.Show.2021.720.mkv']:
            self.assertNotIn('adrama_bare_resolution',parse_series(name).rule_hits)
