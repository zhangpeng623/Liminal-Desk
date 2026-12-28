import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

if __package__:
    from .history import History
else:
    from history import History


def event(eid, stamp, kind='start', mid='', text='', thread='cam-1'):
    return dict(id=eid, thread=thread, kind=kind, message=mid, text=text, time=stamp)


class HistoryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name) / 'workspace'
        self.history = History(self.directory)
        self.addCleanup(lambda: self.history.close())

    def reopen(self):
        self.history.close()
        self.history = History(self.directory)

    def test_pc_thread_order_rename_memo_and_relaunch(self):
        h = self.history
        with patch('time.time', side_effect=[1, 2, 3]):
            first = h.append('pc1', 'user', '你好\n艾米')
            h.append('pc2', 'user', '最近任务')
            second = h.append('pc1', 'assistant', '这是备忘录。', memo=True)
        self.assertEqual([t['title'] for t in h.threads()], ['你好 艾米', '最近任务'])
        h.rename('pc1', ' 手动命名 ')
        self.reopen()
        item = self.history.threads()[0]
        self.assertEqual(item, dict(id='pc1', title='手动命名', source='pc', messages=[
            dict(id=first, role='user', text='你好\n艾米', memo=False),
            dict(id=second, role='assistant', text='这是备忘录。', memo=True)]))
        self.history.remove('pc2')
        self.assertEqual(len(self.history.threads()), 1)

    def test_delayed_user_transcript_keeps_position_without_switching(self):
        h = self.history
        events = [event('s', 1), event('a', 2, 'user', 'q', '语音消息'),
                  event('b', 3, 'assistant', 'r', '你好！')]
        self.assertEqual(h.ingest(events), 'cam-1')
        self.assertEqual(h.ingest([event('s2', 4, thread='cam-2')]), 'cam-2')
        update = event('c', 5, 'user', 'q', '你好艾米')
        self.assertIsNone(h.ingest(events + [update, update]))
        newest, earlier = h.threads()
        self.assertEqual(newest['id'], 'cam-2')
        self.assertFalse(newest['messages'])
        self.assertEqual(earlier['source'], 'cam')
        self.assertEqual(earlier['title'], '你好艾米')
        self.assertEqual([m['text'] for m in earlier['messages']], ['你好艾米', '你好！'])
        h.rename('cam-1', '保持标题')
        self.reopen()
        self.assertIsNone(self.history.ingest(events + [update, event('d', 6, 'user', 'q', '最终稿')]))
        self.assertIsNone(self.history.ingest([event('old', 2.5, 'user', 'q', '旧稿')]))
        original = self.history.threads()[1]
        self.assertEqual(original['title'], '保持标题')
        self.assertEqual(original['messages'][0]['text'], '最终稿')

    def test_tombstone_blocks_replay_and_new_events_after_relaunch(self):
        records = [event('s', 1), event('u', 2, 'user', 'a', '删除内容')]
        self.history.ingest(records)
        self.history.remove('cam-1')
        self.reopen()
        records.append(event('new', 3, 'assistant', 'b', '延迟消息'))
        self.assertIsNone(self.history.ingest(records))
        self.assertEqual(self.history.threads(), [])
        with self.assertRaises(ValueError):
            self.history.append('cam-1', 'user', '延迟回答')

    def test_partial_offline_history_and_mixed_sources(self):
        h = self.history
        events = [event('start2', 10, thread='cam-2'),
                  event('q', 4, 'user', 'i', '问题'),
                  event('r', 4, 'assistant', 'j', '回答')]
        self.assertEqual(h.ingest(events), 'cam-2')
        self.assertIsNone(h.ingest([event('late-start', 1)]))
        h.append('cam-1', 'user', '电脑追问')
        first = h.threads()[0]
        self.assertEqual(first['source'], 'cam')
        self.assertEqual([m['text'] for m in first['messages']], ['问题', '回答', '电脑追问'])
        h.append('pc', 'user', '电脑会话')
        self.assertIsNone(h.ingest([event('collision', 3, 'assistant', 'a', '设备', 'pc')]))
        self.assertEqual(len(h.threads()[0]['messages']), 1)

    def test_bad_data_isolated_and_unknown_ids_not_consumed(self):
        h = self.history
        invalid = [None, {}, event('a', float('nan')), event('a', True),
                   event('a', 0, 'invalid'), event('a', 1, 'user', None)]
        self.assertIsNone(h.ingest(invalid))
        self.assertFalse(h.threads())
        self.assertEqual(h.ingest([event('a', 1)]), 'cam-1')
        for args in [('', 'user', 'a'), ('t', 'other', 'b'), ('t', 'assistant', '')]:
            with self.assertRaises(ValueError):
                h.append(*args)
        with self.assertRaises(ValueError):
            h.rename('cam-1', ' ')

    def test_all_messages_retained_across_repeated_parallel_sync(self):
        batch = [event(str(i), i, 'user', 'm' + str(i), '问题' + str(i)) for i in range(160)]
        with ThreadPoolExecutor(3) as pool:
            ids = list(pool.map(self.history.ingest, [batch] * 3))
        self.assertEqual(ids.count('cam-1'), 1)
        self.reopen()
        self.assertEqual(len(self.history.threads()[0]['messages']), 160)
        self.assertIsNone(self.history.ingest(batch))
