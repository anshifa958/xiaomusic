import unittest
from unittest.mock import AsyncMock

from xiaomusic.command_handler import CommandHandler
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

    def test_voice_play_keyword_extraction(self):
        extract = CommandHandler.extract_platform_voice_play_keyword
        self.assertEqual(extract("播放周杰伦的晴天"), "周杰伦的晴天")
        self.assertEqual(extract("小爱同学，来一首稻香。"), "稻香")
        self.assertEqual(extract("我想听 夜曲"), "夜曲")
        self.assertIsNone(extract("播放列表 我的收藏"))
        self.assertIsNone(extract("下一首"))

    def test_artist_normalization(self):
        self.assertEqual(
            PlatformMusicService._format_artists(
                [{"name": "歌手甲"}, {"name": "歌手乙"}]
            ),
            "歌手甲 / 歌手乙",
        )


if __name__ == "__main__":
    unittest.main()
