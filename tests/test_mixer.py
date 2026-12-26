import io
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from desk.voice_runtime import mixer
from desk.voice_runtime.harness import Harness


def completed(stdout="", returncode=0):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")


class MixerTest(unittest.TestCase):
    def test_snapshot_reads_channels_and_restore_replays_them(self):
        values = {"ADC MUTE": "[on]", "DAC MUTE": "[off]"}
        calls = []

        def run(args, **kwargs):
            calls.append(args)
            if args[:2] == ["amixer", "sget"]:
                return completed(values[args[2]])
            return completed()

        state = mixer.snapshot(run=run)
        self.assertEqual(state, {"ADC MUTE": True, "DAC MUTE": False})
        mixer.restore(state, run=run)
        self.assertEqual(calls[2:], [
            ["amixer", "sset", "ADC MUTE", "on"],
            ["amixer", "sset", "DAC MUTE", "off"],
        ])

    def test_broken_amixer_does_not_break_the_voice_session(self):
        def broken(*args, **kwargs):
            raise OSError("amixer missing")

        self.assertEqual(mixer.snapshot(run=broken), {})
        mixer.restore({"ADC MUTE": True}, run=broken)

    def test_partial_snapshot_still_restores_what_was_read(self):
        def run(args, **kwargs):
            if args[2] == "ADC MUTE":
                return completed(returncode=1)
            return completed("[off]")

        self.assertEqual(mixer.snapshot(run=run), {"DAC MUTE": False})

    def test_open_microphone_unmutes_only_the_capture_switch(self):
        calls = []
        mixer.open_microphone(run=lambda args, **kwargs: calls.append(args))
        self.assertEqual(calls, [["amixer", "sset", "ADC MUTE", "off"]])

    def test_broken_amixer_does_not_break_open_microphone(self):
        def broken(*args, **kwargs):
            raise OSError("amixer missing")

        mixer.open_microphone(run=broken)


class HarnessMixerTest(unittest.TestCase):
    def test_session_restores_mixer_after_vendor_exits(self):
        voice = Harness(None, "/apps/voice/runtime")
        server = Mock()
        server.gate = threading.Lock()
        proc = Mock(returncode=0, stdout=io.StringIO("state -> Ready\n"))
        proc.poll.return_value = None
        started = threading.Event()

        def spawn(*args, **kwargs):
            started.set()
            return proc

        saved = {"ADC MUTE": True, "DAC MUTE": True}
        with TemporaryDirectory() as tmp, \
                patch("desk.voice_runtime.harness.mixer.snapshot", return_value=saved) as snapshot, \
                patch("desk.voice_runtime.harness.mixer.restore") as restore, \
                patch("desk.voice_runtime.harness.subprocess.Popen", side_effect=spawn):
            worker = threading.Thread(target=voice._session, args=(server, Path(tmp), {}))
            worker.start()
            self.assertTrue(started.wait(1))
            voice.stop.set()
            worker.join(2)
            self.assertFalse(worker.is_alive())
            snapshot.assert_called_once_with()
            restore.assert_called_once_with(saved)
            self.assertIsNone(voice._mixer_state)

    def test_close_restores_even_when_the_session_thread_is_stuck(self):
        voice = Harness(None, ".")
        thread = Mock()
        thread.join.return_value = None
        voice.thread = thread
        voice._mixer_state = {"ADC MUTE": True, "DAC MUTE": True}
        with patch("desk.voice_runtime.harness.mixer.restore") as restore:
            voice.close()
            thread.join.assert_called_once_with(timeout=4)
            restore.assert_called_once_with({"ADC MUTE": True, "DAC MUTE": True})
            voice.close()
        restore.assert_called_once_with({"ADC MUTE": True, "DAC MUTE": True})

    def test_popen_failure_still_restores_and_keeps_the_error(self):
        voice = Harness(None, "/apps/voice/runtime")
        server = Mock()
        server.gate = threading.Lock()
        saved = {"ADC MUTE": True}
        with TemporaryDirectory() as tmp, \
                patch("desk.voice_runtime.harness.mixer.snapshot", return_value=saved), \
                patch("desk.voice_runtime.harness.mixer.restore") as restore, \
                patch("desk.voice_runtime.harness.subprocess.Popen", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                voice._session(server, Path(tmp), {})
        restore.assert_called_once_with(saved)
        self.assertIsNone(voice._mixer_state)


if __name__ == "__main__":
    unittest.main()
