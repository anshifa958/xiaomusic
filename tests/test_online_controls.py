"""Exercise the online queue without network access or physical speakers."""

import ast
import asyncio
import json
import logging
import math
import os
import random
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from xiaomusic.audio_playback import fill_missing_duration
from xiaomusic.music_matching import voice_song_matches, voice_song_parts
from xiaomusic.native_queue import build_native_queue
from xiaomusic.voice_preference import get_voice_provider, set_voice_provider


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
    "_platform_mode_path",
    "_platform_saved_mode",
    "_platform_remember_mode",
    "_platform_detect_mode",
    "_platform_apply_mode",
    "_platform_play_queue_item",
    "_platform_play_queue_item_impl",
    "_platform_start_native_queue",
    "_platform_native_select",
    "_platform_native_monitor",
    "_sync_platform_native_position",
    "_platform_native_control",
    "_platform_native_operation",
    "_platform_queue_wait",
    "cancel_platform_queue",
    "platform_playback_status",
    "sync_platform_position",
    "_platform_result_ok",
    "_platform_transport",
    "_platform_seek",
    "platform_control",
    "play_next",
    "play_prev",
    "platform_daily_play",
    "platform_voice_play",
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
    "inspect_audio": AsyncMock(return_value=(False, None)),
    "fill_missing_duration": fill_missing_duration,
    "build_native_queue": build_native_queue,
    "voice_song_matches": voice_song_matches,
    "voice_song_parts": voice_song_parts,
    "json": json,
    "os": os,
    "get_voice_provider": get_voice_provider,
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
        self.mode_dir = tempfile.TemporaryDirectory()
        self.p.config = SimpleNamespace(conf_path=self.mode_dir.name)
        self.p.play_url = AsyncMock(return_value=[{"code": 0}])
        self.p._platform_apply_mode = AsyncMock()
        self.p.music_library = SimpleNamespace(
            _get_proxy_url=lambda url, is_radio, **kw: url
        )
        self.mina = SimpleNamespace(
            player_pause=AsyncMock(return_value={"code": 0}),
            player_play=AsyncMock(return_value={"code": 0}),
            player_set_loop=AsyncMock(return_value={"code": 0}),
            ubus_request=AsyncMock(return_value={"code": 0}),
        )
        self.device = SimpleNamespace(
            group_name="room",
            auth_manager=SimpleNamespace(mina_service=self.mina),
            get_player_status=AsyncMock(
                return_value={
                    "status": 1,
                    "play_song_detail": {"audio_id": "101", "position": 25000},
                }
            ),
        )
        self.p.device_manager = SimpleNamespace(
            devices={"d": self.device}, get_group_device_id_list=lambda _: ["speaker"]
        )
        self.songs = [
            {"id": "1", "title": "First", "artist": "Singer", "duration": 100000},
            {"id": "2", "title": "Second", "duration": 120000},
        ]

        async def legacy_start(did):
            if not await self.p._platform_play_queue_item(did):
                raise RuntimeError("没有可播放的在线歌曲")
            return {"success": True}

        self.p._platform_start_native_queue = legacy_start

    async def asyncTearDown(self):
        self.p.cancel_platform_queue("d")
        await asyncio.sleep(0)
        self.mode_dir.cleanup()

    async def test_status_returns_only_current_song_original_url(self):
        await self.p.platform_play_songs("d", "qq", self.songs)
        queue = self.p._platform_queues["d"]
        queue["source_urls"] = {
            0: "https://audio.example/first",
            1: "https://audio.example/second",
        }
        self.assertEqual(
            self.p.platform_playback_status("d")["original_url"],
            "https://audio.example/first",
        )
        queue.update(current=self.songs[1], current_index=1)
        self.assertEqual(
            self.p.platform_playback_status("d")["original_url"],
            "https://audio.example/second",
        )
        queue["source_urls"].pop(1)
        self.assertEqual(self.p.platform_playback_status("d")["original_url"], "")
        queue["transitioning"] = True
        queue["source_urls"][1] = "https://audio.example/second"
        self.assertEqual(self.p.platform_playback_status("d")["original_url"], "")
        queue["transition_action"] = "seek"
        status = self.p.platform_playback_status("d")
        self.assertEqual(status["original_url"], "https://audio.example/second")
        self.assertEqual(status["transition_action"], "seek")

    async def test_speaker_mode_preserved_when_queue_is_replaced(self):
        self.device.get_player_status.return_value = {
            "loop_type": 3,
            "status": 1,
            "play_song_detail": {"audio_id": "102"},
        }
        await self.p.platform_play_songs("d", "netease", self.songs)
        self.assertEqual(self.p._platform_queues["d"]["mode"], "random")
        self.device.get_player_status.side_effect = RuntimeError("offline")
        await self.p.platform_play_songs("d", "qq", self.songs)
        self.assertEqual(self.p._platform_queues["d"]["mode"], "random")
        self.p.cancel_platform_queue("d")
        self.assertEqual(self.p._platform_saved_mode("d"), "random")

    async def test_reported_speaker_mode_overrides_legacy_saved_mode(self):
        self.p._platform_remember_mode("d", "single")
        self.assertEqual(self.p._platform_saved_mode("d"), "all")
        for loop_type, expected in ((0, "one"), (1, "all"), (3, "random")):
            self.device.get_player_status.return_value = {"loop_type": loop_type}
            self.assertEqual(
                await self.p._platform_detect_mode("d", "single"), expected
            )

    async def test_mode_can_be_changed_before_a_queue_is_started(self):
        del self.p._platform_apply_mode
        self.device.get_player_status.return_value = {"loop_type": 3}
        result = await self.p.platform_control("d", "mode", mode="random")
        self.mina.player_set_loop.assert_awaited_once_with("speaker", type=3)
        self.assertEqual(result["mode"], "random")

    async def test_single_song_mode_is_sent_to_the_speaker(self):
        await self.p.platform_play_songs("d", "qq", [self.songs[0]])
        await self.p.platform_control("d", "mode", mode="one")
        self.p._platform_apply_mode.assert_awaited_once_with("d", "one")
        self.assertEqual(self.p.platform_playback_status("d")["mode"], "one")

    async def test_native_playlist_mode_is_sent_to_the_speaker(self):
        await self.p.platform_play_songs("d", "qq", self.songs)
        self.p._platform_queues["d"]["native"] = True
        await self.p.platform_control("d", "mode", mode="random")
        self.p._platform_apply_mode.assert_awaited_once_with("d", "random")
        self.assertEqual(self.p.platform_playback_status("d")["mode"], "random")

    async def test_mode_is_not_saved_when_speaker_does_not_confirm(self):
        del self.p._platform_apply_mode
        await self.p.platform_play_songs("d", "qq", [self.songs[0]])
        self.device.get_player_status.return_value = {"loop_type": 3}
        with patch("asyncio.sleep", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "未确认"):
                await self.p.platform_control("d", "mode", mode="one")
        self.mina.player_set_loop.assert_awaited_once_with("speaker", type=0)
        self.assertNotEqual(self.p.platform_playback_status("d")["mode"], "one")

    async def test_voice_search_uses_saved_preference_and_falls_back(self):
        set_voice_provider(self.mode_dir.name, "netease")
        service.search = AsyncMock(
            side_effect=[{"data": []}, {"data": [self.songs[0]]}]
        )
        self.p.platform_play_songs = AsyncMock(return_value={"success": True})
        result = await self.p.platform_voice_play("d", "hello")
        self.assertEqual(
            [c.args[0] for c in service.search.await_args_list], ["netease", "qq"]
        )
        self.assertEqual(result["provider"], "qq")

    async def test_netease_playback_uses_proxy(self):
        self.p.music_library._get_proxy_url = lambda url, is_radio, **kw: (
            "http://proxy/audio"
        )
        service.get_play_url = AsyncMock(return_value="https://audio.example/song.flac")
        await self.p.platform_play_songs("d", "netease", [self.songs[0]])
        self.assertEqual(
            self.p.play_url.await_args.kwargs["arg1"], "http://proxy/audio"
        )

    async def test_voice_song_with_artist_skips_wrong_singer_and_changes_platform(self):
        set_voice_provider(self.mode_dir.name, "netease")
        wrong = {"id": "1", "title": "晴天", "artist": "清柚"}
        correct = {"id": "2", "title": "晴天", "artist": "周杰伦"}
        service.search = AsyncMock(
            side_effect=[{"data": [wrong]}, {"data": [wrong]}, {"data": [correct]}]
        )
        self.p.platform_play_songs = AsyncMock(return_value={"success": True})
        result = await self.p.platform_voice_play("d", "周杰伦的晴天")
        self.assertEqual(result["provider"], "qq")
        self.assertEqual(result["song"], correct)
        self.p.platform_play_songs.assert_awaited_once_with("d", "qq", [correct])

    async def test_voice_song_with_artist_does_not_play_wrong_singer(self):
        wrong = {"id": "1", "title": "晴天", "artist": "清柚"}
        service.search = AsyncMock(return_value={"data": [wrong]})
        self.p.platform_play_songs = AsyncMock()
        self.p.handle_fatal_error = AsyncMock(return_value={"success": False})
        result = await self.p.platform_voice_play("d", "周杰伦的晴天")
        self.assertFalse(result["success"])
        self.p.platform_play_songs.assert_not_awaited()

    async def test_voice_search_retries_normalized_query_after_upstream_error(self):
        set_voice_provider(self.mode_dir.name, "qq")
        correct = {"id": "2", "title": "晴天", "artist": "周杰伦"}
        service.search = AsyncMock(
            side_effect=[RuntimeError("502"), {"data": [correct]}]
        )
        self.p.platform_play_songs = AsyncMock(return_value={"success": True})
        result = await self.p.platform_voice_play("d", "周杰伦唱的晴天")
        self.assertEqual(result["song"], correct)
        self.assertEqual(
            service.search.await_args_list[1].args[:2], ("qq", "周杰伦 晴天")
        )
        self.p.platform_play_songs.assert_awaited_once_with("d", "qq", [correct])

    async def test_voice_phrasings_match_the_requested_singer(self):
        correct = {"id": "2", "title": "晴天", "artist": "周杰伦"}
        wrong = {"id": "1", "title": "晴天", "artist": "清柚"}
        for phrase in (
            "播放周杰伦的晴天",
            "播放周杰伦唱的晴天",
            "我想听周杰伦的晴天",
            "我想听周杰伦唱的晴天",
            "我想听周杰伦演唱的晴天",
            "我想听一首周杰伦唱的晴天",
            "给我放一首周杰伦的晴天",
        ):
            with self.subTest(phrase=phrase):
                keyword = Parser.extract_platform_voice_play_keyword(phrase)
                service.search = AsyncMock(return_value={"data": [wrong, correct]})
                self.p.platform_play_songs = AsyncMock(return_value={"success": True})
                result = await self.p.platform_voice_play("d", keyword)
                self.assertEqual(result["song"], correct)

    async def test_selected_song_starts_full_native_playlist(self):
        del self.p._platform_start_native_queue
        self.p.config = SimpleNamespace(
            hostname="http://speaker-host",
            public_port=58090,
            conf_path=self.mode_dir.name,
        )
        self.device._get_audio_id = AsyncMock(side_effect=["101", "102"])
        self.device.get_player_status.return_value = {
            "loop_type": 3,
            "status": 1,
            "play_song_detail": {"audio_id": "102"},
        }
        service.playlist_detail = AsyncMock(return_value={"data": self.songs})
        await self.p.platform_playlist_play("d", "netease", "list", "My list", "2")
        queue = self.p._platform_queues["d"]
        self.assertEqual(len(queue["songs"]), 2)
        self.assertEqual(queue["current_index"], 1)
        self.assertEqual(
            self.mina.ubus_request.await_args.args[3]["startaudioid"], "102"
        )
        self.assertEqual(
            [c.kwargs["type"] for c in self.mina.player_set_loop.await_args_list],
            [1, 3],
        )

    async def test_failed_native_queue_restores_speaker_mode(self):
        del self.p._platform_start_native_queue
        self.p.config = SimpleNamespace(
            hostname="http://speaker-host",
            public_port=58090,
            conf_path=self.mode_dir.name,
        )
        self.device._get_audio_id = AsyncMock(side_effect=["101", "102"])
        self.device.get_player_status.return_value = {"loop_type": 3}
        self.mina.ubus_request.return_value = {"code": 1}
        with self.assertRaisesRegex(RuntimeError, "歌单播放请求"):
            await self.p.platform_play_songs("d", "qq", self.songs, start_index=1)
        self.assertEqual(
            [c.kwargs["type"] for c in self.mina.player_set_loop.await_args_list],
            [1, 3],
        )

    async def test_selected_song_with_duplicate_speaker_id_is_distinct(self):
        del self.p._platform_start_native_queue
        self.p.config = SimpleNamespace(
            hostname="http://speaker-host",
            public_port=58090,
            conf_path=self.mode_dir.name,
        )
        self.device._get_audio_id = AsyncMock(return_value="101")

        async def receive_queue(device_id, method, service_name, payload):
            self.device.get_player_status.return_value = {
                "status": 1,
                "loop_type": 1,
                "play_song_detail": {"audio_id": payload["startaudioid"]},
            }
            return {"code": 0}

        self.mina.ubus_request.side_effect = receive_queue
        await self.p.platform_play_songs("d", "qq", self.songs, start_index=1)
        queue = self.p._platform_queues["d"]
        self.assertEqual(len(set(queue["audio_ids"])), 2)
        self.assertEqual(
            self.mina.ubus_request.await_args.args[3]["startaudioid"],
            queue["audio_ids"][1],
        )

    async def test_queue_pause_resume_and_seek(self):
        await self.p.platform_play_songs("d", "netease", self.songs, "daily")
        self.assertEqual(self.p.platform_playback_status("d")["duration"], 100)
        self.assertEqual(self.p.play_url.await_args.kwargs["name"], "First-Singer")
        await self.p.platform_control("d", "toggle")
        self.assertFalse(self.p.platform_playback_status("d")["playing"])
        self.device.get_player_status.return_value = {
            "status": 2,
            "play_song_detail": {"position": 25000},
        }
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
        self.device.get_player_status.reset_mock()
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

    async def test_native_playlist_tracks_speaker_transition(self):
        del self.p._platform_start_native_queue
        self.p.config = SimpleNamespace(
            hostname="http://speaker-host", public_port=58090
        )
        self.device._get_audio_id = AsyncMock(side_effect=["101", "102"])
        await self.p.platform_play_songs("d", "netease", self.songs)
        queue = self.p._platform_queues["d"]
        self.assertTrue(queue["native"])
        self.assertEqual(len(queue["audio_ids"]), 2)
        call = self.mina.ubus_request.await_args
        self.assertEqual(call.args[1], "player_play_music")
        import json

        payload = json.loads(call.args[3]["music"])
        self.assertEqual(len(payload["payload"]["audio_items"]), 3)
        self.assertNotIn("example.org/audio", json.dumps(payload))
        self.device.get_player_status.return_value = {
            "status": 1,
            "play_song_detail": {
                "audio_id": "102",
                "position": 1200,
                "duration": 120000,
            },
        }
        queue["last_sync"] = 0
        await self.p.sync_platform_position("d")
        status = self.p.platform_playback_status("d")
        self.assertEqual(status["title"], "Second")
        self.assertEqual(status["duration"], 120)

    async def test_native_end_marker_continues_in_loop_mode(self):
        del self.p._platform_start_native_queue
        self.p.config = SimpleNamespace(
            hostname="http://speaker-host", public_port=58090
        )
        self.device._get_audio_id = AsyncMock(side_effect=["101", "102"])
        await self.p.platform_play_songs("d", "netease", self.songs)
        queue = self.p._platform_queues["d"]
        self.p._platform_native_select(queue, 1, 119)
        queue["last_sync"] = 0
        self.device.get_player_status.return_value = {
            "status": 1,
            "play_song_detail": {
                "audio_id": queue["sentinel_id"],
                "position": 100,
                "duration": 1000,
            },
        }
        await self.p.sync_platform_position("d")
        self.assertFalse(queue["stopped"])
        self.assertEqual(
            self.mina.ubus_request.await_args.args[1], "player_play_operation"
        )
        self.assertEqual(self.mina.ubus_request.await_args.args[3]["action"], "next")

    async def test_native_seek_uses_confirmed_position(self):
        del self.p._platform_start_native_queue
        self.p.config = SimpleNamespace(
            hostname="http://speaker-host", public_port=58090
        )
        self.device._get_audio_id = AsyncMock(side_effect=["101", "102"])
        await self.p.platform_play_songs("d", "netease", self.songs)
        self.device.get_player_status.return_value = {
            "status": 1,
            "play_song_detail": {"position": 26000},
        }
        await self.p.platform_control("d", "seek", position=25)
        self.assertEqual(self.p._platform_queues["d"]["elapsed"], 26)
        self.assertFalse(self.p._platform_queue_tasks["d"].done())

    async def test_seek_preserves_actual_pause_for_single_and_native_queue(self):
        for native in (False, True):
            with self.subTest(native=native):
                self.p.cancel_platform_queue("d")
                await self.p.platform_play_songs("d", "netease", [self.songs[0]])
                queue = self.p._platform_queues["d"]
                queue["native"] = native
                queue["playing"] = True  # stale webpage state; speaker is paused
                self.mina.player_pause.reset_mock()
                self.device.get_player_status.side_effect = [
                    {"status": 2, "play_song_detail": {"position": 10000}},
                    {"status": 2, "play_song_detail": {"position": 25000}},
                ]
                with patch("asyncio.sleep", new=AsyncMock()):
                    await self.p.platform_control("d", "seek", position=25)
                self.assertFalse(queue["playing"])
                self.assertEqual(queue["elapsed"], 25)
                self.mina.player_pause.assert_awaited_once_with("speaker")
                self.device.get_player_status.side_effect = None

    async def test_seek_does_not_pause_a_playing_speaker(self):
        await self.p.platform_play_songs("d", "netease", [self.songs[0]])
        self.p._platform_queues["d"]["playing"] = False  # app changed the speaker
        self.device.get_player_status.return_value = {
            "status": 1,
            "play_song_detail": {"position": 25000},
        }
        self.mina.player_pause.reset_mock()
        with patch("asyncio.sleep", new=AsyncMock()):
            await self.p.platform_control("d", "seek", position=25)
        self.assertTrue(self.p._platform_queues["d"]["playing"])
        self.mina.player_pause.assert_not_awaited()

    async def test_failed_seek_still_pauses_a_previously_paused_speaker(self):
        await self.p.platform_play_songs("d", "netease", [self.songs[0]])
        self.device.get_player_status.return_value = {"status": 2}
        self.mina.ubus_request.return_value = {"code": 0, "data": {"code": 12}}
        with self.assertRaisesRegex(RuntimeError, "未接受"):
            await self.p.platform_control("d", "seek", position=25)
        self.mina.player_pause.assert_awaited_once_with("speaker")
        self.assertFalse(self.p._platform_queues["d"]["playing"])

    async def test_native_single_repeat_does_not_advance_duplicate_identity(self):
        del self.p._platform_start_native_queue
        self.p.config = SimpleNamespace(
            hostname="http://speaker-host", public_port=58090
        )
        self.device._get_audio_id = AsyncMock(side_effect=["101", "101"])
        await self.p.platform_play_songs("d", "netease", self.songs)
        queue = self.p._platform_queues["d"]
        queue.update(mode="one", started=time.monotonic() - 99, last_sync=0)
        self.device.get_player_status.return_value = {
            "status": 1,
            "play_song_detail": {
                "audio_id": "101",
                "position": 1000,
                "duration": 100000,
            },
        }
        await self.p.sync_platform_position("d")
        self.assertEqual(queue["current_index"], 0)

    async def test_native_queue_contains_whole_playlist_and_fresh_links(self):
        songs = [{"id": str(i), "title": f"Track {i}"} for i in range(98)]
        self.device._get_audio_id = AsyncMock(
            side_effect=[str(i + 1) for i in range(98)]
        )
        token, ids, sentinel, data = await build_native_queue(
            songs, self.device, "http://speaker-host:58090"
        )
        import json

        items = json.loads(data)["payload"]["audio_items"]
        self.assertEqual(len(items), 99)
        self.assertEqual(len(ids), 98)
        self.assertNotIn(sentinel, ids)
        self.assertTrue(
            all(
                f"/online-stream/{token}/{i}" in item["stream"]["url"]
                for i, item in enumerate(items[:-1])
            )
        )

    async def test_daily_queue_uses_single_song_matching_and_preserves_all_items(self):
        songs = [
            {
                "id": "1",
                "title": "First",
                "artist": "A-B",
                "_daily_recommendation": True,
            },
            {
                "id": "2",
                "title": "Second",
                "artist": "C",
                "_daily_recommendation": True,
            },
        ]
        self.device._get_audio_id = AsyncMock(side_effect=["101", "102"])
        _, ids, _, data = await build_native_queue(
            songs, self.device, "http://host", cross_qq=True
        )
        self.assertEqual(ids, ["101", "102"])
        self.assertEqual(len(json.loads(data)["payload"]["audio_items"]), 3)
        first = self.device._get_audio_id.await_args_list[0]
        self.assertEqual(first.kwargs["song_artist"], "A-B")
        self.assertTrue(first.kwargs["cross_qq"])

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
        player = Player()
        with tempfile.TemporaryDirectory() as conf:
            player.config = SimpleNamespace(conf_path=conf)
            self.assertEqual(
                player._voice_provider_and_keyword("网易云晴天"), (("netease",), "晴天")
            )
            self.assertEqual(
                player._voice_provider_and_keyword("晴天"), (("qq", "netease"), "晴天")
            )
            set_voice_provider(conf, "netease")
            self.assertEqual(
                player._voice_provider_and_keyword("晴天"), (("netease", "qq"), "晴天")
            )
            self.assertEqual(
                player._voice_provider_and_keyword("QQ音乐晴天"), (("qq",), "晴天")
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
    async def test_netease_single_can_resolve_by_qq_id_after_name_failure(self):
        from xiaomusic.platform_music import platform_music_service

        player = Speaker()
        player.config = SimpleNamespace(
            use_music_audio_id="fallback", use_music_api=True, continue_play=False
        )
        player.log = logging.getLogger("test")
        mina = SimpleNamespace(
            mina_request=AsyncMock(
                side_effect=[
                    {"data": {"songList": []}},
                    {"data": {"songList": []}},
                    {
                        "data": {
                            "songList": [
                                {
                                    "origin": "xiaowei",
                                    "originSongID": "42",
                                    "audioID": "matched",
                                }
                            ]
                        }
                    },
                ]
            )
        )
        player.auth_manager = SimpleNamespace(mina_service=mina)
        with patch.object(
            platform_music_service,
            "search",
            new=AsyncMock(
                return_value={
                    "data": [
                        {"title": "Song", "artist": "A / B", "qq_numeric_id": "42"}
                    ]
                }
            ),
        ):
            result = await player._get_audio_id(
                "Song-A / B",
                hide_unmatched=True,
                song_title="Song",
                song_artist="A / B",
                cross_qq=True,
            )
        self.assertEqual(result, "matched")

    async def test_netease_qq_search_ambiguity_is_not_guessed(self):
        from xiaomusic.platform_music import platform_music_service

        player = Speaker()
        player.config = SimpleNamespace(
            use_music_audio_id="fallback", use_music_api=True, continue_play=False
        )
        player.log = logging.getLogger("test")
        mina = SimpleNamespace(
            mina_request=AsyncMock(return_value={"data": {"songList": []}})
        )
        player.auth_manager = SimpleNamespace(mina_service=mina)
        with patch.object(
            platform_music_service,
            "search",
            new=AsyncMock(
                return_value={
                    "data": [
                        {"title": "Song", "artist": "A", "qq_numeric_id": "1"},
                        {"title": "Song", "artist": "A", "qq_numeric_id": "2"},
                    ]
                }
            ),
        ):
            result = await player._get_audio_id(
                "Song-A",
                hide_unmatched=True,
                song_title="Song",
                song_artist="A",
                cross_qq=True,
            )
        self.assertNotEqual(result, "fallback")
        self.assertTrue(result.isdigit())
        self.assertEqual(mina.mina_request.await_count, 2)

    async def test_online_netease_matches_artist_with_hyphen_and_hides_unknown(self):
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
                                "name": "Song (Live)",
                                "artist": {"name": "Top Barry;小宇-宋念宇"},
                                "audioID": "matched",
                            }
                        ]
                    }
                }
            )
        )
        player.auth_manager = SimpleNamespace(mina_service=mina)
        result = await player._get_audio_id(
            "Song-Top Barry / 小宇-宋念宇",
            hide_unmatched=True,
            song_title="Song",
            song_artist="Top Barry / 小宇-宋念宇",
        )
        self.assertEqual(result, "matched")
        self.assertEqual(mina.mina_request.await_args.args[1]["query"], "Song")
        unknown = await player._get_audio_id(
            "Unknown-Artist",
            hide_unmatched=True,
            song_title="Unknown",
            song_artist="Artist",
        )
        self.assertNotIn(unknown, ("matched", "fallback"))

    async def test_qq_numeric_id_takes_priority_and_falls_back_to_metadata(self):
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
                                "name": "Song",
                                "artist": {"name": "Artist"},
                                "audioID": "name",
                            },
                            {
                                "name": "Song (different title)",
                                "origin": "xiaowei",
                                "originSongID": "42",
                                "audioID": "id",
                            },
                        ]
                    }
                }
            )
        )
        player.auth_manager = SimpleNamespace(mina_service=mina)
        self.assertEqual(
            await player._get_audio_id("Song-Artist", qq_numeric_id="42"), "id"
        )
        self.assertEqual(
            await player._get_audio_id("Song-Artist", qq_numeric_id="99"), "name"
        )
        mina.mina_request.return_value = {
            "data": {
                "songList": [
                    {"name": "Duet (Live)", "artist": {"name": "A"}, "audioID": "live"}
                ]
            }
        }
        self.assertEqual(
            await player._get_audio_id("Duet-A / B", qq_numeric_id="100"), "live"
        )
        mina.mina_request.return_value = {
            "data": {
                "songList": [
                    {
                        "name": "Duet (Music Box)",
                        "artist": {"name": "A"},
                        "audioID": "wrong",
                    }
                ]
            }
        }
        self.assertEqual(
            await player._get_audio_id("Duet-A / B", qq_numeric_id="101"), "wrong"
        )

    async def test_bracketed_titles_use_catalog_id(self):
        player = Speaker()
        player.config = SimpleNamespace(
            use_music_audio_id="fallback", use_music_api=True, continue_play=False
        )
        player.log = logging.getLogger("test")
        mina = SimpleNamespace(mina_request=AsyncMock())
        player.auth_manager = SimpleNamespace(mina_service=mina)

        def result(title):
            return {
                "data": {
                    "songList": [
                        {
                            "name": title,
                            "artist": {"name": "门尼"},
                            "audioID": "catalog",
                        }
                    ]
                }
            }

        mina.mina_request.return_value = result("六年 (Us)")
        self.assertEqual(await player._get_audio_id("六年-门尼"), "catalog")
        mina.mina_request.return_value = result("六年 (Us)")
        self.assertEqual(await player._get_audio_id("六年-门"), "fallback")
        mina.mina_request.return_value = {
            "data": {
                "songList": [
                    {"name": "Song", "artist": {"name": "A / B"}, "audioID": "duet"}
                ]
            }
        }
        self.assertEqual(await player._get_audio_id("Song-A / B"), "duet")
        self.assertEqual(await player._get_audio_id("Song-A"), "fallback")
        for title in ("六年 (Live)", "六年 (Remix)", "六年 (Acoustic Version)"):
            player._online_audio_id_cache.clear()
            mina.mina_request.return_value = result(title)
            self.assertEqual(await player._get_audio_id("六年-门尼"), "catalog")
        player._online_audio_id_cache.clear()
        mina.mina_request.return_value = result("不同歌曲")
        self.assertEqual(await player._get_audio_id("六年-门尼"), "fallback")
        count = mina.mina_request.await_count
        first = await player._get_audio_id("六年-门尼", hide_unmatched=True)
        second = await player._get_audio_id("六年-门尼", hide_unmatched=True)
        self.assertEqual(mina.mina_request.await_count, count)
        self.assertNotEqual(first, "fallback")
        self.assertNotEqual(first, second)
        player._online_audio_id_cache.clear()
        mina.mina_request.return_value = result("六年 (Us)")
        self.assertEqual(
            await player._get_audio_id("六年-门尼", hide_unmatched=True), "catalog"
        )
        count = mina.mina_request.await_count
        self.assertEqual(await player._get_audio_id("六年-门尼"), "catalog")
        self.assertEqual(mina.mina_request.await_count, count)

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
