"""Select a speaker-compatible stream without writing audio to disk."""

import asyncio
import json
import logging
import math
import shutil

LOG = logging.getLogger(__name__)


async def inspect_audio(url):
    """Return whether to transcode and the source duration in seconds."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return True, None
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
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=codec_name:format=format_name,duration",
            "-of",
            "json",
            url,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(process.communicate(), timeout=10)
        if process.returncode:
            return True, None
        data = json.loads(out)
        codec = data["streams"][0]["codec_name"]
        formats = set(data["format"]["format_name"].split(","))
        supported = (
            (codec == "flac" and "flac" in formats)
            or (codec == "mp3" and "mp3" in formats)
            or (codec == "aac" and bool(formats & {"aac", "mov", "mp4"}))
        )
        LOG.info(
            "Audio codec=%s container=%s transcode=%s",
            codec,
            ",".join(sorted(formats)),
            not supported,
        )
        try:
            duration = float(data["format"].get("duration", 0))
            if not math.isfinite(duration) or duration <= 0:
                duration = None
        except (TypeError, ValueError):
            duration = None
        return not supported, duration
    except (OSError, ValueError, KeyError, IndexError, TypeError, asyncio.TimeoutError):
        return True, None
    finally:
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()


async def requires_transcode(url):
    """Pass through only combinations verified on the speaker; fail safe."""
    return (await inspect_audio(url))[0]


def fill_missing_duration(song, provider, duration):
    """Keep platform metadata; use the probed duration when it is missing."""
    if duration and not song.get("duration"):
        song["duration"] = round(duration * 1000) if provider == "netease" else duration
