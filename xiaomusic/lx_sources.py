"""Refresh and run community LX sources without giving them account credentials."""

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import aiohttp

from xiaomusic.music_matching import is_known_preview_url

LOG = logging.getLogger(__name__)
UPSTREAM = "https://raw.githubusercontent.com/pdone/lx-music-source/"
UPSTREAM_PREFIXES = ("", "https://gh-proxy.org/", "https://ghproxy.net/")
WORKER = Path(__file__).with_name("lx_source_worker.cjs").resolve()
MAX_SCRIPT = 2 * 1024 * 1024
LOCAL_TZ = timezone(timedelta(hours=8))


def next_update_time(now=None):
    now = (now or datetime.now(LOCAL_TZ)).astimezone(LOCAL_TZ)
    target = now.replace(hour=2, minute=0, second=0, microsecond=0)
    return target if target > now else target + timedelta(days=1)


@lru_cache(maxsize=1)
def node_network_flag():
    result = subprocess.run(
        ["node", "--help"], capture_output=True, text=True, timeout=10, check=True
    )
    return ["--allow-net"] if "--allow-net" in result.stdout else []


class LXSources:
    def __init__(self, conf_path=None):
        self.path = (
            Path(conf_path or os.getenv("XIAOMUSIC_CONF_PATH", "conf")) / "lx_sources"
        )
        self._lock = asyncio.Lock()
        self.refreshing = False
        self.last_error = None
        self._manual_task = None
        self._last_results = {}
        self._test_task = None
        self._pending_retest = False
        self._testing_names = {}

    def settings(self):
        defaults = {"enabled": True, "auto_update": True, "disabled_sources": []}
        try:
            stored = json.loads(
                (self.path / "settings.json").read_text(encoding="utf-8")
            )
            if isinstance(stored, dict):
                for key in ("enabled", "auto_update"):
                    if isinstance(stored.get(key), bool):
                        defaults[key] = stored[key]
                if isinstance(stored.get("disabled_sources"), list):
                    defaults["disabled_sources"] = [
                        n
                        for n in stored["disabled_sources"]
                        if isinstance(n, str) and re.fullmatch(r"[a-z0-9_-]+", n)
                    ]
        except (OSError, ValueError):
            pass
        return defaults

    def save_settings(self, changes):
        if not isinstance(changes, dict) or set(changes) - {
            "enabled",
            "auto_update",
            "disabled_sources",
        }:
            raise ValueError("无效的音源设置")
        for key in ("enabled", "auto_update"):
            if key in changes and not isinstance(changes[key], bool):
                raise ValueError("开关设置必须为布尔值")
        if "disabled_sources" in changes and (
            not isinstance(changes["disabled_sources"], list)
            or any(
                not isinstance(n, str) or not re.fullmatch(r"[a-z0-9_-]+", n)
                for n in changes["disabled_sources"]
            )
        ):
            raise ValueError("无效的音源名称")
        result = self.settings()
        result.update(changes)
        self.path.mkdir(parents=True, exist_ok=True)
        tmp = self.path / "settings.tmp"
        tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path / "settings.json")
        return result

    def status(self):
        try:
            report = json.loads((self.path / "report.json").read_text(encoding="utf-8"))
            if not isinstance(report, dict):
                report = {}
        except (OSError, ValueError):
            report = {}
        try:
            active = json.loads((self.path / "active.json").read_text(encoding="utf-8"))
            if not isinstance(active, list):
                active = []
        except (OSError, ValueError):
            active = []
        statuses = (
            report.get("sources") if isinstance(report.get("sources"), dict) else {}
        )
        names = sorted(
            n
            for n in set(statuses) | {n for n in active if isinstance(n, str)}
            if isinstance(n, str) and re.fullmatch(r"[a-z0-9_-]+", n)
        )
        settings = self.settings()
        tests = self._read_tests()
        sources = []
        for n in names:
            result = tests.get(n)
            if isinstance(result, dict):
                try:
                    digest = hashlib.sha256(
                        (self.path / (n + ".js")).read_bytes()
                    ).hexdigest()
                    if result.get("script_sha256") != digest:
                        result = {"stale": True}
                except OSError:
                    result = {"stale": True}
            else:
                result = None
            sources.append(
                {
                    "name": n,
                    "upstream_status": statuses.get(n, "未知"),
                    "loaded": n in active,
                    "enabled": n not in settings["disabled_sources"],
                    "last_result": self._last_results.get(n),
                    "test": result,
                    "testing": self._testing_names.get(n),
                }
            )

        def source_order(item):
            tested = item.get("test") or {}
            platforms = (
                tested.get("platforms")
                if isinstance(tested.get("platforms"), dict)
                else {}
            )
            success = not tested.get("stale") and any(
                v == "成功" for v in platforms.values()
            )
            rank = (
                0
                if item["loaded"] and success
                else 1
                if item["loaded"]
                and item["upstream_status"] == "可用"
                and not platforms
                else 2
                if item["loaded"] and item["upstream_status"] == "可用"
                else 3
                if item["loaded"]
                else 4
            )
            return rank, item["name"]

        sources.sort(key=source_order)
        return {
            "settings": settings,
            "refreshing": self.refreshing,
            "last_error": self.last_error,
            "checked_at": report.get("checked_at"),
            "next_update_at": next_update_time().isoformat()
            if settings["auto_update"]
            else None,
            "upstream_updated_at": report.get("updated_at"),
            "testing": bool(self._test_task and not self._test_task.done()),
            "sources": sources,
        }

    def _read_tests(self):
        try:
            data = json.loads(
                (self.path / "test-results.json").read_text(encoding="utf-8")
            )
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def start_test_all(self):
        if self._test_task and not self._test_task.done():
            return False
        names = [
            s["name"]
            for s in self.status()["sources"]
            if s["loaded"] and re.fullmatch(r"[a-z0-9_-]+", s["name"])
        ]
        if not names:
            return False
        self._testing_names = dict.fromkeys(names, "排队中")
        self._test_task = asyncio.create_task(self._test_all(names))
        return True

    async def _test_all(self, names):
        sem = asyncio.Semaphore(3)

        async def test_one(name):
            async with sem:
                self._testing_names[name] = "测试中"
                platforms = {}
                digest = None
                completed = False
                try:
                    raw = (self.path / (name + ".js")).read_bytes()
                    script = raw.decode("utf-8")
                    digest = hashlib.sha256(raw).hexdigest()
                    info = await self._worker(
                        {"script": script, "inspect": True}, timeout=8
                    )
                    samples = [
                        (
                            "网易云",
                            "wy",
                            "netease",
                            {
                                "id": "1330348068",
                                "title": "起风了",
                                "artist": "冯沁苑(买辣椒也用券)",
                                "duration": 325868,
                            },
                        ),
                        (
                            "QQ音乐",
                            "tx",
                            "qq",
                            {
                                "id": "003hKob536i6FA",
                                "title": "起风了",
                                "artist": "买辣椒也用券",
                                "duration": 325,
                            },
                        ),
                    ]
                    for label, key, provider, song in samples:
                        if key not in info.get("sources", []):
                            platforms[label] = "不支持"
                            continue
                        try:
                            result = await self._worker(
                                {"script": script, "provider": provider, "song": song}
                            )
                            platforms[label] = (
                                "成功"
                                if result.get("url")
                                and await self.validate_audio(result["url"])
                                and await self.duration_matches(
                                    result["url"], provider, song
                                )
                                else "未成功"
                            )
                        except Exception:
                            platforms[label] = "未成功"
                    completed = True
                except Exception:
                    platforms = {"初始化": "未成功"}
                    completed = True
                finally:
                    if digest and completed:
                        try:
                            self.path.mkdir(parents=True, exist_ok=True)
                            tests = self._read_tests()
                            tests[name] = {
                                "script_sha256": digest,
                                "checked_at": datetime.now(LOCAL_TZ).isoformat(),
                                "platforms": platforms,
                            }
                            tmp = self.path / "test-results.tmp"
                            tmp.write_text(
                                json.dumps(tests, ensure_ascii=False), encoding="utf-8"
                            )
                            os.replace(tmp, self.path / "test-results.json")
                        except OSError:
                            LOG.warning(
                                "LX source test result could not be saved: %s", name
                            )
                    self._testing_names.pop(name, None)

        try:
            await asyncio.gather(*(test_one(n) for n in names))
        except asyncio.CancelledError:
            self._pending_retest = False
            raise
        finally:
            self._testing_names.clear()
            if self._pending_retest:
                self._pending_retest = False
                asyncio.get_running_loop().call_soon(self.start_test_all)

    def start_refresh(self):
        if self.refreshing or (self._manual_task and not self._manual_task.done()):
            return False

        async def run():
            try:
                await self.refresh()
            except Exception:
                LOG.warning("Manual LX source refresh failed")

        self._manual_task = asyncio.create_task(run())
        return True

    async def _worker(self, payload, timeout=22):
        node = shutil.which("node")
        if not node:
            raise RuntimeError("Node.js is not available")
        command = [
            node,
            "--permission",
            *node_network_flag(),
            f"--allow-fs-read={WORKER}",
            str(WORKER),
        ]
        kwargs = {}
        env = {"PATH": os.defpath}
        if sys.platform == "win32":
            env.update(
                {
                    key: os.environ[key]
                    for key in ("SYSTEMROOT", "TEMP", "TMP")
                    if key in os.environ
                }
            )
        if sys.platform != "win32" and os.geteuid() == 0:
            kwargs.update(user=65534, group=65534, extra_groups=[])
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            cwd="/tmp" if sys.platform != "win32" else None,
            **kwargs,
        )
        try:
            output, _ = await asyncio.wait_for(
                process.communicate(json.dumps(payload, ensure_ascii=False).encode()),
                timeout,
            )
        except (asyncio.TimeoutError, asyncio.CancelledError):
            if process.returncode is None:
                process.kill()
            await process.wait()
            raise
        result = json.loads(output)
        if not result.get("ok"):
            raise ValueError(result.get("error", "source worker failed"))
        return result

    async def refresh(self):
        if self.refreshing:
            return
        self.refreshing = True
        self.last_error = None
        try:
            await self._refresh()
            if not self.start_test_all():
                self._pending_retest = True
        except Exception as exc:
            self.last_error = "更新失败，请稍后重试"
            LOG.warning("LX source refresh failed: %s", type(exc).__name__)
            raise
        finally:
            self.refreshing = False

    async def _refresh(self):
        async with self._lock:
            timeout = aiohttp.ClientTimeout(total=20)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                state = None
                last_error = None
                for prefix in UPSTREAM_PREFIXES:
                    try:
                        async with session.get(
                            prefix + UPSTREAM + "health-status/health-state.json"
                        ) as response:
                            response.raise_for_status()
                            candidate = await response.json(content_type=None)
                        statuses = candidate.get("sources")
                        if not isinstance(statuses, dict) or not statuses:
                            raise ValueError("invalid upstream health report")
                        state = candidate
                        if prefix:
                            LOG.info("LX health report fetched via %s", prefix)
                        break
                    except Exception as exc:
                        last_error = exc
                        LOG.warning(
                            "LX health report fetch failed via %s: %s",
                            prefix or "original",
                            type(exc).__name__,
                        )
                if state is None:
                    raise RuntimeError(
                        "all upstream health report sources failed"
                    ) from last_error
                names = [
                    name
                    for name, value in statuses.items()
                    if isinstance(name, str)
                    and re.fullmatch(r"[a-z0-9_-]+", name)
                    and value == "可用"
                ]
                if not names:
                    raise ValueError("upstream reported no available sources")
                self.path.mkdir(parents=True, exist_ok=True)
                sem = asyncio.Semaphore(3)

                async def update(name):
                    async with sem:
                        path = self.path / (name + ".js")
                        for prefix in UPSTREAM_PREFIXES:
                            try:
                                async with session.get(
                                    prefix + UPSTREAM + f"main/{name}/latest.js"
                                ) as response:
                                    response.raise_for_status()
                                    parts, size = [], 0
                                    async for part in response.content.iter_chunked(
                                        65536
                                    ):
                                        size += len(part)
                                        if size > MAX_SCRIPT:
                                            raise ValueError("invalid script size")
                                        parts.append(part)
                                    data = b"".join(parts)
                                if not data:
                                    raise ValueError("invalid script size")
                                script = data.decode("utf-8-sig")
                                changed = False
                                if (
                                    not path.exists()
                                    or path.read_text(encoding="utf-8") != script
                                ):
                                    await self._worker(
                                        {"script": script, "inspect": True}, timeout=8
                                    )
                                    tmp = path.with_suffix(".tmp")
                                    tmp.write_text(script, encoding="utf-8")
                                    os.replace(tmp, path)
                                    changed = True
                                if prefix:
                                    LOG.info(
                                        "LX source %s fetched via %s", name, prefix
                                    )
                                return name, changed
                            except Exception as exc:
                                LOG.warning(
                                    "LX source %s update failed via %s: %s",
                                    name,
                                    prefix or "original",
                                    type(exc).__name__,
                                )
                        return (name if path.exists() else None, False)

                results = await asyncio.gather(*(update(n) for n in names))
                updated = [name for name, _ in results if name]
                if not updated:
                    raise ValueError("no valid sources; retained previous selection")
                updated.sort(key=lambda n: (n != "qingliang", n))
                temp = self.path / "active.tmp"
                temp.write_text(json.dumps(updated), encoding="utf-8")
                os.replace(temp, self.path / "active.json")
                report = {
                    "sources": statuses,
                    "updated_at": state.get("updated_at"),
                    "checked_at": datetime.now().astimezone().isoformat(),
                }
                temp = self.path / "report.tmp"
                temp.write_text(
                    json.dumps(report, ensure_ascii=False), encoding="utf-8"
                )
                os.replace(temp, self.path / "report.json")
                LOG.info(
                    "LX source update: %d available; upstream report %s",
                    len(updated),
                    state.get("updated_at"),
                )
                return any(changed for _, changed in results)

    async def run_daily(self):
        while True:
            try:
                if self.settings()["auto_update"]:
                    await self.refresh()
            except Exception as exc:
                LOG.warning("LX source refresh failed: %s", type(exc).__name__)
            await asyncio.sleep(
                max(0, (next_update_time() - datetime.now(LOCAL_TZ)).total_seconds())
            )

    async def validate_audio(self, url, *, expected_flac=False):
        if is_known_preview_url(url):
            return False
        timeout = aiohttp.ClientTimeout(total=8)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, headers={"Range": "bytes=0-255"}) as response:
                if response.status not in (200, 206):
                    return False
                kind = response.headers.get("Content-Type", "").lower()
                data = await response.content.read(256)
                if not data or data.lstrip().lower().startswith(
                    (b"<!doctype html", b"<html", b'{"')
                ):
                    return False
                if expected_flac:
                    return data.startswith(b"fLaC") or (
                        data.startswith(b"OggS") and b"fLaC" in data
                    )
                if kind.startswith("audio/") or kind.startswith(
                    ("application/octet-stream", "application/ogg")
                ):
                    return True
                return (
                    data.startswith((b"ID3", b"fLaC", b"OggS"))
                    or (len(data) >= 8 and data[4:8] == b"ftyp")
                    or (len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0)
                )

    async def duration_matches(self, url, provider, song):
        try:
            expected = float((song or {}).get("duration") or 0)
            if provider == "netease" or expected > 1000:
                expected /= 1000
            if not math.isfinite(expected) or expected <= 0:
                return True
        except (TypeError, ValueError):
            return True
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            LOG.warning("Audio duration check unavailable: ffprobe missing")
            return False
        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                ffprobe,
                "-v",
                "error",
                "-rw_timeout",
                "6000000",
                "-protocol_whitelist",
                "http,https,tcp,tls,crypto",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                url,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(process.communicate(), timeout=8)
            if process.returncode:
                return False
            actual = float(out.decode("ascii").strip())
            if not math.isfinite(actual) or actual <= 0:
                return False
            if abs(actual - expected) >= 60:
                LOG.info(
                    "Audio duration mismatch: expected %.1fs, got %.1fs",
                    expected,
                    actual,
                )
                return False
            return True
        except (OSError, ValueError, UnicodeError, asyncio.TimeoutError):
            return False
        finally:
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()

    async def resolve(self, provider, song):
        settings = self.settings()
        if not settings["enabled"]:
            return None
        try:
            names = json.loads((self.path / "active.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(names, list):
            return None
        names = [
            name
            for name in names
            if isinstance(name, str)
            and re.fullmatch(r"[a-z0-9_-]+", name)
            and name not in settings["disabled_sources"]
        ]
        tests = self._read_tests()
        label = {"qq": "QQ音乐", "netease": "网易云"}.get(provider)
        now = datetime.now(timezone.utc)

        def rank(name):
            result = tests.get(name)
            if not label or not isinstance(result, dict):
                return 1
            try:
                checked = datetime.fromisoformat(result["checked_at"])
                if checked.tzinfo is None or not timedelta(
                    0
                ) <= now - checked <= timedelta(days=1):
                    return 1
                digest = hashlib.sha256(
                    (self.path / (name + ".js")).read_bytes()
                ).hexdigest()
                if result.get("script_sha256") != digest:
                    return 1
            except (OSError, KeyError, TypeError, ValueError):
                return 1
            platforms = result.get("platforms")
            value = platforms.get(label) if isinstance(platforms, dict) else None
            return 0 if value == "成功" else 2 if value in ("未成功", "不支持") else 1

        groups = [[], [], []]
        for name in names:
            groups[rank(name)].append(name)

        async def attempt(name, quality):
            if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9_-]+", name):
                return None
            try:
                script = (self.path / (name + ".js")).read_text(encoding="utf-8")
                url = (
                    await self._worker(
                        {
                            "script": script,
                            "provider": provider,
                            "song": song,
                            "quality": quality,
                        }
                    )
                ).get("url")
                if (
                    url
                    and await self.validate_audio(url, expected_flac=quality == "flac")
                    and await self.duration_matches(url, provider, song)
                ):
                    self._last_results[name] = "成功"
                    return url
                self._last_results[name] = "未成功"
                return None
            except Exception as exc:
                self._last_results[name] = "未成功"
                LOG.info("LX source %s failed: %s", name, type(exc).__name__)
                return None

        # Bounded parallelism and a finite overall deadline keep playback responsive.
        for quality in ("flac", "320k", "128k"):
            for group in groups:
                for pos in range(0, len(group), 3):
                    tasks = [
                        asyncio.create_task(attempt(name, quality))
                        for name in group[pos : pos + 3]
                    ]
                    try:
                        for future in asyncio.as_completed(tasks, timeout=30):
                            url = await future
                            if url:
                                return url
                    except asyncio.TimeoutError:
                        pass
                    finally:
                        for task in tasks:
                            if not task.done():
                                task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
        return None


lx_sources = LXSources()
