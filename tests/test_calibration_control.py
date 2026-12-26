import unittest
from unittest.mock import Mock, patch

from desk.core import Posture
from desk.main import CalibrationControl, Desk


class CalibrationTest(unittest.TestCase):
    def setUp(self):
        with patch('desk.main.socket') as sockets:
            self.control = CalibrationControl()
        self.sock = sockets.socket.return_value
        self.sock.recvfrom.return_value = (b'calibrate', b'pc')
        self.ui = Mock(enabled=True, pose=Posture())
        self.ui.start_calibration.side_effect = lambda now: Desk.start_calibration(self.ui, now)

    def test_disabled(self):
        self.ui.enabled = False
        self.control.poll(self.ui, 0)
        self.assertFalse(self.ui.pose.calibrating)
        self.assertTrue(self.sock.sendto.call_args.args[0].startswith(b'ERR '))

    def test_duplicate_and_timeout(self):
        self.control.poll(self.ui, 0)
        self.control.poll(self.ui, 1)
        self.ui.start_calibration.assert_called_once_with(0)
        self.ui.pose.update(18, None)
        self.control.report(self.ui)
        self.assertTrue(self.sock.sendto.call_args.args[0].startswith(b'ERR '))
        self.assertIsNone(self.control.peer)

    def test_success(self):
        self.control.poll(self.ui, 0)
        for n in range(45):
            self.ui.pose.update(n / 10, (.4, 200))
            self.control.report(self.ui)
        self.sock.sendto.assert_called_with('OK 校准完成'.encode(), b'pc')
        self.assertIsNone(self.control.peer)
