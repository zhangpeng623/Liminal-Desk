"""Relay the CAM voice session and collect final replies for desktop sync."""
import asyncio
import base64
import json
import math
import secrets
import ssl
import sys
import time
from array import array
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from urllib.parse import urlsplit

from .control import TOOLS


def audio_levels(encoded):
    """Measure RMS, sustained peaks and background from 50 ms frames."""
    try:
        samples = array("f")
        samples.frombytes(base64.b64decode(encoded, validate=True))
    except (ValueError, TypeError):
        return None, 0.0, 0.0
    if not samples:
        return None, 0.0, 0.0
    total = 0.0
    count = 0
    frame_energy = 0.0
    levels = []
    for value in samples[::4]:
        if not math.isfinite(value):
            return None, 0.0, 0.0
        energy = value * value
        total += energy
        frame_energy += energy
        count += 1
        if count % 200 == 0:
            levels.append(math.sqrt(frame_energy / 200))
            frame_energy = 0.0
    levels.sort()
    burst = levels[-3] if len(levels) >= 3 else 0.0
    background = levels[len(levels) // 5] if levels else 0.0
    return math.sqrt(total / count), burst, background


def audio_rms(encoded):
    return audio_levels(encoded)[0]


def loud_audio(encoded, threshold=0.03):
    rms = audio_rms(encoded)
    return rms is not None and rms > threshold

URL = "https://api.modelbest.cn/v1/realtime?model=minicpm-o5-realtime&mode=audio"
MAX_LAG = 5.0
LAG_ERROR = "语音积压，已断开。请检查网络后重开"
RECONNECT = "连接已断开，点“开麦文字”重连"


def compact_audio(encoded, gain=1.0):
    """Quantize each 16 kHz sample with finer resolution near silence."""
    samples = array("f")
    samples.frombytes(base64.b64decode(encoded, validate=True))
    if len(samples) != 16000:
        raise ValueError("Expected one second of audio")
    if sys.byteorder != "little":
        samples.byteswap()
    if gain > 1:
        peak = max(map(abs, samples))
        gain = min(gain, 1 / peak) if peak else 1.0
    for index, sample in enumerate(samples):
        if not math.isfinite(sample):
            raise ValueError("Invalid PCM")
        level = round(math.sqrt(min(1, abs(sample) * gain)) * 128)
        samples[index] = math.copysign(level * level / 16384, sample) if level else 0.0
    if sys.byteorder != "little":
        samples.byteswap()
    return base64.b64encode(samples).decode("ascii")


def text_init(event, live_output=False):
    payload = event["payload"]
    if event["type"] != "session.init" or not payload["fc_duplex"] or payload["protocol_version"] != "5":
        raise ValueError("Expected O5 v5")
    system = payload["system"]
    system["segments"] = [s for s in system["segments"] if s["kind"] == "text"]
    system["tools"] = [t for t in system["tools"] if t["function"]["name"] in TOOLS]
    if {t["function"]["name"] for t in system["tools"]} != set(TOOLS):
        raise ValueError("Missing tools")
    if live_output:
        payload["generate_audio"] = True
        return event
    payload.pop("tts_prompt_audio", None)
    payload["generate_audio"] = False
    payload["config"]["non_spoken_scheduling"] = "latency"
    return event


class Timing:
    def __init__(self):
        self.expected = None
        self.pending = {}
        self.sent = 0
        self.acks = []
        self.lag = 0.0
        self.local_lag = 0.0
        self.ack_lag = 0.0

    def _sample_lag(self, now):
        local = max(0.0, now - self.expected) if self.expected is not None else 0.0
        ack = max((max(0.0, now - sent_at) for _, sent_at in self.pending.values()), default=0.0)
        self.local_lag = max(self.local_lag, local)
        self.ack_lag = max(self.ack_lag, ack)
        return local, ack

    def send(self, key, now):
        if self.expected is None:
            self.expected = now
        if key in self.pending:
            raise ValueError("Duplicate input")
        self.lag = max(0.0, now - self.expected)
        self.local_lag = max(self.local_lag, self.lag)
        self.pending[key] = self.expected, now
        self.sent += 1
        self.expected += 1
        self.check(now)

    def check(self, now):
        self._sample_lag(now)
        if self.local_lag > MAX_LAG or self.ack_lag > MAX_LAG:
            raise TimeoutError(LAG_ERROR)

    def acknowledge(self, key, now):
        self.check(now)
        if key in self.pending:
            _, sent_at = self.pending.pop(key)
            delay = max(0.0, now - sent_at)
            self.acks.append(delay)
            self.ack_lag = max(self.ack_lag, delay)

    def diagnostic(self):
        local_ms = round(self.local_lag * 1000)
        ack_ms = round(self.ack_lag * 1000)
        limit = round(MAX_LAG * 1000)
        if local_ms >= limit and ack_ms >= limit:
            likely = "both"
        elif local_ms >= limit:
            likely = "local"
        elif ack_ms >= limit:
            likely = "cloud"
        else:
            likely = "none"
        return dict(likely=likely, local_ms=local_ms, ack_ms=ack_ms,
                    pending=len(self.pending), sent=self.sent)


def connect(runtime):
    import websockets
    if str(runtime) not in sys.path:
        sys.path.append(str(runtime))
    from map_demos import config, devsig
    if config.transport_mode() != "direct":
        raise RuntimeError("需要官方直连")
    auth = config.credentials()
    if not auth.signer:
        raise RuntimeError("请先绑定 CAM")
    signed = devsig.build(auth.signer, "GET", URL, api_key=auth.api_key,
                          sign_query="?" + urlsplit(URL).query)
    return websockets.connect(URL.replace("https:", "wss:"), additional_headers=dict(signed.headers),
                              ssl=ssl.create_default_context(cafile="/etc/ssl/certs/ca-certificates.crt"),
                              proxy=None, compression="deflate", open_timeout=9, close_timeout=1,
                              max_size=4 << 20)


class TextSession:
    """Only local Harness audio and matching tool results can reach MAP."""
    def __init__(self, voice, server):
        self.voice = voice
        self.server = server
        self.path = "/" + secrets.token_hex(16)
        self.timing = Timing()
        self.live_output = False
        self.used = False
        self.established = False
        self.current = ""
        self.quiet_until = 0.0
        self.drain_until = 0.0
        self.tools = {}
        self.ended = asyncio.Event()
        self.noise_floor = 0.0
        self.opening = None

    @asynccontextmanager
    async def prepare(self, playback):
        """Overlap the network handshake with the wake reply, keeping ALSA exclusive."""
        if playback is None or playback.done():
            yield
            return
        async with AsyncExitStack() as stack:
            self.opening = asyncio.create_task(stack.enter_async_context(connect(self.voice.runtime)))
            try:
                while not playback.done() and not self.voice.stop.is_set():
                    await asyncio.sleep(.02)
                yield
            finally:
                self.opening.cancel()
                await asyncio.gather(self.opening, return_exceptions=True)
                self.opening = None

    def configure(self, data, port):
        data["foreground"].update(endpoint=f"ws://127.0.0.1:{port}{self.path}?model=minicpm-o5-realtime",
                                  apiKey="local", refAudioSegment=False)
        data["audio"]["outputVolume"] = 100 if self.live_output else 0

    def microphone_packet(self, encoded, now):
        if getattr(self.voice, "mic_muted", False):
            return base64.b64encode(bytes(64000)).decode("ascii"), None, False
        blocked = 0
        if self.quiet_until and not self.voice.silent:
            blocked = min(16000, max(0, round((self.quiet_until - now + 1) * 16000)))
        if blocked == 16000:
            return base64.b64encode(bytes(64000)).decode("ascii"), None, False
        if blocked:
            raw = base64.b64decode(encoded, validate=True)
            if len(raw) != 64000:
                raise ValueError("Expected one second of audio")
            encoded = base64.b64encode(bytes(blocked * 4) + raw[blocked * 4:]).decode("ascii")
        rms, burst, background = audio_levels(encoded)
        if rms is None:
            raise ValueError("Invalid PCM")
        threshold = max(0.004, self.noise_floor * 1.8)
        loud = rms > max(0.02, threshold) or burst > max(threshold, background * 2)
        gain = 1.0
        if loud:
            gain = min(3.0, max(1.0, 0.045 / max(rms, burst)))
        elif not blocked:
            self.noise_floor = (min(0.03, self.noise_floor * 0.98 + background * 0.02)
                                if self.noise_floor else min(background, 0.02))
        return compact_audio(encoded, gain), encoded, loud

    async def upstream(self, local, cloud):
        async for raw in local:
            if self.voice.stop.is_set():
                return
            event = json.loads(raw)
            kind = event["type"]
            if kind == "input.append":
                inp = event["input"]
                if inp.get("video_frames") or inp["sample_rate"] != 16000:
                    raise ValueError("Audio only")
                key = inp["input_id"]
                if key in self.timing.pending:
                    print("Voice skipped duplicate input", flush=True)
                    continue
                now = time.monotonic()
                self.timing.send(key, now)
                sound, captured, loud = self.microphone_packet(inp["audio_base64"], now)
                if loud and getattr(self.voice, "on_user", None) is not None:
                    try:
                        self.voice.on_user()
                    except Exception:
                        pass
                collect = getattr(self.voice, "collect_user_audio", None)
                if collect is not None and captured is not None:
                    try:
                        collect(captured, loud)
                    except Exception:
                        pass
                packet = dict(input_id=key, sample_rate=16000, audio_base64=sound)
                await cloud.send(json.dumps(dict(type=kind, input=packet)))
            elif kind == "input.tool_result" and event["tool_call_id"] in self.tools:
                key = event["tool_call_id"]
                self.tools.pop(key)
                try:
                    result = json.loads(event["content"])
                    if not isinstance(result, dict):
                        raise ValueError()
                except (TypeError, ValueError):
                    result = {"error": "工具结果不可读，请核对执行状态"}
                    event["content"] = json.dumps(result)
                self.voice.feedback = result.get("error") or result.get("message", "")
                await cloud.send(json.dumps(dict(type=kind, tool_call_id=key, content=event["content"])))
            elif kind == "session.close":
                return

    async def downstream(self, local, cloud):
        async for raw in cloud:
            if self.voice.stop.is_set():
                return
            event = json.loads(raw)
            kind = event["type"]
            now = time.monotonic()
            if kind == "session.created":
                self.established = True
                self.voice.connected = True
                self.voice.connected_at = now
                if getattr(self.voice, "chat_only", False):
                    self.voice.status = "请说话"
                self.timing.expected = now + 1
            elif kind == "response.unit.started":
                self.timing.acknowledge(event.get("input_id"), now)
            elif kind == "response.tool_call.begin" and getattr(self.voice, "chat_only", False):
                # Wait for the name before forwarding any tool event to the device.
                continue
            elif kind == "response.tool_call.done":
                self.timing.check(now)
                call = event.get("call")
                key = event.get("tool_call_id")
                if (event.get("error") or not isinstance(call, dict) or
                        not isinstance(call.get("name"), str) or call["name"] not in TOOLS or
                        not isinstance(key, str) or not key):
                    if getattr(self.voice, "chat_only", False):
                        print("Desk rejected tool", "error" if event.get("error") else "invalid", flush=True)
                        self.voice.feedback = "这次操作没有执行，可以继续聊天"
                        if isinstance(key, str) and key and not event.get("error"):
                            await cloud.send(json.dumps(dict(type="input.tool_result",
                                tool_call_id=key, content=json.dumps(dict(error="Unsupported tool")))))
                        continue
                    raise ValueError("Unexpected tool")
                if getattr(self.voice, "chat_only", False):
                    begin = {k: event[k] for k in ("input_id","unit_index","tool_call_id") if k in event}
                    await local.send(json.dumps(dict(type="response.tool_call.begin", **begin)))
                self.tools[key] = now
            elif kind == "response.spoken.delta":
                if (getattr(self.voice, "chat_only", False) and self.live_output
                        and not self.voice.silent and (event.get("audio") or event.get("steps"))):
                    self.quiet_until = now + 0.25
                    self.voice.status = "回答中"
                for step in event.get("steps", []):
                    if step.get("kind") == "text":
                        self.current += step.get("text", "")
                if self.current:
                    self.voice.reply = self.current[-96:]
                if not self.live_output or self.voice.silent:
                    continue
            elif kind == "response.spoken.end":
                if (now < self.drain_until and not self.current and not event.get("full_text")
                        and not event.get("audio") and event.get("reason") != "turn_eos"):
                    # Empty follow-up turns can flush the device's still-playing tail.
                    print("Desk protected playback tail", flush=True)
                    continue
                if getattr(self.voice, "chat_only", False) and self.current:
                    reason = event.get("reason")
                    if reason == "turn_eos" and self.live_output and not self.voice.silent:
                        self.drain_until = now + 4
                    print("Desk speech end", reason if reason in ("turn_eos","yield","listen","interrupt","interrupted","stop","max_tokens") else "other", flush=True)
                if event.get("full_text"):
                    self.voice.reply = event["full_text"][-96:]
                # A yield can split a single utterance into several units. Other
                # terminal events, including an interrupted reply, close the
                # turn so its text and captured audio cannot leak into the next.
                if event.get("reason") != "yield":
                    text = (event.get("full_text") or self.current or "").strip()
                    if text and getattr(self.voice, "on_reply", None) is not None:
                        try:
                            self.voice.on_reply(text)
                        except Exception:
                            pass
                    self.current = ""
            elif kind in ("session.closed", "error"):
                print("Voice remote", kind, "units", self.timing.sent, flush=True)
                self.voice.error = RECONNECT if self.established else "面壁会话已结束，请重新连接"
                return
            if "audio" not in event or (self.live_output and not self.voice.silent):
                await local.send(json.dumps(event))

    async def monitor(self):
        while not self.voice.stop.is_set():
            now = time.monotonic()
            if getattr(self.voice, "status", "") == "回答中" and now >= self.quiet_until:
                self.voice.status = "请说话"
            self.timing.check(now)
            if self.timing.expected is not None and now - self.timing.expected > MAX_LAG:
                raise TimeoutError(LAG_ERROR)
            await asyncio.sleep(.1)

    async def exchange(self, local, cloud):
        tasks = [asyncio.create_task(coro) for coro in
                 (self.upstream(local, cloud), self.downstream(local, cloud), self.monitor())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            with self.server.gate:
                self.server.active = False
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def handle(self, local):
        if self.used or urlsplit(local.request.path).path != self.path:
            return
        self.used = True
        self.handler = asyncio.current_task()
        try:
            await local.send('{"type":"session.queue_done"}')
            init = text_init(json.loads(await asyncio.wait_for(local.recv(), 4)), self.live_output)
            connection = nullcontext(await self.opening) if self.opening else connect(self.voice.runtime)
            async with connection as cloud:
                async with asyncio.timeout(12):
                    while True:
                        gate = json.loads(await cloud.recv())
                        if gate["type"] == "session.queue_done":
                            break
                        if gate["type"] == "error":
                            raise RuntimeError("Queue failed")
                await cloud.send(json.dumps(init, ensure_ascii=False))
                await self.exchange(local, cloud)
                if self.established and not self.voice.stop.is_set() and not self.voice.error:
                    self.voice.error = RECONNECT
                await cloud.send('{"type":"session.close"}')
        except TimeoutError as exc:
            if str(exc) == LAG_ERROR:
                diagnostic = self.timing.diagnostic()
                self.voice.backlog = diagnostic
                print("Voice backlog likely=%s local_ms=%d ack_ms=%d pending=%d sent=%d" % (
                    diagnostic["likely"], diagnostic["local_ms"], diagnostic["ack_ms"],
                    diagnostic["pending"], diagnostic["sent"]), flush=True)
                self.voice.error = LAG_ERROR
            else:
                self.voice.error = "语音连接超时"
        except ValueError as exc:
            if not self.voice.stop.is_set():
                reasons = {"Audio only":"输入不是纯语音", "Expected one second of audio":"音频帧长度异常",
                           "Invalid PCM":"麦克风数据异常", "Expected O5 v5":"语音协议不匹配",
                           "Missing tools":"语音工具未注册", "Unexpected tool":"工具调用异常"}
                reason = reasons.get(str(exc), "语音数据解析异常")
                print("Voice protocol", reason, "units", self.timing.sent, flush=True)
                self.voice.error = reason + "，请重新开麦"
        except Exception as exc:
            if not self.voice.stop.is_set():
                print("Voice link", type(exc).__name__, flush=True)
                self.voice.error = RECONNECT if self.established else "语音连接失败，请检查网络或绑定"
        finally:
            self.voice.connected = False
            self.ended.set()
