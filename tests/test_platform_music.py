import unittest
from unittest.mock import AsyncMock

from xiaomusic.platform_music import PlatformMusicService


class PlatformMusicServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_qq_search_response(self):
        service = PlatformMusicService()
        service._request = AsyncMock(
            return_value={
                "code": 200,
                "total": 1,
                "items": [
                    {
                        "songmid": "001abc",
                        "name": "测试歌曲",
                        "singer": [{"name": "测试歌手"}],
                        "album": {"name": "测试专辑"},
                    }
                ],
            }
        )

        result = await service.search("qq", "测试歌曲")

        self.assertEqual(result["data"][0]["id"], "001abc")
        self.assertEqual(result["data"][0]["artist"], "测试歌手")

    async def test_netease_search_response(self):
        service = PlatformMusicService()
        service._request = AsyncMock(
            return_value={
                "code": 200,
                "result": {
                    "songCount": 1,
                    "songs": [
                        {
                            "id": 123,
                            "name": "测试歌曲",
                            "ar": [{"name": "测试歌手"}],
                            "al": {
                                "name": "测试专辑",
                                "picUrl": "https://img.example/1.jpg",
                            },
                            "dt": 180000,
                        }
                    ],
                },
            }
        )

        result = await service.search("netease", "测试歌曲")

        self.assertEqual(result["data"][0]["id"], "123")
        self.assertEqual(result["data"][0]["artist"], "测试歌手")
        self.assertEqual(result["data"][0]["cover"], "https://img.example/1.jpg")

    async def test_qq_play_url_nested_response(self):
        service = PlatformMusicService()
        service._request = AsyncMock(
            return_value={
                "code": 200,
                "data": {
                    "playUrl": {"001abc": {"url": "https://audio.example/qq.m4a"}}
                },
            }
        )

        result = await service.get_play_url("qq", "001abc")

        self.assertEqual(result, "https://audio.example/qq.m4a")

    async def test_netease_play_url_response(self):
        service = PlatformMusicService()
        service._request = AsyncMock(
            return_value={
                "code": 200,
                "data": [{"id": 123, "url": "https://audio.example/ncm.mp3"}],
            }
        )

        result = await service.get_play_url("netease", "123")

        self.assertEqual(result, "https://audio.example/ncm.mp3")

    async def test_netease_prefers_enhanced_v1_play_url(self):
        service = PlatformMusicService()
        service._request = AsyncMock(
            return_value={
                "code": 200,
                "data": [{"id": 123, "url": "https://audio.example/exhigh.flac"}],
            }
        )

        result = await service.get_play_url("netease", "123")

        self.assertEqual(result, "https://audio.example/exhigh.flac")
        service._request.assert_awaited_once_with(
            "netease", "/song/url/v1", {"id": "123", "level": "exhigh"}
        )

    async def test_netease_falls_back_when_v1_has_no_url(self):
        service = PlatformMusicService()
        service._request = AsyncMock(
            side_effect=[
                {"code": 200, "data": [{"id": 123, "url": None}]},
                {
                    "code": 200,
                    "data": [{"id": 123, "url": "https://audio.example/fallback.mp3"}],
                },
            ]
        )

        result = await service.get_play_url("netease", "123")

        self.assertEqual(result, "https://audio.example/fallback.mp3")
        self.assertEqual(service._request.await_count, 2)

    def test_artist_normalization(self):
        self.assertEqual(
            PlatformMusicService._format_artists(
                [{"name": "歌手甲"}, {"name": "歌手乙"}]
            ),
            "歌手甲 / 歌手乙",
        )

    async def test_qq_user_created_playlists_are_included(self):
        service = PlatformMusicService()
        service._request = AsyncMock(
            return_value={
                "code": 200,
                "playlist": [
                    {
                        "tid": 123,
                        "dirId": 1,
                        "dirName": "自建歌单",
                        "picUrl": "https://example.org/cover.jpg",
                        "songNum": 29,
                    },
                    {
                        "tid": 456,
                        "name": "收藏歌单",
                        "picUrl": "https://example.org/other.jpg",
                    },
                ],
            }
        )
        result = await service.list_playlists("qq")
        self.assertEqual(len(result["data"]), 2)
        self.assertEqual(
            result["data"][0],
            {
                "id": "123",
                "name": "自建歌单",
                "cover": "https://example.org/cover.jpg",
                "count": 29,
                "provider": "qq",
            },
        )

    async def test_qq_playlist_pages_are_combined_without_duplicates(self):
        service = PlatformMusicService()
        service._request = AsyncMock(
            side_effect=[
                {
                    "playlist": [{"tid": 1, "dirName": "自建"}],
                    "more": True,
                    "nextFavoriteOffset": 10,
                },
                {
                    "playlist": [
                        {"tid": 1, "dirName": "自建"},
                        {"tid": 2, "name": "收藏"},
                    ],
                    "more": False,
                },
            ]
        )
        result = await service.list_playlists("qq")
        self.assertEqual([item["id"] for item in result["data"]], ["1", "2"])
        self.assertEqual(service._request.await_args.args[2], {"favoriteOffset": 10})

    async def test_qq_playlist_tracks_are_read_across_pages(self):
        service = PlatformMusicService()
        service._request = AsyncMock(
            side_effect=[
                {"songs": [{"mid": "a", "name": "A"}], "more": True},
                {"songs": [{"mid": "b", "name": "B"}], "more": False},
            ]
        )
        result = await service.playlist_detail("qq", "123")
        self.assertEqual([song["id"] for song in result["data"]], ["a", "b"])
        self.assertEqual(service._request.await_args.args[2]["offset"], 1)

    async def test_qq_parallel_pages_keep_original_order(self):
        service = PlatformMusicService()

        async def request(provider, path, params):
            offset = params["offset"]
            values = ["a", "b", "c", "d", "e"][offset : offset + 2]
            return {
                "songs": [{"mid": value, "name": value} for value in values],
                "total": 5,
                "more": offset + len(values) < 5,
            }

        service._request = AsyncMock(side_effect=request)
        result = await service.playlist_detail("qq", "123")
        self.assertEqual([song["id"] for song in result["data"]], list("abcde"))

    async def test_netease_playlist_refresh_uses_fresh_request(self):
        service = PlatformMusicService()
        service._request = AsyncMock(
            side_effect=[
                {"data": {"account": {"id": 12}}},
                {"playlist": [{"id": 99, "name": "保留歌单"}]},
            ]
        )
        result = await service.list_playlists("netease")
        self.assertEqual([p["id"] for p in result["data"]], ["99"])
        status_args, playlist_args = service._request.await_args_list
        self.assertIn("timestamp", status_args.args[2])
        self.assertIn("timestamp", playlist_args.args[2])


if __name__ == "__main__":
    unittest.main()
