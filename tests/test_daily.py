import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from desk import daily, memo


TODAY = memo.stamp_of('2026-12-27T00:00:00+08:00')


class DailyTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / 'notes.json'

    def test_complete_once_and_keep_original_date(self):
        item, _ = memo.add(self.path, '试运行', now=TODAY - 120)
        memo.done(self.path, item['id'], now=TODAY)
        memo.done(self.path, item['id'], now=TODAY + 86400)
        notes = memo.load(self.path)
        self.assertEqual(notes[0]['completed_at'], '2026-12-27T00:00:00+08:00')
        report = daily.report(notes, now=TODAY + 3600)
        self.assertEqual(report['created'], 0)
        self.assertEqual(report['completed_titles'], ['试运行'])
        self.assertEqual(daily.report(notes, now=TODAY + 86400)['completed'], 0)
        memo.delete(self.path, item['id'])
        self.assertEqual(daily.report(memo.load(self.path), now=TODAY)['completed'], 0)

    def test_direct_work_log_is_atomic_and_cannot_set_reminders(self):
        with patch.object(memo, 'save', wraps=memo.save) as save:
            note, _ = memo.add(self.path, '完成开发', completed=True, now=TODAY)
            save.assert_called_once()
        self.assertEqual(note['status'], 'done')
        self.assertEqual(note['completed_at'], note['created_at'])
        report = daily.report(memo.load(self.path), now=TODAY)
        self.assertEqual((report['created'], report['completed'], report['pending']), (1, 1, 0))
        for args in [dict(remind_at=memo.now_iso(TODAY)), dict(kind='meeting'),
                     dict(kind='timer'), dict(repeat='weekly'), dict(early_minutes=10)]:
            with self.assertRaises(ValueError):
                memo.add(self.path, '不该记录', completed=True, **args)
        self.assertEqual(len(memo.load(self.path)), 1)

    def test_unknown_legacy_completion_is_never_assumed_today(self):
        memo.save(self.path, [dict(id='old', text='旧记录', status='done',
                                   created_at=memo.now_iso(TODAY), fired_at=memo.now_iso(TODAY))])
        item, notes = memo.done(self.path, 'old', now=TODAY)
        self.assertIsNone(item['completed_at'])
        self.assertEqual(daily.report(notes, now=TODAY)['completed'], 0)

    def test_deadlines_are_distinct_from_creation_notification_and_completion(self):
        memo.add(self.path, '机密A', memo.now_iso(TODAY), now=TODAY - 3)
        memo.add(self.path, '机密B', memo.now_iso(TODAY + 86400), now=TODAY)
        memo.add(self.path, '倒计时', memo.now_iso(TODAY), now=TODAY, kind='timer')
        memo.add(self.path, '无期限', now=TODAY)
        _, notes = memo.due(self.path, TODAY + 1)
        notes += [
            dict(id='utc', text='机密C', status='done', completed_at='2026-12-26T16:01:01Z'),
            dict(id='bad', text='损坏', status='done', completed_at='oops'),
            dict(id='skip', text='取消', status='cancelled', created_at=memo.now_iso(TODAY)),
        ]
        result = daily.report(notes + notes, now=TODAY + 62)
        self.assertEqual(result['date'], '2026-12-27')
        self.assertEqual(result['completed_titles'], ['机密C'])
        self.assertEqual(result['completed'], 1)
        self.assertEqual(result['created'], 2)
        self.assertEqual(result['pending'], 3)
        self.assertEqual(result['pending_today'], 1)
        self.assertEqual(result['pending_titles'], ['机密A'])
        self.assertNotIn('机密', result['summary'])
        self.assertIn('优先', result['summary'])
        self.assertIsNone(result['presence_seconds'])
        self.assertIsNone(result['drinks'])
        self.assertIsNone(result['posture_alerts'])

    def test_no_opt_in_no_files_and_no_counts(self):
        tracker = daily.Tracker(self.root)
        tracker.sample(True, drink=True, now=TODAY)
        tracker.flush(now=TODAY)
        self.assertIsNone(tracker.snapshot(now=TODAY))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_ignore_ambiguous_and_offline_and_count_only_observed_seconds(self):
        tracker = daily.Tracker(self.root)
        tracker.sample(True, enabled=True, now=TODAY)
        tracker.sample(True, enabled=True, now=TODAY + 2, drink=True)
        for offset, unknown in enumerate([False, None, 2], start=3):
            tracker.sample(unknown, enabled=True, drink=True, posture=True, now=TODAY + offset)
        tracker.sample(True, enabled=True, now=TODAY + 6, posture=True)
        tracker.sample(True, enabled=True, now=TODAY + 8)
        tracker.sample(True, enabled=True, now=TODAY + 3600)
        stats = tracker.snapshot(now=TODAY + 3600)
        self.assertEqual(stats, dict(date='2026-12-27', presence_seconds=4,
                                     drinks=1, posture_alerts=1))
        summary = daily.report([], stats, now=TODAY + 3600)['summary']
        self.assertIn('在座不到1分钟', summary)
        self.assertNotIn('专注', summary)
        self.assertIn('1次饮水动作', summary)

    def test_checkpoint_rate_restart_and_midnight(self):
        tracker = daily.Tracker(self.root)
        with patch.object(tracker, '_write', wraps=tracker._write) as write:
            for second in range(120):
                tracker.sample(True, enabled=True, now=TODAY + second)
            self.assertEqual(write.call_count, 2)
        self.assertEqual(daily.read_stats(self.root, TODAY + 119)['presence_seconds'], 60)
        tracker.flush(TODAY + 119)
        persisted = json.loads(tracker.path.read_text('utf8'))
        self.assertEqual(set(persisted), {'date', 'presence_seconds', 'drinks', 'posture_alerts'})
        tracker = daily.Tracker(self.root)
        tracker.sample(True, enabled=True, now=TODAY + 86399)
        self.assertEqual(tracker.snapshot(TODAY + 86399)['presence_seconds'], 119)
        self.assertEqual(daily.read_stats(self.root, TODAY + 86400)['presence_seconds'], 0)
        tracker.sample(True, enabled=True, now=TODAY + 86400)
        self.assertEqual(tracker.snapshot(TODAY + 86400)['presence_seconds'], 0)
        self.assertEqual(json.loads(tracker.path.read_text('utf8'))['date'], '2026-12-28')

    def test_external_clear_is_respected_by_snapshot_shutdown_and_next_sample(self):
        tracker = daily.Tracker(self.root)
        for operation in ('snapshot', 'flush', 'sample'):
            tracker.sample(True, enabled=True, now=TODAY, drink=True)
            daily.clear_stats(self.root)
            if operation == 'snapshot':
                self.assertIsNone(tracker.snapshot(TODAY))
            elif operation == 'sample':
                tracker.sample(True, enabled=True, now=TODAY + 2)
                self.assertEqual(tracker.snapshot(TODAY + 2)['presence_seconds'], 0)
            tracker.flush(TODAY + 2)
            self.assertEqual(daily.read_stats(self.root, TODAY + 2)['drinks'], 0)

    def test_persisted_opt_out_blocks_stale_enabled_flag(self):
        allowed = True
        tracker = daily.Tracker(self.root, allowed=lambda: allowed)
        tracker.sample(True, enabled=True, drink=True, now=TODAY)
        allowed = False
        tracker.flush(TODAY)
        self.assertIsNone(tracker.snapshot(TODAY))
        daily.clear_stats(self.root)
        tracker.sample(True, enabled=True, drink=True, now=TODAY + 62)
        self.assertFalse(tracker.path.exists())


if __name__ == '__main__':
    unittest.main()
