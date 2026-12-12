"""Persistent default source for voice requests."""

import json
import os
import tempfile
from pathlib import Path

PROVIDERS = frozenset(("qq", "netease"))


def get_voice_provider(conf_path):
    try:
        data = json.loads(
            (Path(conf_path) / "voice-preference.json").read_text("utf-8")
        )
        provider = data.get("provider")
        return provider if provider in PROVIDERS else "qq"
    except (OSError, ValueError, TypeError, AttributeError):
        return "qq"


def set_voice_provider(conf_path, provider):
    if provider not in PROVIDERS:
        raise ValueError("请选择 QQ 音乐或网易云音乐")
    directory = Path(conf_path)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "voice-preference.json"
    fd, name = tempfile.mkstemp(prefix=".voice-preference-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"provider": provider}, stream)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)
