import asyncio
import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from xiaomusic.lx_sources import LXSources, next_update_time
from xiaomusic.platform_music import PlatformMusicService

SCRIPT = """
lx.on(lx.EVENT_NAMES.request, e => {
  if (e.source !== 'wy' || e.info.musicInfo.id !== '123') throw Error('bad request');
  return 'https://audio.example/test.mp3';
});
lx.send(lx.EVENT_NAMES.inited, { status: true, sources: { wy: { qualitys: ['128k'] } } });
"""


class LXSourcesTests(unittest.IsolatedAsyncioTestCase):
    def test_next_update_is_two_am_beijing_time(self):
        tz = timezone(timedelta(hours=8))
        self.assertEqual(
            next_update_time(datetime(2026, 12, 13, 1, 30, tzinfo=tz)),
            datetime(2026, 12, 13, 2, 0, tzinfo=tz),
        )
        self.assertEqual(
            next_update_time(datetime(2026, 12, 13, 2, 0, tzinfo=tz)),
            datetime(2026, 12, 14, 2, 0, tzinfo=tz),
        )

    async def test_refresh_filters_health_and_preserves_old_file_on_failure(self):
        class Content:
            async def iter_chunked(self, size):
                yield SCRIPT.encode()

        class Response:
            def __init__(self, url):
                self.url = url
                self.content = Content()

            async def __aenter__(self):
                if "/old/" in self.url:
                    raise OSError("network down")
                return self

            async def __aexit__(self, *_):
                pass

            def raise_for_status(self):
                pass

            async def json(self, **_):
                return {"sources": {"new": "可用", "old": "可用", "dead": "失效"}}

        class Session:
            def __init__(self, **_):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            def get(self, url):
                return Response(url)

        with tempfile.TemporaryDirectory() as directory:
            service = LXSources(directory)
            service.path.mkdir()
            (service.path / "old.js").write_text("old valid version", encoding="utf-8")
            service._worker = AsyncMock(return_value={"ok": True})
            with (
                patch("xiaomusic.lx_sources.aiohttp.ClientSession", Session),
                patch.object(
                    service, "start_test_all", return_value=True
                ) as start_test,
            ):
                await service.refresh()
                start_test.assert_called_once()
                start_test.reset_mock()
                await service.refresh()
                start_test.assert_called_once()
            self.assertEqual(
                json.loads((service.path / "active.json").read_text()), ["new", "old"]
            )
            self.assertEqual((service.path / "old.js").read_text(), "old valid version")
            self.assertFalse((service.path / "dead.js").exists())
            status = service.status()
            self.assertIsNotNone(status["checked_at"])
            self.assertEqual(
                next(s for s in status["sources"] if s["name"] == "dead")[
                    "upstream_status"
                ],
                "失效",
            )

    async def test_refresh_uses_accelerators_for_health_and_invalid_script(self):
        calls = []

        class Content:
            def __init__(self, url):
                self.url = url

            async def iter_chunked(self, size):
                yield (
                    SCRIPT.encode()
                    if self.url.startswith("https://gh-proxy.org/")
                    else b"bad script"
                )

        class Response:
            def __init__(self, url):
                self.url = url
                self.content = Content(url)

            async def __aenter__(self):
                if "health-status/" in self.url and self.url.startswith(
                    "https://raw.githubusercontent.com/"
                ):
                    raise OSError("origin offline")
                return self

            async def __aexit__(self, *_):
                pass

            def raise_for_status(self):
                pass

            async def json(self, **_):
                if self.url.startswith("https://gh-proxy.org/"):
                    return {"invalid": "report"}
                return {"sources": {"new": "可用"}}

        class Session:
            def __init__(self, **_):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            def get(self, url):
                calls.append(url)
                return Response(url)

        async def inspect(payload, **_):
            if payload["script"] == "bad script":
                raise ValueError("invalid script")
            return {"sources": ["wy"]}

        with tempfile.TemporaryDirectory() as directory:
            service = LXSources(directory)
            service._worker = AsyncMock(side_effect=inspect)
            with patch("xiaomusic.lx_sources.aiohttp.ClientSession", Session):
                await service._refresh()
            self.assertEqual((service.path / "new.js").read_text(), SCRIPT)
            self.assertEqual(
                json.loads((service.path / "active.json").read_text()), ["new"]
            )
            self.assertTrue(
                any(
                    u.startswith("https://ghproxy.net/") and "health-status/" in u
                    for u in calls
                )
            )
            self.assertTrue(
                any(
                    u.startswith("https://gh-proxy.org/") and "/main/new/" in u
                    for u in calls
                )
            )

    async def test_all_accelerators_failing_preserves_existing_state(self):
        class Response:
            async def __aenter__(self):
                raise OSError("offline")

            async def __aexit__(self, *_):
                pass

        class Session:
            def __init__(self, **_):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            def get(self, url):
                return Response()

        with tempfile.TemporaryDirectory() as directory:
            service = LXSources(directory)
            service.path.mkdir()
            (service.path / "active.json").write_text('["old"]')
            (service.path / "old.js").write_text("old")
            with patch("xiaomusic.lx_sources.aiohttp.ClientSession", Session):
                with self.assertRaises(RuntimeError):
                    await service.refresh()
            self.assertEqual(
                json.loads((service.path / "active.json").read_text()), ["old"]
            )
            self.assertEqual((service.path / "old.js").read_text(), "old")

    async def test_source_settings_persist_and_affect_resolution(self):
        with tempfile.TemporaryDirectory() as directory:
            service = LXSources(directory)
            service.path.mkdir()
            (service.path / "active.json").write_text(json.dumps(["first", "second"]))
            (service.path / "first.js").write_text("first")
            (service.path / "second.js").write_text("second")
            service._worker = AsyncMock(
                return_value={"url": "https://audio.example/test.mp3"}
            )
            service.validate_audio = AsyncMock(return_value=True)
            service.save_settings({"disabled_sources": ["first"], "auto_update": False})
            self.assertFalse(LXSources(directory).settings()["auto_update"])
            result = await service.resolve("qq", {"id": "1"})
            self.assertEqual(result, "https://audio.example/test.mp3")
            self.assertEqual(service._worker.await_args.args[0]["script"], "second")
            service.save_settings({"enabled": False})
            self.assertIsNone(await service.resolve("qq", {"id": "1"}))
            with self.assertRaises(ValueError):
                service.save_settings({"enabled": "false"})

    async def test_playback_orders_by_current_platform_and_fresh_results(self):
        with tempfile.TemporaryDirectory() as directory:
            service = LXSources(directory)
            service.path.mkdir()
            names = [
                "failed",
                "old",
                "changed",
                "untested",
                "qq",
                "netease",
                "disabled",
            ]
            (service.path / "active.json").write_text(json.dumps(names))
            now = datetime.now(timezone.utc)
            results = {}
            for name in names:
                (service.path / (name + ".js")).write_text(name)
                results[name] = {
                    "script_sha256": hashlib.sha256(name.encode()).hexdigest(),
                    "checked_at": now.isoformat(),
                    "platforms": {"QQ音乐": "未成功", "网易云": "未成功"},
                }
            results["qq"]["platforms"]["QQ音乐"] = "成功"
            results["netease"]["platforms"]["网易云"] = "成功"
            results["old"]["checked_at"] = (now - timedelta(days=2)).isoformat()
            results["changed"]["script_sha256"] = "outdated"
            del results["untested"]
            (service.path / "test-results.json").write_text(json.dumps(results))
            service.save_settings({"disabled_sources": ["disabled"]})
            service._worker = AsyncMock(return_value={})
            for provider, expected in (
                ("qq", ["qq", "old", "changed", "untested", "failed", "netease"]),
                ("netease", ["netease", "old", "changed", "untested", "failed", "qq"]),
            ):
                service._worker.reset_mock()
                self.assertIsNone(await service.resolve(provider, {"id": "1"}))
                self.assertEqual(
                    [
                        call.args[0]["script"]
                        for call in service._worker.await_args_list
                    ],
                    expected * 3,
                )

    async def test_failed_refresh_keeps_previous_report_and_shows_error(self):
        with tempfile.TemporaryDirectory() as directory:
            service = LXSources(directory)
            service.path.mkdir()
            report = {
                "sources": {"old": "可用"},
                "checked_at": "2026-12-13T01:00:00+08:00",
            }
            (service.path / "report.json").write_text(json.dumps(report))
            service._refresh = AsyncMock(side_effect=OSError("offline"))
            with self.assertRaises(OSError):
                await service.refresh()
            status = service.status()
            self.assertEqual(status["checked_at"], report["checked_at"])
            self.assertEqual(status["last_error"], "更新失败，请稍后重试")
            self.assertFalse(status["refreshing"])

    async def test_batch_tests_all_sources_records_and_sorts_results(self):
        with tempfile.TemporaryDirectory() as directory:
            service = LXSources(directory)
            service.path.mkdir()
            (service.path / "active.json").write_text(json.dumps(["failed", "working"]))
            (service.path / "report.json").write_text(
                json.dumps({"sources": {"failed": "可用", "working": "可用"}})
            )
            (service.path / "failed.js").write_text("failed")
            (service.path / "working.js").write_text("working")

            async def worker(payload, timeout=22):
                if payload.get("inspect"):
                    return {"sources": ["wy", "tx"]}
                if payload["script"] == "failed":
                    raise ValueError("not available")
                return {"url": "https://audio.example/test.mp3"}

            service._worker = worker
            service.validate_audio = AsyncMock(return_value=True)
            service.duration_matches = AsyncMock(return_value=True)
            self.assertTrue(service.start_test_all())
            self.assertFalse(service.start_test_all())
            await service._test_task
            state = service.status()
            self.assertEqual(
                [x["name"] for x in state["sources"]], ["working", "failed"]
            )
            self.assertEqual(
                state["sources"][0]["test"]["platforms"],
                {"网易云": "成功", "QQ音乐": "成功"},
            )
            self.assertEqual(
                state["sources"][1]["test"]["platforms"],
                {"网易云": "未成功", "QQ音乐": "未成功"},
            )
            self.assertIsNotNone(state["sources"][0]["test"]["checked_at"])
            self.assertFalse(state["testing"])
            (service.path / "working.js").write_text("new version")
            self.assertTrue(
                next(s for s in service.status()["sources"] if s["name"] == "working")[
                    "test"
                ]["stale"]
            )

    async def test_refresh_during_test_queues_another_test(self):
        with tempfile.TemporaryDirectory() as directory:
            service = LXSources(directory)
            service.path.mkdir()
            (service.path / "active.json").write_text(json.dumps(["one"]))
            (service.path / "one.js").write_text("script")
            started, release = asyncio.Event(), asyncio.Event()

            async def worker(payload, timeout=22):
                if payload.get("inspect"):
                    started.set()
                    await release.wait()
                    return {"sources": []}
                raise AssertionError("no supported platforms")

            service._worker = AsyncMock(side_effect=worker)
            service._refresh = AsyncMock(return_value=True)
            self.assertTrue(service.start_test_all())
            previous = service._test_task
            await started.wait()
            await service.refresh()
            self.assertTrue(service._pending_retest)
            release.set()
            await previous
            await asyncio.sleep(0)
            self.assertIsNot(service._test_task, previous)
            await service._test_task
            self.assertEqual(service._worker.await_count, 2)

    async def test_worker_initializes_and_resolves(self):
        with tempfile.TemporaryDirectory() as directory:
            service = LXSources(directory)
            inspected = await service._worker({"script": SCRIPT, "inspect": True})
            self.assertEqual(inspected["sources"], ["wy"])
            result = await service._worker(
                {"script": SCRIPT, "provider": "netease", "song": {"id": "123"}}
            )
            self.assertEqual(result["url"], "https://audio.example/test.mp3")
            with self.assertRaises(ValueError):
                await service._worker(
                    {
                        "script": SCRIPT,
                        "provider": "netease",
                        "song": {"id": "123"},
                        "quality": "flac",
                    }
                )
            result = await service._worker(
                {
                    "script": SCRIPT,
                    "provider": "netease",
                    "song": {"id": "123"},
                    "quality": "128k",
                }
            )
            self.assertEqual(result["url"], "https://audio.example/test.mp3")

    async def test_bad_source_is_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            service = LXSources(directory)
            service.path.mkdir()
            (service.path / "active.json").write_text(
                json.dumps(["broken", "working"]), encoding="utf-8"
            )
            (service.path / "broken.js").write_text(
                "throw Error('broken')", encoding="utf-8"
            )
            (service.path / "working.js").write_text(SCRIPT, encoding="utf-8")
            service.validate_audio = AsyncMock(return_value=True)
            result = await service.resolve("netease", {"id": "123"})
            self.assertEqual(result, "https://audio.example/test.mp3")
            by_name = {s["name"]: s for s in service.status()["sources"]}
            self.assertEqual(by_name["working"]["last_result"], "成功")

    async def test_unreachable_audio_url_is_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            service = LXSources(directory)
            service.path.mkdir()
            (service.path / "active.json").write_text(json.dumps(["first", "second"]))
            (service.path / "first.js").write_text("first")
            (service.path / "second.js").write_text("second")

            async def worker(payload):
                return {"url": "https://audio.example/" + payload["script"]}

            async def valid(url, **kwargs):
                return url.endswith("second")

            service._worker = worker
            service.validate_audio = valid
            self.assertEqual(
                await service.resolve("qq", {"id": "1"}),
                "https://audio.example/second",
            )

    async def test_duration_filters_a_difference_of_sixty_seconds_or_more(self):
        service = LXSources()
        process = unittest.mock.Mock(returncode=0)
        process.communicate = AsyncMock()
        process.wait = AsyncMock()
        with (
            patch("xiaomusic.lx_sources.shutil.which", return_value="ffprobe"),
            patch(
                "xiaomusic.lx_sources.asyncio.create_subprocess_exec",
                new_callable=AsyncMock,
                return_value=process,
            ),
        ):
            for actual, expected in (
                (60, False),
                (209, False),
                (210, True),
                (269.8, True),
                (329, False),
            ):
                process.communicate.return_value = (str(actual).encode(), None)
                self.assertEqual(
                    await service.duration_matches(
                        "https://example.org/a.mp3", "qq", {"duration": 269}
                    ),
                    expected,
                )
            process.communicate.return_value = (b"269.8", None)
            self.assertTrue(
                await service.duration_matches(
                    "https://example.org/a.mp3", "netease", {"duration": 269000}
                )
            )

    async def test_short_source_is_skipped_for_a_full_length_source(self):
        with tempfile.TemporaryDirectory() as directory:
            service = LXSources(directory)
            service.path.mkdir()
            (service.path / "active.json").write_text(json.dumps(["preview", "full"]))
            for name in ("preview", "full"):
                (service.path / (name + ".js")).write_text(name)

            async def worker(payload):
                return {"url": "https://audio.example/" + payload["script"]}

            async def matches(url, provider, song):
                return url.endswith("full")

            service._worker = worker
            service.validate_audio = AsyncMock(return_value=True)
            service.duration_matches = matches
            url = await service.resolve("qq", {"id": "1", "duration": 269})
            self.assertEqual(url, "https://audio.example/full")

    async def test_validation_requires_readable_audio_bytes(self):
        class Content:
            def __init__(self, data):
                self.data = data

            async def read(self, _):
                return self.data

        class Response:
            status = 206
            headers = {"Content-Type": "audio/mpeg"}

            def __init__(self, data):
                self.content = Content(data)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

        class Session:
            data = b""

            def __init__(self, **_):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            def get(self, url, **_):
                return Response(self.data)

        service = LXSources()
        with patch("xiaomusic.lx_sources.aiohttp.ClientSession", Session):
            self.assertFalse(await service.validate_audio("https://audio.example/"))
            Session.data = b"<!doctype html>error"
            self.assertFalse(await service.validate_audio("https://audio.example/"))
            Session.data = b"ID3\x04\x00audio"
            self.assertTrue(await service.validate_audio("https://audio.example/"))
            self.assertFalse(
                await service.validate_audio(
                    "https://audio.example/", expected_flac=True
                )
            )
            Session.data = b"fLaC\x00audio"
            self.assertTrue(
                await service.validate_audio(
                    "https://audio.example/", expected_flac=True
                )
            )

    async def test_lossless_source_wins_over_a_faster_non_flac_response(self):
        with tempfile.TemporaryDirectory() as directory:
            service = LXSources(directory)
            service.path.mkdir()
            (service.path / "active.json").write_text(json.dumps(["fast", "lossless"]))
            for name in ("fast", "lossless"):
                (service.path / (name + ".js")).write_text(name)

            async def worker(payload):
                if payload["script"] == "lossless":
                    await asyncio.sleep(0.01)
                return {"url": "https://audio.example/" + payload["script"]}

            async def valid(url, *, expected_flac=False):
                return not expected_flac or url.endswith("lossless")

            service._worker = worker
            service.validate_audio = valid
            service.duration_matches = AsyncMock(return_value=True)
            self.assertEqual(
                await service.resolve("qq", {"id": "1", "duration": 269}),
                "https://audio.example/lossless",
            )

    async def test_official_failure_falls_back_to_lx(self):
        service = PlatformMusicService()
        service._get_platform_play_url = AsyncMock(
            side_effect=RuntimeError("not available")
        )
        service.song_detail = AsyncMock(side_effect=RuntimeError("not available"))
        with patch(
            "xiaomusic.lx_sources.lx_sources.resolve",
            new_callable=AsyncMock,
            return_value="https://audio.example/test.mp3",
        ) as resolve:
            result = await service.get_play_url("netease", "123", {"title": "Example"})
        self.assertEqual(result, "https://audio.example/test.mp3")
        resolve.assert_awaited_once_with("netease", {"id": "123", "title": "Example"})

    async def test_no_lx_source_preserves_original_error(self):
        service = PlatformMusicService()
        service._get_platform_play_url = AsyncMock(
            side_effect=RuntimeError("not available")
        )
        service.song_detail = AsyncMock(side_effect=RuntimeError("not available"))
        with patch(
            "xiaomusic.lx_sources.lx_sources.resolve",
            new_callable=AsyncMock,
            return_value=None,
        ):
            with self.assertRaisesRegex(RuntimeError, "not available"):
                await service.get_play_url("qq", "123")

    async def test_alternate_platform_precedes_lx(self):
        service = PlatformMusicService()
        service._get_platform_play_url = AsyncMock(
            side_effect=[
                RuntimeError("not available"),
                "https://audio.example/other.mp3",
            ]
        )
        service.search = AsyncMock(
            return_value={
                "data": [
                    {
                        "id": "qq123",
                        "title": "Example",
                        "artist": "Artist",
                        "duration": 180,
                    }
                ]
            }
        )
        with (
            patch(
                "xiaomusic.lx_sources.lx_sources.resolve", new_callable=AsyncMock
            ) as resolve,
            patch(
                "xiaomusic.lx_sources.lx_sources.duration_matches",
                new_callable=AsyncMock,
                return_value=True,
            ),
        ):
            result = await service.get_play_url(
                "netease",
                "123",
                {"title": "Example", "artist": "Artist", "duration": 180000},
            )
        self.assertEqual(result, "https://audio.example/other.mp3")
        resolve.assert_not_awaited()
        self.assertEqual(
            service._get_platform_play_url.await_args_list[1].args[:2], ("qq", "qq123")
        )

    async def test_different_version_is_not_selected(self):
        service = PlatformMusicService()
        service._get_platform_play_url = AsyncMock(
            side_effect=RuntimeError("not available")
        )
        service.search = AsyncMock(
            return_value={
                "data": [
                    {
                        "id": "qq123",
                        "title": "Example (Live)",
                        "artist": "Artist",
                        "duration": 180,
                    }
                ]
            }
        )
        with patch(
            "xiaomusic.lx_sources.lx_sources.resolve",
            new_callable=AsyncMock,
            return_value="https://audio.example/lx.mp3",
        ):
            result = await service.get_play_url(
                "netease",
                "123",
                {"title": "Example", "artist": "Artist", "duration": 180000},
            )
        self.assertEqual(result, "https://audio.example/lx.mp3")
        self.assertEqual(service._get_platform_play_url.await_count, 1)

    def test_preview_is_not_treated_as_full_track(self):
        self.assertIsNone(
            PlatformMusicService._extract_play_url(
                {
                    "url": "https://audio.example/preview.mp3",
                    "freeTrialInfo": {"start": 0},
                }
            )
        )
        self.assertIsNone(
            PlatformMusicService._extract_play_url(
                "https://ws.stream.qqmusic.qq.com/RS020039MnYb0qxYhV.mp3"
            )
        )

    async def test_playlist_tracks_choose_fallback_independently(self):
        service = PlatformMusicService()

        async def official(provider, song_id, song=None):
            if provider == "netease" and song_id == "n1":
                return "https://audio.example/netease.mp3"
            raise RuntimeError("not available")

        service._get_platform_play_url = AsyncMock(side_effect=official)
        service.search = AsyncMock(
            side_effect=[
                {
                    "data": [
                        {
                            "id": "n1",
                            "title": "One",
                            "artist": "Artist",
                            "duration": 180000,
                        }
                    ]
                },
                {"data": []},
            ]
        )
        with (
            patch(
                "xiaomusic.lx_sources.lx_sources.resolve",
                new_callable=AsyncMock,
                return_value="https://audio.example/lx.mp3",
            ) as resolve,
            patch(
                "xiaomusic.lx_sources.lx_sources.duration_matches",
                new_callable=AsyncMock,
                return_value=True,
            ),
        ):
            first = await service.get_play_url(
                "qq", "q1", {"title": "One", "artist": "Artist", "duration": 180}
            )
            second = await service.get_play_url(
                "qq", "q2", {"title": "Two", "artist": "Artist", "duration": 200}
            )
        self.assertEqual(first, "https://audio.example/netease.mp3")
        self.assertEqual(second, "https://audio.example/lx.mp3")
        resolve.assert_awaited_once_with(
            "qq", {"id": "q2", "title": "Two", "artist": "Artist", "duration": 200}
        )
