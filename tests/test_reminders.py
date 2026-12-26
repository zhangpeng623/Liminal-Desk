import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from desk import reminders


class ReminderTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'settings.json'

    def test_settings_defaults_validation_and_save(self):
        settings = reminders.Settings(self.path)
        self.assertEqual(settings.data['water_minutes'], 45)
        self.path.write_text('{"water_minutes": 30, "walk_minutes": 1, "voice_enabled": "yes", "quiet_start": "25:00"}', 'utf8')
        settings = reminders.Settings(self.path)
        self.assertEqual(settings.data['water_minutes'], 30)
        self.assertEqual(settings.data['walk_minutes'], 1)
        self.assertIs(settings.data['voice_enabled'], True)
        self.assertEqual(settings.data['quiet_start'], '22:30')
        self.path.write_text('{"water_minutes": 0}', 'utf8')
        self.assertEqual(reminders.Settings(self.path).data['water_minutes'], 45)
        settings.data['walk_minutes'] = 90
        settings.save()
        self.assertEqual(reminders.Settings(self.path).data['walk_minutes'], 90)

    def test_quiet_overnight(self):
        settings = dict(quiet_start='22:30', quiet_end='07:30')
        at = lambda hour, minute=0: datetime(2026, 12, 24, hour, minute, tzinfo=reminders.TZ).timestamp()
        self.assertTrue(reminders.quiet(at(23), settings))
        self.assertTrue(reminders.quiet(at(7, 29), settings))
        self.assertFalse(reminders.quiet(at(7, 30), settings))
        self.assertFalse(reminders.quiet(at(12), settings))
        self.assertFalse(reminders.quiet(at(22), settings))
        self.assertFalse(reminders.quiet(at(12), dict(quiet_start='00:00', quiet_end='00:00')))

    def test_wake_keyword_validation(self):
        self.assertEqual(reminders.DEFAULTS['wake_keyword'], 'ni3 hao3 ai4 mi3')
        self.path.write_text('{"wake_keyword": "xiao3 ai4 tong2 xue2"}', 'utf8')
        self.assertEqual(reminders.Settings(self.path).data['wake_keyword'], 'xiao3 ai4 tong2 xue2')
        for bad in ('Hello', '你好', '', 'ni3!', 'x' * 81, 123, None):
            self.path.write_text(json.dumps({'wake_keyword': bad}), 'utf8')
            self.assertEqual(reminders.Settings(self.path).data['wake_keyword'], 'ni3 hao3 ai4 mi3')

    def test_weather_alert_once_per_day(self):
        state = reminders.ReminderState()
        noon = datetime(2026, 12, 24, 12, tzinfo=reminders.TZ).timestamp()
        data = dict(rain=True, cold=True, rain_text='带伞', cold_text='添衣')
        first = reminders.weather_alert(data, noon, state)
        self.assertEqual(first, '带伞；添衣')
        self.assertEqual(reminders.weather_alert(data, noon + 60, state), '')
        next_day = datetime(2026, 12, 25, 12, tzinfo=reminders.TZ).timestamp()
        self.assertEqual(reminders.weather_alert(data, next_day, state), '带伞；添衣')
        self.assertEqual(reminders.weather_alert(dict(error='x'), next_day, state), '')

    def test_extra_rate_limit(self):
        settings = dict(quiet_start='22:30', quiet_end='07:30', proactive_min_gap_minutes=20, proactive_daily_max=2)
        state = reminders.ReminderState()
        noon = datetime(2026, 12, 24, 12, tzinfo=reminders.TZ).timestamp()
        self.assertTrue(state.allow_extra(noon, settings))
        state.record_extra(noon, settings)
        self.assertFalse(state.allow_extra(noon + 60, settings))
        self.assertTrue(state.allow_extra(noon + 1200, settings))
        state.record_extra(noon + 1200, settings)
        self.assertFalse(state.allow_extra(noon + 3600, settings))
        self.assertTrue(state.allow_extra(noon + 86400, settings))


if __name__ == '__main__':
    unittest.main()
