import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from desk import desktop_api, memo
from desktop.python.assistant import chat


class AssistantTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        clock = patch('time.time', return_value=memo.stamp_of('2026-12-27T14:30:00+08:00'))
        clock.start()
        self.addCleanup(clock.stop)

    def ask(self, text):
        answer = chat(self.directory, text)
        self.assertEqual(set(answer), {'text', 'memo'})
        self.assertIsInstance(answer['memo'], bool)
        return answer

    def snapshot(self):
        return desktop_api.handle(self.directory, {'action': 'snapshot'})

    def test_reads_and_writes_share_memo_directory(self):
        self.assertIn('没有待办', self.ask('查看备忘录')['text'])
        self.assertTrue(self.ask('艾米，请帮我记一下，整理演示资料。')['memo'])
        desktop_api.handle(self.directory, {'action': 'add', 'task': '检查同步'})
        self.assertIn('1. 检查同步', self.ask('看看我的待办')['text'])
        self.ask('把第一条备忘录标记为完成')
        self.assertEqual(self.snapshot()['notes'][0]['status'], 'done')
        self.assertNotIn('检查同步', self.ask('查看备忘录')['text'])
        self.ask('补记成果，录制视频')
        result = self.ask('艾米，帮我总结今天的工作')['text']
        self.assertIn('完成了2项', result)
        self.assertIn('录制视频', result)
        self.assertIn('检查同步', result)

    def test_appointments_are_real_records_in_beijing_time(self):
        examples = [
            ('帮我记一下，明天下午三点开会', '开会', '2026-12-28T15:00'),
            ('提醒我明天上午十点半交材料', '交材料', '2026-12-28T10:30'),
            ('10 分钟后提醒我喝水', '喝水', '2026-12-27T14:40'),
            ('今天 16:00 提醒我整理桌面', '整理桌面', '2026-12-27T16:00'),
        ]
        for prompt, task, stamp in examples:
            with self.subTest(prompt=prompt):
                self.assertIn('不会响铃', self.ask(prompt)['text'])
                note = self.snapshot()['notes'][0]
                self.assertEqual(note['text'], task)
                self.assertEqual(note['remind_at'][:16], stamp)

    def test_invalid_or_unrelated_requests_never_mutate_data(self):
        self.ask('添加一条备忘录：测试用例')
        before = self.snapshot()
        for prompt in ('你好', '备忘录', '清空备忘录', '新建聊天', '记一下', '帮我记一下' + '字'*101,
                       '明天25点提醒我交材料', '今天三点提醒我打电话', '提醒我喝水',
                       '把第八条标记为完成', '不要提醒我了', '请查询天气'):
            self.ask(prompt)
        self.assertEqual(before, self.snapshot())

    def test_markdown_in_memo_is_data(self):
        title = '![示意图](https://example.invalid/image.png)'
        self.ask('帮我记下' + title)
        self.assertEqual(self.snapshot()['notes'][0]['text'], title)
        self.assertNotIn('![', self.ask('查看备忘录')['text'])

    def test_completion_requires_an_explicit_command(self):
        self.ask('帮我记一下，整理资料')
        self.ask('帮我记一下，确认投影')
        for prompt in ('不要完成第一条', '没有完成第2条', '如何完成第一条备忘录'):
            self.ask(prompt)
        self.assertEqual(self.snapshot()['report']['completed'], 0)
        self.assertIn('整理资料', self.ask('帮我完成第 2 项待办事项')['text'])
        self.assertIn('确认投影', self.ask('第一条完成了')['text'])
        self.assertEqual(self.snapshot()['report']['completed'], 2)
