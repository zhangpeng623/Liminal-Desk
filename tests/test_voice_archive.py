import base64
import os
import queue
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import UUID

from desk import memo, voice_archive
from desk.core import Agenda
from desk.main import Desk


class VoiceArchiveTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.archive = voice_archive.Recorder(self.directory)
        self.events = queue.Queue()

    def write(self, *events):
        for event in events:
            self.events.put(event)
        self.archive.drain(self.events)

    def read(self):
        return voice_archive.pending(self.directory)

    def test_offline_sequence_ack_and_late_updates(self):
        self.assertEqual(self.read(), [])
        with patch('time.time', side_effect=[3, 2, 1]):
            self.write(('user', '语音消息', 1), ('assistant', '好的'))
        first = self.read()
        self.assertEqual([e['kind'] for e in first], ['start', 'user', 'assistant'])
        self.assertEqual(first[1]['text'], voice_archive.UNKNOWN)
        self.assertEqual(self.read(), first)
        self.assertEqual(voice_archive.pending(self.directory, limit=2), first[:2])
        self.assertTrue(first[0]['time'] < first[1]['time'] < first[2]['time'])
        for event in first:
            for key in ('id', 'thread', 'message'):
                UUID(event[key])
        if os.name == 'posix':
            self.assertEqual((self.directory / 'voice-outbox.sqlite3').stat().st_mode & 0o777, 0o600)
        self.write(('start',), ('user', '语音消息', 2), ('assistant', '好的'),
                   ('user_text', '第二轮', 2), ('user_text', '第一轮', 1),
                   ('user_text', '重复的第一轮', 1))
        self.assertEqual(voice_archive.ack(self.directory, [e['id'] for e in first]), 3)
        self.assertEqual(voice_archive.ack(self.directory, [e['id'] for e in first]), 0)
        rest = self.read()
        self.assertEqual(len(rest), 5)
        self.assertEqual(rest[-1]['text'], '第一轮')
        self.assertEqual(rest[-1]['message'], first[1]['message'])
        self.assertNotEqual(rest[-1]['id'], first[1]['id'])
        self.assertEqual(rest[-1]['thread'], first[1]['thread'])
        self.assertEqual(rest[-2]['thread'], rest[0]['thread'])
        self.assertNotEqual(rest[-1]['thread'], rest[0]['thread'])
        self.assertEqual(rest[-2]['message'], rest[1]['message'])

    def test_restart_and_storage_retry(self):
        with patch.object(voice_archive, '_database', side_effect=sqlite3.OperationalError('busy')):
            self.write(('user', '语音消息', 4), ('assistant', '稍后再试'))
        self.assertFalse(self.read())
        self.archive.drain(self.events, final=True)
        self.archive = voice_archive.Recorder(self.directory)
        self.write(('user', '语音消息', 1), ('user_text', '', 1))
        rows = self.read()
        self.assertEqual(len(rows), 5)
        self.assertNotEqual(rows[0]['thread'], rows[-1]['thread'])
        self.assertEqual(rows[-1]['text'], voice_archive.UNKNOWN)

    def test_simultaneous_ack_and_append(self):
        self.write(('user', '语音消息', 1))
        previous = self.read()
        thread = threading.Thread(target=self.write, args=(('user_text', '新文字', 1),))
        thread.start()
        voice_archive.ack(self.directory, [e['id'] for e in previous])
        thread.join()
        rows = self.read()
        self.assertEqual([r['text'] for r in rows], ['新文字'])
        self.assertEqual(rows[0]['message'], previous[1]['message'])

    def desk(self):
        ui = Desk(Agenda(self.directory / 'notes.json', 0), [], Mock())
        self.addCleanup(ui.chat.close)
        ui.next_memo_check = ui.next_agenda_check = 999
        return ui

    def test_tool_restarts_once_after_response_and_does_not_show_history(self):
        ui = self.desk()
        chat = ui.chat
        chat.silent = False
        chat.active = Mock(return_value=True)
        chat.toggle = Mock()
        ui.apply_ui_action('memo', 9)
        self.assertEqual(ui.page, 1)
        chat._on_user()
        with patch('time.monotonic', return_value=10):
            self.assertIn('error', chat.invoke('desk_new_session', {'bad': 1}))
            self.assertIn('message', chat.invoke('desk_new_session', {}))
            self.assertIn('message', chat.invoke('desk_new_session', {}))
        ui.tick(10.5, None, fresh_pose=False)
        self.assertTrue(chat.mic_muted)
        with patch('time.monotonic', return_value=11):
            chat._on_reply('好的，开始新会话')
            chat._on_reply('好的，开始新会话')
        ui.tick(11.5, None, fresh_pose=False)
        chat.toggle.assert_not_called()
        ui.tick(12, None, fresh_pose=False)
        chat.toggle.assert_called_once()
        self.assertTrue(ui.restart_voice)
        chat.active.return_value = False
        ui.tick(13, None, fresh_pose=False)
        ui.tick(14, None, fresh_pose=False)
        self.assertFalse(ui.restart_voice)
        self.assertEqual(chat.toggle.call_count, 2)
        self.assertEqual([e['kind'] for e in self.read()], ['start', 'user', 'assistant', 'start'])
        self.assertFalse(ui.current_messages())
        self.assertEqual(ui.page, 0)
        self.assertFalse(ui.camera_page or ui.history)
        self.assertFalse((self.directory / 'chat_sessions.json').exists())

    def test_spoken_session_command_fallback_is_strict_and_idempotent(self):
        ui = self.desk()
        chat = ui.chat
        chat.asr = Mock()
        chat.silent = True
        audio = base64.b64encode(bytes(32000)).decode()

        def reply():
            chat.collect_user_audio(audio, True)
            chat._on_reply('好的')
            return chat.asr.request.call_args.args[1]

        for mention in ('不要打开新会话', '帮我记一下新建会话', '怎么新建会话'):
            reply()(mention)
            self.assertIsNone(chat.new_session_deadline)
        delayed = reply()
        current = reply()
        delayed('新建会话')
        self.assertIsNone(chat.new_session_deadline)
        current('艾米，请帮我打开一个新会话。')
        self.assertTrue(chat.rotate_session(0, force=True))
        chat.context_closed = False
        chat.mic_muted = False
        after_tool = reply()
        chat.invoke('desk_new_session', {})
        self.assertTrue(chat.rotate_session(0, force=True))
        chat.context_closed = False
        after_tool('新建会话')
        self.assertFalse(chat.rotate_session(0, force=True))
        ui.archive.drain(chat.events)
        self.assertEqual(sum(r['kind'] == 'start' for r in self.read()), 3)

    def test_microphone_close_prevents_reopen(self):
        ui = self.desk()
        ui.chat.active = Mock(return_value=True)
        ui.chat.toggle = Mock()
        with patch('time.monotonic', return_value=20):
            ui.chat.invoke('desk_new_session', {})
        ui.tick(27, None, fresh_pose=False)
        self.assertTrue(ui.restart_voice)
        ui.apply_ui_action('microphone-off', 28)
        ui.chat.active.return_value = False
        ui.tick(29, None, fresh_pose=False)
        self.assertFalse(ui.restart_voice)
        ui.chat.toggle.assert_called_once()

    def test_asr_callbacks_release_audio_and_bind_to_original_turn(self):
        ui = self.desk()
        chat = ui.chat
        chat.asr = Mock()
        chat.asr.request.return_value = True
        audio = base64.b64encode(bytes(32000)).decode()
        for text in ('第一条回复', '第二条回复'):
            chat.collect_user_audio(audio, True)
            chat._on_reply(text)
        one, two = [item.args for item in chat.asr.request.call_args_list]
        two[1]('第二条发言')
        one[1]('')
        self.assertFalse(one[0].exists() or two[0].exists())
        ui.archive.drain(chat.events)
        rows = self.read()
        self.assertEqual(rows[1]['text'], voice_archive.UNKNOWN)
        self.assertEqual(rows[-1]['message'], rows[3]['message'])
        self.assertEqual(rows[-1]['text'], '第二条发言')

    def test_absolute_alarm_fires_at_clock_time(self):
        ui = self.desk()
        clock = memo.stamp_of('2026-12-27T15:30:00+08:00')
        with patch('time.time', return_value=clock):
            ui.chat.invoke('desk_note', {'task': '设置明天8点闹钟'})
            ui.chat.invoke('desk_note', {'task': '闹钟', 'remind_at': '明天8点', 'kind': 'note'})
        due = memo.stamp_of('2026-12-28T08:00:00+08:00')
        self.assertEqual(ui.agenda.memo_due(due - 1), [])
        self.assertEqual(len(ui.agenda.memo_due(due)), 2)
        self.assertEqual(ui.agenda.memo_due(due + 1), [])
