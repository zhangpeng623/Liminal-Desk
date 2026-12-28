import json
import tempfile
import unittest
from pathlib import Path

from desk import memo


class MemoTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'notes.json'

    def test_legacy_migration(self):
        self.path.write_text(json.dumps([
            '明天拿书', '  ',
            {'id': 'n-old', 'text': '旧定时', 'remind_at': '2026-12-25T15:00:00+08:00',
             'status': 'done', 'fired_at': '2026-12-25T15:00:00+08:00', 'kind': 'timer'},
            {'text': '坏字段', 'status': 'weird', 'kind': 'alarm', 'repeat': 'yearly', 'early_minutes': 999},
            {'text': '已过期', 'status': 'expired', 'repeat': 'daily', 'early_minutes': 5},
        ], ensure_ascii=False), 'utf8')
        notes = memo.load(self.path)
        self.assertEqual(len(notes), 4)
        self.assertEqual(notes[0]['text'], '明天拿书')
        self.assertEqual(notes[0]['status'], 'pending')
        self.assertIsNone(notes[0]['remind_at'])
        self.assertEqual(notes[0]['repeat'], 'none')
        self.assertEqual(notes[0]['early_minutes'], 0)
        self.assertEqual(notes[0]['kind'], 'note')
        self.assertEqual(notes[0]['source'], 'local')
        self.assertIsNone(notes[0]['external_id'])
        self.assertEqual(notes[1]['kind'], 'timer')
        self.assertEqual(notes[1]['source'], 'local')
        self.assertIsNone(notes[1]['external_id'])
        self.assertEqual(notes[1]['status'], 'done')
        self.assertEqual(notes[1]['repeat'], 'none')
        self.assertEqual(notes[1]['early_minutes'], 0)
        self.assertEqual(notes[2]['status'], 'pending')
        self.assertEqual(notes[2]['kind'], 'note')
        self.assertEqual(notes[2]['repeat'], 'none')
        self.assertEqual(notes[2]['early_minutes'], 0)
        self.assertEqual(notes[3]['status'], 'expired')
        self.assertEqual(notes[3]['repeat'], 'daily')
        self.assertEqual(notes[3]['early_minutes'], 5)

    def test_add_validation_and_time_normalization(self):
        with self.assertRaises(ValueError):
            memo.add(self.path, '')
        with self.assertRaises(ValueError):
            memo.add(self.path, 'x' * 101)
        with self.assertRaises(ValueError):
            memo.add(self.path, 'x', '明天下午')
        note, notes = memo.add(self.path, '交报告', '2026-12-25T07:00:00Z')
        self.assertEqual(note['remind_at'], '2026-12-25T15:00:00+08:00')
        self.assertEqual(note['status'], 'pending')
        self.assertEqual(len(notes), 1)
        self.assertEqual(memo.load(self.path)[0]['id'], note['id'])
        self.assertEqual(note['source'], 'local')
        self.assertIsNone(note['external_id'])

    def test_delete_removes_only_selected_note_and_its_reminder(self):
        first, _ = memo.add(self.path, '第一条', '2026-12-25T09:00:00+08:00')
        second, _ = memo.add(self.path, '第二条', '2026-12-25T10:00:00+08:00')
        removed, notes = memo.delete(self.path, first['id'])
        self.assertEqual(removed['id'], first['id'])
        self.assertEqual([note['id'] for note in notes], [second['id']])
        self.assertEqual([note['text'] for note in memo.load(self.path)], ['第二条'])
        hits, _ = memo.due(self.path, memo.stamp_of('2026-12-25T09:00:00+08:00'))
        self.assertEqual(hits, [])
        self.assertIsNone(memo.delete(self.path, 'missing')[0])
        with self.assertRaises(ValueError):
            memo.delete(self.path, '')

    def test_spoken_calendar_dates_are_real_reminders(self):
        now = memo.datetime(2026, 12, 26, 18, 0, tzinfo=memo.TZ).timestamp()
        cases = {
            '明天早上8点': '2026-12-27T08:00:00+08:00',
            '明天早上八点半': '2026-12-27T08:30:00+08:00',
            '明天下午3点': '2026-12-27T15:00:00+08:00',
            '后天晚上8点': '2026-12-28T20:00:00+08:00',
            '下周一上午9点': '2026-12-28T09:00:00+08:00',
            '12月27日8点': '2026-12-27T08:00:00+08:00',
            '今晚8点': '2026-12-26T20:00:00+08:00',
            '晚上12点': '2026-12-27T00:00:00+08:00',
            '8点': '2026-12-27T08:00:00+08:00',
        }
        for spoken, expected in cases.items():
            self.assertEqual(memo.parse_time(spoken, now), expected, spoken)
        for bad in ('明天下午', '今天早上8点', '25点', '13月1日8点'):
            with self.assertRaises(ValueError, msg=bad):
                memo.parse_time(bad, now)
        note, notes = memo.add(self.path, '开会', '明天早上8点', now=now)
        self.assertEqual(note['remind_at'], '2026-12-27T08:00:00+08:00')
        self.assertEqual(note['kind'], 'note')
        hits, _ = memo.due(self.path, memo.stamp_of(note['remind_at']))
        self.assertEqual([hit['text'] for hit in hits], ['开会'])

    def test_source_and_external_id_fields(self):
        note, notes = memo.add(self.path, '日历会议', '2026-12-25T15:00:00+08:00',
                               kind='meeting', source='calendar', external_id='ics:1:20261225T070000Z')
        self.assertEqual(note['source'], 'calendar')
        self.assertEqual(note['external_id'], 'ics:1:20261225T070000Z')
        loaded = memo.load(self.path)[0]
        self.assertEqual(loaded['source'], 'calendar')
        self.assertEqual(loaded['external_id'], 'ics:1:20261225T070000Z')
        with self.assertRaises(ValueError):
            memo.add(self.path, 'x', source='weird')
        with self.assertRaises(ValueError):
            memo.add(self.path, 'x', external_id='')
        with self.assertRaises(ValueError):
            memo.add(self.path, 'x', external_id=123)
        self.path.write_text(json.dumps([
            {'text': '坏来源', 'source': 'cloud', 'external_id': 42},
        ], ensure_ascii=False), 'utf8')
        legacy = memo.load(self.path)[0]
        self.assertEqual(legacy['source'], 'local')
        self.assertIsNone(legacy['external_id'])

    def test_upsert_by_external_id(self):
        first, notes = memo.upsert(self.path, '周会', 'ext-1', '2026-12-25T09:00:00+08:00',
                                   kind='meeting', early_minutes=10, source='calendar')
        self.assertEqual(len(notes), 1)
        self.assertEqual(first['source'], 'calendar')
        self.assertEqual(first['external_id'], 'ext-1')
        second, notes = memo.upsert(self.path, '周会（改）', 'ext-1', '2026-12-25T09:30:00+08:00',
                                    kind='meeting', early_minutes=5, source='calendar')
        self.assertEqual(len(notes), 1)
        self.assertEqual(second['id'], first['id'])
        self.assertEqual(second['text'], '周会（改）')
        self.assertEqual(second['remind_at'], '2026-12-25T09:30:00+08:00')
        self.assertEqual(second['early_minutes'], 5)
        self.assertEqual(second['created_at'], first['created_at'])
        other, notes = memo.upsert(self.path, '另一场', 'ext-2', '2026-12-25T10:00:00+08:00',
                                   kind='meeting')
        self.assertEqual(len(notes), 2)
        self.assertNotEqual(other['id'], first['id'])
        self.assertEqual(other['source'], 'local')
        for bad in (('', 'ext-3'), ('x' * 101, 'ext-3')):
            with self.assertRaises(ValueError):
                memo.upsert(self.path, bad[0], bad[1], '2026-12-25T09:00:00+08:00')
        for bad_external in (None, '', '   ', 42):
            with self.assertRaises(ValueError):
                memo.upsert(self.path, '会议', bad_external, '2026-12-25T09:00:00+08:00')
        with self.assertRaises(ValueError):
            memo.upsert(self.path, '会议', 'ext-3', kind='meeting')
        with self.assertRaises(ValueError):
            memo.upsert(self.path, '会议', 'ext-3', '2026-12-25T09:00:00+08:00', kind='meeting',
                        early_minutes=121)

    def test_cancel_missing_only_touches_future_calendar_notes(self):
        memo.upsert(self.path, '未来日历会', 'ext-future', '2026-12-26T10:00:00+08:00',
                    kind='meeting', source='calendar')
        memo.upsert(self.path, '过去日历会', 'ext-past', '2026-12-25T10:00:00+08:00',
                    kind='meeting', source='calendar')
        memo.add(self.path, '本地备忘', '2026-12-26T11:00:00+08:00')
        now = memo.stamp_of('2026-12-26T08:00:00+08:00')
        cancelled, notes = memo.cancel_missing(self.path, 'calendar', [], now_epoch=now)
        self.assertEqual([n['external_id'] for n in cancelled], ['ext-future'])
        by_text = {n['text']: n for n in notes}
        self.assertEqual(by_text['未来日历会']['status'], 'cancelled')
        self.assertEqual(by_text['过去日历会']['status'], 'pending')
        self.assertEqual(by_text['本地备忘']['status'], 'pending')

    def test_new_fields_default_and_validation(self):
        with self.assertRaises(ValueError):
            memo.add(self.path, 'x', repeat='yearly', remind_at='2026-12-25T15:00:00+08:00')
        with self.assertRaises(ValueError):
            memo.add(self.path, 'x', repeat='daily')
        with self.assertRaises(ValueError):
            memo.add(self.path, 'x', kind='meeting')
        with self.assertRaises(ValueError):
            memo.add(self.path, 'x', early_minutes=121)
        with self.assertRaises(ValueError):
            memo.add(self.path, 'x', early_minutes=-1)
        with self.assertRaises(ValueError):
            memo.add(self.path, 'x', early_minutes=True)
        with self.assertRaises(ValueError):
            memo.add(self.path, 'x', kind='alarm', remind_at='2026-12-25T15:00:00+08:00')
        note, _ = memo.add(self.path, '普通')
        self.assertEqual(note['repeat'], 'none')
        self.assertEqual(note['early_minutes'], 0)
        self.assertEqual(note['kind'], 'note')
        note, _ = memo.add(self.path, '晨会', '2026-12-25T09:00:00+08:00',
                           kind='meeting', repeat='weekdays', early_minutes=10)
        self.assertEqual(note['kind'], 'meeting')
        self.assertEqual(note['repeat'], 'weekdays')
        self.assertEqual(note['early_minutes'], 10)
        text = memo.describe(note)
        self.assertIn('提前10分钟', text)
        self.assertIn('工作日重复', text)

    def test_repeat_daily(self):
        note, _ = memo.add(self.path, '吃药', '2026-12-25T09:00:00+08:00', repeat='daily')
        when = memo.stamp_of(note['remind_at'])
        hits, notes = memo.due(self.path, when)
        self.assertEqual([h['text'] for h in hits], ['吃药'])
        self.assertEqual(hits[0]['remind_at'], '2026-12-25T09:00:00+08:00')
        self.assertEqual(notes[0]['remind_at'], '2026-12-26T09:00:00+08:00')
        self.assertIsNone(notes[0]['fired_at'])
        self.assertEqual(notes[0]['status'], 'pending')
        hits, notes = memo.due(self.path, memo.stamp_of('2026-12-26T09:00:00+08:00'))
        self.assertEqual(len(hits), 1)
        self.assertEqual(notes[0]['remind_at'], '2026-12-27T09:00:00+08:00')
        hits, notes = memo.due(self.path, memo.stamp_of('2026-12-27T09:00:00+08:00'))
        self.assertEqual(len(hits), 1)
        self.assertEqual(notes[0]['remind_at'], '2026-12-28T09:00:00+08:00')
        hits, notes = memo.due(self.path, memo.stamp_of('2026-12-30T09:00:00+08:00'))
        self.assertEqual(hits, [])
        self.assertEqual(notes[0]['status'], 'pending')
        self.assertEqual(notes[0]['remind_at'], '2026-12-31T09:00:00+08:00')

    def test_repeat_weekly_and_weekdays(self):
        note, _ = memo.add(self.path, '周会', '2026-12-25T09:00:00+08:00', repeat='weekly')
        when = memo.stamp_of(note['remind_at'])
        hits, notes = memo.due(self.path, when)
        self.assertEqual([h['text'] for h in hits], ['周会'])
        self.assertEqual(notes[0]['remind_at'], '2027-01-01T09:00:00+08:00')
        self.assertEqual(notes[0]['status'], 'pending')
        self.assertIsNone(notes[0]['fired_at'])
        note, _ = memo.add(self.path, '工作日提醒', '2026-12-25T09:00:00+08:00', repeat='weekdays')
        when = memo.stamp_of(note['remind_at'])
        hits, notes = memo.due(self.path, when)
        self.assertEqual([h['text'] for h in hits], ['工作日提醒'])
        self.assertEqual(notes[-1]['remind_at'], '2026-12-28T09:00:00+08:00')
        self.assertEqual(notes[-1]['status'], 'pending')

    def test_early_minutes(self):
        note, _ = memo.add(self.path, '开会', '2026-12-25T15:00:00+08:00',
                           kind='meeting', early_minutes=10)
        when = memo.stamp_of(note['remind_at'])
        hits, notes = memo.due(self.path, when - 601)
        self.assertEqual(hits, [])
        self.assertIsNone(notes[0]['fired_at'])
        hits, notes = memo.due(self.path, when - 600)
        self.assertEqual([h['id'] for h in hits], [note['id']])
        self.assertIsNotNone(notes[0]['fired_at'])
        self.assertIn('提前', memo.describe(notes[0]))

    def test_expired_after_24_hours(self):
        note, _ = memo.add(self.path, '旧提醒', '2026-12-25T15:00:00+08:00')
        when = memo.stamp_of(note['remind_at'])
        hits, notes = memo.due(self.path, when + 86401)
        self.assertEqual(hits, [])
        self.assertEqual(notes[0]['status'], 'expired')
        self.assertIsNotNone(notes[0]['fired_at'])
        self.assertIn('已过期', memo.describe(notes[0]))
        hits, _ = memo.due(self.path, when + 86402)
        self.assertEqual(hits, [])

    def test_not_expired_at_exactly_24_hours(self):
        note, _ = memo.add(self.path, '边界', '2026-12-25T15:00:00+08:00')
        when = memo.stamp_of(note['remind_at'])
        hits, notes = memo.due(self.path, when + 86400)
        self.assertEqual([h['id'] for h in hits], [note['id']])
        self.assertEqual(notes[0]['status'], 'pending')

    def test_snooze(self):
        note, _ = memo.add(self.path, '吃药', '2026-12-25T09:00:00+08:00',
                           repeat='daily', early_minutes=15)
        now = memo.stamp_of('2026-12-25T08:00:00+08:00')
        moved, notes = memo.snooze(self.path, note['id'], 20, now=now)
        self.assertEqual(moved['remind_at'], '2026-12-25T08:20:00+08:00')
        self.assertIsNone(moved['fired_at'])
        self.assertEqual(moved['early_minutes'], 0)
        self.assertEqual(moved['repeat'], 'daily')
        self.assertEqual(moved['status'], 'pending')
        self.assertEqual(notes[0]['remind_at'], '2026-12-25T08:20:00+08:00')
        self.assertEqual(memo.load(self.path)[0]['remind_at'], '2026-12-25T08:20:00+08:00')
        missing, _ = memo.snooze(self.path, 'missing', 5, now=now)
        self.assertIsNone(missing)
        for bad in (0, 241, 1.5, True, '10', None):
            with self.assertRaises(ValueError):
                memo.snooze(self.path, note['id'], bad, now=now)
        memo.done(self.path, note['id'])
        self.assertIsNone(memo.snooze(self.path, note['id'], 5, now=now)[0])

    def test_today(self):
        memo.add(self.path, '早会', '2026-12-26T08:00:00+08:00', kind='meeting')
        memo.add(self.path, '午饭', '2026-12-26T12:30:00+08:00')
        memo.add(self.path, '明天', '2026-12-27T08:00:00+08:00')
        memo.add(self.path, '没时间')
        done, _ = memo.add(self.path, '已完成', '2026-12-26T09:00:00+08:00')
        memo.done(self.path, done['id'])
        fired, _ = memo.add(self.path, '已提醒', '2026-12-26T07:00:00+08:00')
        memo.due(self.path, memo.stamp_of(fired['remind_at']))
        memo.add(self.path, '跨时区', '2026-12-25T16:30:00Z')
        now = memo.stamp_of('2026-12-26T15:00:00+08:00')
        items = memo.today(self.path, now)
        self.assertEqual([n['text'] for n in items], ['跨时区', '早会', '午饭'])

    def test_due_fires_once_and_done(self):
        note, _ = memo.add(self.path, '开会', '2026-12-25T15:00:00+08:00')
        when = memo.stamp_of(note['remind_at'])
        hits, notes = memo.due(self.path, when - 1)
        self.assertEqual(hits, [])
        self.assertIsNone(notes[0]['fired_at'])
        hits, notes = memo.due(self.path, when)
        self.assertEqual([h['id'] for h in hits], [note['id']])
        self.assertIsNotNone(notes[0]['fired_at'])
        hits, _ = memo.due(self.path, when + 60)
        self.assertEqual(hits, [])
        done, notes = memo.done(self.path, note['id'])
        self.assertEqual(done['status'], 'done')
        self.assertIn('✓', memo.describe(done))
        self.assertIn('12-25 15:00', memo.describe(done))

    def test_recent_and_cli(self):
        memo.add(self.path, '一')
        memo.add(self.path, '二')
        self.assertEqual([n['text'] for n in memo.recent(self.path, 1)], ['二'])
        import io
        from contextlib import redirect_stdout
        out = io.StringIO()
        with redirect_stdout(out):
            code = memo.main(['--path', str(self.path), 'add', '三', '--remind-at', '2026-12-25T15:00:00+08:00', '--json'])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())['text'], '三')
        out = io.StringIO()
        with redirect_stdout(out):
            memo.main(['--path', str(self.path), 'list', '--json'])
        self.assertEqual(len(json.loads(out.getvalue())), 3)


if __name__ == '__main__':
    unittest.main()
