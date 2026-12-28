import io
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

if __package__:
    from .server import Service, serve
else:
    from server import Service, serve

from desk import desktop_api, voice_archive


START = dict(id='start', thread='voice', kind='start', time=11)
USER = dict(id='q', thread='voice', kind='user', message='m', time=12, text='（语音未识别）')
ANSWER = dict(id='a', thread='voice', kind='assistant', message='m2', time=13, text='可以。')
ASR = dict(id='asr', thread='voice', kind='user', message='m', time=14, text='听得见吗？')


class FakeSession:
    def __init__(self, directory):
        self.directory = directory
        self.events = []
        self.requests = []
        self.connected = True

    def request(self, action, **args):
        self.requests.append(dict(action=action, **args))
        if not self.connected:
            raise OSError('offline')
        if action == 'sync':
            return dict(desktop_api.handle(self.directory, dict(action='snapshot')),
                        events=self.events)
        return desktop_api.handle(self.directory, dict(action=action, **args))

    def close(self):
        pass


class ServiceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name) / 'pc'
        self.board = Path(temp.name) / 'cam'
        self.cam = FakeSession(self.board)
        self.server = Service(self.data, self.cam)
        self.addCleanup(lambda: self.server.close())

    def reopen(self):
        self.server.close()
        self.server = Service(self.data, self.cam)

    def ask(self, text):
        name = ('set_alarm' if '闹钟' in text else 'list_memos' if '查看' in text else
                'complete_memo' if '完成' in text else 'add_memo')
        message = dict(content='你好') if text=='你好' else dict(
            tool_calls=[dict(function=dict(name=name,arguments='{}'))])
        with patch(type(self.server.model).__module__+'.post',return_value=(200,message)):
            state = self.server.dispatch(dict(action='chat', thread='pc-thread', text=text, modelKey='mock'))
        return state['threads'][0]['messages'][-1]['text']

    def test_commit_then_ack_once_and_delayed_transcript(self):
        self.cam.events = [START, USER, ANSWER]
        self.server.sync()
        first = self.server.snapshot()
        self.assertEqual(first['mode'], 'online')
        self.assertEqual(first['focus'], 'voice')
        self.assertNotEqual(first['threads'][0]['title'], USER['text'])
        self.assertIsNone(self.server.snapshot()['focus'])
        self.assertEqual(self.cam.requests, [dict(action='sync', ack=[])])
        self.cam.events = [ASR]
        self.server.sync()
        self.assertEqual(self.cam.requests[-1]['ack'], ['start', 'q', 'a'])
        self.assertIsNone(self.server.snapshot()['focus'])
        self.assertEqual([m['text'] for m in self.server.snapshot()['threads'][0]['messages']],
                         ['听得见吗？', '可以。'])
        self.reopen()
        self.cam.events = [START, USER, ANSWER, ASR]
        self.server.sync()
        self.assertIsNone(self.server.snapshot()['focus'])
        self.assertEqual(len(self.server.snapshot()['threads'][0]['messages']), 2)
        self.server.dispatch(dict(action='rename', thread='voice', title='回顾'))
        self.assertEqual(self.server.snapshot()['threads'][0]['title'], '回顾')
        self.server.dispatch(dict(action='remove', thread='voice'))
        self.server.sync()
        self.assertFalse(self.server.snapshot()['threads'])

    def test_failed_commit_is_not_acknowledged(self):
        self.cam.events = [START]
        with patch.object(self.server.history, 'ingest', side_effect=OSError):
            self.server.sync()
        self.server.sync()
        self.assertEqual(self.cam.requests[-1]['ack'], [])
        self.assertEqual(self.server.snapshot()['focus'], 'voice')

    def test_voice_preview_only_on_temporary_demo(self):
        from desk import voice_archive
        new = dict(action='preview_voice', intent='new')
        alarm = dict(action='preview_voice', intent='alarm')
        with self.assertRaises(ValueError):
            self.server.dispatch(alarm)
        service = Service(self.data / 'demo', demo=True)
        self.addCleanup(service.close)
        first = service.dispatch(new)
        second = service.dispatch(alarm)
        self.assertEqual(first['focus'], second['focus'])
        self.assertEqual(second['threads'][0]['source'], 'cam')
        self.assertEqual(second['threads'][0]['messages'][0]['text'], '设置明天8点闹钟')
        self.assertIn('T08:00', second['notes'][0]['remind_at'])
        self.assertEqual(voice_archive.pending(service.directory), [])
        service.dispatch(dict(action='remove', thread=second['focus']))
        self.assertNotEqual(service.dispatch(alarm)['focus'], second['focus'])
        self.assertFalse(self.cam.requests)

    def test_board_outbox_reconnect_restart_and_two_batches(self):
        # Exercise both real SQLite stores and the board line protocol. Only
        # the transport is replaced, so no connection or device is required.
        def request(action, **args):
            packet = json.dumps(dict(action=action, **args)).encode() + b'\n'
            self.assertLessEqual(len(packet), 4096)
            writer = io.BytesIO()
            desktop_api.serve(self.board, io.BytesIO(packet), writer)
            header, response = writer.getvalue().splitlines()
            self.assertEqual(header, b'liminal-desktop/1')
            return json.loads(response)

        self.cam.connected = False
        self.server.sync()
        self.assertEqual(self.server.snapshot()['mode'], 'offline')
        events = queue.Queue()
        events.put(('user', '语音消息', 1))
        for index in range(78):
            events.put(('assistant', '回复' + str(index)))
        events.put(('start',))
        events.put(('user_text', '设置明天8点闹钟', 1))
        voice_archive.Recorder(self.board).drain(events)
        request('add', task='闹钟', remind_at='明天8点')
        self.cam.request = request
        self.server.sync()
        first = self.server.snapshot()
        self.assertEqual(first['mode'], 'online')
        self.assertEqual(first['notes'][0]['text'], '闹钟')
        self.assertIn('T08:00', first['notes'][0]['remind_at'])
        self.assertEqual(len(voice_archive.pending(self.board, limit=100)), 82)
        # Simulate loss of a pending acknowledgement by restarting the PC.
        self.reopen()
        self.server.sync()
        replay = self.server.snapshot()
        self.assertEqual(replay['threads'], first['threads'])
        self.assertIsNone(replay['focus'])
        self.server.sync()
        newest = self.server.snapshot()
        new, old = newest['threads']
        self.assertEqual(newest['focus'], new['id'])
        self.assertEqual(new['messages'], [])
        self.assertEqual(old['id'], first['focus'])
        self.assertEqual(old['messages'][0]['text'], '设置明天8点闹钟')
        self.assertEqual(len(old['messages']), 79)
        self.assertEqual(len(voice_archive.pending(self.board)), 2)
        self.server.sync()
        self.assertFalse(voice_archive.pending(self.board))
        self.assertIsNone(self.server.snapshot()['focus'])

    def test_demo_process_is_isolated_and_cleans_up_on_eof(self):
        temp = self.board / 'demo-temp'
        temp.mkdir(parents=True)
        real = self.board / 'unused-data'
        env = dict(os.environ, TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp))
        commands = [dict(action='chat', thread='demo', text=prompt) for prompt in (
            '帮我记一下，测试演示隔离', '完成第一条备忘录', '总结今天的工作')]
        payload = b''.join(
            json.dumps(dict(jsonrpc='2.0', method='desk', id=i, params=cmd),
                       ensure_ascii=False).encode() + b'\n'
            for i, cmd in enumerate(commands))
        result = subprocess.run(
            [sys.executable, '-Bu', str(Path(__file__).with_name('server.py')),
             '--demo', '--data', str(real)], input=payload, capture_output=True,
            env=env, check=True, timeout=10)
        replies = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([record['id'] for record in replies], [0, 1, 2])
        state = replies[-1]['result']
        self.assertEqual(state['mode'], 'demo')
        summary = state['threads'][0]['messages'][-1]['text']
        self.assertIn('今日工作总结', summary)
        self.assertIn('测试演示隔离', summary)
        self.assertFalse(real.exists())
        self.assertFalse(list(temp.glob('amy-preview-*')))

    def test_persistent_snapshot_offline_chat_cannot_mutate_cam(self):
        self.server.sync()
        self.assertIn('已记入', self.ask('帮我记一下明天上午十点讨论产品细节'))
        self.assertIn('已写入松果 CAM', self.ask('设置明天8点闹钟'))
        self.assertEqual(self.cam.requests[-1]['task'], '闹钟')
        self.assertIn('T08:00', self.cam.requests[-1]['remind_at'])
        self.assertNotIn('不会响铃', self.ask('设置明天晚上九点的闹钟'))
        before = self.server.snapshot()
        self.cam.connected = False
        self.reopen()
        self.assertEqual(self.server.snapshot()['mode'], 'connecting')
        self.server.sync()
        self.assertEqual(self.server.snapshot()['mode'], 'offline')
        self.assertEqual(self.server.snapshot()['threads'], before['threads'])
        self.assertEqual(self.server.snapshot()['notes'], before['notes'])
        count = len(self.cam.requests)
        self.assertIn('上次同步', self.ask('查看我的备忘录'))
        self.assertIn('暂时无法修改', self.ask('帮我记一下明天开会'))
        with self.assertRaises(ValueError):
            self.server.dispatch(dict(action='add', task='不应写入'))
        self.assertEqual(len(self.cam.requests), count)
        self.cam.connected = True
        self.server.sync()
        self.assertEqual(self.server.snapshot()['notes'], before['notes'])
        self.assertIn('已标记完成', self.ask('完成第一条备忘录'))
        notes = self.server.snapshot()['notes']
        self.assertEqual(notes[0]['status'], 'done')
        self.server.dispatch(dict(action='snooze', id=notes[1]['id'], minutes=10))
        self.server.dispatch(dict(action='delete', id=notes[1]['id']))
        self.assertEqual(len(self.server.snapshot()['notes']), 2)

    def test_background_connect_does_not_block_chat_or_navigation(self):
        connecting, proceed = threading.Event(), threading.Event()

        def offline(*_args, **kwargs):
            connecting.set()
            proceed.wait(timeout=2)
            raise OSError()

        with patch.object(self.cam, 'request', side_effect=offline):
            self.server.start()
            try:
                self.assertTrue(connecting.wait(timeout=1))
                self.assertIn('你好', self.ask('你好'))
                self.assertIn('尚未连接', self.ask('帮我记一下测试'))
                self.assertEqual(self.server.snapshot()['mode'], 'connecting')
            finally:
                proceed.set()

    def test_demo_json_rpc_with_invalid_input(self):
        service = Service(self.data / 'demo', demo=True)
        self.addCleanup(service.close)
        commands = [
            dict(action='snapshot'),
            dict(action='chat', thread='demo', text='设置明天8点闹钟'),
            dict(action='chat', text='缺少会话编号'),
            dict(action='privacy', stats_enabled=True),
        ]
        payloads = [dict(method='desk', id=i, params=c) for i,c in enumerate(commands)]
        output = io.BytesIO()
        serve(service, io.BytesIO(b'\n'.join(json.dumps(r).encode() for r in payloads)), output)
        responses = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(responses[0]['result']['mode'], 'demo')
        self.assertEqual(len(responses[0]['result']['threads']), 3)
        self.assertIn('不会响铃', responses[1]['result']['threads'][0]['messages'][1]['text'])
        self.assertIn('error', responses[2])
        self.assertIn('error', responses[3])
        self.assertFalse(self.cam.requests)
