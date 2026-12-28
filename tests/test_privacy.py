import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from desk import privacy, speech


class PrivacyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / 'privacy.json'

    def test_read_defaults_and_malformed_settings(self):
        defaults = dict(stats_enabled=False, cloud_asr=False)
        self.assertEqual(privacy.read(self.root), defaults)
        self.assertFalse(self.path.exists())
        for malformed in ('{', 'null', '[]', '{"stats_enabled":1,"private_reminders":"false"}'):
            self.path.write_text(malformed, 'utf8')
            self.assertEqual(privacy.read(self.root), defaults)

    def test_partial_updates_are_strict_and_private(self):
        directory = self.root / 'new'
        settings = privacy.update(directory, stats_enabled=True)
        self.assertEqual(settings, dict(stats_enabled=True, cloud_asr=False))
        if os.name == 'posix':
            self.assertEqual((directory / 'privacy.json').stat().st_mode & 0o777, 0o600)
        for args in ({}, {'stats_enabled': 0}, {'stats_enabled': 'true'},
                     {'private_reminders': None}, {'random': False}):
            with self.assertRaises(ValueError):
                privacy.update(directory, **args)
            self.assertEqual(privacy.read(directory), settings)

    def test_failed_update_preserves_old_value(self):
        settings = privacy.update(self.root, stats_enabled=True)
        with patch.object(privacy.os, 'replace', side_effect=OSError):
            with self.assertRaises(OSError):
                privacy.update(self.root, stats_enabled=False)
        self.assertEqual(privacy.read(self.root), settings)
        self.assertFalse(list(self.root.glob('.privacy-*')))

    def test_legacy_private_flag_is_ignored(self):
        self.path.write_text('{"private_reminders":true,"stats_enabled":true}', 'utf8')
        self.assertEqual(privacy.read(self.root), dict(stats_enabled=True, cloud_asr=False))
        with self.assertRaises(ValueError):
            privacy.update(self.root, private_reminders=True)

    def test_private_speech_never_reuses_or_stores_dynamic_cache(self):
        label = '客户合同 123'
        legacy = self.root / (speech.cache_key(label) + '.wav')
        legacy.write_bytes(b'legacy' * 20)
        played = []

        def generate(text, output, *args, **kwargs):
            Path(output).write_bytes(b'temporary' * 30)

        def play(path, volume):
            self.assertNotEqual(path.parent, self.root)
            self.assertTrue(path.is_file())
            played.append(path)
            return True

        with patch.object(speech, '_synthesize', side_effect=generate):
            self.assertIsNone(speech.synthesize(label, folder=self.root))
            self.assertTrue(speech.speak(label, folder=self.root, play=play))
            def fail_play(path, volume):
                played.append(path)
                raise OSError('audio unavailable')

            with self.assertRaises(OSError):
                speech.speak(label, folder=self.root, play=fail_play)
        self.assertEqual(len(played), 2)
        self.assertFalse(any(path.parent.exists() for path in played))
        self.assertEqual(list(self.root.iterdir()), [legacy])

    def test_failed_synthesis_cleans_partial_audio_and_does_not_log(self):
        paths = []

        def fail(text, output, *args, **kwargs):
            paths.append(output)
            output.write_bytes(b'partial')
            raise RuntimeError(text)

        logs = io.StringIO()
        with patch.object(speech, '_synthesize', side_effect=fail), \
                redirect_stdout(logs), redirect_stderr(logs):
            self.assertFalse(speech.speak('私人事项', folder=self.root))
        self.assertNotIn('私人事项', logs.getvalue())
        self.assertFalse(paths[0].parent.exists())

    def test_explicit_cleanup_only_removes_legacy_dynamic_files(self):
        fixed = self.root / (speech.cache_key(speech.WAKE_REPLY) + '.wav')
        speed = fixed.with_suffix('.1.25.wav')
        legacy = self.root / (speech.cache_key('私人事项') + '.wav')
        partial = legacy.with_suffix('.tmp.trim.wav')
        user = self.root / 'recording.wav'
        for item in (fixed, speed, legacy, partial, user):
            item.write_bytes(b'audio')
        self.assertEqual(speech.clear_dynamic_cache(self.root), 2)
        self.assertEqual(set(self.root.iterdir()), {fixed, speed, user})
        self.assertEqual(speech.clear_dynamic_cache(self.root), 0)
