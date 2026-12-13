"""Refresh and run community LX sources without giving them account credentials."""

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import aiohttp

LOG = logging.getLogger(__name__)
UPSTREAM = "https://raw.githubusercontent.com/pdone/lx-music-source/"
WORKER = Path(__file__).with_name("lx_source_worker.cjs").resolve()
MAX_SCRIPT = 2 * 1024 * 1024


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
        async with self._lock:
            timeout = aiohttp.ClientTimeout(total=20)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    UPSTREAM + "health-status/health-state.json"
                ) as response:
                    response.raise_for_status()
                    state = await response.json(content_type=None)
                statuses = state.get("sources")
                if not isinstance(statuses, dict) or not statuses:
                    raise ValueError("invalid upstream health report")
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
                        try:
                            async with session.get(
                                UPSTREAM + f"main/{name}/latest.js"
                            ) as response:
                                response.raise_for_status()
                                parts, size = [], 0
                                async for part in response.content.iter_chunked(65536):
                                    size += len(part)
                                    if size > MAX_SCRIPT:
                                        raise ValueError("invalid script size")
                                    parts.append(part)
                                data = b"".join(parts)
                            if len(data) > MAX_SCRIPT or not data:
                                raise ValueError("invalid script size")
                            script = data.decode("utf-8-sig")
                            path = self.path / (name + ".js")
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
                            return name
                        except Exception as exc:
                            LOG.warning(
                                "LX source %s update failed: %s",
                                name,
                                type(exc).__name__,
                            )
                            return (
                                name if (self.path / (name + ".js")).exists() else None
                            )

                updated = [
                    n for n in await asyncio.gather(*(update(n) for n in names)) if n
                ]
                if not updated:
                    raise ValueError("no valid sources; retained previous selection")
                updated.sort(key=lambda n: (n != "qingliang", n))
                temp = self.path / "active.tmp"
                temp.write_text(json.dumps(updated), encoding="utf-8")
                os.replace(temp, self.path / "active.json")
                LOG.info(
                    "LX source update: %d available; upstream report %s",
                    len(updated),
                    state.get("updated_at"),
                )

    async def run_daily(self):
        while True:
            try:
                await self.refresh()
            except Exception as exc:
                LOG.warning("LX source refresh failed: %s", type(exc).__name__)
            await asyncio.sleep(24 * 60 * 60)

    async def validate_audio(self, url):
        timeout = aiohttp.ClientTimeout(total=8)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, headers={"Range": "bytes=0-255"}) as response:
                if response.status not in (200, 206):
                    return False
                kind = response.headers.get("Content-Type", "").lower()
                if kind.startswith("audio/") or kind.startswith(
                    ("application/octet-stream", "application/ogg")
                ):
                    return True
                data = await response.content.read(16)
                return (
                    data.startswith((b"ID3", b"fLaC", b"OggS"))
                    or (len(data) >= 8 and data[4:8] == b"ftyp")
                    or (len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0)
                )

    async def resolve(self, provider, song):
        try:
            names = json.loads((self.path / "active.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(names, list):
            return None

        async def attempt(name):
            if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9_-]+", name):
                return None
            try:
                script = (self.path / (name + ".js")).read_text(encoding="utf-8")
                url = (
                    await self._worker(
                        {"script": script, "provider": provider, "song": song}
                    )
                ).get("url")
                if url and await self.validate_audio(url):
                    return url
                return None
            except Exception as exc:
                LOG.info("LX source %s failed: %s", name, type(exc).__name__)
                return None

        # Bounded parallelism and a finite overall deadline keep playback responsive.
        for pos in range(0, len(names), 3):
            tasks = [
                asyncio.create_task(attempt(name)) for name in names[pos : pos + 3]
            ]
            try:
                for future in asyncio.as_completed(tasks, timeout=20):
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
