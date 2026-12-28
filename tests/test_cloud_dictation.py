import asyncio
import base64
import json
import queue
import unittest
from array import array
from unittest.mock import patch, AsyncMock
from desk.voice_runtime import transcribe as module


class DictationTests(unittest.TestCase):
    def setUp(self):
        self.events = queue.Queue()
        self.service = module.Dictation('runtime', self.events)
        self.chunk = base64.b64encode(array('f', [.03]*16000)).decode()

    def test_off_and_busy_use_local_only(self):
        with patch.object(module, 'transcribe') as api:
            self.service.start(1, [])('本地')
            self.service.enabled = True
            self.service.busy.acquire()
            self.service.start(2, [])('第二条')
            api.assert_not_called()
        self.assertEqual(self.events.get_nowait(), ('user_text','本地',1))
        self.assertEqual(self.events.get_nowait(), ('user_text','第二条',2))

    def test_one_result_per_turn(self):
        for cloud, expected in [('明早八点', '明早八点'), ('', '本地'), (TimeoutError(), '本地')]:
            self.service.enabled = True
            with patch.object(module, 'transcribe', side_effect=[cloud]):
                done = self.service.start(3, [self.chunk])
                done('本地')
                self.assertEqual(self.events.get(timeout=2), ('user_text', expected, 3))
                done('重复')
                self.assertTrue(self.service.busy.acquire(timeout=2))
                self.service.busy.release()
                self.assertTrue(self.events.empty())

    def test_no_silence_upload(self):
        with patch.object(module.realtime, 'connect') as connect:
            result = asyncio.run(module.transcribe('runtime', [module.SILENCE], lambda: True))
            self.assertFalse(result)
            connect.assert_not_called()

    def test_tool_free_audio_session(self):
        ws = AsyncMock()
        ws.__aenter__.return_value = ws
        events = [dict(type='session.queue_done'), dict(type='session.created'),
                  dict(type='response.unit.committed'),
                  dict(type='response.spoken.end',reason='turn_eos',full_text='明早八点')]
        ws.recv.side_effect = [json.dumps(e) for e in events]
        with patch.object(module.realtime, 'connect', return_value=ws):
            result = asyncio.run(module.transcribe('runtime',[self.chunk],lambda: True))
        self.assertEqual(result, '明早八点')
        init = json.loads(ws.send.await_args_list[0].args[0])['payload']
        self.assertEqual(init['system']['tools'], [])
        self.assertFalse(init['generate_audio'])
