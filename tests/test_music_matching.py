import unittest

from xiaomusic.music_matching import (
    artist_names,
    artists_match,
    song_key,
    voice_song_matches,
)


class MusicMatchingTests(unittest.TestCase):
    def test_voice_song_with_de_in_title_is_not_treated_as_singer(self):
        song = {"title": "爱你的心", "artist": "某歌手"}
        self.assertEqual(voice_song_matches("爱你的心", [song]), [song])

    def test_remove_balanced_brackets_anywhere_in_title(self):
        self.assertEqual(song_key("歌名【翻唱（现场）】 (Remix)"), "歌名")
        self.assertEqual(song_key("前[附注]后《译名》"), "前后")
        self.assertEqual(song_key("Song (Unclosed"), "song (unclosed")
        self.assertEqual(song_key("（只有说明）"), "")

    def test_artist_separators_and_half_threshold(self):
        self.assertEqual(
            artist_names("甲.乙·丙，丁；戊 / 己-庚|辛+壬 & 癸"),
            set("甲乙丙丁戊己庚辛壬癸"),
        )
        self.assertTrue(artists_match("甲·乙；丙-丁", "丙 / 甲"))
        self.assertFalse(artists_match("甲·乙；丙", "乙"))
        self.assertFalse(artists_match("", "甲"))
