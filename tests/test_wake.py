import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from desk.wake import WakeController, matches_wake, matches_wake_pieces

try:
    import numpy as np
except ImportError:
    np = None


@unittest.skipIf(np is None, 'NumPy required for microphone samples')
class WakeActivityTest(unittest.TestCase):
    def test_short_voiced_phrase_survives_window_averaging(self):
        from desk.wake_worker import RATE, STEP, WINDOW, has_activity, preprocess
        samples = np.zeros(WINDOW, dtype=np.int16)
        samples[-STEP:] = 1500 * np.sin(2 * np.pi * 160 * np.arange(STEP) / RATE)
        self.assertGreater(preprocess(samples)[1], 0.01)
        self.assertTrue(has_activity(samples))

    def test_stationary_noise_is_reduced_without_truncating(self):
        from desk.wake_worker import WINDOW, preprocess
        noise = np.random.RandomState(17).normal(0, 500, WINDOW - 70).astype(np.int16)
        filtered, rms = preprocess(noise)
        self.assertEqual(len(filtered), len(noise))
        self.assertLess(rms, noise.std() / 32768 * .6)
        self.assertEqual(preprocess(np.zeros(WINDOW, dtype=np.int16))[1], 0)

    def test_close_loud_speech_survives_denoise_and_normalization(self):
        from desk.wake_worker import RATE, WINDOW, normalize_for_model, preprocess
        samples = (0.72 * np.sin(2 * np.pi * 190 * np.arange(WINDOW) / RATE)
                   + 0.2 * np.sin(2 * np.pi * 420 * np.arange(WINDOW) / RATE))
        samples = (np.clip(samples, -1, 1) * 32767).astype(np.int16)
        original = np.sqrt(np.mean((samples.astype(np.float32) / 32768.0) ** 2))
        filtered, before = preprocess(samples)
        self.assertGreater(original, 0.2)
        self.assertGreater(before, original * 0.25)
        self.assertGreater(np.sqrt(np.mean(filtered * filtered)), before * 0.9)
        normalized = normalize_for_model(filtered)
        self.assertLessEqual(np.max(np.abs(normalized)), 0.941)
        self.assertGreater(np.sqrt(np.mean(normalized * normalized)), 0.02)

    def test_rejects_silence_click_and_steady_noise(self):
        from desk.wake_worker import WINDOW, has_activity
        samples = np.full(WINDOW, 300, dtype=np.int16)
        self.assertFalse(has_activity(samples))
        samples[1000] = 30000
        self.assertFalse(has_activity(samples))
        noise = np.random.RandomState(7).normal(0, 500, WINDOW).astype(np.int16)
        self.assertFalse(has_activity(noise))
        noise[-4000:] *= 3
        self.assertTrue(has_activity(noise))

    def test_focus_speech_centres_a_quiet_tail(self):
        from desk.wake_worker import RATE, WINDOW, focus_speech
        samples = np.zeros(WINDOW, dtype=np.float32)
        start = WINDOW - int(0.65 * RATE)
        samples[start:] = 0.018 * np.sin(
            2 * np.pi * 180 * np.arange(WINDOW - start) / RATE)
        focused = focus_speech(samples)
        self.assertEqual(len(focused), WINDOW)
        middle = focused[WINDOW // 2 - 1000:WINDOW // 2 + 1000]
        self.assertGreater(np.sqrt(np.mean(middle * middle)),
                           np.sqrt(np.mean(focused * focused)))

    def test_weak_keyword_hit_needs_confirmation(self):
        from desk.wake_worker import next_weak_streak, should_wake
        self.assertFalse(should_wake(0.06, False, 1))
        self.assertTrue(should_wake(0.06, False, 2))
        self.assertTrue(should_wake(0.08, False, 1))
        self.assertTrue(should_wake(0.07, False, 1))
        self.assertTrue(should_wake(0.06, True, 1))
        self.assertTrue(should_wake(0.20, False, 1))
        self.assertEqual(next_weak_streak(1, 0.06), 2)
        self.assertEqual(next_weak_streak(1, 0.0, active=False), 0)
        self.assertEqual(next_weak_streak(1, 0.01), 0)


class WakeControllerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def script(self, body):
        path = self.folder / 'worker.py'
        path.write_text(textwrap.dedent(body), 'utf8')
        return path

    def wait(self, predicate, timeout=3):
        end = time.time() + timeout
        while time.time() < end:
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def test_ready_wake_event_and_stop(self):
        script = self.script("""
            import time
            print('READY', flush=True)
            time.sleep(0.1)
            print('WAKE', flush=True)
            time.sleep(5)
        """)
        wake = WakeController(script=script, python=sys.executable)
        try:
            self.assertTrue(wake.start())
            self.assertTrue(self.wait(lambda: wake.ready))
            self.assertTrue(self.wait(lambda: wake.event.is_set()))
            self.assertTrue(wake.poll())
            self.assertFalse(wake.poll())
            wake.stop()
            self.assertFalse(wake.running())
            self.assertFalse(wake.ready)
        finally:
            wake.stop()

    def test_error_and_toggle(self):
        script = self.script("print('ERROR boom', flush=True)\nimport time; time.sleep(5)\n")
        wake = WakeController(script=script, python=sys.executable)
        try:
            wake.start()
            self.assertTrue(self.wait(lambda: wake.status == '唤醒不可用'))
            self.assertIn('boom', wake.last_error)
            self.assertFalse(wake.toggle())
            self.assertFalse(wake.running())
            self.assertTrue(wake.toggle())
            self.assertTrue(self.wait(lambda: wake.running()))
        finally:
            wake.stop()

    def test_disabled_does_not_start(self):
        wake = WakeController(script=self.folder / 'missing.py', enabled=False)
        self.assertFalse(wake.start())
        self.assertFalse(wake.running())

    def test_keyword_passed_to_worker(self):
        output = self.folder / 'keyword.txt'
        script = self.script(f"""
            import os, time
            from pathlib import Path
            Path({str(output)!r}).write_text(os.environ.get('LIMINAL_WAKE_KEYWORD', ''), 'utf8')
            print('READY', flush=True)
            time.sleep(5)
        """)
        wake = WakeController(script=script, python=sys.executable, keyword='ni3 hao3 ai4 mi3')
        try:
            self.assertTrue(wake.start())
            self.assertTrue(self.wait(lambda: wake.ready))
            self.assertEqual(output.read_text('utf8'), 'ni3 hao3 ai4 mi3')
        finally:
            wake.stop()

    def test_matches_wake_tolerates_asr_variants(self):
        for text in ('你好艾米', '你好 艾米', '你好艾米莉', '你好 爱 你', '你号艾米',
                     '你好阿米', '你好啊艾米', '嗯，你好爱米！', '你还艾米', '你艾米'):
            self.assertTrue(matches_wake(text), text)
        for text in ('', '你好', '你 还 爱 你', '今天天气怎么样', None):
            self.assertFalse(matches_wake(text), text)

    def test_crashed_worker_backs_off(self):
        script = self.script("print('READY', flush=True)\n")
        wake = WakeController(script=script, python=sys.executable)
        try:
            self.assertTrue(wake.start())
            self.assertTrue(self.wait(lambda: not wake.running() and wake.retry_at > 0))
            self.assertGreater(wake.retry_at, time.monotonic() - 0.1)
            self.assertFalse(wake.start())
        finally:
            wake.stop()

    def test_exited_worker_keeps_unconsumed_wake(self):
        wake = WakeController(script=self.script("print('WAKE', flush=True)"))
        try:
            self.assertTrue(wake.start())
            self.assertTrue(self.wait(lambda: not wake.running() and wake.event.is_set()))
            self.assertFalse(wake.start())
            self.assertTrue(wake.poll())
        finally:
            wake.stop()

    def test_partial_callbacks(self):
        self.assertTrue(matches_wake_pieces(['你好', '艾米']))
        self.assertTrue(matches_wake_pieces(['你', '好', '艾', '米']))
        self.assertTrue(matches_wake_pieces(['你', '好', '艾', '米', '今天', '天气']))
        self.assertTrue(matches_wake_pieces(['你好艾米', '今天的天气如何']))
        self.assertFalse(matches_wake_pieces(['你好', '天气', '艾米']))


if __name__ == '__main__':
    unittest.main()
