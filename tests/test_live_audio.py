import asyncio
import base64
import json
import logging
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from desk.voice_runtime import control, realtime
from desk.voice_runtime.harness import DEFAULT_VOLUME, Harness, EmptyHandshakeFilter
from desk.voice_runtime.realtime import TextSession

ROOT = Path(__file__).resolve().parents[1]


class VoiceLoggingTest(unittest.TestCase):
    def test_only_empty_handshakes_are_coalesced(self):
        def record(n):
            error = ValueError('invalid handshake')
            error.__cause__ = EOFError(f'stream ends after {n} bytes, before end of line')
            return logging.LogRecord('voice', logging.ERROR, __file__, 1,
                                     'opening handshake failed', (), (ValueError, error, None))
        rule = EmptyHandshakeFilter()
        first = record(0)
        self.assertTrue(rule.filter(first))
        self.assertIsNone(first.exc_info)
        self.assertFalse(rule.filter(record(0)))
        partial = record(1)
        self.assertTrue(rule.filter(partial))
        self.assertIsNotNone(partial.exc_info)
TOOLS = {"desk_note": "测试工具"}
control.TOOLS = realtime.TOOLS = TOOLS


def init_event():
    return dict(type="session.init", payload=dict(
        protocol_version="5", fc_duplex=True, config={}, generate_audio=True,
        system=dict(segments=[dict(kind="text")],
                    tools=[dict(function=dict(name=name)) for name in TOOLS])))


def input_event(ident):
    silence = base64.b64encode(bytes(64000)).decode()
    return dict(type="input.append", input=dict(input_id=ident, sample_rate=16000,
                                                audio_base64=silence))


def playback_run(levels, fail_gain=None):
    def run(args, **kwargs):
        if args[:3] == ["amixer", "-q", "cset"]:
            gain = int(args[4])
            levels.append(gain)
            if gain == fail_gain:
                raise OSError("amixer unavailable")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    return run


def delta(audio, text):
    return dict(type="response.spoken.delta", audio=audio,
                steps=[dict(kind="text", text=text)])


async def wait_until(predicate, timeout=2):
    async def poll():
        while not predicate():
            await asyncio.sleep(.005)

    await asyncio.wait_for(poll(), timeout)


NATIVE_ASYNC_TIMEOUT = getattr(asyncio, "timeout", None)


def asyncio_timeout(seconds):
    if NATIVE_ASYNC_TIMEOUT is not None:
        return NATIVE_ASYNC_TIMEOUT(seconds)

    class Shim:
        async def __aenter__(self):
            self.task = asyncio.current_task()
            self.handle = asyncio.get_running_loop().call_later(seconds, self.task.cancel)
            return self

        async def __aexit__(self, kind, value, trace):
            self.handle.cancel()
            if isinstance(value, asyncio.CancelledError):
                raise TimeoutError()
            return False

    return Shim()


class LocalPipe:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.out = []
        self.changed = asyncio.Event()
        self.init_read = 0

    async def recv(self):
        self.init_read += 1
        if self.init_read != 1:
            raise AssertionError("同一会话不应重复握手")
        return json.dumps(init_event())

    async def send(self, raw):
        self.out.append(json.loads(raw))
        self.changed.set()

    def push(self, event):
        self.incoming.put_nowait(event)

    async def __aiter__(self):
        while True:
            event = await self.incoming.get()
            if event is None:
                return
            yield json.dumps(event)

    async def wait_for(self, predicate, timeout=2):
        async def poll():
            while not predicate():
                self.changed.clear()
                if predicate():
                    return
                await self.changed.wait()

        await asyncio.wait_for(poll(), timeout)


class ScriptedCloud:
    def __init__(self):
        self.queue = asyncio.Queue()
        self.sent = []
        self.inputs = []
        self.entered = 0
        self.closed = 0
        self.finished = False

    async def __aenter__(self):
        self.entered += 1
        return self

    async def __aexit__(self, kind, value, trace):
        return False

    async def recv(self):
        return json.dumps(dict(type="session.queue_done"))

    async def send(self, raw):
        event = json.loads(raw)
        self.sent.append(event)
        if event.get("type") == "input.append":
            self.inputs.append(event["input"]["input_id"])
        if event.get("type") == "session.close":
            self.closed += 1

    def put(self, event):
        self.queue.put_nowait(event)

    def finish(self):
        if not self.finished:
            self.finished = True
            self.queue.put_nowait(None)

    async def __aiter__(self):
        while True:
            event = await self.queue.get()
            if event is None:
                return
            yield json.dumps(event)


class LocalServiceHarness(Harness):
    def __init__(self, job, runtime, settings_path=None):
        super().__init__(job, runtime, settings_path=settings_path)
        self.runs = 0
        self.ready = threading.Event()

    def _run(self):
        self.runs += 1
        try:
            with self._mixer_lock:
                self._playback_ready = True
            self.apply_playback()
            self.ready.set()
            while not self.stop.wait(.01):
                pass
        finally:
            with self._mixer_lock:
                self._playback_ready = False
            self.status = "语音关闭"


class LocalSessionIntegration(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)

    async def test_wake_connects_while_playing_and_releases_connection(self):
        voice = Harness(None, ROOT)
        session = TextSession(voice, None)
        playback = asyncio.get_running_loop().create_future()
        entered = asyncio.Event()

        async def prepare():
            async with session.prepare(playback):
                entered.set()
                self.assertIs(await session.opening, cloud)

        with patch('desk.voice_runtime.realtime.connect') as connect:
            cloud = ScriptedCloud()
            connect.return_value.__aenter__.return_value = cloud
            task = asyncio.create_task(prepare())
            await wait_until(lambda: connect.return_value.__aenter__.await_count == 1)
            self.assertFalse(entered.is_set())
            playback.set_result(True)
            await asyncio.wait_for(task, 1)
            self.assertTrue(entered.is_set())
            connect.return_value.__aexit__.assert_awaited_once()
            self.assertIsNone(session.opening)

    async def test_stop_during_wake_cancels_pending_handshake(self):
        voice = Harness(None, ROOT)
        session = TextSession(voice, None)
        playback = asyncio.get_running_loop().create_future()
        handshake = asyncio.get_running_loop().create_future()

        async def open_connection(*args):
            return await handshake

        with patch('desk.voice_runtime.realtime.connect') as connect:
            connect.return_value.__aenter__.side_effect = open_connection
            asyncio.get_running_loop().call_soon(voice.stop.set)
            async with session.prepare(playback):
                self.assertTrue(voice.stop.is_set())
            self.assertTrue(handshake.cancelled())
            self.assertFalse(playback.done())

    async def test_one_live_session_applies_controls_and_filters_muted_audio(self):
        levels = []
        with patch("desk.voice_runtime.mixer.subprocess.run", side_effect=playback_run(levels)):
            voice = LocalServiceHarness(None, ROOT, settings_path=self.base / "settings.json")
            voice.set_speaker(True)
            voice.toggle()
            self.assertTrue(voice.ready.wait(1))
            self.assertEqual(levels, [429])
            session = TextSession(voice, SimpleNamespace(gate=threading.Lock(), active=True))
            session.live_output = True
            local = LocalPipe()
            local.request = SimpleNamespace(path=session.path)
            cloud = ScriptedCloud()
            connects = []

            def connect(runtime):
                connects.append(runtime)
                return cloud

            handler = None
            with patch.object(asyncio, "timeout", asyncio_timeout, create=True), \
                    patch("desk.voice_runtime.realtime.connect", side_effect=connect):
                handler = asyncio.create_task(session.handle(local))
                try:
                    await wait_until(lambda: any(e.get("type") == "session.init" for e in cloud.sent))
                    cloud.put(dict(type="session.created", session_id="offline-1"))

                    cloud.put(delta("a1", "第一段"))
                    await local.wait_for(lambda: self.audio_ids(local.out) == ["a1"])
                    voice.adjust_volume(10)
                    self.assertEqual(levels[-1], 476)

                    cloud.put(delta("a2", "第二段"))
                    await local.wait_for(lambda: self.audio_ids(local.out) == ["a1", "a2"])
                    voice.adjust_volume(-10)
                    self.assertEqual(levels[-1], 429)

                    cloud.put(delta("a3", "第三段"))
                    await local.wait_for(lambda: self.audio_ids(local.out) == ["a1", "a2", "a3"])
                    local.push(input_event("before-mute"))
                    await wait_until(lambda: cloud.inputs == ["before-mute"])

                    voice.set_speaker(False)
                    self.assertTrue(voice.silent)
                    self.assertEqual(levels[-1], 0)
                    cloud.put(delta("muted", "静音段"))
                    await wait_until(lambda: voice.reply.endswith("静音段"))
                    await asyncio.sleep(0)
                    self.assertEqual(self.audio_ids(local.out), ["a1", "a2", "a3"])

                    voice.set_speaker(True)
                    self.assertFalse(voice.silent)
                    self.assertEqual(levels[-1], 429)
                    cloud.put(delta("a5", "恢复段"))
                    await local.wait_for(lambda: self.audio_ids(local.out) == ["a1", "a2", "a3", "a5"])
                    local.push(input_event("after-controls"))
                    await wait_until(lambda: cloud.inputs == ["before-mute", "after-controls"])

                    final_text = "第一段第二段第三段静音段恢复段"
                    cloud.put(dict(type="response.spoken.end", reason="listen", full_text=final_text))
                    await local.wait_for(lambda: any(e.get("type") == "response.spoken.end" for e in local.out))

                    self.assertEqual(voice.reply, final_text)
                    self.assertEqual(levels, [429, 476, 429, 0, 429])
                    self.assertEqual(voice.runs, 1)
                    self.assertEqual(len(connects), 1)
                    self.assertEqual(cloud.entered, 1)
                    self.assertEqual(local.init_read, 1)
                    self.assertFalse(handler.done())
                    self.assertTrue(voice.active())
                    self.assertIsNone(voice.error)
                finally:
                    voice.close()
                    cloud.finish()
                    if handler is not None:
                        try:
                            await asyncio.wait_for(handler, 2)
                        except asyncio.CancelledError:
                            pass

    @staticmethod
    def audio_ids(events):
        return [event["audio"] for event in events
                if event.get("type") == "response.spoken.delta" and "audio" in event]


class VolumeIntegration(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)

    def test_disabled_speaker_restores_saved_volume_and_zero_resets_to_default(self):
        levels = []
        settings = self.base / "settings.json"
        with patch("desk.voice_runtime.mixer.subprocess.run", side_effect=playback_run(levels)):
            voice = LocalServiceHarness(None, ROOT, settings_path=settings)
            voice.adjust_volume(10)
            voice.toggle()
            self.assertTrue(voice.ready.wait(1))
            self.assertEqual(levels, [0])
            try:
                voice.set_speaker(True)
                self.assertFalse(voice.silent)
                self.assertEqual(voice.volume, 24)
                self.assertEqual(levels[-1], 476)

                for _ in range(9):
                    voice.adjust_volume(10)
                self.assertEqual(voice.volume, 100)
                self.assertEqual(levels[-1], 600)

                for _ in range(10):
                    voice.adjust_volume(-10)
                self.assertTrue(voice.silent)
                self.assertEqual(voice.volume, 0)
                self.assertEqual(levels[-1], 0)

                voice.set_speaker(True)
                self.assertFalse(voice.silent)
                self.assertEqual(voice.volume, DEFAULT_VOLUME)
                self.assertEqual(levels[-1], 429)
                self.assertEqual(json.loads(settings.read_text("utf8")), {"volume": DEFAULT_VOLUME})
                self.assertEqual(voice.runs, 1)
                self.assertFalse(voice.stop.is_set())
                self.assertIsNone(voice.error)
            finally:
                voice.close()

    def test_mixer_failure_stops_the_live_session_and_reports_the_error(self):
        levels = []
        with patch("desk.voice_runtime.mixer.subprocess.run", side_effect=playback_run(levels, 476)):
            voice = LocalServiceHarness(None, ROOT)
            voice.set_speaker(True)
            voice.toggle()
            self.assertTrue(voice.ready.wait(1))
            try:
                voice.adjust_volume(10)
                voice.thread.join(2)
                self.assertEqual(levels, [429, 476])
                self.assertTrue(voice.stop.is_set())
                self.assertFalse(voice.active())
                self.assertIn("外放调节失败", voice.error)
                self.assertEqual(voice.runs, 1)
            finally:
                voice.close()


if __name__ == "__main__":
    unittest.main()
