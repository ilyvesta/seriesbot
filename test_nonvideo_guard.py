"""Regression guards for genuine non-video contamination; keep subtitles."""
import unittest
from types import SimpleNamespace as N
from series_parse import parse_series, SeriesParsed
from series_catalog import unsupported_file, from_message, adopted_record

class NonVideoGuardTests(unittest.TestCase):
    def test_layout_cannot_bypass_extension(self):
        for ext in ("pdf","txt","NFO","mp3","flac","PNG"):
            for base in ("Avatar.The.Last.Airbender.S01E01", "S01E01 Avatar The Last Airbender"):
                p=parse_series(base+"."+ext)
                self.assertEqual(p.kind,"none")
                self.assertEqual(p.hint,"non_video_file")
    def test_subtitles_and_video_preserved(self):
        for ext in ("srt","ASS","vtt","idx","sub","mkv","MP4","zip"):
            self.assertFalse(unsupported_file("Example.S01E01."+ext))
        self.assertTrue(unsupported_file("Example.mkv","PDF"))
        self.assertTrue(unsupported_file("Example.pdf","MKV"))
        self.assertEqual(parse_series("Example.S01E01.srt").kind,"episode")
    def test_override_and_adoption_cannot_bypass_extension(self):
        m=N(document=N(file_name="Example.S01E01.pdf",file_unique_id="test",file_size=200),caption="Example S01E01",chat=N(id=-1),id=1)
        p=SeriesParsed(raw="Example.S01E01.mkv",kind="episode",show="Example",season=1,episodes=(1,))
        self.assertIsNone(from_message(m,parsed_override=p))
        self.assertIsNone(adopted_record(m,"Example",None,1,1))
