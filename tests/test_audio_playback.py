import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from xiaomusic.audio_playback import requires_transcode


class AudioPlaybackTests(unittest.IsolatedAsyncioTestCase):
    async def probe(self, codec, container):
        payload = json.dumps(
            {"streams": [{"codec_name": codec}], "format": {"format_name": container}}
        ).encode()
        process = SimpleNamespace(
            returncode=0, communicate=AsyncMock(return_value=(payload, b""))
        )
        with (
            patch("xiaomusic.audio_playback.shutil.which", return_value="ffprobe"),
            patch(
                "xiaomusic.audio_playback.asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=process),
            ),
        ):
            return await requires_transcode("https://example.org/audio")

    async def test_compatible_audio_keeps_original_quality(self):
        for codec, container in [("flac", "flac"), ("mp3", "mp3"), ("aac", "mov,mp4")]:
            self.assertFalse(await self.probe(codec, container))

    async def test_alac_and_unverified_containers_are_transcoded(self):
        for codec, container in [("alac", "mov,mp4"), ("flac", "ogg"), ("opus", "ogg")]:
            self.assertTrue(await self.probe(codec, container))

    async def test_failed_inspection_uses_transcoding(self):
        with patch("xiaomusic.audio_playback.shutil.which", return_value=None):
            self.assertTrue(await requires_transcode("https://example.org/audio"))
