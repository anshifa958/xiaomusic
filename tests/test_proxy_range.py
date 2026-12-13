import ast
import asyncio
import base64
import logging
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlparse

import aiohttp


def load_handler(namespace, name="_proxy_handler"):
    tree = ast.parse(Path("xiaomusic/api/routers/file.py").read_text(encoding="utf-8"))
    node = next(
        n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == name
    )
    node.decorator_list = []
    exec(
        compile(
            ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])),
            "<proxy>",
            "exec",
        ),
        namespace,
    )
    return namespace[name]


class ProxyTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_queue_transcodes_at_playback_and_fills_duration(self):
        song = {"id": "song", "duration": 0}
        queue = {
            "native": True,
            "stream_token": "queue",
            "songs": [song],
            "provider": "qq",
        }
        inspect_audio = AsyncMock(return_value=(True, 123.5))
        transcode = AsyncMock(return_value="stream")
        from xiaomusic.audio_playback import fill_missing_duration

        ns = {
            "xiaomusic": SimpleNamespace(_platform_queues={"device": queue}),
            "platform_music_service": SimpleNamespace(
                get_play_url=AsyncMock(return_value="https://example.org/audio")
            ),
            "inspect_audio": inspect_audio,
            "fill_missing_duration": fill_missing_duration,
            "_transcode_mp3": transcode,
        }
        handler = load_handler(ns, "online_stream")
        self.assertEqual(await handler("queue", 0), "stream")
        self.assertEqual(song["duration"], 123.5)
        self.assertEqual(queue["source_urls"][0], "https://example.org/audio")
        transcode.assert_awaited_once_with("https://example.org/audio")

    async def test_native_queue_stores_original_url_for_each_song(self):
        queue = {
            "native": True,
            "stream_token": "queue",
            "songs": [{"id": "a"}, {"id": "b"}],
            "provider": "qq",
        }
        from xiaomusic.audio_playback import fill_missing_duration

        ns = {
            "xiaomusic": SimpleNamespace(
                _platform_queues={"device": queue},
                music_library=SimpleNamespace(
                    _get_proxy_url=lambda url, is_radio: "http://proxy"
                ),
            ),
            "platform_music_service": SimpleNamespace(
                get_play_url=AsyncMock(
                    side_effect=["https://audio.example/b", "https://audio.example/a"]
                )
            ),
            "inspect_audio": AsyncMock(return_value=(False, None)),
            "fill_missing_duration": fill_missing_duration,
            "RedirectResponse": lambda url, **kw: url,
        }
        handler = load_handler(ns, "online_stream")
        await handler("queue", 1)
        await handler("queue", 0)
        self.assertEqual(
            queue["source_urls"],
            {0: "https://audio.example/a", 1: "https://audio.example/b"},
        )

    async def test_transcode_streams_memory_and_stops_process(self):
        class Process:
            returncode = None
            stdout = SimpleNamespace(
                read=AsyncMock(side_effect=[b"ID3", b"audio", b""])
            )
            wait = AsyncMock()

            def terminate(self):
                self.returncode = 0

        class Streaming:
            def __init__(self, iterator, **kwargs):
                self.iterator, self.options = iterator, kwargs

        process = Process()
        ns = {
            "asyncio": asyncio,
            "shutil": SimpleNamespace(which=lambda _: "/usr/bin/ffmpeg"),
            "StreamingResponse": Streaming,
            "BackgroundTask": lambda f: f,
        }
        handler = load_handler(ns, "_transcode_mp3")
        with patch(
            "asyncio.create_subprocess_exec",
            new_callable=AsyncMock,
            return_value=process,
        ) as create:
            response = await handler("https://audio.example/test.flac")
            self.assertEqual(
                [chunk async for chunk in response.iterator], [b"ID3", b"audio"]
            )
        self.assertEqual(response.options["media_type"], "audio/mpeg")
        self.assertIn("pipe:1", create.await_args.args)
        process.wait.assert_awaited_once()

    async def test_range_is_forwarded_and_partial_response_preserved(self):
        class Content:
            async def iter_chunked(self, size):
                yield b"abc"

        response = SimpleNamespace(
            status=206,
            url="https://example.com/song.m4a",
            headers={
                "Content-Type": "audio/mp4",
                "Content-Length": "3",
                "Content-Range": "bytes 1-3/10",
                "Accept-Ranges": "bytes",
            },
            content=Content(),
        )
        session = SimpleNamespace(
            get=AsyncMock(return_value=response), close=AsyncMock(), closed=False
        )

        class Streaming:
            def __init__(self, iterator, **kwargs):
                self.iterator, self.options = iterator, kwargs

        ns = {
            "Request": object,
            "base64": base64,
            "uuid": uuid,
            "log": logging.getLogger(__name__),
            "xiaomusic": SimpleNamespace(
                music_library=SimpleNamespace(
                    expand_self_url=lambda url: (urlparse(url), url)
                )
            ),
            "aiohttp": SimpleNamespace(
                ClientSession=lambda **kwargs: session,
                ClientTimeout=lambda **kwargs: None,
                TCPConnector=lambda **kwargs: None,
                ClientConnectionError=aiohttp.ClientConnectionError,
            ),
            "asyncio": asyncio,
            "config": SimpleNamespace(get_self_netloc=lambda: "localhost"),
            "_is_bili_cdn": lambda name: False,
            "StreamingResponse": Streaming,
            "BackgroundTask": lambda f: f,
        }
        handler = load_handler(ns)
        request = SimpleNamespace(
            headers={"range": "bytes=1-3", "if-range": '"version"'}
        )
        result = await handler(
            base64.b64encode(b"https://example.com/song.m4a").decode(), False, request
        )
        self.assertEqual(session.get.await_args.kwargs["headers"]["range"], "bytes=1-3")
        self.assertEqual(
            session.get.await_args.kwargs["headers"]["if-range"], '"version"'
        )
        self.assertEqual(result.options["status_code"], 206)
        self.assertEqual(result.options["headers"]["Content-Range"], "bytes 1-3/10")
        self.assertEqual(result.options["headers"]["Content-Length"], "3")
        self.assertEqual([chunk async for chunk in result.iterator], [b"abc"])
        session.close.assert_awaited_once()
