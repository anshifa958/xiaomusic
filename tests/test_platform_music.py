import asyncio
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestServer

from xiaomusic.platform_music import PlatformMusicService


class PlatformLoginRenewalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.context = ExitStack()
        self.addCleanup(self.context.close)
        auth_dir = self.context.enter_context(tempfile.TemporaryDirectory())
        self.context.enter_context(
            patch.dict("os.environ", {"XIAOMUSIC_CONF_PATH": auth_dir})
        )
        self.service = PlatformMusicService()
        self.auth = {"cookie": "MUSIC_U=old; __csrf=csrf"}
        self.service._save_auth("netease", self.auth)

    async def serve_refresh(self, refresh, status=None):
        app = web.Application()
        app.router.add_post("/login/refresh", refresh)
        if status is not None:
            app.router.add_get("/login/status", status)
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        self.context.enter_context(
            patch.dict(
                "os.environ", {"XIAOMUSIC_NETEASE_API_URL": str(server.make_url("/"))}
            )
        )

    async def test_netease_refresh_sends_cookie_in_header_and_saves_new_token(self):
        received = {}

        async def refresh(request):
            received.update(
                cookie=request.headers.get("Cookie"), query=dict(request.query)
            )
            return web.json_response(
                {"code": 200}, headers={"Set-Cookie": "MUSIC_U=fresh; Path=/"}
            )

        await self.serve_refresh(refresh)
        self.assertEqual(await self.service._renew_netease_login(self.auth), 200)
        self.assertEqual(received, {"cookie": self.auth["cookie"], "query": {}})
        self.assertEqual(
            self.service._load_auth("netease"), {"cookie": "MUSIC_U=fresh; __csrf=csrf"}
        )

    async def test_netease_refresh_retains_cookie_after_upstream_rejection(self):
        async def refresh(_request):
            return web.json_response(
                {"code": 301}, headers={"Set-Cookie": "MUSIC_U=; Path=/"}
            )

        await self.serve_refresh(refresh)
        self.assertEqual(await self.service._renew_netease_login(self.auth), 301)
        self.assertEqual(self.service._load_auth("netease"), self.auth)

    async def test_netease_accepted_refresh_checks_and_keeps_the_current_cookie(self):
        received = {}

        async def refresh(_request):
            return web.json_response(
                {"code": 200, "bizCode": 201},
                headers={"Set-Cookie": "NMTID=other; Path=/"},
            )

        async def status(request):
            received.update(
                cookie=request.headers.get("Cookie"),
                bypass=request.headers.get("X-Apicache-Bypass"),
                query=dict(request.query),
            )
            return web.json_response({"data": {"profile": {"userId": 1}}})

        await self.serve_refresh(refresh, status)
        self.assertEqual(await self.service._renew_netease_login(self.auth), 201)
        self.assertEqual(
            received, {"cookie": self.auth["cookie"], "bypass": "1", "query": {}}
        )
        self.assertEqual(self.service._load_auth("netease"), self.auth)

    async def test_netease_accepted_refresh_without_a_valid_login_is_unconfirmed(self):
        async def refresh(_request):
            return web.json_response({"code": 200, "bizCode": "201"})

        async def status(_request):
            return web.json_response({"data": {"account": None, "profile": None}})

        await self.serve_refresh(refresh, status)
        self.assertIsNone(await self.service._renew_netease_login(self.auth))
        self.assertEqual(self.service._load_auth("netease"), self.auth)

    async def test_netease_confirmed_session_uses_normal_refresh_interval(self):
        self.service._renew_netease_login = AsyncMock(return_value=201)
        with patch(
            "xiaomusic.platform_music.asyncio.sleep", side_effect=asyncio.CancelledError
        ) as sleep:
            with self.assertRaises(asyncio.CancelledError):
                await self.service._keep_login_current("netease", 6 * 3600)
        sleep.assert_awaited_once_with(6 * 3600)

    async def test_netease_refresh_cannot_overwrite_a_new_scan(self):
        async def refresh(_request):
            self.service._save_auth("netease", {"cookie": "MUSIC_U=other"})
            return web.json_response(
                {"code": 200}, headers={"Set-Cookie": "MUSIC_U=fresh; Path=/"}
            )

        await self.serve_refresh(refresh)
        await self.service._renew_netease_login(self.auth)
        self.assertEqual(
            self.service._load_auth("netease"), {"cookie": "MUSIC_U=other"}
        )

    async def test_qq_background_task_resolves_saved_session(self):
        for auth in (
            {"session_token": "existing-session"},
            {"cookie": "qqmusic_session=existing-session"},
        ):
            with self.subTest(auth=auth):
                self.service._save_auth("qq", auth)
                self.service.login_status = AsyncMock(
                    return_value={"service_available": True}
                )
                with patch(
                    "xiaomusic.platform_music.asyncio.sleep",
                    side_effect=asyncio.CancelledError,
                ):
                    with self.assertRaises(asyncio.CancelledError):
                        await self.service._keep_login_current("qq", 3600)
                self.service.login_status.assert_awaited_once_with("qq")


class PlatformMusicServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        audio = patch(
            "xiaomusic.lx_sources.lx_sources.validate_audio",
            new_callable=AsyncMock,
            return_value=True,
        )
        audio.start()
        self.addCleanup(audio.stop)

    async def test_logged_out_qq_request_does_not_reuse_saved_credentials(self):
        service = PlatformMusicService()
        service._load_auth = Mock(
            return_value={"session_token": "old", "cookie": "old"}
        )
        service._save_auth = Mock()
        service.login_status = AsyncMock(
            return_value={"service_available": True, "logged_in": False}
        )

        class Response:
            status = 200
            headers = {"Set-Cookie": "ignored"}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            async def json(self, **_):
                return {"code": 200}

        class Headers(dict):
            def getall(self, key, default):
                return [self[key]] if key in self else default

        Response.headers = Headers(Response.headers)

        class Session:
            def __init__(self, **_):
                self.sent = None

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            def request(self, *args, **kwargs):
                self.sent = kwargs["headers"]
                self.params = kwargs["params"]
                return Response()

        session = Session()
        with patch(
            "xiaomusic.platform_music.aiohttp.ClientSession", return_value=session
        ):
            await service._request("qq", "/user/playlist")
        self.assertNotIn("Cookie", session.sent)
        self.assertNotIn("X-QQ-Session", session.sent)
        service._save_auth.assert_not_called()
        with patch(
            "xiaomusic.platform_music.aiohttp.ClientSession", return_value=session
        ):
            await service._request("netease", "/user/playlist")
        self.assertNotIn("cookie", session.params)
        service._save_auth.assert_not_called()

    async def test_qq_search_retries_anonymously_on_api_error(self):
        service = PlatformMusicService()
        service.login_status = AsyncMock(
            return_value={"service_available": True, "logged_in": False}
        )
        service._request = AsyncMock(
            side_effect=[
                RuntimeError("502"),
                {"items": [{"songmid": "1", "name": "晴天", "singerName": "周杰伦"}]},
            ]
        )
        result = await service.search("qq", "周杰伦 晴天")
        self.assertEqual(result["data"][0]["artist"], "周杰伦")
        self.assertEqual(service._request.await_count, 2)
        self.assertEqual(
            service._request.await_args_list[0].kwargs,
            {"use_auth": False, "auth_verified": False},
        )
        self.assertEqual(
            service._request.await_args.kwargs,
            {"use_auth": False, "auth_verified": False},
        )

    async def test_search_uses_account_only_when_login_status_is_true(self):
        for provider in ("qq", "netease"):
            for logged in (False, True):
                with self.subTest(provider=provider, logged=logged):
                    service = PlatformMusicService()
                    service.login_status = AsyncMock(
                        return_value={"service_available": True, "logged_in": logged}
                    )
                    service._request = AsyncMock(return_value={})
                    await service.search(provider, "测试")
                    self.assertEqual(
                        service._request.await_args.kwargs,
                        {"use_auth": logged, "auth_verified": logged},
                    )

    async def test_search_fails_if_login_status_unknown(self):
        service = PlatformMusicService()
        service.login_status = AsyncMock(
            return_value={"service_available": False, "logged_in": False}
        )
        service._request = AsyncMock()
        with self.assertRaises(RuntimeError):
            await service.search("qq", "测试")
        service._request.assert_not_awaited()

    async def test_logged_in_search_retry_stays_authenticated(self):
        service = PlatformMusicService()
        service.login_status = AsyncMock(
            return_value={"service_available": True, "logged_in": True}
        )
        service._request = AsyncMock(side_effect=[RuntimeError("502"), {"items": []}])
        await service.search("qq", "测试")
        for call in service._request.await_args_list:
            self.assertEqual(call.kwargs, {"use_auth": True, "auth_verified": True})

    async def test_qq_search_response(self):
        service = PlatformMusicService()
        service.login_status = AsyncMock(
            return_value={"service_available": True, "logged_in": False}
        )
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
        service.login_status = AsyncMock(
            return_value={"service_available": True, "logged_in": False}
        )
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
        self.assertEqual(
            service._request.await_args.kwargs,
            {"use_auth": False, "auth_verified": False},
        )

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
            "netease", "/song/url/v1", {"id": "123", "level": "lossless"}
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

    async def test_platform_tries_lower_quality_when_lossless_duration_wrong(self):
        service = PlatformMusicService()
        service._request = AsyncMock(
            side_effect=[
                {"data": [{"url": "https://audio.example/wrong.flac"}]},
                {"data": [{"url": "https://audio.example/full.mp3"}]},
            ]
        )
        with patch(
            "xiaomusic.lx_sources.lx_sources.duration_matches",
            new_callable=AsyncMock,
            side_effect=[False, True],
        ):
            result = await service.get_play_url("netease", "123", {"duration": 269000})
        self.assertEqual(result, "https://audio.example/full.mp3")
        self.assertEqual(
            [call.args[2]["level"] for call in service._request.await_args_list],
            ["lossless", "exhigh"],
        )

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
