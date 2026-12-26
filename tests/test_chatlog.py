import tempfile
import unittest
from pathlib import Path

from desk import chatlog


class ChatLogTest(unittest.TestCase):
    def test_late_turn_only_updates_its_own_message(self):
        original, current = chatlog.new_session(), chatlog.new_session()
        sessions = [current, original]
        chatlog.add_message(sessions, original['id'], 'user', '语音消息', turn=1)
        chatlog.add_message(sessions, original['id'], 'user', '语音消息', turn=2)
        chatlog.add_message(sessions, current['id'], 'user', '语音消息', turn=3)
        chatlog.update_user_text(sessions, current['id'], '第一条发言', turn=1)
        self.assertEqual([item['text'] for item in original['messages']], ['第一条发言', '语音消息'])
        self.assertEqual(current['messages'][0]['text'], '语音消息')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'chat.json'

    def test_append_load_and_cap(self):
        messages = []
        messages = chatlog.append(self.path, messages, 'user', '语音消息')
        messages = chatlog.append(self.path, messages, 'assistant', '你好，我是艾米', now=100)
        loaded = chatlog.load(self.path)
        self.assertEqual([m['role'] for m in loaded], ['user', 'assistant'])
        self.assertEqual(loaded[1]['text'], '你好，我是艾米')
        self.assertRegex(loaded[1]['time'], r'^\d\d:\d\d$')
        self.assertEqual(chatlog.append(self.path, messages, 'assistant', '   '), messages)
        self.assertEqual(chatlog.append(self.path, messages, 'system', 'x'), messages)
        for i in range(70):
            messages = chatlog.append(self.path, messages, 'user', 'm%d' % i)
        self.assertEqual(len(messages), chatlog.MAX_MESSAGES)
        self.assertEqual(chatlog.load(self.path)[-1]['text'], 'm69')

    def test_broken_file_is_empty(self):
        self.path.write_text('{bad', 'utf8')
        self.assertEqual(chatlog.load(self.path), [])
        self.path.write_text('{"a": 1}', 'utf8')
        self.assertEqual(chatlog.load(self.path), [])

    def test_sessions_create_add_and_title(self):
        path = self.path.with_name('sessions.json')
        sessions = [chatlog.new_session(now=100)]
        sid = sessions[0]['id']
        sessions = chatlog.add_message(sessions, sid, 'user', '语音消息')
        self.assertEqual(sessions[0]['title'], '新会话')
        sessions = chatlog.update_user_text(sessions, sid, '湖南长沙今天天气')
        self.assertEqual(sessions[0]['messages'][-1]['text'], '湖南长沙今天天气')
        self.assertEqual(sessions[0]['title'], '湖南长沙今天天气')
        sessions = chatlog.add_message(sessions, sid, 'assistant', '今天4到10度')
        chatlog.save_sessions(path, sessions)
        loaded = chatlog.load_sessions(path)
        self.assertEqual(len(loaded), 1)
        self.assertEqual([m['role'] for m in loaded[0]['messages']], ['user', 'assistant'])
        self.assertEqual(loaded[0]['title'], '湖南长沙今天天气')
        sessions = chatlog.add_message(sessions, sid, 'user', '那明天呢')
        self.assertEqual(sessions[0]['title'], '湖南长沙今天天气')
        sessions = chatlog.add_message(sessions, sid, 'user', '语音消息')
        sessions = chatlog.update_user_text(sessions, sid, '晚一点会下雨')
        self.assertEqual(sessions[0]['messages'][-1]['text'], '晚一点会下雨')
        sessions = chatlog.update_user_text(sessions, sid, '不应覆盖')
        self.assertEqual(sessions[0]['messages'][-1]['text'], '晚一点会下雨')


if __name__ == '__main__':
    unittest.main()
