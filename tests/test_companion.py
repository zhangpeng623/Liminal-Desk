import io
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from desk import desktop_api, memo, privacy, pc_agent, pc_sync
from desk.main import Desk, Agenda, DAILY_PAGE, draw, PALETTE


class CompanionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.path = self.directory / 'notes.json'
        self.ui = Desk(Agenda(self.path, 0), [], Mock())
        self.ui.chat.silent = True

    def send(self, action, **kwargs):
        return desktop_api.handle(self.directory, dict(action=action, **kwargs))

    def test_voice_desktop_and_board_share_one_report(self):
        data = self.send('add', task='原型评审')
        self.assertEqual(data['notes'][0]['status'], 'pending')
        self.ui.tap(580, 130, 1)
        self.ui.tap(222, 433, 2)
        self.assertEqual(self.send('snapshot')['report']['completed_titles'], ['原型评审'])
        chat = self.ui.chat
        self.assertIn('message', chat.invoke('desk_log_work', {'task': '新增成果'}))
        self.send('log_work', task='隐藏正文')
        result = chat.invoke('desk_daily', {})
        self.assertIn('完成了3项', result['message'])
        self.assertNotIn('新增成果', str(result))
        self.assertNotIn('原型评审', str(result))
        self.assertNotIn('隐藏正文', str(result))
        self.ui.tick(9, None, fresh_pose=False)
        self.assertEqual(self.ui.page, DAILY_PAGE)
        self.assertEqual(self.ui.report['completed'], 3)
        self.assertIn('error', chat.invoke('desk_daily', {'path': 'no'}))
        self.assertIn('error', chat.invoke('desk_log_work', {'task': ''}))

    def test_reminders_and_voice_return_text(self):
        item, _ = memo.add(self.path, '保密任务', memo.after(-1))
        with patch('desk.main.quiet', return_value=False):
            self.ui.tick(5, None, fresh_pose=False)
        self.assertIn('保密任务', self.ui.notice)
        for name, data in [('desk_read', {}), ('desk_snooze', dict(id=item['id'], minutes=5)),
                           ('desk_note_done', dict(id=item['id'])), ('desk_note_delete', dict(id=item['id']))]:
            result = self.ui.chat.invoke(name, data)
            self.assertIn('message', result)
            self.assertIn('保密任务', str(result))
        self.ui.apply_ui_action('memo', 7)
        self.assertEqual(self.ui.page, 1)
        self.assertFalse((self.directory / 'chat_sessions.json').exists())

    def test_cloud_dictation_requires_confirmation(self):
        ui = self.ui
        ui.tap(211, 396, 10)
        ui.tap(350, 357, 11)
        self.assertFalse(ui.chat.dictation.enabled)
        ui.tap(350, 357, 12)
        self.assertTrue(ui.chat.dictation.enabled)
        self.assertFalse(privacy.read(self.directory)['stats_enabled'])
        ui.tap(350, 357, 13)
        ui.tap(350, 357, 14)
        self.assertFalse(ui.chat.dictation.enabled)

    def test_prefs_opt_in_and_disable_invalidate_live_stats(self):
        ui = self.ui
        ui.tap(211, 396, 10)
        self.assertEqual(ui.page, DAILY_PAGE)
        ui.tap(125, 357, 11)
        self.assertFalse(privacy.read(self.directory)['stats_enabled'])
        ui.tap(125, 357, 12)
        self.assertTrue(privacy.read(self.directory)['stats_enabled'])
        ui.enabled = ui.camera_ready = ui.tracker.present = True
        ui.pose.update = Mock(return_value=True)
        ui.drink.update = Mock(return_value=True)
        ui.update_vision(15, None, [object()], True, False)
        ui.update_vision(16, None, [object(), object()], True, False)
        self.assertEqual(ui.chat.today_report()['drinks'], 1)
        self.assertEqual(ui.chat.today_report()['posture_alerts'], 1)
        self.send('clear_stats')
        self.assertEqual(ui.chat.today_report()['drinks'], 0)
        self.send('privacy', stats_enabled=False)
        ui.chat.daily.flush()
        self.assertIsNone(ui.chat.today_report()['drinks'])
        self.assertFalse((self.directory / 'daily.json').exists())

    def test_removed_private_setting_and_location(self):
        with self.assertRaises(ValueError):
            self.send('privacy', private_reminders=True)
        chat = self.ui.chat
        chat.location_label = '私人位置'
        self.assertNotIn('私人位置', str(chat.invoke('desk_status', {})))
        with patch('desk.chat.weather', return_value=dict(message='晴', latitude=1, longitude=2)):
            self.assertEqual(chat.invoke('desk_weather', {}), {'message': '晴'})

    def test_stream_mutations_and_strict_parameters(self):
        outputs = io.BytesIO()
        desktop_api.serve(self.directory, io.BytesIO(
            b'not-json\n' + json.dumps(dict(action='add', task='中文\n内容')).encode() + b'\n'), outputs)
        ready, error, response = outputs.getvalue().splitlines()
        self.assertEqual(ready, b'liminal-desktop/1')
        self.assertIn('error', json.loads(error))
        note = json.loads(response)['notes'][0]
        self.assertEqual(note['text'], '中文\n内容')
        self.assertNotIn('external_id', note)
        updated = self.send('snooze', id=note['id'], minutes=10)
        self.assertGreater(memo.stamp_of(updated['notes'][0]['remind_at']), time.time())
        self.assertEqual(self.send('done', id=note['id'])['report']['completed'], 1)
        self.assertFalse(self.send('delete', id=note['id'])['notes'])
        for name, data in [('add', {'task': 'x', 'path': 'bad'}), ('privacy', {'stats_enabled': 1}),
                           ('add', {'task': 'x', 'remind_at': memo.after(-30)}),
                           ('delete', {'id': 'missing'}), ('snapshot', {'path': 'x'})]:
            with self.assertRaises(ValueError):
                self.send(name, **data)

    def test_pc_open_and_bridge_permissions(self):
        incoming = io.StringIO('{"tool":"open","args":{"app":"记事本"}}\n{"tool":"ping"}\n')
        outgoing = io.StringIO()
        with patch.object(pc_agent.subprocess, 'Popen') as start:
            pc_agent.bridge_loop(outgoing, incoming, lambda: False)
            start.assert_not_called()
        denied, ping = map(json.loads, outgoing.getvalue().splitlines())
        self.assertIn('error', denied)
        self.assertEqual(ping, {'message': 'online'})

    def test_direct_display_and_daily_screen(self):
        ui = self.ui
        ui.colors = list(PALETTE)
        frame = Mock()
        self.send('add', task='临时保密数据')
        ui.apply_ui_action('memo', 1)
        draw(frame, ui, 1)
        self.assertIn('临时保密数据', str(frame.draw_string.call_args_list))
        frame.reset_mock()
        ui.apply_ui_action('daily', 3)
        draw(frame, ui, 3)
        self.assertIn('今日总结', str(frame.draw_string.call_args_list))
        self.assertNotIn('私密提醒', str(frame.draw_string.call_args_list))
        self.assertNotIn('临时保密数据', str(frame.draw_string.call_args_list))

    def test_client_round_trip_with_board_subprocess(self):
        # Run the real flat-import CAM entry point in a disposable directory.
        process = subprocess.Popen([sys.executable, '-Bu', '-c',
            'import desktop_api as d, sys; d.serve(sys.argv[1], sys.stdin.buffer, sys.stdout.buffer)',
            str(self.directory)], cwd=Path(desktop_api.__file__).parent,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait, timeout=5)
        self.addCleanup(process.stdin.close)
        response = Mock()
        response.readline.side_effect = lambda n: process.stdout.readline(n).decode()
        client = Mock()
        client.exec_command.return_value = (process.stdin, response, None)
        session = pc_sync.DesktopSession('paired-device')
        with patch.object(pc_agent, 'paired_client', return_value=client), \
             patch.object(pc_agent, 'start_bridge', return_value=(None, None)), \
             patch('desk.pc_sync.threading.Thread'):
            self.assertFalse(session.request('snapshot')['privacy']['private_reminders'])
            self.assertFalse(session.request('snapshot')['apps_enabled'])
            self.ui.chat.invoke('desk_note', {'task': '来自艾米'})
            items = session.request('add', task='来自电脑')['notes']
            self.assertEqual([n['text'] for n in items], ['来自电脑', '来自艾米'])
            session.request('done', id=items[0]['id'])
            self.assertEqual(self.ui.chat.today_report()['completed_titles'], ['来自电脑'])
            session.request('delete', id=items[0]['id'])
            self.assertEqual(len(memo.load(self.path)), 1)
            session.close()

    def test_session_keeps_user_text_out_of_command_and_never_replays(self):
        client = Mock()
        output = io.StringIO('liminal-desktop/1\n' + json.dumps(self.send('snapshot')) + '\n')
        stream = io.BytesIO()
        client.exec_command.return_value = (stream, output, None)
        session = pc_sync.DesktopSession('board')
        with patch.object(pc_agent, 'paired_client', return_value=client) as connect, \
             patch.object(pc_agent, 'start_bridge', return_value=(None, None)), \
             patch('desk.pc_sync.threading.Thread'):
            self.assertTrue(session.request('apps', enabled=True)['apps_enabled'])
            with self.assertRaisesRegex(ValueError, '刷新'):
                session.request('add', task='私人记录')
            self.assertNotIn('私人记录', str(client.exec_command.call_args))
            self.assertEqual(stream.getvalue().decode().count('私人记录'), 1)
            self.assertFalse(session._apps)
            connect.assert_called_once()
            client.close.assert_called_once()
            session.close()
            with self.assertRaises(ValueError):
                session.request('snapshot')
