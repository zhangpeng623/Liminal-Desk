import sys
import tempfile
import textwrap
import time
import unittest
import base64
from pathlib import Path
from queue import Empty
from unittest.mock import patch

from desk.asr import AsrController, clean_text, normalize_text, pick_text, speech_windows, trim_window


class CleanTextTest(unittest.TestCase):
    def test_strips_fillers_and_noise(self):
        self.assertEqual(clean_text('  嗯，你好！ '), '你好')
        self.assertEqual(clean_text('帮我定个十分钟倒计时。'), '帮我定个10分钟倒计时')
        self.assertEqual(clean_text('  嗯，三点半提醒我！ '), '3点半提醒我')
        self.assertEqual(clean_text('嗯，一点也不想睡！'), '一点也不想睡')
        self.assertEqual(clean_text(''), '')
        self.assertEqual(clean_text('啊'), '')
        self.assertEqual(clean_text('好好好好'), '')
        self.assertEqual(clean_text(None), '')
        self.assertEqual(clean_text('设置 三十秒 倒记时 提示 我 喝水'), '设置30秒倒计时提示我喝水')
        self.assertEqual(clean_text('到几时30秒提醒我喝水'), '倒计时30秒提醒我喝水')
        self.assertEqual(clean_text('你 好 艾 米'), '你好艾米')
        self.assertEqual(clean_text('设 置 三 十 秒 倒 记 时 提 醒 我 喝 水'), '设置30秒倒计时提醒我喝水')
        self.assertEqual(normalize_text('你到几时回来'), '你到几时回来')


class TrimAndPickTest(unittest.TestCase):
    def test_pause_separates_phrases_without_losing_soft_onsets(self):
        rms = [0.001] * 40 + [0.04] * 50 + [0.001] * 100 + [0.012] * 40 + [0.001] * 50
        first, second = speech_windows(rms, 160, 320, len(rms) * 160)
        self.assertLessEqual(first[0], 20 * 160)
        self.assertLess(first[1], second[0])
        self.assertLessEqual(second[0], 170 * 160)
        self.assertEqual(second[1], len(rms) * 160)
        self.assertEqual(len(speech_windows([0.012] * 20 + [0.006] * 10 + [0.012] * 20,
                                            160, 320, 8000)), 1)

    def test_trim_window_keeps_quiet_tail(self):
        rms = [0.001] * 20 + [0.05] * 20 + [0.004] * 5 + [0.001] * 55
        bounds = trim_window(rms, 160, 320, 100 * 160, rate=16000)
        self.assertIsNotNone(bounds)
        start, end = bounds
        self.assertLessEqual(start, 20 * 160)
        self.assertGreater(end, 45 * 160)
        self.assertGreaterEqual(end, 44 * 160 + int(0.35 * 16000))
        self.assertIsNone(trim_window([0.0] * 30, 160, 320, 30 * 160))
        self.assertIsNone(trim_window([], 160, 320, 0))

    def test_pick_text_uses_most_complete_piece(self):
        self.assertEqual(pick_text(['', '你好 ', '你好 艾米 ', '好']), '你好艾米')
        self.assertEqual(pick_text(['我', '我 现在 在 干什么', '']), '我现在在干什么')
        self.assertEqual(pick_text([]), '')


class ChatAudioCollectionTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        from desk.voice_runtime import control, realtime
        saved = (control.TOOLS, realtime.TOOLS)
        from desk.core import Agenda
        from desk.chat import Chat
        self.addCleanup(self._restore_tools, saved)
        self.chat = Chat(Agenda(self.folder / 'notes.json', 0))
        self.chat.local_asr = True

    @staticmethod
    def _restore_tools(saved):
        from desk.voice_runtime import control, realtime
        control.TOOLS, realtime.TOOLS = saved

    def test_preroll_recovers_leading_audio(self):
        chat = self.chat
        chat.collect_user_audio('a', False)
        chat.collect_user_audio('b', False)
        chat.collect_user_audio('c', True)
        self.assertTrue(chat.user_turn)
        self.assertEqual(chat.user_audio, ['a', 'b', 'c'])
        self.assertEqual(chat.events.get_nowait(), ('user', '语音消息', 1))
        chat.collect_user_audio('d', False)
        self.assertEqual(chat.user_audio[-1], 'd')
        for index in range(40):
            chat.collect_user_audio('x%d' % index, False)
        self.assertEqual(len(chat.user_audio), chat.max_user_audio)

    def test_disconnect_preserves_unanswered_turn_once(self):
        from unittest.mock import Mock
        self.chat._submit_user_audio = Mock()
        self.chat.collect_user_audio('first', True)
        self.chat.reset_turn()
        self.chat.reset_turn()
        self.chat._submit_user_audio.assert_called_once_with(['first'], 1)

    def test_close_clears_audio_and_reply_submits(self):
        chat = self.chat
        chunk = base64.b64encode(b'\0' * (16000 * 4 // 2)).decode()
        chat.collect_user_audio(chunk, True)
        self.assertEqual(chat.events.get_nowait(), ('user', '语音消息', 1))
        seen = []
        callbacks = []

        class FakeAsr:
            def request(self, path, callback):
                seen.append(Path(path))
                callbacks.append(callback)
                return True

            def stop(self):
                pass

        chat.asr = FakeAsr()
        with patch.object(chat, '_ensure_asr'):
            chat._on_reply('好的')
        self.assertEqual(chat.events.get_nowait(), ('assistant', '好的'))
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0].exists())
        seen[0].unlink()
        self.assertFalse(chat.user_turn)
        self.assertEqual(chat.user_audio, [])
        chat.collect_user_audio('b', True)
        self.assertEqual(chat.events.get_nowait(), ('user', '语音消息', 2))
        callbacks[0]('第一条发言')
        self.assertEqual(chat.events.get_nowait(), ('user_text', '第一条发言', 1))
        chat.close()
        self.assertEqual(chat.user_audio, [])
        self.assertEqual(list(chat.pre_audio), [])

    def test_production_chat_does_not_collect_diagnostic_transcript(self):
        from desk.core import Agenda
        from desk.chat import Chat
        chat = Chat(Agenda(self.folder / 'plain-notes.json', 0))
        self.assertFalse(chat.local_asr)
        chat.collect_user_audio('ignored', True)
        self.assertFalse(chat.user_turn)
        self.assertEqual(chat.user_audio, [])
        self.assertIsNone(chat.asr)
        with self.assertRaises(Empty):
            chat.events.get_nowait()


class NormalizeTextTest(unittest.TestCase):
    def test_time_phrases(self):
        self.assertEqual(normalize_text('十分钟'), '10分钟')
        self.assertEqual(normalize_text('五分钟'), '5分钟')
        self.assertEqual(normalize_text('半个小时'), '30分钟')
        self.assertEqual(normalize_text('半小时'), '30分钟')
        self.assertEqual(normalize_text('一刻钟'), '15分钟')
        self.assertEqual(normalize_text('三刻钟'), '45分钟')
        self.assertEqual(normalize_text('三点'), '3点')
        self.assertEqual(normalize_text('两点半'), '2点半')
        self.assertEqual(normalize_text('十二点'), '12点')
        self.assertEqual(normalize_text('一小时'), '1小时')
        self.assertEqual(normalize_text('两个小时'), '2个小时')
        self.assertEqual(normalize_text('两秒'), '2秒')
        self.assertEqual(normalize_text('帮我定个十分钟倒计时'), '帮我定个10分钟倒计时')
        self.assertEqual(normalize_text('一个半小时'), '90分钟')
        self.assertEqual(normalize_text('两个半小时'), '150分钟')
        self.assertEqual(normalize_text('三点开会'), '3点开会')
        self.assertEqual(normalize_text('三点见'), '3点见')
        self.assertEqual(normalize_text('三点一刻'), '3点一刻')

    def test_ordinary_words_unchanged(self):
        for word in ('一起', '一直', '一点', '快一点', '一点也不', '一点点', '十分感谢', '有一点',
                     '两点意见', '三点水'):
            self.assertEqual(normalize_text(word), word)
        self.assertEqual(normalize_text(None), '')
        self.assertEqual(normalize_text(''), '')


class AsrControllerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def wait(self, predicate, timeout=3):
        end = time.time() + timeout
        while time.time() < end:
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def test_ready_request_and_callback(self):
        script = self.folder / 'worker.py'
        script.write_text(textwrap.dedent("""
            import json, sys
            print('READY', flush=True)
            for line in sys.stdin:
                path = line.strip()
                if path == 'QUIT':
                    break
                print('TEXT ' + json.dumps('转写:' + path, ensure_ascii=False), flush=True)
        """), 'utf8')
        seen = []
        asr = AsrController(script=script, python=sys.executable, callback=seen.append)
        try:
            self.assertTrue(asr.start())
            self.assertTrue(self.wait(lambda: asr.ready))
            self.assertTrue(asr.request('/tmp/a.f32'))
            self.assertTrue(self.wait(lambda: seen == ['转写:/tmp/a.f32']))
            self.assertTrue(asr.request('/tmp/b.f32'))
            self.assertTrue(self.wait(lambda: len(seen) == 2))
            self.assertEqual(seen[1], '转写:/tmp/b.f32')
        finally:
            asr.stop()
        self.assertFalse(asr.running())
        self.assertFalse(asr.ready)

    def test_request_starts_worker_lazily(self):
        script = self.folder / 'worker.py'
        script.write_text("import sys\nprint('READY', flush=True)\nfor line in sys.stdin:\n    if line.strip()=='QUIT': break\n", 'utf8')
        asr = AsrController(script=script, python=sys.executable)
        try:
            self.assertTrue(asr.request('/tmp/x.f32'))
            self.assertTrue(self.wait(lambda: asr.ready))
        finally:
            asr.stop()


if __name__ == '__main__':
    unittest.main()
