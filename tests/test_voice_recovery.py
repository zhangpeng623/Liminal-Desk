import unittest

from desk.main import (VOICE_RETRY_EXHAUSTED, VoiceRecovery)
from desk.voice_runtime.realtime import LAG_ERROR


class VoiceRecoveryTest(unittest.TestCase):
    def test_retry_uses_backoff_and_resets_after_stable_connection(self):
        recovery = VoiceRecovery(delays=(1, 2, 4), stable_after=5)
        self.assertEqual(
            recovery.update(10, False, False, LAG_ERROR), 'scheduled')
        self.assertEqual(recovery.retry_at, 11)
        self.assertEqual(recovery.attempts, 1)
        self.assertEqual(recovery.notice, '语音积压，1秒后自动重连')
        self.assertIsNone(
            recovery.update(11, False, False, LAG_ERROR, can_retry=False))
        self.assertEqual(recovery.retry_at, 11)
        self.assertEqual(
            recovery.update(11, False, False, LAG_ERROR), 'retry')
        self.assertIsNone(recovery.retry_at)

        self.assertIsNone(recovery.update(11.1, True, True, LAG_ERROR))
        self.assertEqual(
            recovery.update(12, False, False, LAG_ERROR), 'scheduled')
        self.assertEqual(recovery.retry_at, 14)
        self.assertEqual(recovery.attempts, 2)
        self.assertEqual(
            recovery.update(14, False, False, LAG_ERROR), 'retry')
        self.assertIsNone(recovery.update(14.1, True, True, None))
        self.assertIsNone(recovery.update(19.2, True, True, None))
        self.assertEqual(recovery.attempts, 0)

    def test_retry_stops_after_all_backoff_attempts(self):
        recovery = VoiceRecovery(delays=(1,), stable_after=10)
        self.assertEqual(
            recovery.update(0, False, False, LAG_ERROR), 'scheduled')
        self.assertEqual(recovery.update(1, False, False, LAG_ERROR), 'retry')
        self.assertIsNone(recovery.update(1.1, True, True, None))
        self.assertEqual(
            recovery.update(2, False, False, LAG_ERROR), 'exhausted')
        self.assertEqual(recovery.notice, VOICE_RETRY_EXHAUSTED)
        self.assertIsNone(recovery.retry_at)

    def test_disabled_microphone_cancels_automatic_reconnect(self):
        recovery = VoiceRecovery()
        self.assertIsNone(
            recovery.update(10, False, False, LAG_ERROR, microphone_disabled=True))
        self.assertIsNone(recovery.retry_at)
        self.assertTrue(recovery.handled)


if __name__ == '__main__':
    unittest.main()
