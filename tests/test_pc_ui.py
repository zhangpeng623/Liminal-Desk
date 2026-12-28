from datetime import datetime
import importlib.util
import tempfile
import time
import unittest
from unittest.mock import patch

from desk import desktop_api

if importlib.util.find_spec('tkinter'):
    from desk import pc_ui
else:
    pc_ui = None


@unittest.skipUnless(pc_ui, 'Windows companion uses tkinter')
class UiHelpersTest(unittest.TestCase):
    def test_reminder(self):
        now = datetime(2026, 12, 27, 10, tzinfo=pc_ui.TZ)
        self.assertIsNone(pc_ui.reminder(' ', now))
        self.assertEqual(pc_ui.reminder('2026-12-27 10:01', now), '2026-12-27T10:01:00+08:00')
        for value in ('yesterday', '2026-12-26 12:30', '2026-12-27 10:00'):
            with self.assertRaises(ValueError):
                pc_ui.reminder(value, now)

    def test_search(self):
        notes = [dict(status=s, text='CAM 记录') for s in ('pending', 'done', 'cancelled')]
        self.assertEqual(pc_ui.select_notes(notes, 'all', ' cam '), notes[:2])
        self.assertEqual(pc_ui.select_notes(notes, 'done', ''), notes[1:2])
        self.assertFalse(pc_ui.select_notes(notes, 'pending', '天气'))


class LocalSession:
    def __init__(self, directory):
        self.directory = directory
        self.disconnects = 0

    def request(self, action, **kwargs):
        return desktop_api.handle(self.directory, dict(action=action, **kwargs))

    def disconnect(self):
        self.disconnects += 1

    def close(self):
        pass


@unittest.skipUnless(pc_ui, 'Windows companion uses tkinter')
class UiTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.session = LocalSession(tmp.name)
        try:
            self.root = pc_ui.tk.Tk()
        except pc_ui.tk.TclError:
            self.skipTest('No local display')
        self.root.withdraw()
        self.ui = pc_ui.Desktop(self.root, self.session)
        self.addCleanup(self.ui.close)
        self.sync()

    def sync(self):
        deadline = time.monotonic() + 3
        while self.ui.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.01)
        self.assertFalse(self.ui.busy)

    def test_creation_work_log_privacy_pause_resume(self):
        ui = self.ui
        ui.task.set('明天的文稿')
        ui._add()
        self.sync()
        self.assertEqual(ui.task.get(), '')
        note = ui.data['notes'][0]
        self.assertEqual(note['text'], '明天的文稿')
        with patch.object(pc_ui.messagebox, 'askyesno', return_value=False):
            ui._delete(note)
        self.assertFalse(ui.busy)
        with patch.object(pc_ui.messagebox, 'askyesno', return_value=True):
            ui._done(note)
        self.sync()
        ui.navigate(1)
        with patch.object(pc_ui.simpledialog, 'askstring', return_value='项目答辩'):
            ui._log_work()
        self.sync()
        self.assertEqual(ui.data['report']['completed'], 2)
        for masked in (False, True):
            if ui.masked != masked:
                ui.mask()
            with patch.object(self.root, 'clipboard_clear'), patch.object(self.root, 'clipboard_append') as copy:
                ui._copy()
            for text in ('明天的文稿', '项目答辩'):
                self.assertEqual(text in copy.call_args.args[0], not masked)
        ui.navigate(2)
        ui._stats(True)
        self.sync()
        self.assertTrue(ui.data['privacy']['stats_enabled'])
        ui.task.set('私人草稿')
        ui.request('snapshot')
        ui.pause()
        self.sync()
        self.assertIsNone(ui.data)
        self.assertEqual(ui.task.get(), '')
        self.assertEqual(self.session.disconnects, 1)
        ui.pause()
        self.sync()
        self.assertTrue(ui.masked)
        self.assertEqual(len(ui.data['notes']), 2)
