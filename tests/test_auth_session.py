"""Saved Xiaomi sessions should survive normal container restarts."""

import ast
import json
import logging
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock


class FakeMina:
    def __init__(self, account):
        self.account = account

    async def device_list(self):
        result = await self.account.mi_request("micoapi", "url", None, {})
        return result.get("data")


source = ast.parse(Path("xiaomusic/auth.py").read_text(encoding="utf-8"))
original = next(
    n for n in source.body if isinstance(n, ast.ClassDef) and n.name == "AuthManager"
)
method = next(
    n
    for n in original.body
    if isinstance(n, ast.AsyncFunctionDef) and n.name == "_reuse_saved_session"
)
cls = ast.ClassDef(
    name="AuthManager", bases=[], keywords=[], body=[method], decorator_list=[]
)
namespace = {
    "os": os,
    "json": json,
    "time": time,
    "MiNAService": FakeMina,
    "MiIOService": lambda account: object(),
}
exec(
    compile(
        ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[])),
        "auth.py",
        "exec",
    ),
    namespace,
)
AuthManager = namespace["AuthManager"]


class SavedSessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        Path(self.tmp.name, "auth.json").write_text(json.dumps({"userId": "user"}))
        self.auth = AuthManager()
        self.auth.config = SimpleNamespace(
            conf_path=self.tmp.name, account="", password=""
        )
        self.auth.log = logging.getLogger("test")
        self.auth._patch_account = MagicMock()
        self.account = SimpleNamespace(
            token={"userId": "user", "micoapi": ["key", "session"]},
            mi_request=AsyncMock(return_value={"data": [{"name": "speaker"}]}),
        )

    async def test_valid_cached_session_is_used_without_relogin(self):
        request = self.account.mi_request
        self.assertTrue(await self.auth._reuse_saved_session(self.account))
        self.assertIs(self.account.mi_request, request)
        self.assertFalse(request.await_args.kwargs["relogin"])
        self.assertTrue(self.auth._last_login_ok)

    async def test_different_account_does_not_use_old_session(self):
        self.account.token["userId"] = "other"
        self.assertFalse(await self.auth._reuse_saved_session(self.account))
        self.account.mi_request.assert_not_awaited()

    async def test_invalid_session_falls_back_without_destroying_token(self):
        request = self.account.mi_request
        request.side_effect = RuntimeError("session expired")
        self.assertFalse(await self.auth._reuse_saved_session(self.account))
        self.assertIs(self.account.mi_request, request)
        self.assertTrue(self.account.token["micoapi"])


if __name__ == "__main__":
    unittest.main()
