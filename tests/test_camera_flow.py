import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch, call

from desk.core import Agenda, feature
from desk.main import (Desk, CAL_OPEN, CAL_MOVE, CAL_DONE, GREETING_INTRO,
                       greeting_followup_text)


class CameraFlow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ui = Desk(Agenda(Path(temp.name) / 'notes.json', 0), [], Mock())
        self.ui.enabled = self.ui.camera_ready = True
        self.ui.alert = Mock()
        self.normal = (.5, 200, 0., 0., 220)
        for name, value in [('desk.main.quiet', False), ('builtins.print', None)]:
            ctx = patch(name, return_value=value)
            ctx.start()
            self.addCleanup(ctx.stop)

    def test_long_transcript_scrolls_without_losing_the_end(self):
        ui = self.ui
        text = '测试' * 249 + '结尾'
        ui.add_message('user', text)
        pages = ui.current_messages()
        self.assertEqual(len(pages), 3)
        self.assertEqual(''.join(page['text'].replace('\n', '') for page in pages), text)
        ui.scroll_by(2)
        self.assertEqual(ui.scroll, 2)
        self.assertEqual(ui.sessions[0]['messages'][-1]['text'], text)

    def test_timer_during_chat(self):
        ui = self.ui
        ui.camera_ready = False
        ui.chat.active = Mock(return_value=True)
        with patch('time.time', return_value=1000.75):
            result = ui.chat.invoke('desk_timer', {'seconds': 30, 'label': '喝水'})
            self.assertEqual(result, {'message': '好的，30秒后提醒你喝水'})
            ui.chat.invoke('desk_note', {'task': '普通备忘', 'remind_at': ui.agenda.notes[-1]['remind_at']})
        with patch('time.time', return_value=1030.75):
            self.assertEqual(ui.agenda.memo_due(1030.74), [])
            ui.tick(31, None, fresh_pose=False)
            ui.tick(32, None, fresh_pose=False)
        self.assertEqual(ui.alert.call_count, 2)
        ui.alert.assert_called_with(31, '倒计时到了：喝水', sound=True, speak=True,
                                    fallback='时间到了', interrupt=True)
        self.assertEqual([note['text'] for note in ui.agenda.memo_due(1032)], ['普通备忘'])

    def test_timer_fires_without_camera_presence(self):
        ui = self.ui
        ui.camera_ready = True
        ui.tracker.present = False
        with patch('time.time', return_value=1000.75):
            ui.chat.invoke('desk_timer', {'seconds': 30, 'label': '喝水'})
        with patch('time.time', return_value=1030.75):
            ui.tick(31, None, fresh_pose=False)
        self.assertEqual(ui.alert.call_count, 1)
        self.assertIn('倒计时到了', ui.alert.call_args.args[1])

    def test_camera_close_and_open_actions_change_real_state(self):
        ui = self.ui
        ui.camera_page = True
        ui.apply_ui_action('camera-off', 10)
        self.assertTrue(ui.camera_disabled)
        self.assertFalse(ui.camera_page)
        self.assertFalse(ui.enabled)
        self.assertEqual(ui.activity, '摄像头已关闭')
        ui.apply_ui_action('camera-on', 11)
        self.assertFalse(ui.camera_disabled)
        self.assertTrue(ui.camera_page)

    def test_microphone_close_disables_wake_and_releases_after_reply(self):
        ui = self.ui
        ui.wake = None
        ui.enabled = False
        ui.next_memo_check = 999
        ui.next_agenda_check = 999
        ui.chat.active = Mock(return_value=True)
        ui.chat.toggle = Mock()
        ui.chat.reply_count = 5
        ui.apply_ui_action('microphone-off', 10)
        self.assertTrue(ui.microphone_disabled)
        self.assertTrue(ui.chat.mic_muted)
        self.assertFalse(ui.chat.microphone_enabled)
        ui.chat.toggle.assert_not_called()
        ui.chat.reply_count = 6
        ui.tick(11, None, fresh_pose=False)
        ui.chat.toggle.assert_called_once()
        ui.apply_ui_action('microphone-on', 12)
        self.assertFalse(ui.microphone_disabled)
        self.assertFalse(ui.chat.mic_muted)
        self.assertTrue(ui.chat.microphone_enabled)

    def test_due_walk_reminder_speaks_when_user_is_present(self):
        ui = self.ui
        ui.enabled = False
        ui.tracker.present = True
        ui.was_present = True
        ui.next_memo_check = 999
        ui.next_agenda_check = 0
        ui.agenda.water = 99999
        ui.agenda.walk = 10
        ui.alert.reset_mock()
        ui.tick(11, None, fresh_pose=False)
        ui.alert.assert_called()
        self.assertIn('起来走走', ui.alert.call_args.args[1])
        self.assertEqual(ui.agenda.walk, 11 + ui.agenda.move)

    def test_alert_interrupts_chat_and_resumes_after_playback(self):
        from concurrent.futures import Future
        ui = self.ui
        ui.chat.silent = False
        ui.chat.volume = 20
        ui.chat.active = Mock(return_value=True)
        ui.chat.toggle = Mock()
        Desk.alert(ui, 10, '倒计时到了：喝水', sound=True, speak=True, interrupt=True)
        ui.chat.toggle.assert_called_once_with()
        self.assertEqual(ui.pending_audio, [('倒计时到了：喝水', True, None)])
        ui.chat.active = Mock(return_value=False)
        played = Future()
        played.set_result(True)
        ui.pool.submit.return_value = played
        ui.tick(11, None, fresh_pose=False)
        ui.tick(12, None, fresh_pose=False)
        self.assertEqual(ui.chat.toggle.call_count, 2)

    def frames(self, start, count, pair, people=()):
        for n in range(count):
            self.ui.update_vision(start+n*.4, pair, people, True, False)

    def test_first_frame_page_return_reopen_reconnect(self):
        ui = self.ui
        ui.camera_opened(0, reconnect=True)
        ui.tap(580, 180, 1)
        self.assertTrue(ui.camera_page)
        self.assertEqual(ui.pose.start, 4)
        self.frames(0, 16, self.normal)
        self.assertEqual(ui.pose.base, (.5, 200))
        self.assertEqual(ui.alert.call_args_list, [
            call(0, CAL_OPEN, True, True, kind='info'),
            call(6, CAL_DONE, True, True, kind='success')])
        ui.tap(550, 28, 7)
        self.assertFalse(ui.camera_page)
        ui.tap(580, 180, 8)
        self.assertIsNone(ui.pose.base)
        self.frames(8, 16, self.normal)
        self.assertEqual(ui.alert.call_count, 4)
        ui.camera_opened(15, reconnect=True)
        self.assertIsNone(ui.pose.base)
        self.frames(15, 55, None)
        self.assertFalse(ui.pose.base)
        self.frames(38, 10, self.normal)
        self.assertEqual(ui.alert.call_count, 6)

    def test_main_loop_first_frame_even_with_touch_fault(self):
        from desk import main as app
        import sys
        maix = Mock()
        maix.app.need_exit.side_effect = [False]*20 + [True]
        maix.touchscreen.TouchScreen.return_value.read.side_effect = OSError('touch')
        pts = [320,120]+[0]*8+[420,220,220,220]+[0]*20
        maix.nn.YOLO11.return_value.detect.return_value = [SimpleNamespace(points=pts)]
        ui = self.ui
        ui.enabled = ui.camera_ready = False
        ui.start_weather = ui.start_wake = ui.start_greeting = ui.start_pc_watch = Mock()
        ui.chat.prefetch = Mock()
        ui.view.edges = Mock(return_value=None)
        ui.cups.boxes = Mock(return_value=[])
        ui.next_memo_check = 999
        clock = Mock()
        clock.monotonic.side_effect = lambda: 100 + .4*clock.sleep.call_count
        clock.time.return_value = 0
        with patch.dict(sys.modules, maix=maix), patch.object(app, 'time', clock), \
                patch.object(app, 'Desk', return_value=ui), patch.object(app, 'Agenda'), \
                patch.object(app, 'CalibrationControl'), patch.object(app, 'draw'):
            app.main()
        self.assertEqual(ui.pose.base, (.5, 200))
        self.assertEqual(ui.alert.call_args_list, [])
        self.assertEqual(maix.display.Display.return_value.show.call_count, 20)

    def test_two_stage_greeting_weather_waits_and_is_not_duplicated(self):
        ui = self.ui
        ui.enabled = False
        ui.next_memo_check = 999
        ui.next_agenda_check = 0
        ui.weather_data = dict(city='广东中山', current_temp=7.2, min=5, max=12,
                               cold=True, cold_text='天气渐冷，注意添衣')
        weather = greeting_followup_text(ui.weather_data)
        ui.greeting_ready = GREETING_INTRO
        ui.calibration_silent = True
        ui.pose.calibrating = True
        ui.alert = Mock()
        with patch('desk.main.quiet', return_value=False):
            ui.tick(1, None, fresh_pose=False)
        ui.alert.assert_called_once()
        self.assertEqual(ui.alert.call_args.args[1], GREETING_INTRO)
        ui.alert.reset_mock()
        ui.followup_greeting = weather
        ui.followup_greeting_ready = True
        with patch('desk.main.quiet', return_value=False):
            ui.tick(2, None, fresh_pose=False)
            ui.tick(100, None, fresh_pose=False)
        ui.alert.assert_called_once()
        self.assertEqual(ui.alert.call_args.args[1], weather)

    def test_start_greeting_publishes_intro_without_waiting_for_weather(self):
        ui = self.ui
        ui.weather_data = {}
        with patch('desk.main.threading.Thread') as thread:
            ui.start_greeting()
        self.assertEqual(ui.greeting_ready, GREETING_INTRO)
        thread.assert_called_once()

    def test_angle_change_then_slump_then_recovery(self):
        ui = self.ui
        ui.tap(580, 180, 0)
        self.frames(0, 16, self.normal)
        side = (.5, 200, -.45, 0., 220)
        self.frames(7, 5, side)
        self.frames(9, 4, self.normal)
        self.assertEqual(ui.alert.call_count, 2)
        self.frames(11, 28, side)
        self.assertEqual([c.args[1] for c in ui.alert.call_args_list],
                         [CAL_OPEN, CAL_DONE, CAL_MOVE, CAL_DONE])
        self.assertEqual(ui.pose.angle, (-.45, 0.))
        sunk = (.5, 200, -.45, 0., 242)
        self.frames(23, 32, sunk)
        self.assertEqual(ui.alert.call_count, 5)
        self.frames(36, 10, side)
        self.frames(40, 32, sunk)
        self.assertEqual(ui.alert.call_count, 6)

    def test_drinking_does_not_change_baseline_or_trigger_posture(self):
        ui = self.ui
        ui.camera_opened(0)
        pts = [266,92]+[0]*8+[499,204,272,228]+[0]*4+[153,380,380,385]+[0]*12
        people = [SimpleNamespace(points=pts)]
        ui.vessels = [(64,117,247,172)]
        self.frames(0, 20, feature(people), people)
        self.assertIsNone(ui.pose.base)
        ui.vessels = []
        self.frames(8, 14, self.normal)
        self.assertEqual(ui.pose.base, (.5, 200))
        ui.vessels = [(64,117,247,172)]
        self.frames(32, 100, feature(people), people)
        self.assertEqual(ui.pose.angle, (0., 0.))
        self.assertAlmostEqual(ui.agenda.water, 32.8+ui.agenda.interval)
        self.assertEqual(ui.alert.call_count, 4)

    def test_manual_calibration_is_not_overwritten_on_page_entry(self):
        ui = self.ui
        ui.start_calibration(0)
        ui.tap(580, 180, 1)
        self.assertEqual(ui.pose.start, 2)
        self.frames(0, 11, self.normal)
        self.assertEqual(ui.pose.base, (.5, 200))
        self.assertEqual(ui.alert.call_count, 1)

    def test_preview_restarts_stale_background_calibration(self):
        ui = self.ui
        ui.camera_opened(0, reconnect=True)
        self.frames(0, 55, None)
        ui.tap(580, 180, 23)
        self.assertEqual(ui.pose.start, 27)
        self.assertTrue(ui.pose.calibrating)
        self.frames(23, 16, self.normal)
        self.assertEqual(ui.pose.base, (.5, 200))
        self.assertEqual([c.args[1] for c in ui.alert.call_args_list],
                         [CAL_OPEN, CAL_OPEN, CAL_DONE])

    def test_slumping_sideways_does_not_replace_baseline(self):
        ui = self.ui
        ui.camera_opened(0)
        self.frames(0, 16, self.normal)
        self.frames(7, 35, (.42, 200, -.38, 0., 242))
        self.assertEqual(ui.pose.shoulder, 220)
        self.assertEqual(ui.pose.angle, (0., 0.))
        self.assertEqual(ui.alert.call_count, 3)
        self.assertIn('头肩下沉', ui.pose.status)
        ui.moved = True
        self.frames(22, 1, (.42, 200, -.38, 0., 242))
        self.assertEqual(ui.alert.call_args.args[1], CAL_MOVE)

    def test_unrelated_cup_boxes_do_not_combine(self):
        pts = [300,150]+[0]*8+[400,240,200,240]+[0]*4+[293,270,0,0]+[0]*12
        people = [SimpleNamespace(points=pts)]
        for i in range(8):
            boxes = [(209 if i%2 else 304,170,80,100)]
            self.assertFalse(self.ui.drink.update(i*.4, people, boxes))
        self.assertEqual(len(self.ui.drink.hits), 1)
