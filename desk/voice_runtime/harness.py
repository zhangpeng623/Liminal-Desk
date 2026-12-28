"""One explicitly started, time-limited, audio-only official Harness session."""
import json
import logging
import asyncio
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import mixer
from .control import ToolServer
from .realtime import TextSession
from .audio_service import command

ENDPOINT = "wss://api.modelbest.cn/v1/realtime?model=minicpm-o5-realtime"
PROMPT = "你是松果 CAM 上的 Liminal 语音助手，用中文简短回答。"

DEFAULT_VOLUME = 14
VOLUME_STEP = 10


class EmptyHandshakeFilter(logging.Filter):
    """Coalesce only loopback connections closed before sending any bytes."""
    def __init__(self):
        super().__init__()
        self.count = 0

    def filter(self, record):
        if record.getMessage() != "opening handshake failed" or not record.exc_info:
            return True
        exc = record.exc_info[1]
        while exc is not None:
            if isinstance(exc, EOFError) and str(exc).startswith("stream ends after 0 bytes,"):
                self.count += 1
                if self.count > 1:
                    return False
                record.msg = "Desk voice: local connection closed without data; repeats omitted"
                record.args = ()
                record.levelno, record.levelname = logging.WARNING, "WARNING"
                record.exc_info = record.exc_text = None
                return True
            exc = exc.__cause__
        return True


voice_log = logging.getLogger("liminal.voice.loopback")
voice_log.addFilter(EmptyHandshakeFilter())


def config(runtime, server, output_volume=DEFAULT_VOLUME):
    data = json.loads((runtime / "config.example.json").read_text("utf8"))
    data["foreground"].update(endpoint=ENDPOINT, apiKey="", mode="audio",
                              protocolVersion="5", autoStartSession=True,
                              taskPrompt=PROMPT, tlsInsecureSkipVerify=False)
    for key in ("video", "foregroundMemory", "background", "asr"):
        data[key]["enabled"] = False
    data["audio"].update(micDebugDump=False, echoDebugDump=False, maxSessionMinutes=2,
                         micGateWhilePlaying=True, residualEchoGuard=True,
                         outputVolume=max(0, min(100, int(output_volume))))
    data["tools"]["custom"] = dict(http=list(server.definitions()), mcp=[])
    return data


class Harness:
    def __init__(self, job, runtime, settings_path=None):
        self.job, self.runtime = job, Path(runtime)
        self.thread = None
        self.stop = threading.Event()
        self.status = "语音关闭"
        self.error = None
        self.connected = False
        self.connected_at = 0.0
        self.backlog = None
        self.silent = True
        self.feedback = self.reply = ""
        self.settings_path = Path(settings_path) if settings_path else None
        self.volume = self._load_volume()
        self._playback_ready = False
        self._mixer_lock = threading.Lock()
        self._mixer_state = None

    def active(self):
        return self.thread is not None and self.thread.is_alive()

    def _load_volume(self):
        if self.settings_path is None:
            return DEFAULT_VOLUME
        try:
            value = json.loads(self.settings_path.read_text("utf8")).get("volume", DEFAULT_VOLUME)
            if isinstance(value, bool) or not isinstance(value, int):
                return DEFAULT_VOLUME
            return max(0, min(100, value))
        except (OSError, ValueError, TypeError, AttributeError):
            return DEFAULT_VOLUME

    def _save_volume(self):
        if self.settings_path is None:
            return
        temporary = None
        try:
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(prefix=".settings-", dir=self.settings_path.parent)
            temporary = Path(name)
            with os.fdopen(fd, "w", encoding="utf8") as handle:
                json.dump({"volume": self.volume}, handle)
            os.replace(temporary, self.settings_path)
            temporary = None
        except OSError:
            pass
        finally:
            if temporary is not None:
                try:
                    temporary.unlink()
                except OSError:
                    pass

    def set_speaker(self, enabled):
        """Switch replies between text and speaker, live when a session is running."""
        if enabled and not self.volume:
            self.adjust_volume(DEFAULT_VOLUME)
        self.silent = not enabled
        self.feedback = self.reply = ""
        self.error = None
        self.apply_playback()
        return True

    def adjust_volume(self, delta=VOLUME_STEP):
        """Change speaker-reply volume, live when a session is running."""
        self.volume = max(0, min(100, int(self.volume) + int(delta)))
        if not self.volume:
            self.silent = True
        self._save_volume()
        self.apply_playback()
        return self.volume

    def apply_playback(self):
        with self._mixer_lock:
            if self._playback_ready:
                try:
                    mixer.playback_level(0 if self.silent else self.volume)
                except (OSError, subprocess.SubprocessError):
                    self.error = "外放调节失败，请重新开麦"
                    self.stop.set()

    def toggle(self):
        if self.active():
            self.status = "关闭中"
            self.stop.set()
            return
        self.stop.clear()
        self.error = None
        self.connected = False
        self.connected_at = 0.0
        self.feedback = self.reply = ""
        self.status = "连接中"
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _read(self, pipe):
        for line in pipe:
            if "state -> Ready" in line and not self.stop.is_set() and not getattr(self, "chat_only", False):
                self.status = "请说话"
            elif "state -> Failed" in line and self.status != "关闭中":
                self.error = self.error or "语音连接失败，请检查网络或绑定"
            elif " 402 " in line:
                self.error = "请检查面壁账户额度"

    def _run(self):
        try:
            with tempfile.TemporaryDirectory(prefix="liminal-o5-", dir="/tmp") as folder:
                server = ToolServer(self.job)
                try:
                    data = config(self.runtime, server, self.volume)
                    asyncio.run(self._text(server, Path(folder), data))
                finally:
                    server.close()
        except Exception as exc:
            print("Voice session", type(exc).__name__, flush=True)
            self.error = "语音启动失败，请检查官方组件"
        finally:
            self.status = "语音关闭"
            self.connected = False

    async def _text(self, server, folder, data):
        import websockets
        session = TextSession(self, server)
        session.live_output = True
        playback = getattr(self, "wake_playback", None)
        async with session.prepare(playback), websockets.serve(
                session.handle, "127.0.0.1", 0, max_size=4000000,
                compression=None, close_timeout=1, logger=voice_log) as listener:
            if self.stop.is_set():
                return
            session.configure(data, listener.sockets[0].getsockname()[1])
            worker = asyncio.create_task(asyncio.to_thread(self._session, server, folder, data))
            try:
                while not worker.done() and not session.ended.is_set() and not self.stop.is_set():
                    await asyncio.sleep(.05)
            finally:
                self.stop.set()
                if getattr(session, "handler", None) and not session.ended.is_set():
                    session.handler.cancel()
                await worker

    def _session(self, server, folder, data):
        path = folder / "config.json"
        path.write_text(json.dumps(data, ensure_ascii=False), "utf8")
        if self.stop.is_set():
            return
        saved_mixer = mixer.snapshot()
        with self._mixer_lock:
            self._mixer_state = saved_mixer
        proc, reader = None, None
        try:
            if "audio" in data:
                mixer.prepare_playback(folder)
                with self._mixer_lock:
                    mixer.playback_level(0 if self.silent else self.volume)
                    self._playback_ready = True
            seconds = getattr(self, "session_seconds", 120)
            proc = subprocess.Popen(command(self.runtime, folder, seconds),
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, errors="replace")
            reader = threading.Thread(target=self._read, args=(proc.stdout,), daemon=True)
            reader.start()
            until = time.monotonic() + seconds - 4
            self.until = until
            while proc.poll() is None and not self.stop.wait(.1) and time.monotonic() < until:
                pass
        finally:
            self.until = 0
            with self._mixer_lock:
                self._playback_ready = False
            with server.gate:
                server.active = False
            if proc is not None:
                proc.stdin.close()
                try:
                    proc.wait(timeout=2.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                if reader is not None:
                    reader.join(timeout=1)
                proc.stdout.close()
            if saved_mixer:
                mixer.restore(saved_mixer)
            with self._mixer_lock:
                if self._mixer_state is saved_mixer:
                    self._mixer_state = None
        if proc is not None and proc.returncode and not self.error and self.status != "关闭中":
            self.error = "语音已断开，请检查网络后重开"

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=4)
        with self._mixer_lock:
            saved_mixer, self._mixer_state = self._mixer_state, None
        if saved_mixer:
            mixer.restore(saved_mixer)
