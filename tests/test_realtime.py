import asyncio
import base64
import json
import math
import random
import threading
import unittest
import zlib
from array import array
from types import SimpleNamespace

from desk.voice_runtime import control, realtime
from desk.voice_runtime.harness import Harness
from desk.voice_runtime.realtime import MAX_LAG, Timing, TextSession, compact_audio, text_init

TOOLS = {"desk_note": "测试工具"}
control.TOOLS = realtime.TOOLS = TOOLS


class TransportTest(unittest.TestCase):
    def test_audio_rms_and_loud_gate(self):
        quiet = base64.b64encode(array("f", [0.02] * 16000).tobytes()).decode()
        loud = base64.b64encode(array("f", [0.2] * 16000).tobytes()).decode()
        self.assertAlmostEqual(realtime.audio_rms(quiet), 0.02, places=5)
        self.assertAlmostEqual(realtime.audio_rms(loud), 0.2, places=5)
        self.assertFalse(realtime.loud_audio(quiet))
        self.assertTrue(realtime.loud_audio(loud))
        self.assertFalse(realtime.loud_audio(quiet, 0.05))
        self.assertIsNone(realtime.audio_rms(base64.b64encode(b"").decode()))
        self.assertIsNone(realtime.audio_rms("AAAA"))

    def test_pcm(self):
        rng = random.Random(9)
        source = array("f", (.2*math.sin(n*.11)+rng.uniform(-.001,.001) for n in range(16000)))
        data = base64.b64encode(source.tobytes())
        encoded = compact_audio(data).encode()
        received = array("f",base64.b64decode(encoded))
        self.assertEqual(len(received),16000)
        self.assertLess(len(zlib.compress(encoded)),len(zlib.compress(data))*.25)
        self.assertLess(max(abs(a-b) for a,b in zip(source,received)),.05)
        silence = base64.b64encode(bytes(64000)).decode()
        self.assertEqual(compact_audio(silence),silence)
        with self.assertRaises(ValueError):
            compact_audio("AAAA")

    def test_late_audio_and_missing_ack(self):
        t = Timing()
        t.send("first",1)
        t.acknowledge("first",1.25)
        self.assertEqual(t.acks,[.25])
        t.send("second",2)
        t.acknowledge("wrong",3)
        with self.assertRaises(TimeoutError):
            t.check(2 + MAX_LAG + .01)
        t = Timing()
        t.expected = 1
        with self.assertRaises(TimeoutError):
            t.send("late",1 + MAX_LAG + .01)

    def test_backlog_diagnostic_distinguishes_local_send_and_cloud_ack(self):
        t = Timing()
        t.expected = 1
        t.send("normal", 1.25)
        self.assertEqual(t.diagnostic(), dict(
            likely="none", local_ms=250, ack_ms=0, pending=1, sent=1))
        t.acknowledge("normal", 2)
        self.assertEqual(t.diagnostic()["ack_ms"], 750)
        self.assertEqual(t.acks, [0.75])

        local = Timing()
        local.expected = 1
        with self.assertRaises(TimeoutError):
            local.send("late", 1 + MAX_LAG + .01)
        diagnostic = local.diagnostic()
        self.assertEqual(diagnostic["likely"], "local")
        self.assertGreaterEqual(diagnostic["local_ms"], round(MAX_LAG * 1000))

        cloud = Timing()
        cloud.send("waiting", 1)
        with self.assertRaises(TimeoutError):
            cloud.check(1 + MAX_LAG + .01)
        diagnostic = cloud.diagnostic()
        self.assertEqual(diagnostic["likely"], "cloud")
        self.assertGreaterEqual(diagnostic["ack_ms"], round(MAX_LAG * 1000))

    def test_silent_handshake(self):
        tools = [dict(function=dict(name=n)) for n in [*TOOLS,"web_search"]]
        event = dict(type="session.init",payload=dict(protocol_version="5",fc_duplex=True,
                     system=dict(tools=tools,segments=[dict(kind="audio"),dict(kind="text")]),
                     config={},generate_audio=True,tts_prompt_audio={"data":"audio"}))
        p = text_init(event)["payload"]
        self.assertNotIn("tts_prompt_audio",p)
        self.assertFalse(p["generate_audio"])
        self.assertEqual(p["system"]["segments"],[{"kind":"text"}])
        self.assertEqual(len(p["system"]["tools"]),len(TOOLS))
        self.assertEqual(p["config"]["non_spoken_scheduling"],"latency")


class Pipe:
    def __init__(self,*events):
        self.events=events
        self.out=[]

    async def __aiter__(self):
        for event in self.events:
            yield json.dumps(event)

    async def send(self,raw):
        self.out.append(json.loads(raw))


class SessionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.voice=Harness(None,".")
        self.server=SimpleNamespace(active=True,gate=threading.Lock())
        self.s=TextSession(self.voice,self.server)

    async def test_chat_keeps_reply_after_unknown_or_failed_tool(self):
        self.voice.chat_only=True
        local=Pipe()
        cloud=Pipe(dict(type="response.tool_call.begin",tool_call_id="t"),
                   dict(type="response.tool_call.done",tool_call_id="t",call=dict(name="unknown")),
                   dict(type="response.tool_call.done",error=True,tool_call_id="broken"),
                   dict(type="response.spoken.end",full_text="继续聊"))
        await self.s.downstream(local,cloud)
        self.assertEqual(self.voice.reply,"继续聊")
        self.assertEqual(len(local.out),1)
        self.assertEqual(cloud.out[0]["tool_call_id"],"t")
        self.assertFalse(self.s.tools)

    async def test_chat_valid_tool_then_unparseable_result(self):
        self.voice.chat_only=True
        local=Pipe()
        await self.s.downstream(local,Pipe(dict(type="response.tool_call.done",tool_call_id="t",
            call=dict(name=next(iter(TOOLS))))))
        self.assertEqual([p["type"] for p in local.out],["response.tool_call.begin","response.tool_call.done"])
        cloud=Pipe()
        await self.s.upstream(Pipe(dict(type="input.tool_result",tool_call_id="t",content="bad")),cloud)
        self.assertIn("error",json.loads(cloud.out[0]["content"]))
        self.assertFalse(self.s.tools)

    async def test_duplicate_pending_packet_not_forwarded(self):
        event=dict(type="input.append",input=dict(input_id="a",sample_rate=16000,
            audio_base64=base64.b64encode(bytes(64000)).decode()))
        cloud=Pipe()
        await self.s.upstream(Pipe(event,event),cloud)
        self.assertEqual(len(cloud.out),1)

    async def test_desk_echo_gate_expires(self):
        self.voice.chat_only=True
        self.s.live_output=True
        self.voice.set_speaker(True)
        await self.s.downstream(Pipe(),Pipe(dict(type="response.spoken.delta",audio="packet")))
        cloud=Pipe()
        original=base64.b64encode(array("f",[0.125]*16000).tobytes()).decode()
        def mic(key):
            return Pipe(dict(type="input.append",input=dict(input_id=key,sample_rate=16000,audio_base64=original)))
        await self.s.upstream(mic("playing"),cloud)
        self.s.quiet_until=0
        await self.s.upstream(mic("after"),cloud)
        self.assertEqual(base64.b64decode(cloud.out[0]["input"]["audio_base64"]),bytes(64000))
        self.assertEqual(cloud.out[1]["input"]["audio_base64"],compact_audio(original))

    async def test_weak_speech_after_echo_survives_in_same_packet(self):
        self.voice.set_speaker(True)
        self.s.quiet_until = 10.25
        samples = array('f', [0.2] * 4000 + [0.001] * 4000 + [0.009] * 8000)
        sound, captured, loud = self.s.microphone_packet(base64.b64encode(samples), 11)
        self.assertTrue(loud)
        self.assertEqual(base64.b64decode(captured)[:16000], bytes(16000))
        self.assertEqual(base64.b64decode(captured)[16000:], samples[4000:].tobytes())
        output = array('f', base64.b64decode(sound))
        self.assertEqual(len(output), 16000)
        self.assertEqual(max(output[:4000]), 0)
        self.assertGreater(output[-1], 0.02)

    async def test_low_steady_noise_does_not_start_turn(self):
        samples = array('f', [0.009] * 16000)
        original = base64.b64encode(samples).decode()
        sound, captured, loud = self.s.microphone_packet(original, 11)
        self.assertFalse(loud)
        self.assertEqual(sound, compact_audio(original))

    async def test_muted_microphone_sends_only_silence(self):
        self.voice.mic_muted = True
        samples = array('f', [0.2] * 16000)
        original = base64.b64encode(samples).decode()
        sound, captured, loud = self.s.microphone_packet(original, 11)
        self.assertFalse(loud)
        self.assertIsNone(captured)
        self.assertEqual(base64.b64decode(sound), bytes(64000))

    async def test_ready_status_waits_for_cloud(self):
        self.voice.chat_only = True
        self.voice.status = '连接中'
        self.voice._read(['state -> Ready'])
        self.assertEqual(self.voice.status, '连接中')
        await self.s.downstream(Pipe(), Pipe(dict(type='session.created')))
        self.assertEqual(self.voice.status, '请说话')
        self.assertTrue(self.voice.connected)
        self.assertGreater(self.voice.connected_at, 0)

    async def test_empty_yield_does_not_flush_chat_tail(self):
        self.voice.chat_only=True
        self.s.live_output=True
        self.voice.set_speaker(True)
        local=Pipe()
        await self.s.downstream(local,Pipe(
            dict(type="response.spoken.delta",steps=[dict(kind="text",text="再见")]),
            dict(type="response.spoken.end",reason="turn_eos"),
            dict(type="response.spoken.end",reason="yield")))
        self.assertEqual(len(local.out),2)
        self.assertEqual(local.out[-1]['reason'],'turn_eos')

    async def test_audio_stripped_and_partial_text_visible(self):
        self.assertTrue(self.voice.silent)
        local=Pipe()
        await self.s.downstream(local,Pipe(dict(type="response.spoken.delta",audio="never play",
                  steps=[dict(kind="text",text="收到")])))
        self.assertEqual(self.voice.reply,"收到")
        self.assertEqual(local.out,[])
        await self.s.downstream(local,Pipe(dict(type="response.spoken.end",reason="turn_eos",full_text="收到了")))
        self.assertEqual(self.voice.reply,"收到了")
        self.assertEqual(self.s.current,"")

    async def test_live_speaker_switch_keeps_transcript_and_connection(self):
        local = Pipe()
        self.s.live_output = True
        delta = dict(type="response.spoken.delta", audio="packet",
                     steps=[dict(kind="text", text="收到")])
        for enabled in (True, False, True):
            self.voice.set_speaker(enabled)
            await self.s.downstream(local, Pipe(delta))
            self.assertFalse(self.voice.stop.is_set())
        self.assertEqual(local.out, [delta, delta])
        self.assertTrue(self.voice.reply.endswith("收到"))

    async def test_reject_video(self):
        with self.assertRaises(ValueError):
            await self.s.upstream(Pipe(dict(type="input.append",input=dict(video_frames=["img"]))),Pipe())

    async def test_stale_call_never_reaches_harness(self):
        self.s.timing.send("old",0)
        local=Pipe()
        with self.assertRaises(TimeoutError):
            await self.s.downstream(local,Pipe(dict(type="response.tool_call.done",tool_call_id="1",
                                          call=dict(name="signal_start"))))
        self.assertEqual(local.out,[])

    async def test_close_tool_gate_on_disconnect(self):
        await asyncio.wait_for(self.s.exchange(Pipe(),Pipe()),timeout=1)
        self.assertFalse(self.server.active)

    async def test_desk_chat_hooks_capture_user_and_final_reply(self):
        events = []
        self.voice.on_user = lambda: events.append(('user', ''))
        self.voice.on_reply = lambda text: events.append(('reply', text))
        self.voice.collect_user_audio = lambda encoded, loud: events.append(('collect', loud))
        loud = base64.b64encode(array("f", [0.2] * 16000).tobytes()).decode()
        event = dict(type="input.append", input=dict(input_id="u1", sample_rate=16000, audio_base64=loud))
        await self.s.upstream(Pipe(event), Pipe())
        self.assertEqual(events, [('user', ''), ('collect', True)])
        local = Pipe()
        await self.s.downstream(local, Pipe(
            dict(type="response.spoken.delta", steps=[dict(kind="text", text="你好")]),
            dict(type="response.spoken.end", reason="turn_eos", full_text="你好，我是艾米")))
        self.assertEqual(events[-1], ('reply', '你好，我是艾米'))
        self.assertEqual(self.voice.reply, "你好，我是艾米")

    async def test_interrupted_and_unlabelled_replies_do_not_merge_turns(self):
        replies = []
        self.voice.on_reply = replies.append
        await self.s.downstream(Pipe(), Pipe(
            dict(type='response.spoken.delta', steps=[dict(kind='text', text='原话')]),
            dict(type='response.spoken.end', reason='interrupted'),
            dict(type='response.spoken.end', full_text='确认新会话'),
            dict(type='response.spoken.delta', steps=[dict(kind='text', text='本轮')]),
            dict(type='response.spoken.end', reason='yield'),
            dict(type='response.spoken.delta', steps=[dict(kind='text', text='结束')]),
            dict(type='response.spoken.end', reason='turn_eos')))
        self.assertEqual(replies, ['原话', '确认新会话', '本轮结束'])

    async def test_short_phrase_starts_turn_but_click_does_not(self):
        events = []
        self.voice.collect_user_audio = lambda encoded, loud: events.append(loud)
        for duration in (300, 3200):
            samples = array("f", [0.035] * duration + [0.0] * (16000 - duration))
            encoded = base64.b64encode(samples.tobytes()).decode()
            event = dict(type="input.append", input=dict(input_id=str(duration), sample_rate=16000,
                                                         audio_base64=encoded))
            await self.s.upstream(Pipe(event), Pipe())
        self.assertEqual(events, [False, True])

    async def test_background_noise_does_not_start_turn(self):
        events = []
        self.voice.on_user = lambda: events.append('user')
        self.voice.collect_user_audio = lambda encoded, loud: events.append(('collect', loud))
        noise = base64.b64encode(array("f", [0.02] * 16000).tobytes()).decode()
        loud = base64.b64encode(array("f", [0.2] * 16000).tobytes()).decode()
        for key, audio in (('n1', noise), ('n2', noise), ('n3', loud)):
            event = dict(type="input.append", input=dict(input_id=key, sample_rate=16000, audio_base64=audio))
            await self.s.upstream(Pipe(event), Pipe())
        self.assertEqual(events, [('collect', False), ('collect', False), 'user', ('collect', True)])
