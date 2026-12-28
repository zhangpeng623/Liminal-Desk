import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from desk.core import Posture, feature, Agenda


def person(nose=140):
    return SimpleNamespace(points=[320, nose] + [0] * 8 + [420, 220, 220, 220] + [0] * 20)


class DeskTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'notes.json'
        self.a = Agenda(self.path, 0)
        self.p = Posture()
        self.p.calibrate(0)
        for i in range(41):
            self.assertFalse(self.p.update(i / 10, feature([person()])))
        self.assertEqual(self.p.base, (.4, 200))

    def test_no_body_or_many(self):
        for people in ([], [person(), person()], [person(-1)]):
            self.assertIsNone(feature(people))

    def test_periodic_reminders(self):
        low = feature([person(180)])
        alarms = [i for i in range(5, 90) if self.p.update(i, low)]
        self.assertEqual(alarms, [17, 77])

    def test_recovery_rearms_after_three_seconds(self):
        alarms = [i for i in range(5, 50)
                  if self.p.update(i, (.4 if 18 <= i <= 21 else .19, 200))]
        self.assertEqual(alarms, [17, 34])

    def test_brief_recovery_or_missing_does_not_rearm(self):
        for i in range(5, 78):
            pair = (.4 if 18 <= i <= 20 or 22 <= i <= 23 else .19, 200)
            self.assertEqual(self.p.update(i, None if i == 21 else pair), i in (17, 77))

    def test_short_dip_and_return(self):
        for i in range(5, 100):
            self.assertFalse(self.p.update(i, feature([person(140 if i % 10 < 2 else 190)])))

    def test_missing_resets(self):
        for i in range(5, 100):
            self.assertFalse(self.p.update(i, None if i % 10 < 3 else (.19, 200)))

    def test_freeze(self):
        self.assertFalse(self.p.update(5, (.18, 200)))
        self.assertFalse(self.p.update(30, (.18, 200)))

    def test_distance(self):
        for i in range(5, 45):
            self.assertFalse(self.p.update(i, (.18, 331)))

    def test_distance_change_needs_larger_drop(self):
        for i in range(5, 25):
            self.assertFalse(self.p.update(i, (.29, 290)))
        self.assertEqual([i for i in range(25, 45) if self.p.update(i, (.18, 290))], [37])

    def test_short_loss_freezes_timer(self):
        alarms = [i for i in range(5, 25)
                  if self.p.update(i, None if i == 10 else (.19, 200))]
        self.assertEqual(alarms, [19])

    def test_single_frame_noise(self):
        alarms = [i for i in range(5, 25)
                  if self.p.update(i, (.4 if i == 10 else .19, 200))]
        self.assertEqual(alarms, [17])

    def test_timeout(self):
        self.p.calibrate(22)
        self.p.update(41, None)
        self.assertIsNone(self.p.base)
        self.assertFalse(self.p.calibrating)

    def test_posture_auto_calibration(self):
        p = Posture()
        self.assertIsNone(p.base)
        for i in range(31):
            self.assertFalse(p.update(i / 10, (.4, 200)))
        self.assertEqual(p.base, (.4, 200))
        self.assertEqual(p.status, '自动校准完成')
        unstable = Posture()
        for i in range(40):
            unstable.update(i / 10, (.4 if i % 2 == 0 else .55, 200))
        self.assertIsNone(unstable.base)
        low = Posture()
        for i in range(40):
            low.update(i / 10, (.1, 200))
        self.assertIsNone(low.base)

    def test_water(self):
        self.assertFalse(self.a.due(2699))
        self.assertIn('喝', self.a.due(2700))
        self.assertFalse(self.a.due(2701))
        self.assertIn('走', self.a.due(3600))
        self.assertIn('喝', self.a.due(5400))

    def test_pause_and_resume(self):
        self.a.pause(100)
        self.a.pause(110)
        self.a.resume(160)
        self.assertEqual(self.a.water, 2700 + 60)
        self.assertEqual(self.a.walk, 3600 + 60)
        self.assertIsNone(self.a.away_since)

    def test_notes(self):
        for args in ({}, {'task': ''}, {'task': 'a' * 101}, None, {'task': 'x', 'extra': 1}):
            self.assertIn('error', self.a.invoke('desk_note', args))
        self.assertIn('error', self.a.invoke('signal_start', {'task': 'abc'}))
        self.assertFalse(self.path.exists())
        saved = self.a.invoke('desk_note', {'task': '明天拿书'})
        self.assertIn('已保存', saved['message'])
        self.assertEqual(Agenda(self.path, 0).notes[0]['text'], '明天拿书')
        self.assertIn('明天拿书', self.a.invoke('desk_read', {})['message'])
        ident = self.a.notes[0]['id']
        self.assertIn('已完成', self.a.invoke('desk_note_done', {'id': ident})['message'])
        self.assertIn('error', self.a.invoke('desk_note_done', {'id': 'missing'}))

    def test_timed_memo(self):
        from desk.memo import stamp_of
        result = self.a.invoke('desk_note', {'task': '交报告', 'remind_at': '2026-12-25T15:00:00+08:00'})
        self.assertIn('提醒', result['message'])
        note = self.a.notes[0]
        self.assertEqual(note['remind_at'], '2026-12-25T15:00:00+08:00')
        when = stamp_of('2026-12-25T15:00:00+08:00')
        self.assertEqual(self.a.memo_due(when - 1), [])
        hits = self.a.memo_due(when)
        self.assertEqual([h['text'] for h in hits], ['交报告'])
        self.assertEqual(self.a.memo_due(when + 10), [])
        self.assertIn('error', self.a.invoke('desk_note', {'task': 'x', 'remind_at': 'not-a-time'}))

    def test_spoken_tomorrow_meeting_becomes_a_real_reminder(self):
        from desk import memo
        fixed = memo.datetime(2026, 12, 26, 18, 0, tzinfo=memo.TZ).timestamp()
        with patch('desk.memo.time.time', return_value=fixed):
            result = self.a.invoke('desk_note', {
                'task': '明天早上8点开会，记得提醒我',
            })
        self.assertIn('12-27 08:00', result['message'])
        note = self.a.notes[-1]
        self.assertEqual(note['kind'], 'meeting')
        self.assertEqual(note['remind_at'], '2026-12-27T08:00:00+08:00')
        hits = self.a.memo_due(memo.stamp_of(note['remind_at']))
        self.assertEqual([hit['text'] for hit in hits], ['明天早上8点开会，记得提醒我'])

    def test_meeting_repeat_and_snooze(self):
        from desk.memo import stamp_of
        result = self.a.invoke('desk_note', {
            'task': '每周例会', 'remind_at': '2026-12-25T09:00:00+08:00',
            'repeat': 'weekly', 'early_minutes': 10, 'kind': 'meeting'})
        self.assertIn('已保存', result['message'])
        self.assertIn('每周重复', result['message'])
        self.assertIn('提前 10 分钟', result['message'])
        note = self.a.notes[-1]
        self.assertEqual(note['kind'], 'meeting')
        self.assertEqual(note['repeat'], 'weekly')
        self.assertEqual(note['early_minutes'], 10)
        self.a.invoke('desk_note', {'task': '明天开会', 'remind_at': '2026-12-26T10:00:00+08:00'})
        self.assertEqual(self.a.notes[-1]['kind'], 'meeting')
        result = self.a.invoke('desk_note', {
            'task': '吃药', 'remind_at': '2026-12-26T08:00:00+08:00', 'repeat': 'daily'})
        self.assertEqual(self.a.notes[-1]['kind'], 'note')
        self.assertIn('每天重复', result['message'])
        result = self.a.invoke('desk_note', {
            'task': '例会', 'remind_at': '2026-12-26T09:00:00+08:00', 'early_minutes': 10.0})
        self.assertIn('提前 10 分钟', result['message'])
        for bad in ({'task': 'x', 'repeat': 'yearly', 'remind_at': '2026-12-26T08:00:00+08:00'},
                    {'task': 'x', 'early_minutes': 121},
                    {'task': 'x', 'kind': 'alarm', 'remind_at': '2026-12-26T08:00:00+08:00'},
                    {'task': 'x', 'kind': 'meeting'},
                    {'task': 'x', 'repeat': 'daily'}):
            self.assertIn('error', self.a.invoke('desk_note', bad))
        target = self.a.notes[0]
        before = __import__('time').time()
        result = self.a.invoke('desk_snooze', {'id': target['id'], 'minutes': 15})
        self.assertIn('已延后 15 分钟', result['message'])
        moved = self.a.notes[0]
        self.assertTrue(moved['remind_at'].endswith('+08:00'))
        when = stamp_of(moved['remind_at'])
        self.assertGreaterEqual(when, before + 899)
        self.assertLessEqual(when, before + 906)
        self.assertIsNone(moved['fired_at'])
        self.assertEqual(moved['early_minutes'], 0)
        self.assertEqual(moved['repeat'], 'weekly')
        for bad in ({}, {'id': target['id']}, {'id': target['id'], 'minutes': 0},
                    {'id': target['id'], 'minutes': 241}, {'id': target['id'], 'minutes': True},
                    {'id': target['id'], 'minutes': 1.5}, {'id': target['id'], 'minutes': 5, 'extra': 1},
                    {'id': 'missing', 'minutes': 5}):
            self.assertIn('error', self.a.invoke('desk_snooze', bad))

    def test_countdown_timer(self):
        from desk.memo import stamp_of
        before = __import__('time').time()
        result = self.a.invoke('desk_timer', {'minutes': 5, 'label': '泡面'})
        self.assertEqual(result, {'message': '好的，5分钟后提醒你泡面'})
        self.assertNotIn('编号', result['message'])
        self.assertNotIn('n-', result['message'])
        note = self.a.notes[-1]
        self.assertEqual(note['kind'], 'timer')
        self.assertEqual(note['text'], '泡面')
        when = stamp_of(note['remind_at'])
        self.assertGreaterEqual(when, before + 299)
        self.assertLessEqual(when, before + 306)
        hits = self.a.memo_due(when)
        self.assertEqual([h['text'] for h in hits], ['泡面'])
        self.assertEqual(hits[0]['kind'], 'timer')
        for bad in ({}, {'seconds': 0}, {'seconds': -1}, {'minutes': 1441},
                    {'seconds': True}, {'seconds': 5, 'extra': 1}, {'label': 'x'}):
            self.assertIn('error', self.a.invoke('desk_timer', bad))

    def test_settings_tool_updates_the_real_schedule(self):
        from desk.reminders import Settings
        with patch('desk.core.time.monotonic', return_value=1000):
            result = self.a.invoke('desk_settings', {'water_minutes': 1})
        self.assertIn('每 1 分钟一次', result['message'])
        self.assertNotIn('延后', result['message'])
        self.assertEqual(self.a.interval, 60)
        self.assertEqual(self.a.water, 1060)
        self.assertEqual(Settings(self.path.with_name('settings.json')).data['water_minutes'], 1)
        with patch('desk.core.time.monotonic', return_value=2000):
            result = self.a.invoke('desk_settings', {'walk_minutes': 5})
        self.assertIn('每 5 分钟一次', result['message'])
        self.assertEqual(self.a.move, 300)
        self.assertEqual(self.a.walk, 2300)
        for bad in ({}, {'water_minutes': 0}, {'water_minutes': 241},
                    {'water_minutes': 1.5}, {'water_minutes': True},
                    {'water_minutes': 1, 'extra': 1}):
            self.assertIn('error', self.a.invoke('desk_settings', bad))

    def test_clear_memos_removes_every_record(self):
        from desk import memo
        self.a.invoke('desk_note', {'task': '普通备忘'})
        self.a.invoke('desk_timer', {'seconds': 30, 'label': '喝水'})
        self.assertEqual(len(memo.load(self.path)), 2)
        result = self.a.invoke('desk_clear_memos', {})
        self.assertIn('已清空 2 条', result['message'])
        self.assertEqual(self.a.notes, [])
        self.assertEqual(memo.load(self.path), [])
        self.assertIn('本来就是空', self.a.invoke('desk_clear_memos', {})['message'])
        self.assertIn('error', self.a.invoke('desk_clear_memos', {'scope': 'all'}))

    def test_delete_one_memo_by_newest_id_keeps_other_records(self):
        from desk import memo
        from desk.memo import stamp_of
        self.a.invoke('desk_note', {
            'task': '交报告', 'remind_at': '2026-12-25T09:00:00+08:00'})
        self.a.invoke('desk_note', {
            'task': '拿快递', 'remind_at': '2026-12-25T10:00:00+08:00'})
        listing = self.a.invoke('desk_read', {})['message']
        self.assertTrue(listing.startswith('最近的备忘录（从新到旧）'))
        newest_id = self.a.notes[-1]['id']
        self.assertLess(listing.index(newest_id), listing.index(self.a.notes[0]['id']))
        result = self.a.invoke('desk_note_delete', {'id': newest_id})
        self.assertEqual(result, {'message': '已删除：拿快递', 'id': newest_id})
        self.assertEqual([note['text'] for note in memo.load(self.path)], ['交报告'])
        self.assertEqual(
            [note['text'] for note in self.a.memo_due(
                stamp_of('2026-12-25T09:00:00+08:00'))],
            ['交报告'])
        self.assertEqual(
            self.a.memo_due(stamp_of('2026-12-25T10:00:00+08:00')), [])
        self.assertIn('error', self.a.invoke('desk_note_delete', {'id': 'missing'}))
        self.assertIn('error', self.a.invoke('desk_note_delete', {}))

    def test_desk_note_timer_kind_without_time_rejected(self):
        before = len(self.a.notes)
        result = self.a.invoke('desk_note', {'task': '喝水', 'kind': 'timer'})
        self.assertIn('error', result)
        self.assertEqual(len(self.a.notes), before)
        self.assertFalse(self.path.exists())

    def test_desk_note_reminder_without_duration_rejected(self):
        before = len(self.a.notes)
        result = self.a.invoke('desk_note', {'task': '提醒我喝水'})
        self.assertIn('error', result)
        self.assertIn('desk_timer', result['error'])
        self.assertEqual(len(self.a.notes), before)

    def test_desk_note_countdown_phrase_routes_to_timer(self):
        from desk.memo import stamp_of
        cases = [
            ('30秒倒计时提示我喝水', 30, '喝水'),
            ('设置了30秒倒计时提示我喝水', 30, '喝水'),
            ('帮我设置三十秒倒计时提醒我喝水', 30, '喝水'),
            ('30秒后提醒我喝水', 30, '喝水'),
            ('一分钟后提醒我关火', 60, '关火'),
            ('定个5分钟倒计时', 300, '倒计时'),
            ('帮我设置一个30秒的倒计时', 30, '倒计时'),
            ('半分钟计时提醒我喝水', 30, '喝水'),
            ('30秒倒记时提示我喝水', 30, '喝水'),
            ('到几时30秒提醒我喝水', 30, '喝水'),
        ]
        for task, seconds, label in cases:
            before = __import__('time').time()
            result = self.a.invoke('desk_note', {'task': task})
            self.assertIn('message', result, (task, result))
            self.assertEqual(set(result), {'message'})
            if label == '喝水':
                self.assertEqual(result['message'], '好的，30秒后提醒你喝水')
            self.assertNotIn('编号', result['message'])
            note = self.a.notes[-1]
            self.assertEqual(note['kind'], 'timer', task)
            self.assertEqual(note['text'], label, task)
            when = stamp_of(note['remind_at'])
            self.assertGreaterEqual(when, before + seconds - 2, task)
            self.assertLessEqual(when, before + seconds + 5, task)
        hits = self.a.memo_due(__import__('time').time() + 301)
        self.assertTrue(any(hit['text'] == '倒计时' for hit in hits))

    def test_plain_note_message_hides_internal_id(self):
        saved = self.a.invoke('desk_note', {'task': '明天拿书'})
        self.assertIn('已保存', saved['message'])
        self.assertNotIn('编号', saved['message'])
        self.assertNotIn('没有设置闹钟', saved['message'])
        timed = self.a.invoke('desk_note', {'task': '交报告', 'remind_at': '2026-12-25T15:00:00+08:00'})
        self.assertIn('已保存', timed['message'])
        self.assertIn('提醒', timed['message'])
        self.assertNotIn('编号', timed['message'])

    def test_duration_and_label_helpers(self):
        from desk.core import duration_seconds, timer_label, is_timer_request
        self.assertEqual(duration_seconds('设置30秒倒计时提示我喝水'), 30)
        self.assertEqual(duration_seconds('一分钟后提醒我关火'), 60)
        self.assertEqual(duration_seconds('帮我设置三十秒倒计时提醒我喝水'), 30)
        self.assertEqual(duration_seconds('半分钟计时提醒我喝水'), 30)
        self.assertIsNone(duration_seconds('明天下午三点交报告'))
        self.assertEqual(timer_label('设置30秒倒计时提示我喝水'), '喝水')
        self.assertEqual(timer_label('一分钟后提醒我关火'), '关火')
        self.assertEqual(timer_label('定个5分钟倒计时'), '倒计时')
        self.assertTrue(is_timer_request('30秒倒计时提示我喝水'))
        self.assertTrue(is_timer_request('提醒我喝水', 'timer'))
        self.assertFalse(is_timer_request('明天拿书'))

    def test_status_tool(self):
        import importlib
        from desk.voice_runtime import control, realtime
        from desk import chat as chat_module
        saved = (control.TOOLS, realtime.TOOLS)
        try:
            importlib.reload(chat_module)
            chat = chat_module.Chat(self.a)
            srv = chat_module.Notes(chat)
            try:
                names = {tool['name'] for tool in srv.definitions()}
                import json
                from urllib.request import urlopen
                url = next(t['url'] for t in srv.definitions() if t['name'] == 'desk_read')
                self.a.invoke('desk_note', {'task': '整理材料'})
                for body in (b'', b'null', b'{}', b'{"target":"memo"}'):
                    with urlopen(url, data=body, timeout=3) as response:
                        self.assertIn('整理材料', json.load(response)['message'])
                    self.assertEqual(chat.ui_actions.get_nowait(), 'memo')
            finally:
                srv.close()
            self.assertIn('desk_calendar', names)
            self.assertIn('desk_note_delete', names)
            self.assertIn('desk_snooze', names)
            self.assertIn('desk_settings', names)
            self.assertIn('desk_clear_memos', names)
            self.assertIn('desk_open', names)
            self.assertIn('desk_camera', names)
            self.assertIn('desk_microphone', names)
            self.assertIn('desk_volume', names)
            self.assertIn('pc_open', names)
            self.a.water = 1000 + 125
            self.a.walk = 1000 + 3600
            with patch('desk.chat.time.monotonic', return_value=1000):
                result = chat.invoke('desk_status', {})
            self.assertIn('2 分 5 秒', result['message'])
            self.assertIn('60 分 0 秒', result['message'])
        finally:
            control.TOOLS, realtime.TOOLS = saved

    def test_timer_prompt_and_tool_contract(self):
        import importlib
        from desk.voice_runtime import control, realtime
        from desk import chat as chat_module
        saved = (control.TOOLS, realtime.TOOLS)
        try:
            importlib.reload(chat_module)
            chat = chat_module.Chat(self.a)
            srv = chat_module.Notes(chat)
            try:
                tools = {tool['name']: tool for tool in srv.definitions()}
            finally:
                srv.close()
            kind_desc = tools['desk_note']['parameters']['properties']['kind']['description']
            self.assertNotIn('timer 倒计时', kind_desc)
            self.assertIn('desk_timer', kind_desc)
            self.assertIn('不要用 desk_note', control.TOOLS['desk_timer'])
            self.assertIn('倒计时', chat_module.PROMPT)
            self.assertIn('设置30秒倒计时提示我喝水', chat_module.PROMPT)
            self.assertIn('不要念出编号', chat_module.PROMPT)
            self.assertIn('desk_timer', chat_module.PROMPT)
            self.assertIn('desk_settings', chat_module.PROMPT)
            self.assertIn('desk_clear_memos', chat_module.PROMPT)
            self.assertIn('desk_note_delete', chat_module.PROMPT)
            self.assertIn('删除第一个事情的备忘录', chat_module.PROMPT)
            self.assertIn('desk_open', chat_module.PROMPT)
            self.assertIn('desk_camera', chat_module.PROMPT)
            self.assertIn('desk_microphone', chat_module.PROMPT)
            self.assertIn('desk_volume', chat_module.PROMPT)
            self.assertIn('pc_open', chat_module.PROMPT)
            self.assertIn('禁止调用 desk_snooze', chat_module.PROMPT)
            self.assertIn('清空备忘录', chat_module.PROMPT)
            self.assertIn('看看备忘录有什么', chat_module.PROMPT)
            self.assertIn('关闭备忘录', chat_module.PROMPT)
            self.assertIn('返回摄像头', chat_module.PROMPT)
            self.assertIn('返回备忘录', chat_module.PROMPT)
            self.assertIn('退出应用', chat_module.PROMPT)
            self.assertIn('子页面说“退出”只返回主界面', chat_module.PROMPT)
            self.assertIn("desk_open（target='memo'）", chat_module.PROMPT)
            self.assertIn("desk_open（target='home'）", chat_module.PROMPT)
            self.assertIn("target 填 exit", chat_module.PROMPT)
            result = chat.invoke('desk_read', {})
            self.assertEqual('没有备忘录', result['message'])
            self.assertEqual(chat.ui_actions.get_nowait(), 'memo')
            result = chat.invoke('desk_open', {'target': 'memo'})
            self.assertEqual('没有备忘录', result['message'])
            self.assertEqual(chat.ui_actions.get_nowait(), 'memo')
            result = chat.invoke('desk_open', {'target': 'home'})
            self.assertIn('关闭当前页面', result['message'])
            self.assertEqual(chat.ui_actions.get_nowait(), 'home')
            result = chat.invoke('desk_open', {'target': 'exit'})
            self.assertIn('退出', result['message'])
            self.assertEqual(chat.ui_actions.get_nowait(), 'exit')
            result = chat.invoke('desk_camera', {'action': 'close'})
            self.assertIn('关闭摄像头', result['message'])
            self.assertEqual(chat.ui_actions.get_nowait(), 'camera-off')
            chat.camera_enabled = False
            self.assertIn('已关闭', chat.invoke('desk_camera', {'action': 'status'})['message'])
            result = chat.invoke('desk_microphone', {'action': 'close'})
            self.assertIn('关闭麦克风', result['message'])
            self.assertEqual(chat.ui_actions.get_nowait(), 'microphone-off')
            self.assertFalse(chat.microphone_enabled)
            self.assertTrue(chat.mic_muted)
            self.assertIn('已关闭', chat.invoke('desk_microphone', {'action': 'status'})['message'])
            result = chat.invoke('desk_microphone', {'action': 'open'})
            self.assertIn('打开麦克风', result['message'])
            self.assertEqual(chat.ui_actions.get_nowait(), 'microphone-on')
            self.assertFalse(chat.mic_muted)
            chat.volume = 14
            chat.silent = False
            result = chat.invoke('desk_volume', {'action': 'up'})
            self.assertIn('24%', result['message'])
            self.assertEqual(chat.volume, 24)
            result = chat.invoke('desk_volume', {'action': 'set', 'value': 35})
            self.assertEqual(chat.volume, 35)
            self.assertIn('35%', result['message'])
            chat.invoke('desk_volume', {'action': 'mute'})
            self.assertTrue(chat.silent)
            chat.invoke('desk_volume', {'action': 'unmute'})
            self.assertFalse(chat.silent)
            self.assertIn('35%', chat.invoke('desk_volume', {'action': 'status'})['message'])
            with patch('desk.chat.ask', return_value={'message': '已打开记事本'}) as ask:
                self.assertEqual(chat.invoke('pc_open', {'app': '记事本'})['message'],
                                 '已打开记事本')
            ask.assert_called_once_with('open', app='记事本')
        finally:
            control.TOOLS, realtime.TOOLS = saved

    def test_drink_detector(self):
        from desk.core import DrinkDetector
        detector = DrinkDetector(hold=.8, cooldown=30)
        raised = person()
        raised.points[18:20] = [390, 275]
        cup = [(310,150,80,110)]
        times = (0, .4, .8, 1, 2, 30, 31, 31.4, 31.8)
        self.assertEqual([t for t in times if detector.update(t, [raised], cup)], [.8, 31.8])

    def test_drink_requires_cup_near_mouth(self):
        from desk.core import DrinkDetector
        body = person()
        body.points[18:20] = [390, 275]
        for boxes in ([], [(310,260,80,110)], [(5,150,80,110)]):
            detector = DrinkDetector()
            for n in range(15):
                self.assertFalse(detector.update(n*.4, [body], boxes))

    def test_drink_intermittent_detection(self):
        from desk.core import DrinkDetector
        body = person()
        body.points[18:20] = [390,275]
        detector = DrinkDetector()
        cup = [(310,150,80,110)]
        self.assertEqual([i for i in range(5) if detector.update(i*.35,[body],cup if i%2==0 else [])], [4])

    def test_preview_hand_and_bottle(self):
        from desk.core import DrinkDetector
        # Nose, shoulders and wrist mapped from each preview to camera pixels.
        for nose, shoulders, wrist, expected in (
            ([262,168], [455,265,245,231], [319,220], False),
            ([289,154], [453,251,249,228], [362,296], True),
            ([238,134], [437,236,250,219], [256,310], True),
            ([238,134], [437,236,250,219], [346,310], False),
            ([320,140], [420,220,220,220], [330,150], False),
        ):
            detector = DrinkDetector()
            body = person()
            body.points[:2] = nose
            body.points[10:14] = shoulders
            for n, pos in enumerate(([400,400], wrist, wrist, wrist, wrist, [400,400])):
                body.points[18:20] = pos
                self.assertEqual(detector.update(n*.4, [body], [(nose[0]-35,nose[1],100,140)]), expected and n == 3)

    def test_sinking_and_repeat(self):
        body = person(180)
        body.points[11] = body.points[13] = 260
        pair = feature([body])
        for i in range(5, 19):
            self.assertFalse(self.p.update(i, pair, allow_alert=False))
        self.assertTrue(self.p.update(19, pair))
        self.assertFalse(self.p.update(20, pair))
        self.assertIn('头肩下沉', self.p.status)
        self.assertNotIn('冷却', self.p.status)
        self.p.update(21, feature([person()]))
        self.assertEqual(self.p.status, '坐姿接近基准')
        self.p.calibrate(22)
        self.assertIsNone(self.p.next_reminder)

    def test_manual_timeout_disables_auto_calibration(self):
        posture = Posture()
        posture.calibrate(0)
        self.assertFalse(posture.update(20, (.4, 200)))
        self.assertEqual(posture.status, '校准超时，请重新校准')
        for i in range(20):
            self.assertFalse(posture.update(21 + i * 0.2, (.4, 200)))
        self.assertIsNone(posture.base)
        self.assertEqual(posture.status, '校准超时，请重新校准')


class WeatherTest(unittest.TestCase):
    def forecast(self):
        return dict(
            current=dict(time='2026-12-24T12:00', temperature_2m=22, weather_code=0),
            daily=dict(weather_code=[0, 61], temperature_2m_min=[10, 11],
                       temperature_2m_max=[22, 24], precipitation_probability_max=[0, 65]),
            hourly=dict(time=['2026-12-24T12:00', '2026-12-24T13:00', '2026-12-24T14:00',
                              '2026-12-24T15:00', '2026-12-24T16:00', '2026-12-24T17:00'],
                        precipitation_probability=[10, 60, 0, 0, 0, 0],
                        weather_code=[0, 61, 0, 0, 0, 0]))

    def test_auto_location_and_cache(self):
        from desk import weather as w
        place = dict(mode='auto', label='广东中山', city='中山', latitude=22.52, longitude=113.38)
        with patch.dict(w.CACHE, clear=True), \
                patch.object(w, 'resolve_china', return_value=None), \
                patch.object(w, 'current_location', return_value=place) as loc, \
                patch.object(w, 'get', return_value=self.forecast()) as api:
            result = w.weather(now=1000)
            self.assertIn('广东中山', result['message'])
            self.assertIn('今天晴', result['message'])
            self.assertIn('明天小雨', result['message'])
            self.assertTrue(result['rain'])
            self.assertTrue(result['cold'])
            self.assertEqual(w.weather(now=1001)['message'], result['message'])
            self.assertEqual(api.call_count, 1)
            self.assertEqual(loc.call_count, 2)

    def test_city_geocode(self):
        from desk import weather as w
        place = dict(label='广东茂名', city='茂名', latitude=21.66, longitude=110.9)
        with patch.dict(w.CACHE, clear=True), \
                patch.object(w, 'resolve_china', return_value=None), \
                patch.object(w, 'geocode', return_value=place) as geo, \
                patch.object(w, 'get', return_value=self.forecast()) as api:
            result = w.weather('茂名市', now=1000)
            self.assertEqual(result['city'], '广东茂名')
            self.assertEqual(geo.call_args.args[0], '茂名市')
            self.assertEqual(api.call_args.kwargs['latitude'], 21.66)

    def test_weather_unavailable(self):
        from desk import weather as w
        with patch.dict(w.CACHE, clear=True), \
                patch.object(w, 'resolve_china', return_value=None), \
                patch.object(w, 'current_location', return_value=None):
            self.assertIn('error', w.weather(now=1000))
        with patch.dict(w.CACHE, clear=True), \
                patch.object(w, 'resolve_china', return_value=None), \
                patch.object(w, 'current_location', return_value=dict(label='广东中山', latitude=22.5, longitude=113.3)), \
                patch.object(w, 'get', side_effect=TimeoutError):
            self.assertIn('error', w.weather(now=1000))

    def test_china_weather_changsha(self):
        from desk import weather as w
        info = dict(code='101250101', label='湖南长沙', city='长沙', station='长沙')
        today = w.datetime.now(w.TZ).strftime('%m/%d').lstrip('0')
        index_text = (
            'var cityDZ ={"weatherinfo":{"city":"长沙","temp":"5","tempn":"1",'
            '"weather":"小雨","fctime":"202612261100"}};'
            'var alarmDZ ={"w":[]};'
            'var dataSK ={"temp":"3.5","time":"11:00","WD":"西北风","WS":"3级",'
            '"aqi":"80","weather":"小雨"};'
            'var fc ={"f":[{"fa":"07","fb":"07","fc":"10","fd":"4","fi":"%s","fj":"今天"},'
            '{"fa":"00","fb":"00","fc":"7","fd":"0","fi":"12/27","fj":"星期日"}]};' % today)
        sk_text = ('var dataSK ={"temp":"3.5","time":"11:05","WD":"西北风","WS":"3级",'
                   '"aqi":"80","weather":"小雨"};')
        clock = w.datetime.now(w.TZ).strftime('%H:%M')
        sk_text = sk_text.replace('11:05', clock)
        with patch.dict(w.CACHE, clear=True), \
                patch.object(w, 'resolve_china', return_value=info) as resolve, \
                patch.object(w, 'get_text', side_effect=[index_text, sk_text]) as api:
            result = w.weather('湖南长沙', now=1000)
            self.assertEqual(result['city'], '湖南长沙')
            self.assertEqual(result['source'], '中国天气网')
            self.assertEqual(result['min'], 4)
            self.assertEqual(result['max'], 10)
            self.assertAlmostEqual(result['current_temp'], 3.5)
            self.assertIn('现在3.5℃', result['message'])
            self.assertIn('今天4到10℃', result['message'])
            self.assertIn('明天0到7℃', result['message'])
            self.assertTrue(result['rain'])
            self.assertTrue(result['cold'])
            self.assertEqual(resolve.call_args.args[0], '湖南长沙')
            self.assertTrue(api.call_args_list[0].args[0].startswith(w.WEATHER_INDEX))
            self.assertEqual(w.weather('湖南长沙', now=1001)['message'], result['message'])
            self.assertEqual(api.call_count, 2)

    def test_stale_china_weather_falls_back(self):
        from desk import weather as w
        info = dict(code='101250101', label='湖南长沙', city='长沙', station='长沙')
        old = (w.datetime.now(w.TZ) - __import__('datetime').timedelta(days=1)).strftime('%m/%d').lstrip('0')
        stale = ('var fc ={"f":[{"fa":"00","fb":"00","fc":"10","fd":"4","fi":"%s","fj":"今天"}]};' % old)
        with patch.dict(w.CACHE, clear=True), \
                patch.object(w, 'resolve_china', return_value=info), \
                patch.object(w, 'geocode', return_value=dict(label='湖南长沙', city='长沙',
                                                             latitude=28.2, longitude=112.9)), \
                patch.object(w, 'get_text', return_value=stale), \
                patch.object(w, 'get', return_value=self.forecast()) as api:
            result = w.weather('湖南长沙', now=1000)
        self.assertEqual(result['source'], 'Open-Meteo')
        self.assertEqual(api.call_args.args[0], w.FORECAST)

    def test_china_weather_rejects_stale_and_missing_observations(self):
        from desk import weather
        now = weather.datetime.now(weather.TZ)
        yesterday = now - weather.timedelta(days=1)
        index = ('var cityDZ={"weatherinfo":{"temp":"12"}};'
                 'var fc={"f":[{"fc":"12","fd":"10","fi":"%s"}]};' % now.strftime('%m/%d'))
        stale = 'var dataSK={"temp":"9","time":"%s","date":"%s月%s日"};' % (
            now.strftime('%H:%M'), yesterday.month, yesterday.day)
        for record in ('', stale, stale.replace('9"', '999"')):
            with self.subTest(record=record), patch.object(weather, 'get_text', side_effect=[index, record]):
                with self.assertRaisesRegex(ValueError, 'missing recent observation'):
                    weather.china_weather(dict(code='101250101'))

    def test_observation_at_midnight(self):
        from desk import weather
        now = weather.datetime(2026, 1, 1, 0, 5, tzinfo=weather.TZ)
        observed = weather.observation_time(dict(time='23:55', date='12月31日'), now)
        self.assertEqual(now - observed, weather.timedelta(minutes=10))
        with self.assertRaises(ValueError):
            weather.observation_time(dict(time='21:55', date='12月31日'), now)

    def test_other_city_does_not_replace_location(self):
        from desk import chat
        session = SimpleNamespace(location_label='广东中山', forecast='本地预报')
        with patch.object(chat, 'weather', return_value=dict(city='长沙', message='长沙天气')):
            result = chat.Chat.invoke(session, 'desk_weather', dict(city='长沙'))
        self.assertEqual(result['city'], '长沙')
        self.assertEqual(session.location_label, '广东中山')
        self.assertEqual(session.forecast, '本地预报')

    def test_wttr_backup_has_min_max(self):
        from desk import weather as w
        payload = dict(
            current_condition=[dict(weatherCode='113', temp_C='20',
                                    localObsDateTime='2026-12-25 10:00')],
            weather=[
                dict(date='2026-12-25', mintempC='10', maxtempC='22',
                     hourly=[dict(chanceofrain='10')]),
                dict(date='2026-12-26', mintempC='11', maxtempC='23',
                     hourly=[dict(chanceofrain='20')]),
            ])
        with patch.object(w, 'get', return_value=payload):
            result = w.backup('广东中山', 22.5, 113.3, '')
        self.assertEqual(result['min'], 10)
        self.assertEqual(result['max'], 22)
        self.assertEqual(result['current_temp'], 20)
        self.assertEqual(result['source'], 'wttr.in')


class DeskToolsTest(unittest.TestCase):
    def test_greeting_text(self):
        from desk.main import GREETING_INTRO, greeting_text
        text = greeting_text(dict(city='广东中山', min=14, max=18, rain=True, cold=False,
                                  rain_text='今天有雨，出门记得带伞'))
        self.assertTrue(text.startswith(GREETING_INTRO))
        self.assertIn('广东中山', text)
        self.assertIn('14到18度', text)
        local = greeting_text(dict(city='长沙', current_temp=7.2, min=-2.8, max=7.3))
        self.assertIn('现在气温7.2度，全天预报-2.8到7.3度', local)
        self.assertIn('带伞', text)
        self.assertEqual(greeting_text({}), GREETING_INTRO)
        self.assertEqual(greeting_text(dict(error='offline')), GREETING_INTRO)
        notes = [dict(text='交报告', remind_at='2026-12-25T15:00:00+08:00', status='pending'),
                 dict(text='每周例会', remind_at='2026-12-25T09:30:00+08:00', status='pending'),
                 dict(text='拿快递', remind_at='2026-12-25T18:00:00+08:00', status='pending'),
                 dict(text='第四条', remind_at='2026-12-25T20:00:00+08:00', status='pending'),
                 dict(text='已完成', remind_at='2026-12-25T08:00:00+08:00', status='done')]
        with_notes = greeting_text(dict(city='广东中山', min=14, max=18), notes)
        self.assertIn('注意：', with_notes)
        self.assertIn('15:00 交报告', with_notes)
        self.assertIn('09:30 每周例会', with_notes)
        self.assertIn('18:00 拿快递', with_notes)
        self.assertNotIn('第四条', with_notes)
        self.assertNotIn('已完成', with_notes)
        long_note = [dict(text='一二三四五六七八九十十一十二十三', remind_at='2026-12-25T10:00:00+08:00',
                          status='pending')]
        truncated = greeting_text({}, long_note)
        self.assertIn('注意：10:00 ', truncated)
        self.assertIn('…', truncated)
        self.assertNotIn('。，', truncated)
        self.assertEqual(greeting_text({}, []), GREETING_INTRO)

    def test_long_message_bubble_visible(self):
        from desk.main import draw_messages
        class Frame:
            def draw_circle(self, *args, **kwargs):
                pass
        labels = []
        messages = [dict(role='assistant', text='长' * 500, time='12:00')]
        draw_messages(Frame(), SimpleNamespace(scroll=0), 70, 468, [(0, 0, 0)] * 7,
                      lambda x, y, text, c=None, size=None: labels.append(text),
                      lambda *args: None, messages)
        self.assertTrue(labels)

    def test_avatar_page_has_no_transcript_text(self):
        from desk.main import _draw_chat_page

        class Frame:
            def draw_rect(self, *args, **kwargs):
                pass

            def draw_circle(self, *args, **kwargs):
                pass

            def draw_line(self, *args, **kwargs):
                pass

        labels = []
        ui = SimpleNamespace(
            colors=[(0, 0, 0)] * 10,
            chat=SimpleNamespace(active=lambda: False, status='语音关闭',
                                 error=None, until=0),
            tone=None,
            wake=SimpleNamespace(ready=True, enabled=True),
            notice='', until=0, notice_kind='info',
        )
        _draw_chat_page(
            Frame(), ui, 0, [(0, 0, 0)] * 10,
            lambda x, y, text, c=None, size=None: labels.append(text),
            (None, 0),
        )
        joined = ' '.join(labels)
        self.assertIn('艾米待命', joined)
        self.assertIn('你好艾米', joined)
        self.assertNotIn('语音消息', joined)

    def test_start_wake_passes_keyword(self):
        from concurrent.futures import ThreadPoolExecutor
        from desk import main as desk_main
        with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(1) as pool:
            ui = desk_main.Desk(Agenda(Path(tmp) / 'notes.json', 0), [], pool)
            seen = {}
            class FakeWake:
                def __init__(self, **kwargs):
                    seen.update(kwargs)
                    self.enabled = kwargs.get('enabled', True)
                def start(self):
                    pass
            with patch.object(desk_main, 'WakeController', FakeWake):
                ui.start_wake()
            self.assertEqual(seen.get('keyword'), 'ni3 hao3 ai4 mi3')

    def test_action_stability_and_missing(self):
        from desk.activity import Activity
        tracker = Activity()
        p = person()
        p.points[18:20] = [200, 80]
        tracker.update([p])
        self.assertEqual(tracker.update([p]), '举左手')
        self.assertTrue(tracker.present)
        p.points[20:22] = [440, 80]
        tracker.update([p])
        self.assertEqual(tracker.update([p]), '举双手')
        self.assertIn('2人', tracker.update([p, p]))
        self.assertEqual(tracker.update([]), '未检测到人')
        for _ in range(2):
            tracker.update([])
        self.assertFalse(tracker.present)

    def test_pc_allowlist(self):
        from desk.pc_agent import tool
        self.assertIn('GB', tool('status'))
        self.assertIn(':', tool('time'))
        with self.assertRaises(ValueError):
            tool('shell')
        with self.assertRaises(ValueError):
            tool('memo_read', {})
        with self.assertRaises(ValueError):
            tool('memo_add', {'task': ''})
        with patch('desk.pc_agent.subprocess.Popen') as popen:
            self.assertIn('已打开记事本', tool('open', {'app': '记事本'}))
        popen.assert_called_once()
        with patch('desk.pc_agent.webbrowser.open', return_value=True):
            self.assertIn('已打开浏览器', tool('open', {'app': '浏览器'}))
        with self.assertRaises(ValueError):
            tool('open', {'app': '命令提示符'})


class DeskMainHelpersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from desk.voice_runtime import control, realtime
        saved = (control.TOOLS, realtime.TOOLS)
        import desk.main  # noqa: F401  # importing chat overwrites the tool allowlist
        control.TOOLS, realtime.TOOLS = saved

    def test_panel_hit_matches_layout_centers(self):
        from desk.main import PANEL_W, PANEL_X, panel_hit, panel_layout
        layout = panel_layout()
        bx, bw = PANEL_X, PANEL_W
        for name in ('chat', 'memo', 'mute', 'camera', 'exit'):
            x = bx + bw // 2
            y = layout[name + '_y'] + layout[name + '_h'] // 2
            self.assertEqual(panel_hit(x, y, layout), name)
        vy = layout['volume_y'] + layout['volume_h'] // 2
        vw, vg = layout['volume_w'], layout['volume_gap']
        self.assertEqual(panel_hit(bx + vw // 2, vy, layout), 'vol-')
        self.assertEqual(panel_hit(bx + vw + vg + vw // 2, vy, layout), 'vol+')
        self.assertIsNone(panel_hit(0, 0, layout))
        self.assertIsNone(panel_hit(bx + bw + 1, layout['chat_y'] + 1, layout))
        self.assertIsNone(panel_hit(bx + bw // 2, layout['status_y'] + 10, layout))

    def test_camera_and_memo_button_hit(self):
        from desk.main import (CAM_BACK_X, CAM_BTN_H, CAM_BTN_W, CAM_BTN_Y,
                               CAM_CALIBRATE_X, MEMO_BACK, camera_page_hit,
                               memo_button_hit, rect_contains)
        cy = CAM_BTN_Y + CAM_BTN_H // 2
        self.assertEqual(camera_page_hit(CAM_CALIBRATE_X + CAM_BTN_W // 2, cy),
                         'calibrate')
        self.assertEqual(camera_page_hit(CAM_BACK_X + CAM_BTN_W // 2, cy), 'back')
        self.assertIsNone(camera_page_hit(10, cy))
        self.assertEqual(memo_button_hit(MEMO_BACK[0] + 1, MEMO_BACK[1] + 1), 'back')
        self.assertIsNone(memo_button_hit(0, 0))
        self.assertTrue(rect_contains((0, 0, 10, 10), 9, 9))
        self.assertFalse(rect_contains((0, 0, 10, 10), 10, 9))

    def test_history_page_and_hit(self):
        from desk.main import (HISTORY_BTN_H, HISTORY_BTN_W, HISTORY_BTN_Y,
                               HISTORY_NEXT_X, HISTORY_PREV_X, HISTORY_ROW_H,
                               HISTORY_TOP, history_hit, history_page_state)
        sessions = [{'id': 's%d' % i} for i in range(13)]
        first = history_page_state(sessions, 0)
        self.assertEqual((first['pages'], first['scroll'], first['count']), (3, 0, 13))
        self.assertEqual(first['page_text'], '1 / 3')
        self.assertFalse(first['prev_enabled'])
        self.assertTrue(first['next_enabled'])
        self.assertEqual([s['id'] for s in first['items']][:2], ['s0', 's1'])
        by = HISTORY_BTN_Y + HISTORY_BTN_H // 2
        self.assertIsNone(history_hit(HISTORY_PREV_X + HISTORY_BTN_W // 2, by,
                                      sessions, 0))
        self.assertEqual(history_hit(HISTORY_NEXT_X + HISTORY_BTN_W // 2, by,
                                     sessions, 0), 'next')
        row_y = HISTORY_TOP + HISTORY_ROW_H * 2 + 10
        self.assertEqual(history_hit(100, row_y, sessions, 0), ('select', 2))
        self.assertIsNone(history_hit(100, HISTORY_TOP + 49, sessions, 0))
        self.assertIsNone(history_hit(100, 20, sessions, 0))
        last = history_page_state(sessions, 99)
        self.assertEqual((last['pages'], last['scroll'], len(last['items'])), (3, 2, 1))
        self.assertEqual(last['page_text'], '3 / 3')
        self.assertTrue(last['prev_enabled'])
        self.assertFalse(last['next_enabled'])
        self.assertEqual(history_hit(100, HISTORY_TOP + 10, sessions, 2),
                         ('select', 12))
        empty = history_page_state([], 0)
        self.assertEqual(empty['page_text'], '0 / 0')
        self.assertFalse(empty['prev_enabled'])
        self.assertFalse(empty['next_enabled'])
        self.assertIsNone(history_hit(100, HISTORY_TOP + 10, [], 0))

    def test_layout_messages_bubbles(self):
        from desk.main import layout_messages
        messages = [
            {'role': 'assistant', 'text': '你好', 'time': '09:01'},
            {'role': 'user', 'text': '今天天气怎么样', 'time': '09:02'},
            {'role': 'assistant', 'text': '长' * 100},
        ]
        bubbles = layout_messages(messages, 0, 84, 470)
        self.assertEqual([b['role'] for b in bubbles],
                         ['assistant', 'user', 'assistant'])
        self.assertEqual([b['show_avatar'] for b in bubbles], [True, True, True])
        self.assertEqual([b['when'] for b in bubbles], ['09:01', '09:02', ''])
        self.assertTrue(all(96 <= b['width'] <= 372 for b in bubbles))
        self.assertEqual(bubbles[0]['x'], 50)
        self.assertEqual(bubbles[1]['x'], 468 - bubbles[1]['width'])
        self.assertEqual(bubbles[-1]['y'] + bubbles[-1]['height'], 470)
        for older, newer in zip(bubbles, bubbles[1:]):
            self.assertLessEqual(older['y'] + older['height'], newer['y'])
        same_role = layout_messages([
            {'role': 'assistant', 'text': '一'},
            {'role': 'assistant', 'text': '二'},
        ], 0, 84, 470)
        self.assertEqual([b['show_avatar'] for b in same_role], [True, False])
        scrolled = layout_messages(messages, 1, 84, 470)
        self.assertEqual(len(scrolled), 2)
        self.assertEqual(scrolled[-1]['lines'][0], '今天天气怎么样')
        many = [{'role': 'assistant', 'text': '行' * 500, 'time': '12:00'}
                for _ in range(10)]
        fitted = layout_messages(many, 0, 70, 200)
        self.assertTrue(fitted)
        self.assertGreaterEqual(fitted[0]['y'], 70)
        self.assertLessEqual(fitted[-1]['y'] + fitted[-1]['height'], 200)

    def test_weather_summary(self):
        from desk.main import weather_summary
        self.assertEqual(weather_summary(None), ('天气获取中', False))
        self.assertEqual(weather_summary({}), ('天气获取中', False))
        self.assertEqual(weather_summary({'error': 'x'}), ('天气不可用', False))
        self.assertEqual(weather_summary({'city': '广东中山', 'min': 14, 'max': 18}),
                         ('广东中山 14~18℃', True))
        self.assertEqual(weather_summary({'city': '广东中山', 'min': 6, 'max': 15,
                                          'current_temp': 11.4}), ('广东中山 11.4℃', True))
        self.assertEqual(weather_summary({'label': '非常长的城市名称',
                                          'min': 1.4, 'max': 2.6}),
                         ('非常长… 1~3℃', True))
        self.assertEqual(weather_summary({'city': '中山', 'min': 'bad', 'max': 2}),
                         ('天气不可用', False))

    def test_memo_alert_payload(self):
        from desk.main import due_alert_fallback, memo_alert_payload
        text, fallback = memo_alert_payload([{'kind': 'timer', 'text': '泡面'}])
        self.assertEqual((text, fallback), ('倒计时到了：泡面', '时间到了'))
        text, fallback = memo_alert_payload([
            {'kind': 'meeting', 'text': '例会'}, {'kind': 'note', 'text': '交报告'}])
        self.assertEqual((text, fallback),
                         ('会议提醒：例会；备忘录：交报告', '备忘录时间到了'))
        text, fallback = memo_alert_payload([{'text': '其他'}])
        self.assertEqual((text, fallback), ('备忘录：其他', '有新的提醒'))
        self.assertEqual(due_alert_fallback('该喝水了'), '该喝水了')
        self.assertEqual(due_alert_fallback('起来走走'), '休息一下')

    def test_user_facing_wording_always_uses_full_memo_name(self):
        root = Path(__file__).resolve().parents[1] / 'desk'
        for source in root.rglob('*.py'):
            text = source.read_text('utf8')
            self.assertNotRegex(text, '备忘(?!录)', str(source))


if __name__ == '__main__':
    unittest.main()
