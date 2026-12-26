"""The vendor audio binary must never run in launcher.service."""
import io
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from desk.voice_runtime import audio_service
from desk.voice_runtime.harness import Harness


class ServiceTest(unittest.TestCase):
    def test_failed_state_during_explicit_stop(self):
        voice = Harness(None, "/apps/voice/runtime")
        voice.status = "关闭中"
        voice._read(["state -> Failed"])
        self.assertIsNone(voice.error)
        voice.status = "请说话"
        voice._read(["state -> Failed"])
        self.assertIsNotNone(voice.error)
        original = voice.error
        voice.status = "关闭中"
        voice._read(["state -> Failed"])
        self.assertEqual(voice.error, original)

    def test_separate_transient_service(self):
        cmd = audio_service.command(Path("/apps/voice/runtime"), Path("/tmp/config"))
        self.assertEqual(cmd[0], "/usr/bin/systemd-run")
        self.assertIn("--pipe", cmd)
        self.assertIn("--wait", cmd)
        self.assertIn("--collect", cmd)
        self.assertIn("--property=RuntimeMaxSec=120", cmd)
        self.assertIn("--property=KillMode=control-group", cmd)
        self.assertEqual(Path(cmd[-1]), Path("/tmp/config"))
        self.assertNotIn("launcher.service", " ".join(cmd))

    def test_no_launch_after_owner_exit(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "config.json").write_text("{}")
            with patch.object(audio_service.select, "select", return_value=([1],[],[])), \
                 patch.object(audio_service.subprocess, "Popen") as spawn:
                self.assertEqual(audio_service.serve(Path(tmp)), 0)
                spawn.assert_not_called()

    def test_eof_stops_child(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "config.json").write_text("{}")
            child = Mock()
            child.poll.return_value = None
            saved = {"ADC MUTE": True, "DAC MUTE": True}
            with patch.object(audio_service.select,"select",side_effect=[([],[],[]),([1],[],[])]), \
                 patch.object(audio_service.subprocess,"Popen",return_value=child), \
                 patch.object(audio_service.mixer,"snapshot",return_value=saved), \
                 patch.object(audio_service.mixer,"open_microphone") as open_microphone, \
                 patch.object(audio_service.mixer,"restore") as restore:
                self.assertEqual(audio_service.serve(Path(tmp)),0)
                child.terminate.assert_called_once()
                child.wait.assert_called_once()
                open_microphone.assert_called_once_with()
                restore.assert_called_once_with(saved)

    def test_mixer_is_restored_when_the_vendor_exits(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "config.json").write_text("{}")
            child = Mock()
            child.poll.return_value = 0
            child.returncode = 0
            saved = {"ADC MUTE": True, "DAC MUTE": True}
            with patch.object(audio_service.select,"select",return_value=([],[],[])), \
                 patch.object(audio_service.subprocess,"Popen",return_value=child), \
                 patch.object(audio_service.mixer,"snapshot",return_value=saved), \
                 patch.object(audio_service.mixer,"open_microphone"), \
                 patch.object(audio_service.mixer,"restore") as restore:
                self.assertEqual(audio_service.serve(Path(tmp)),0)
            restore.assert_called_once_with(saved)

    def test_microphone_opens_before_the_vendor_starts(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "config.json").write_text("{}")
            calls = []
            child = Mock()
            child.poll.return_value = 0
            child.returncode = 0
            saved = {"ADC MUTE": True, "DAC MUTE": True}

            def opened():
                calls.append("open")

            def spawned(*args, **kwargs):
                calls.append("spawn")
                return child

            with patch.object(audio_service.select, "select", return_value=([], [], [])), \
                 patch.object(audio_service.subprocess, "Popen", side_effect=spawned), \
                 patch.object(audio_service.mixer, "snapshot", return_value=saved), \
                 patch.object(audio_service.mixer, "open_microphone", side_effect=opened), \
                 patch.object(audio_service.mixer, "restore"):
                self.assertEqual(audio_service.serve(Path(tmp)), 0)
            self.assertEqual(calls, ["open", "spawn"])

    def test_microphone_is_restored_when_the_vendor_cannot_start(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "config.json").write_text("{}")
            saved = {"ADC MUTE": True, "DAC MUTE": True}
            with patch.object(audio_service.select, "select", return_value=([], [], [])), \
                 patch.object(audio_service.subprocess, "Popen", side_effect=OSError("boom")), \
                 patch.object(audio_service.mixer, "snapshot", return_value=saved), \
                 patch.object(audio_service.mixer, "open_microphone") as open_microphone, \
                 patch.object(audio_service.mixer, "restore") as restore:
                with self.assertRaises(OSError):
                    audio_service.serve(Path(tmp))
            open_microphone.assert_called_once_with()
            restore.assert_called_once_with(saved)

    def test_mixer_is_not_touched_without_a_launch(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "config.json").write_text("{}")
            with patch.object(audio_service.select,"select",return_value=([1],[],[])), \
                 patch.object(audio_service.mixer,"snapshot") as snapshot, \
                 patch.object(audio_service.mixer,"restore") as restore:
                self.assertEqual(audio_service.serve(Path(tmp)),0)
            snapshot.assert_not_called()
            restore.assert_not_called()

    def test_no_direct_launch_on_service_failure(self):
        voice = Harness(None, "/apps/voice/runtime")
        server = Mock()
        server.gate = threading.Lock()
        proc = Mock(returncode=1,stdout=io.StringIO("service unavailable"))
        proc.poll.return_value = 1
        with TemporaryDirectory() as tmp, \
             patch.object(audio_service.mixer, "snapshot", return_value={"ADC MUTE": True}), \
             patch.object(audio_service.mixer, "restore"), \
             patch("desk.voice_runtime.harness.subprocess.Popen",return_value=proc) as spawn:
            voice._session(server,Path(tmp),{})
            self.assertEqual(spawn.call_count,1)
            self.assertEqual(spawn.call_args.args[0][0],"/usr/bin/systemd-run")
            self.assertFalse(server.active)
            self.assertIsNotNone(voice.error)
            proc.stdin.close.assert_called_once()
