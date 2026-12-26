import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from desk import calendar_sync, memo
from desk.core import Agenda


def event(uid, summary, dtstart, extra=''):
    return (
        'BEGIN:VEVENT\n'
        'UID:%s\n'
        'SUMMARY:%s\n'
        'DTSTART:%s\n'
        '%s'
        'END:VEVENT\n' % (uid, summary, dtstart, extra)
    )


def calendar(*events):
    return 'BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Desk Test//EN\n' + ''.join(events) + 'END:VCALENDAR\n'


class CalendarSyncTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.ics = self.dir / 'calendar.ics'
        self.notes = self.dir / 'notes.json'
        self.now = '2026-12-26T08:00:00+08:00'

    def write(self, text):
        self.ics.write_text(text, 'utf8')

    def test_basic_event_folding_escape_and_utc(self):
        body = (
            'BEGIN:VEVENT\n'
            'UID:basic-1@test\n'
            'SUMMARY:项目评审\\, 第一轮\n'
            ' 继续讨论\n'
            'DTSTART:20261226T010000Z\n'
            'DTEND:20261226T020000Z\n'
            'BEGIN:VALARM\n'
            'ACTION:DISPLAY\n'
            'TRIGGER:-PT10M\n'
            'END:VALARM\n'
            'END:VEVENT\n'
        )
        self.write(calendar(body))
        result = calendar_sync.sync(self.ics, now=self.now)
        self.assertNotIn('error', result)
        self.assertEqual(result['imported'], 1)
        self.assertEqual(result['skipped'], 0)
        notes = memo.load(self.notes)
        self.assertEqual(len(notes), 1)
        note = notes[0]
        self.assertEqual(note['text'], '项目评审, 第一轮继续讨论')
        self.assertEqual(note['remind_at'], '2026-12-26T09:00:00+08:00')
        self.assertEqual(note['kind'], 'meeting')
        self.assertEqual(note['repeat'], 'none')
        self.assertEqual(note['early_minutes'], 10)
        self.assertEqual(note['source'], 'calendar')
        self.assertIn('basic-1@test', note['external_id'])
        self.assertEqual(note['status'], 'pending')

    def test_timezone_and_floating_defaults_to_shanghai(self):
        body = (
            event('tz-1', '上海时区', '20261226T100000', '') +
            event('tz-2', '浮动时间', '20261226T110000', '') +
            event('tz-3', 'UTC 时间', '20261226T040000Z', '')
        )
        body = body.replace('DTSTART:20261226T100000', 'DTSTART;TZID=Asia/Shanghai:20261226T100000')
        self.write(calendar(body))
        result = calendar_sync.sync(self.ics, now=self.now)
        self.assertEqual(result['imported'], 3)
        notes = {note['text']: note for note in memo.load(self.notes)}
        self.assertEqual(notes['上海时区']['remind_at'], '2026-12-26T10:00:00+08:00')
        self.assertEqual(notes['浮动时间']['remind_at'], '2026-12-26T11:00:00+08:00')
        self.assertEqual(notes['UTC 时间']['remind_at'], '2026-12-26T12:00:00+08:00')

    def test_rrule_daily_interval_count(self):
        extra = 'RRULE:FREQ=DAILY;INTERVAL=2;COUNT=3\n'
        self.write(calendar(event('daily-1', '双日站会', '20261226T090000', extra)))
        result = calendar_sync.sync(self.ics, now=self.now, horizon_days=30)
        self.assertEqual(result['imported'], 3)
        notes = sorted(memo.load(self.notes), key=lambda n: n['remind_at'])
        self.assertEqual([n['remind_at'] for n in notes],
                         ['2026-12-26T09:00:00+08:00',
                          '2026-12-28T09:00:00+08:00',
                          '2026-12-30T09:00:00+08:00'])
        self.assertEqual(len({n['external_id'] for n in notes}), 3)

    def test_rrule_weekly_byday_and_until(self):
        extra = 'RRULE:FREQ=WEEKLY;INTERVAL=1;BYDAY=MO,WE;UNTIL=20270106T020000Z\n'
        self.write(calendar(event('weekly-1', '周会', '20261228T093000', extra)))
        result = calendar_sync.sync(self.ics, now=self.now, horizon_days=30)
        self.assertEqual(result['imported'], 4)
        notes = sorted(memo.load(self.notes), key=lambda n: n['remind_at'])
        self.assertEqual([n['remind_at'] for n in notes],
                         ['2026-12-28T09:30:00+08:00',
                          '2026-12-30T09:30:00+08:00',
                          '2027-01-04T09:30:00+08:00',
                          '2027-01-06T09:30:00+08:00'])

    def test_old_count_series_not_missed(self):
        daily = event('old-daily', '老每日站会', '20230101T090000',
                      'RRULE:FREQ=DAILY;COUNT=2000\n')
        weekly = event('old-weekly', '老周会', '20200106T090000',
                       'RRULE:FREQ=WEEKLY;COUNT=1000\n')
        self.write(calendar(daily + weekly))
        result = calendar_sync.sync(self.ics, now=self.now, horizon_days=30)
        self.assertNotIn('error', result)
        self.assertGreaterEqual(result['imported'], 2)
        notes = memo.load(self.notes)
        daily_notes = sorted(n['remind_at'] for n in notes if n['text'] == '老每日站会')
        weekly_notes = sorted(n['remind_at'] for n in notes if n['text'] == '老周会')
        self.assertEqual(daily_notes[0], '2026-12-26T09:00:00+08:00')
        self.assertEqual(weekly_notes[0], '2026-12-28T09:00:00+08:00')

    def test_snoozed_calendar_note_preserved_on_resync(self):
        self.write(calendar(event('snooze-1', '延后会议', '20261226T100000', '')))
        calendar_sync.sync(self.ics, now=self.now)
        note = memo.load(self.notes)[0]
        snooze_at = memo.stamp_of('2026-12-26T09:50:00+08:00')
        moved, _ = memo.snooze(self.notes, note['id'], 15, now=snooze_at)
        self.assertEqual(moved['remind_at'], '2026-12-26T10:05:00+08:00')
        self.assertIsNotNone(moved['snoozed_at'])
        again = calendar_sync.sync(self.ics, now='2026-12-26T09:51:00+08:00')
        self.assertEqual((again['imported'], again['updated'], again['unchanged']), (0, 0, 1))
        kept = memo.load(self.notes)[0]
        self.assertEqual(kept['remind_at'], '2026-12-26T10:05:00+08:00')
        self.assertEqual(kept['status'], 'pending')
        after = calendar_sync.sync(self.ics, now='2026-12-26T10:10:00+08:00')
        self.assertEqual(after['cancelled'], 0)
        self.assertEqual(memo.load(self.notes)[0]['status'], 'pending')

    def test_valarm_early_and_default(self):
        alarm_long = (
            'BEGIN:VALARM\nTRIGGER:-PT1H30M\nEND:VALARM\n'
        )
        body = (
            event('alarm-1', '长提醒', '20261226T140000', alarm_long) +
            event('alarm-2', '默认提醒', '20261226T150000', '')
        )
        self.write(calendar(body))
        result = calendar_sync.sync(self.ics, now=self.now)
        self.assertEqual(result['imported'], 2)
        notes = {note['text']: note for note in memo.load(self.notes)}
        self.assertEqual(notes['长提醒']['early_minutes'], 90)
        self.assertEqual(notes['默认提醒']['early_minutes'], 10)

    def test_repeat_sync_is_idempotent_and_updates(self):
        self.write(calendar(event('idem-1', '评审', '20261226T100000', '')))
        first = calendar_sync.sync(self.ics, now=self.now)
        self.assertEqual((first['imported'], first['updated'], first['unchanged']), (1, 0, 0))
        note_id = memo.load(self.notes)[0]['id']
        second = calendar_sync.sync(self.ics, now=self.now)
        self.assertEqual((second['imported'], second['updated'], second['unchanged']), (0, 0, 1))
        self.assertEqual(len(memo.load(self.notes)), 1)
        self.write(calendar(event('idem-1', '评审改期标题', '20261226T100000', '')))
        third = calendar_sync.sync(self.ics, now=self.now)
        self.assertEqual((third['imported'], third['updated'], third['unchanged']), (0, 1, 0))
        notes = memo.load(self.notes)
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]['id'], note_id)
        self.assertEqual(notes[0]['text'], '评审改期标题')

    def test_removed_event_cancelled_but_local_note_kept(self):
        self.write(calendar(event('gone-1', '被删会议', '20261226T100000', '')))
        calendar_sync.sync(self.ics, now=self.now)
        local, _ = memo.add(self.notes, '本地备忘', '2026-12-26T11:00:00+08:00')
        self.write(calendar())
        result = calendar_sync.sync(self.ics, now=self.now)
        self.assertEqual(result['cancelled'], 1)
        notes = {note['text']: note for note in memo.load(self.notes)}
        self.assertEqual(notes['被删会议']['status'], 'cancelled')
        self.assertEqual(notes['本地备忘']['status'], 'pending')
        self.assertEqual(notes['本地备忘']['id'], local['id'])

    def test_invalid_and_out_of_range_events_skipped(self):
        body = (
            event('bad-1', '坏时间', 'not-a-time', '') +
            event('past-1', '过去的会', '20261225T090000', '') +
            event('future-1', '未来的会', '20261227T090000', '')
        )
        self.write(calendar(body))
        result = calendar_sync.sync(self.ics, now=self.now)
        self.assertEqual(result['imported'], 1)
        self.assertEqual(result['skipped'], 2)
        self.assertEqual(result['parse_errors'], 1)
        self.assertEqual(result['out_of_range'], 1)
        self.assertEqual([n['text'] for n in memo.load(self.notes)], ['未来的会'])

    def test_missing_file_returns_error(self):
        result = calendar_sync.sync(self.dir / 'missing.ics', now=self.now)
        self.assertIn('error', result)
        self.assertEqual(result['imported'], 0)
        self.assertFalse(self.notes.exists())

    def test_cli_json_and_error_code(self):
        self.write(calendar(event('cli-1', '命令行会议', '20261226T100000', '')))
        out = io.StringIO()
        with redirect_stdout(out):
            code = calendar_sync.main(['--path', str(self.ics), '--memo-path', str(self.notes),
                                       '--now', self.now, '--json'])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload['imported'], 1)
        self.assertIn('导入 1 条', payload['message'])
        out = io.StringIO()
        with redirect_stdout(out):
            code = calendar_sync.main(['--path', str(self.dir / 'none.ics'),
                                       '--memo-path', str(self.notes), '--json'])
        self.assertEqual(code, 1)
        self.assertIn('error', json.loads(out.getvalue()))

    def test_default_memo_path_is_sibling(self):
        self.write(calendar(event('sib-1', '同目录会议', '20261226T100000', '')))
        result = calendar_sync.sync(self.ics, now=self.now)
        self.assertEqual(result['imported'], 1)
        self.assertTrue(self.notes.exists())

    def test_memo_upsert_deduplicates_by_external_id(self):
        note, notes = memo.upsert(self.notes, '会议 A', 'ext-1', '2026-12-26T10:00:00+08:00',
                                  kind='meeting', early_minutes=10, source='calendar')
        self.assertEqual(len(notes), 1)
        updated, notes = memo.upsert(self.notes, '会议 B', 'ext-1', '2026-12-26T10:30:00+08:00',
                                     kind='meeting', early_minutes=5, source='calendar')
        self.assertEqual(len(notes), 1)
        self.assertEqual(updated['id'], note['id'])
        self.assertEqual(updated['text'], '会议 B')
        self.assertEqual(updated['remind_at'], '2026-12-26T10:30:00+08:00')
        self.assertEqual(updated['early_minutes'], 5)
        self.assertEqual(memo.load(self.notes)[0]['text'], '会议 B')


class DeskCalendarToolTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.ics = self.dir / 'calendar.ics'
        self.notes = self.dir / 'notes.json'
        self.now = '2026-12-26T08:00:00+08:00'

    def test_desk_calendar_imports_meetings_and_memo_due_fires(self):
        self.ics.write_text(calendar(
            event('tool-1', '工具会议', '20261226T100000',
                  'BEGIN:VALARM\nTRIGGER:-PT10M\nEND:VALARM\n')), 'utf8')
        agenda = Agenda(self.notes, 0)
        fixed_now = datetime.fromisoformat(self.now)
        with patch.object(calendar_sync, '_coerce_now', return_value=fixed_now):
            result = agenda.invoke('desk_calendar', {'path': str(self.ics)})
        self.assertNotIn('error', result)
        self.assertIn('导入 1 条', result['message'])
        self.assertEqual(result['imported'], 1)
        self.assertEqual(agenda.notes[0]['kind'], 'meeting')
        self.assertEqual(agenda.notes[0]['source'], 'calendar')
        when = memo.stamp_of('2026-12-26T10:00:00+08:00')
        self.assertEqual(agenda.memo_due(when - 601), [])
        hits = agenda.memo_due(when - 600)
        self.assertEqual([hit['text'] for hit in hits], ['工具会议'])

    def test_desk_calendar_default_path(self):
        self.ics.write_text(calendar(event('tool-2', '默认路径会议', '20261226T110000', '')), 'utf8')
        agenda = Agenda(self.notes, 0)
        fixed_now = datetime.fromisoformat(self.now)
        with patch.object(calendar_sync, 'DEFAULT_PATH', self.ics), \
                patch.object(calendar_sync, '_coerce_now', return_value=fixed_now):
            result = agenda.invoke('desk_calendar', {})
        self.assertNotIn('error', result)
        self.assertEqual(result['imported'], 1)

    def test_desk_calendar_error_paths(self):
        agenda = Agenda(self.notes, 0)
        self.assertIn('error', agenda.invoke('desk_calendar', {'path': str(self.dir / 'missing.ics')}))
        self.assertIn('error', agenda.invoke('desk_calendar', {'path': 123}))
        self.assertIn('error', agenda.invoke('desk_calendar', {'path': '   '}))
        self.assertIn('error', agenda.invoke('desk_calendar', {'extra': 'x'}))
        self.assertIn('error', agenda.invoke('desk_calendar', 'bad'))
        self.assertIn('error', agenda.invoke('desk_calendar', None))


if __name__ == '__main__':
    unittest.main()
