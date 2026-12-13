"""Persistent default source for voice requests."""

import json
import os
import tempfile
from pathlib import Path

PROVIDERS = frozenset(("qq", "netease"))


def _get_provider(conf_path, filename):
    try:
        data = json.loads((Path(conf_path) / filename).read_text("utf-8"))
        provider = data.get("provider")
        return provider if provider in PROVIDERS else "qq"
    except (OSError, ValueError, TypeError, AttributeError):
        return "qq"


def _set_provider(conf_path, filename, provider):
    if provider not in PROVIDERS:
        raise ValueError("请选择 QQ 音乐或网易云音乐")
    directory = Path(conf_path)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    fd, name = tempfile.mkstemp(prefix=".platform-preference-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"provider": provider}, stream)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def get_voice_provider(conf_path):
    return _get_provider(conf_path, "voice-preference.json")


def set_voice_provider(conf_path, provider):
    _set_provider(conf_path, "voice-preference.json", provider)


def get_search_provider(conf_path):
    return _get_provider(conf_path, "search-preference.json")


def set_search_provider(conf_path, provider):
    _set_provider(conf_path, "search-preference.json", provider)
