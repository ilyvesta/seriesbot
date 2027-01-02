import unittest
from normalize import normalize
from series_parse import parse_series

class DragonBallRepeatedEpisode(unittest.TestCase):
    def test_observed_variants_keep_numbers_and_raw(self):
        for episode in range(7,19):
            for ext in ('mkv','mp4','webm'):
                raw=f'@Tamilcartoontv1 {episode}dragonball heroes ep{episode}.{ext}'
                p=parse_series(raw)
                with self.subTest(raw=raw):
                    self.assertEqual((normalize(p.show),p.season,p.episodes,p.raw),('dragonball heroes',0,(episode,),raw))
                    self.assertFalse(p.absolute)
                    self.assertIn('dragonball_repeated_episode',p.rule_hits)
    def test_conflicting_and_unrelated_titles_are_not_rewritten(self):
        for raw in ('@Tamilcartoontv1 9dragonball heroes ep8.webm',
                    '9dragonball heroes ep9.webm',
                    '@Other 9dragonball heroes ep9.webm',
                    '@Tamilcartoontv1 9other show ep9.webm',
                    '@Tamilcartoontv1 9dragonball heroes ep9.zip'):
            self.assertNotIn('dragonball_repeated_episode',parse_series(raw).rule_hits)
    def test_existing_unprefixed_uploader_layout_is_unchanged(self):
        p=parse_series('@Tamilcartoontv1 dragonball heroes ep6.webm')
        self.assertEqual((normalize(p.show),p.season,p.episodes),('dragonball heroes',0,(6,)))
        self.assertNotIn('dragonball_repeated_episode',p.rule_hits)

class DragonBallRegistry(unittest.TestCase):
    def test_default_registry_preserves_old_batches_and_adds_only_twelve(self):
        from group_repair import PATH, SUPPLEMENT_PATH, load_manifest, split_batches
        old,_=load_manifest(PATH)
        extra,_=load_manifest(SUPPLEMENT_PATH)
        all_entries,_=load_manifest()
        self.assertEqual(len(extra),12)
        self.assertEqual(sum(x['count'] for x in extra),12)
        self.assertEqual(all_entries,old+extra)
        self.assertTrue(all(x['target']==extra[0]['target'] for x in extra))
        self.assertEqual(split_batches(all_entries)[:-1],split_batches(old)[:-1])
        self.assertEqual(split_batches(all_entries)[-1],split_batches(old)[-1]+extra)


class AVAnimeLayout(unittest.TestCase):
    def test_observed_anime_recovery(self):
        from series_catalog import _resolve_parsed, show_id
        for raw_title, title, episodes in (
            ('Dragon Ball Beerus','Dragon Ball Super: Beerus',range(1,13)),
            ('Spirit Circle','Spirit Circle',range(1,8)),
            ('The Reincarnated Elf','The Reincarnated Elf',range(1,2)),
        ):
            for ep in episodes:
                for quality in ('480p','720p','1080p'):
                    raw=f'[ΛV] Ep-{ep:02d} S1 {raw_title} [Sub] [{quality}].mkv'
                    p,_=_resolve_parsed(raw,'')
                    self.assertEqual((p.kind,p.show,p.season,p.episodes,p.resolution),('episode',title,1,(ep,),quality))
                    self.assertIn('av_anime_episode',p.rule_hits)
                    self.assertNotIn('parent_required',p.rule_hits)
                    if raw_title=='Dragon Ball Beerus':
                        self.assertEqual(show_id(p.show,p.year),'7721bcc9e99b')

    def test_unverified_layouts_do_not_gain_auto_admission(self):
        for raw in ('[ΛV] Ep-01 S1 Some Show.mkv',
                    '[ΛV] Ep-01 S1 Some Show E02 [Sub] [720p].mkv',
                    '[ΛV] Ep-01 S1 Some Show Movie [Sub] [720p].mkv',
                    '[ΛV] Ep-00 S1 Some Show [Sub] [720p].mkv',
                    '[ΛV] Ep-01 S0 Some Show [Sub] [720p].mkv',
                    '[ΛV] Ep-01 S1 Some Show [Sub] [720p].srt'):
            self.assertNotIn('av_anime_episode',parse_series(raw).rule_hits)
