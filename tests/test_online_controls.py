"""Exercise the online queue without network access or physical speakers."""

import ast
import asyncio
import logging
import math
import random
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock


def extract_class(path, name, methods, namespace):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    original = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name
    )
    nodes = [
        n
        for n in original.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in methods
    ]
    cls = ast.ClassDef(name=name, bases=[], keywords=[], body=nodes, decorator_list=[])
    exec(
        compile(
            ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[])),
            path,
            "exec",
        ),
        namespace,
    )
    return namespace[name]


methods = {
    "platform_playlist_play",
    "platform_play_songs",
    "_platform_play_queue_item",
    "_platform_play_queue_item_impl",
    "_platform_remaining",
    "_platform_queue_wait",
    "cancel_platform_queue",
    "platform_playback_status",
    "sync_platform_position",
    "_platform_result_ok",
    "_platform_transport",
    "platform_control",
    "play_next",
    "play_prev",
    "platform_daily_play",
    "platform_voice_artist_play",
    "_voice_provider_and_keyword",
}
service = SimpleNamespace(
    get_play_url=AsyncMock(return_value="https://example.org/audio"),
    daily_recommendations=AsyncMock(),
    song_detail=AsyncMock(
        return_value={
            "id": "1",
            "title": "First",
            "artist": "Singer",
            "duration": 100000,
        }
    ),
)
ns = {
    "asyncio": asyncio,
    "random": random,
    "time": time,
    "math": math,
    "platform_music_service": service,
}
Player = extract_class("xiaomusic/xiaomusic.py", "XiaoMusic", methods, ns)
Parser = extract_class(
    "xiaomusic/command_handler.py",
    "CommandHandler",
    {
        "is_daily_recommendation_request",
        "extract_platform_voice_play_keyword",
        "extract_platform_voice_playlist_keyword",
        "extract_platform_voice_artist_keyword",
    },
    {"re": __import__("re")},
)
Recommendations = extract_class(
    "xiaomusic/platform_music.py",
    "PlatformMusicService",
    {"_data", "_format_artists", "daily_recommendations", "song_detail"},
    {"time": time, "quote": __import__("urllib.parse", fromlist=["quote"]).quote},
)
Speaker = extract_class(
    "xiaomusic/device_player.py", "XiaoMusicDevice", {"_get_audio_id"}, {"time": time}
)


class OnlineControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.p = Player()
        self.p._platform_queues = {}
        self.p._platform_queue_tasks = {}
        self.p.log = logging.getLogger("test")
        self.p.play_url = AsyncMock(return_value=[{"code": 0}])
        self.p.music_library = SimpleNamespace(_get_proxy_url=lambda url, is_radio: url)
        self.mina = SimpleNamespace(
            player_pause=AsyncMock(return_value={"code": 0}),
            player_play=AsyncMock(return_value={"code": 0}),
            ubus_request=AsyncMock(return_value={"code": 0}),
        )
        self.device = SimpleNamespace(
            group_name="room",
            auth_manager=SimpleNamespace(mina_service=self.mina),
            get_player_status=AsyncMock(
                return_value={"play_song_detail": {"position": 25000}}
            ),
        )
        self.p.device_manager = SimpleNamespace(
            devices={"d": self.device}, get_group_device_id_list=lambda _: ["speaker"]
        )
        self.songs = [
            {"id": "1", "title": "First", "artist": "Singer", "duration": 100000},
            {"id": "2", "title": "Second", "duration": 120000},
        ]

    async def asyncTearDown(self):
        self.p.cancel_platform_queue("d")
        await asyncio.sleep(0)

    async def test_queue_pause_resume_and_seek(self):
        await self.p.platform_play_songs("d", "netease", self.songs, "daily")
        self.assertEqual(self.p.platform_playback_status("d")["duration"], 100)
        self.assertEqual(self.p.play_url.await_args.kwargs["name"], "First-Singer")
        await self.p.platform_control("d", "toggle")
        self.assertFalse(self.p.platform_playback_status("d")["playing"])
        await self.p.platform_control("d", "seek", position=25)
        self.assertEqual(self.p.platform_playback_status("d")["offset"], 25)
        self.mina.ubus_request.assert_awaited_once_with(
            "speaker",
            "player_set_positon",
            "mediaplayer",
            {"position": 25000, "media": "app_ios"},
        )
        await self.p.platform_control("d", "toggle")
        self.assertTrue(self.p.platform_playback_status("d")["playing"])
        await self.p.platform_control("d", "next")
        self.assertEqual(self.p.platform_playback_status("d")["title"], "Second")
        await self.p.platform_control("d", "previous")
        self.assertEqual(self.p.platform_playback_status("d")["title"], "First")

    async def test_seek_rejects_unconfirmed_or_invalid_position(self):
        await self.p.platform_play_songs("d", "netease", self.songs)
        with self.assertRaises(ValueError):
            await self.p.platform_control("d", "seek", position=float("nan"))
        self.device.get_player_status.return_value = {
            "play_song_detail": {"position": 0}
        }
        with self.assertRaisesRegex(RuntimeError, "无法确认"):
            await self.p.platform_control("d", "seek", position=25)

    async def test_netease_seek_uses_confirmed_speaker_position_and_margin(self):
        await self.p.platform_play_songs("d", "netease", self.songs)
        self.device.get_player_status.return_value = {
            "play_song_detail": {"position": 26000}
        }
        await self.p.platform_control("d", "seek", position=25)
        queue = self.p._platform_queues["d"]
        self.assertEqual(queue["elapsed"], 26)
        self.assertEqual(self.p._platform_remaining(queue), 71)
        self.assertEqual(
            self.p._platform_remaining(
                {"provider": "qq", "duration": 100, "elapsed": 26}
            ),
            73.5,
        )

    async def test_stop_replays_and_mode(self):
        await self.p.platform_play_songs("d", "qq", self.songs)
        await self.p.platform_control("d", "mode", "all")
        self.assertEqual(self.p.platform_playback_status("d")["mode"], "all")
        await self.p.platform_control("d", "stop")
        self.assertTrue(self.p.platform_playback_status("d")["stopped"])
        await self.p.platform_control("d", "toggle")
        self.assertTrue(self.p.platform_playback_status("d")["playing"])

    async def test_no_queue_never_falls_back_to_local(self):
        for action in ("toggle", "next", "previous", "stop"):
            with self.assertRaisesRegex(ValueError, "在线"):
                await self.p.platform_control("d", action)

    async def test_speaker_failure_is_not_success(self):
        self.p.play_url.return_value = [None]
        with self.assertRaisesRegex(RuntimeError, "没有可播放"):
            await self.p.platform_play_songs("d", "qq", self.songs)

    async def test_nested_device_failure_is_rejected(self):
        await self.p.platform_play_songs("d", "netease", self.songs)
        self.mina.player_pause.return_value = {"code": 0, "data": {"code": 12}}
        with self.assertRaisesRegex(RuntimeError, "音箱没有确认"):
            await self.p.platform_control("d", "toggle")
        self.assertTrue(self.p.platform_playback_status("d")["playing"])

    async def test_position_synchronizes_from_device(self):
        await self.p.platform_play_songs("d", "netease", self.songs)
        self.p._platform_queues["d"]["last_sync"] = 0
        await self.p.sync_platform_position("d")
        self.assertGreaterEqual(self.p.platform_playback_status("d")["offset"], 25)

    async def test_position_poll_does_not_cancel_song_transition(self):
        await self.p.platform_play_songs("d", "netease", self.songs)
        self.p._platform_queues["d"]["last_sync"] = 0
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_play(**kwargs):
            entered.set()
            await release.wait()
            return [{"code": 0}]

        self.p.play_url = AsyncMock(side_effect=slow_play)
        changing = asyncio.create_task(self.p.platform_control("d", "next"))
        await entered.wait()
        await self.p.sync_platform_position("d")
        self.device.get_player_status.assert_not_awaited()
        release.set()
        await changing
        self.assertEqual(self.p.platform_playback_status("d")["title"], "Second")

    async def test_position_reset_near_end_does_not_cancel_automatic_next(self):
        await self.p.platform_play_songs("d", "netease", self.songs)
        queue = self.p._platform_queues["d"]
        queue.update(last_sync=0, started=time.monotonic() - 99, elapsed=0)
        self.device.get_player_status.return_value = {
            "status": 2,
            "play_song_detail": {"position": 0},
        }
        timer = self.p._platform_queue_tasks["d"]
        await self.p.sync_platform_position("d")
        self.assertTrue(queue["playing"])
        self.assertIs(self.p._platform_queue_tasks["d"], timer)
        self.assertGreater(self.p.platform_playback_status("d")["offset"], 98)

    async def test_auto_next_pauses_native_loop_before_switch(self):
        await self.p.platform_play_songs("d", "netease", self.songs)
        self.p._platform_queue_tasks.pop("d").cancel()
        await self.p._platform_queue_wait("d", 0)
        self.mina.player_pause.assert_awaited_once_with("speaker")
        self.assertEqual(self.p.platform_playback_status("d")["title"], "Second")

    async def test_missing_metadata_is_loaded_for_old_clients(self):
        await self.p.platform_play_songs("d", "netease", [{"id": "1"}])
        status = self.p.platform_playback_status("d")
        self.assertEqual((status["title"], status["duration"]), ("First", 100))
        self.assertEqual(self.p.play_url.await_args.kwargs["name"], "First-Singer")


class VoiceParserTests(unittest.TestCase):
    def test_defaults_and_explicit_requests(self):
        self.assertTrue(Parser.is_daily_recommendation_request("小爱同学，播放音乐"))
        self.assertFalse(Parser.is_daily_recommendation_request("播放晴天"))
        self.assertEqual(
            Parser.extract_platform_voice_artist_keyword("播放周杰伦的歌"), "周杰伦"
        )
        self.assertEqual(
            Parser.extract_platform_voice_artist_keyword("播放歌手周杰伦的歌"), "周杰伦"
        )
        self.assertEqual(
            Parser.extract_platform_voice_playlist_keyword("播放网易云歌单红心"),
            "网易云红心",
        )
        self.assertEqual(Parser.extract_platform_voice_play_keyword("播放晴天"), "晴天")
        self.assertEqual(
            Parser.extract_platform_voice_play_keyword("播放歌曲晴天"), "晴天"
        )
        self.assertEqual(
            Player._voice_provider_and_keyword("网易云晴天"), (("netease",), "晴天")
        )


class DailyRecommendationTests(unittest.IsolatedAsyncioTestCase):
    async def test_metadata_for_both_providers(self):
        client = Recommendations()
        client._request = AsyncMock(
            return_value={
                "songs": [{"name": "Song", "ar": [{"name": "Artist"}], "dt": 123000}]
            }
        )
        song = await client.song_detail("netease", "42")
        self.assertEqual(
            (song["title"], song["artist"], song["duration"]),
            ("Song", "Artist", 123000),
        )
        client._request.return_value = {
            "response": {
                "songinfo": {
                    "data": {
                        "track_info": {
                            "name": "Song",
                            "singer": [{"name": "Artist"}],
                            "interval": 123,
                        }
                    }
                }
            }
        }
        song = await client.song_detail("qq", "abc")
        self.assertEqual(
            (song["title"], song["artist"], song["duration"]), ("Song", "Artist", 123)
        )

    async def test_converts_netease_daily_results(self):
        client = Recommendations()
        client._request = AsyncMock(
            return_value={
                "code": 200,
                "data": {
                    "dailySongs": [
                        {
                            "id": 42,
                            "name": "Song",
                            "ar": [{"name": "Artist"}],
                            "dt": 123000,
                        }
                    ]
                },
            }
        )
        songs = await client.daily_recommendations()
        self.assertEqual(
            (
                songs[0]["id"],
                songs[0]["title"],
                songs[0]["artist"],
                songs[0]["duration"],
            ),
            ("42", "Song", "Artist", 123000),
        )
        self.assertEqual(
            client._request.await_args.args[:2], ("netease", "/recommend/songs")
        )

    async def test_empty_recommendations_reports_login_problem(self):
        client = Recommendations()
        client._request = AsyncMock(return_value={"data": {"dailySongs": []}})
        with self.assertRaisesRegex(RuntimeError, "每日推荐"):
            await client.daily_recommendations()


class SpeakerMetadataTests(unittest.IsolatedAsyncioTestCase):
    async def test_music_id_requires_matching_title_and_artist(self):
        player = Speaker()
        player.config = SimpleNamespace(
            use_music_audio_id="fallback", use_music_api=True, continue_play=False
        )
        player.log = logging.getLogger("test")
        mina = SimpleNamespace(
            mina_request=AsyncMock(
                return_value={
                    "data": {
                        "songList": [
                            {
                                "name": "Different",
                                "artist": {"name": "Other"},
                                "audioID": "wrong",
                            },
                            {
                                "name": "Title-With-Hyphen",
                                "artist": {"name": "Singer"},
                                "audioID": "correct",
                            },
                        ]
                    }
                }
            )
        )
        player.auth_manager = SimpleNamespace(mina_service=mina)
        self.assertEqual(
            await player._get_audio_id("Title-With-Hyphen-Singer"), "correct"
        )
        self.assertEqual(
            mina.mina_request.await_args.args[1]["query"], "Title-With-Hyphen"
        )
        self.assertEqual(await player._get_audio_id("Missing-Singer"), "fallback")


if __name__ == "__main__":
    unittest.main()
