import ast
import asyncio
import base64
import logging
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlparse

import aiohttp


def load_handler(namespace):
    tree = ast.parse(Path("xiaomusic/api/routers/file.py").read_text(encoding="utf-8"))
    node = next(
        n
        for n in tree.body
        if isinstance(n, ast.AsyncFunctionDef) and n.name == "_proxy_handler"
    )
    exec(
        compile(
            ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])),
            "<proxy>",
            "exec",
        ),
        namespace,
    )
    return namespace["_proxy_handler"]


class ProxyTests(unittest.IsolatedAsyncioTestCase):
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
