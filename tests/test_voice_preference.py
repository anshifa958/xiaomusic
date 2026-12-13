import json
import tempfile
import unittest
from pathlib import Path

from xiaomusic.voice_preference import (
    get_search_provider,
    get_voice_provider,
    set_search_provider,
    set_voice_provider,
)


class VoicePreferenceTests(unittest.TestCase):
    def test_search_and_voice_preferences_persist_independently(self):
        with tempfile.TemporaryDirectory() as conf:
            set_voice_provider(conf, "netease")
            set_search_provider(conf, "qq")
            self.assertEqual(get_voice_provider(conf), "netease")
            self.assertEqual(get_search_provider(conf), "qq")
            set_search_provider(conf, "netease")
            set_voice_provider(conf, "qq")
            self.assertEqual(get_voice_provider(conf), "qq")
            self.assertEqual(get_search_provider(conf), "netease")

    def test_default_and_persisted_setting(self):
        with tempfile.TemporaryDirectory() as conf:
            self.assertEqual(get_voice_provider(conf), "qq")
            set_voice_provider(conf, "netease")
            self.assertEqual(get_voice_provider(conf), "netease")
            self.assertEqual(
                json.loads((Path(conf) / "voice-preference.json").read_text())[
                    "provider"
                ],
                "netease",
            )

    def test_invalid_setting_does_not_replace_previous_value(self):
        with tempfile.TemporaryDirectory() as conf:
            set_voice_provider(conf, "netease")
            with self.assertRaises(ValueError):
                set_voice_provider(conf, "other")
            self.assertEqual(get_voice_provider(conf), "netease")

    def test_invalid_file_falls_back_to_qq(self):
        with tempfile.TemporaryDirectory() as conf:
            (Path(conf) / "voice-preference.json").write_text("bad json")
            self.assertEqual(get_voice_provider(conf), "qq")
