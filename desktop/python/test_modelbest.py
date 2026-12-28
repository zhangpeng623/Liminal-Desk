import tempfile
import unittest
from unittest.mock import patch, Mock

if __package__:
    from . import server, modelbest
else:
    import server, modelbest


def tool(name, args='{}'):
    return 200, dict(tool_calls=[dict(function=dict(name=name, arguments=args))])


class CloudTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cam = Mock()
        self.cam.request.return_value = {'notes': []}
        self.s = server.Service(tmp.name, self.cam)
        self.addCleanup(self.s.close)
        self.s.mode = 'online'
        patcher = patch.object(modelbest,'post')
        self.send = patcher.start()
        self.addCleanup(patcher.stop)

    def ask(self, text, result):
        self.send.return_value = result
        state = self.s.dispatch(dict(action='chat', thread='a', text=text, modelKey='mock-secret'))
        self.assertNotIn('mock-secret',str(state))
        return state['threads'][0]['messages'][-1]['text']

    def test_alarm_and_offline(self):
        self.assertIn('已写入松果 CAM',self.ask('设置明天8点闹钟',tool('set_alarm')))
        self.assertIn('T08:00',self.cam.request.call_args.kwargs['remind_at'])
        self.s.mode = 'offline'
        self.assertIn('尚未连接',self.ask('设置明天8点闹钟',tool('set_alarm')))
        self.cam.request.assert_called_once()

    def test_polite_time_only_reminder(self):
        text = '能帮我设置明天早上八点的提醒吗'
        expected = modelbest.assistant.memo.parse_time('明天8点')
        for response in [(200, dict(content='我无法直接设置闹钟，请确认完整日期。')),
                         tool('set_alarm'), tool('add_memo', dict(task='提醒', when='今天九点'))]:
            self.cam.request.reset_mock()
            self.assertIn('已写入松果 CAM', self.ask(text, response))
            self.cam.request.assert_called_once_with('add', task='定时提醒', remind_at=expected)
        self.s.mode = 'offline'
        self.cam.request.reset_mock()
        self.assertIn('尚未连接', self.ask(text, (200, dict(content='请确认日期'))))
        self.cam.request.assert_not_called()

    def test_missed_tool_only_recovers_explicit_creates(self):
        prose = (200, dict(content='请提供日期'))
        for text, task in [('请帮我添加一条备忘录：整理材料', '整理材料'),
                           ('明天早上8点提醒我做早餐', '做早餐'),
                           ('可以帮我记一下，取快递吗？', '取快递')]:
            self.cam.request.reset_mock()
            self.assertIn('已记入', self.ask(text, prose))
            self.cam.request.assert_called_once()
            self.assertEqual(self.cam.request.call_args.kwargs['task'], task)
        self.cam.request.reset_mock()
        for text in ['不要设置明早八点的提醒', '你能设置提醒吗', '怎么添加备忘录',
                     '明天八点或九点提醒我开会', '明早八点左右提醒我开会',
                     '能帮我设置明天的提醒吗', '添加备忘录', '你是什么模型']:
            self.ask(text, prose)
        self.ask('能帮我设置明天早上八点的提醒吗', (401, None))
        self.cam.request.assert_not_called()

    def test_natural_reminders_validate_against_the_request(self):
        for text, name, task in [
            ('明天早上8点提示我做早餐','add_memo','做早餐'),
            ('明天早上8点提示我做早餐','set_alarm','做早餐'),
            ('做早餐这件事，明早八点叫我一下','add_memo','做早餐'),
            ('明早八点提醒我做早餐','add_memo','提醒我做早餐'),
        ]:
            self.cam.request.reset_mock()
            result = self.ask(text,tool(name,dict(task=task,when='今天九点')))
            self.assertIn('已记入',result)
            self.cam.request.assert_called_once()
            params = self.cam.request.call_args.kwargs
            self.assertEqual(params['task'],'做早餐')
            self.assertIn('T08:00',params['remind_at'])
            self.assertEqual(params['remind_at'][:10], modelbest.assistant.memo.parse_time('明天8点')[:10])
        self.ask('麻烦你半小时后通知我去取快递',tool('add_memo',dict(task='通知我去取快递')))
        self.assertEqual(self.cam.request.call_args.kwargs['task'],'去取快递')

    def test_ambiguous_negated_or_invented_reminders_do_not_write(self):
        for prompt in ['明天提示我做早餐','不要明天八点提示我做早餐','明早八点或九点提示我做早餐',
                       '明早八点提示我开会','明早八点左右提示我做早餐','怎么设置明早八点提示我做早餐']:
            self.ask(prompt,tool('add_memo',dict(task='做早餐',when='明天八点')))
        self.cam.request.assert_not_called()

    def test_no_key_no_fallback_no_history(self):
        for text in ('你好','今天天气怎么样','设置明天8点闹钟'):
            with self.assertRaisesRegex(ValueError,'配置 MiniCPM'):
                self.s.dispatch(dict(action='chat',thread='test',text=text))
        self.assertFalse(self.s.history.threads())
        self.send.assert_not_called()
        self.cam.request.assert_not_called()

    def test_verification_and_ordinary_questions(self):
        self.send.return_value = 401,None
        with self.assertRaisesRegex(ValueError,'401'):
            self.s.dispatch(dict(action='verifyModel',key='wrong'))
        self.send.return_value = 200,dict(content='你好')
        self.assertTrue(self.s.dispatch(dict(action='verifyModel',key='mock'))['verified'])
        self.assertFalse(self.s.history.threads())
        self.s.mode = 'offline'
        for text in ('你好','今天天气怎么样','谢谢','几点了'):
            self.assertEqual(self.ask(text,(200,dict(content='模型响应'))),'模型响应')
            self.assertEqual(self.send.call_args.args[1]['messages'][-1]['content'],text)
        self.assertEqual(self.send.call_count,6)

    def test_invalid_calls(self):
        for text,response in [('不要设置明天8点闹钟',tool('set_alarm')),
                              ('明天提醒我开会',tool('add_memo')),
                              ('设置明天8点闹钟',tool('add_memo')),
                              ('帮我记一下项目',tool('add_memo','{"task":"extra"}')),
                              ('打开浏览器',tool('open')),
                              ('你好',tool('log_work')),
                              ('设置明天8点闹钟',(200,dict(content='已设置好了'))),
                              ('你好',(401,None))]:
            self.assertNotIn('已设置',self.ask(text,response))
        self.cam.request.assert_not_called()

    def test_tools_no_history_upload(self):
        self.assertIn('已记入',self.ask('帮我记一下，私人材料',tool('add_memo')))
        self.cam.request.assert_called_once_with('add',task='私人材料',remind_at=None)
        self.assertIn('今日工作总结',self.ask('今天做了什么',tool('daily_summary')))
        self.assertEqual('你好',self.ask('嗨',(200,dict(content='你好'))))
        self.ask('继续',(200,dict(content='好的')))
        payload = str(self.send.call_args.args[1])
        self.assertIn('嗨',payload)
        self.assertNotIn('私人材料',payload)
        self.assertNotIn('今天做了什么',payload)

    def test_fallback_only_once(self):
        self.send.side_effect = [(400,None),(200,dict(content='{"tool":"set_alarm"}'))]
        self.assertIn('已写入',self.ask('设置明天8点闹钟',None))
        self.cam.request.assert_called_once()

    def test_retry_prediction_never_replays_write(self):
        self.send.side_effect = [TimeoutError(),tool('set_alarm',{})]
        self.assertIn('已写入',self.ask('设置明天8点闹钟',None))
        self.assertEqual(self.send.call_count,2)
        self.cam.request.assert_called_once()

    def test_empty_or_object_arguments(self):
        self.s.notes = []
        for args in (None, '', '  ', {}, '{}'):
            self.assertIn('没有待办', self.ask('查看备忘录有啥',tool('list_memos',args)))
        self.cam.request.assert_not_called()

    def test_malformed_response_distinct_from_timeout(self):
        self.send.side_effect = [tool('list_memos','{'),tool('list_memos','{'),
                                 TimeoutError(),TimeoutError()]
        self.assertIn('格式异常',self.ask('查看备忘录有啥',None))
        self.assertIn('超时',self.ask('查看备忘录有啥',None))
        self.cam.request.assert_not_called()

    def test_does_not_save_pasted_key(self):
        with self.assertRaises(ValueError):
            self.ask('sk-'+'a'*30, (200,dict(content='no')))
        self.assertEqual(self.s.history.threads(),[])
        self.send.assert_not_called()
