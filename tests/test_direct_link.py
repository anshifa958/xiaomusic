import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit


def direct_link_handler(namespace):
    tree = ast.parse(
        Path("xiaomusic/api/routers/platform.py").read_text(encoding="utf-8")
    )
    node = next(
        n
        for n in tree.body
        if isinstance(n, ast.AsyncFunctionDef) and n.name == "platform_direct_link"
    )
    node.decorator_list = []
    exec(
        compile(
            ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])),
            "<platform>",
            "exec",
        ),
        namespace,
    )
    return namespace["platform_direct_link"]


class FakeHTTPException(Exception):
    def __init__(self, status_code, detail):
        self.status_code = status_code
        self.detail = detail


class DirectLinkTests(unittest.IsolatedAsyncioTestCase):
    async def test_uses_playback_resolver_and_preserves_song_identity(self):
        service = SimpleNamespace(
            song_detail=AsyncMock(
                return_value={"title": "星晴", "artist": "周杰伦", "duration": 259}
            ),
            get_play_url=AsyncMock(return_value="https://audio.example/song.flac"),
        )
        ns = {
            "platform_music_service": service,
            "urlsplit": urlsplit,
            "HTTPException": FakeHTTPException,
            "JSONResponse": lambda value, **kw: (value, kw),
        }
        handler = direct_link_handler(ns)
        value, options = await handler(
            {
                "provider": "qq",
                "song_id": "id",
                "title": "星晴",
                "artist": "周杰伦",
                "duration": 259,
            }
        )
        self.assertEqual(value["url"], "https://audio.example/song.flac")
        self.assertEqual(options["headers"]["Cache-Control"], "no-store")
        self.assertEqual(service.get_play_url.await_args.args[0:2], ("qq", "id"))
        self.assertEqual(service.get_play_url.await_args.args[2]["artist"], "周杰伦")

    async def test_rejects_invalid_source_and_does_not_return_fake_link(self):
        service = SimpleNamespace(
            song_detail=AsyncMock(return_value={}),
            get_play_url=AsyncMock(return_value="javascript:alert(1)"),
        )
        ns = {
            "platform_music_service": service,
            "urlsplit": urlsplit,
            "HTTPException": FakeHTTPException,
            "JSONResponse": lambda value, **kw: value,
        }
        with self.assertRaises(FakeHTTPException) as raised:
            await direct_link_handler(ns)(
                {"provider": "netease", "song_id": "id", "title": "歌", "duration": 200}
            )
        self.assertEqual(raised.exception.status_code, 502)
