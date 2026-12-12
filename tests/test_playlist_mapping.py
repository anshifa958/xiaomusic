import unittest

from xiaomusic.native_queue import match_qq_playlist


class PlaylistMappingTests(unittest.TestCase):
    def test_id_precedes_position_and_missing_id_uses_verified_order(self):
        songs = [{"qq_numeric_id": "1"}, {"qq_numeric_id": "2"}]
        tracks = [
            {"origin": "xiaowei", "originSongID": "1", "audioID": "a"},
            {"origin": "", "originSongID": "", "audioID": "b"},
        ]
        self.assertEqual(match_qq_playlist(songs, tracks), ["a", "b"])

    def test_reordered_or_incomplete_list_never_uses_position(self):
        songs = [{"qq_numeric_id": "1"}, {"qq_numeric_id": "2"}]
        reordered = [
            {"origin": "", "audioID": "b"},
            {"origin": "xiaowei", "originSongID": "1", "audioID": "a"},
        ]
        self.assertEqual(match_qq_playlist(songs, reordered), ["a", None])
        self.assertEqual(match_qq_playlist(songs, reordered[:1]), [None, None])

    def test_no_anchors_and_conflicting_ids_are_not_guessed(self):
        songs = [{"qq_numeric_id": "1"}, {"qq_numeric_id": "2"}]
        self.assertEqual(
            match_qq_playlist(songs, [{"audioID": "a"}, {"audioID": "b"}]),
            [None, None],
        )
        tracks = [
            {"origin": "xiaowei", "originSongID": "1", "audioID": "a"},
            {"origin": "xiaowei", "originSongID": "1", "audioID": "b"},
        ]
        self.assertEqual(match_qq_playlist(songs, tracks), [None, None])
