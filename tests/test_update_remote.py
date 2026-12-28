import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from desk import update_remote as updater


class TestDeskUpdate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.apps = root / 'apps'
        self.dest = self.apps / updater.NAME
        self.stage = self.apps / '.desk-update-12345678'
        self.vision = root / 'tmp/maixpy_run'
        self.proc = root / 'proc'
        self.proc.mkdir()
        paths = patch.multiple(updater, APPS=self.apps, VISION=self.vision, PROC=self.proc)
        paths.start()
        self.addCleanup(paths.stop)
        self.project(self.dest, '0.6.6')
        self.project(self.stage, '0.8.0')
        self.info = self.apps / 'app.info'
        self.before = b'[liminal_desk]\nversion=0.6.6\n[other]\nname=Example\n'
        self.info.write_bytes(self.before)
        (self.stage / 'voice_archive.py').write_text('archive')
        (self.stage / 'update_remote.py').write_text('updater')

    def project(self, folder, version, ident='liminal_desk'):
        folder.mkdir(parents=True)
        (folder / 'main.py').write_text('# ' + version)
        (folder / 'app.yaml').write_text(f'id: {ident}\nversion: {version}\n')

    def test_updates_both_with_independent_backups(self):
        self.project(self.vision, '0.7.0')
        (self.vision / 'extra.txt').write_text('local')
        updater.update(self.stage, self.dest, True)
        for folder, old in [(self.dest, '0.6.6'), (self.vision, '0.7.0')]:
            backup, = folder.parent.glob(folder.name + '.bak-*')
            self.assertEqual((backup / 'main.py').read_text(), '# ' + old)
            self.assertEqual((folder / 'main.py').read_text(), '# 0.8.0')
            self.assertTrue((folder / 'voice_archive.py').is_file())
            self.assertFalse((folder / 'update_remote.py').exists())
        self.assertEqual((self.vision / 'extra.txt').read_text(), 'local')
        self.assertFalse((self.dest / 'extra.txt').exists())
        self.assertIn('version=0.8.0', self.info.read_text())
        self.assertIn('[other]', self.info.read_text())

    def test_incompatible_board_python_aborts_before_backup(self):
        (self.stage / 'voice_archive.py').write_text('def broken(')
        with self.assertRaisesRegex(SystemExit, 'preflight failed'):
            updater.update(self.stage, self.dest, True)
        self.assertEqual(self.info.read_bytes(), self.before)
        self.assertFalse(list(self.apps.glob('*.bak-*')))

    def test_default_ignores_maixvision(self):
        self.project(self.vision, '0.7.0')
        updater.update(self.stage, self.dest)
        self.assertEqual((self.vision / 'main.py').read_text(), '# 0.7.0')
        self.assertEqual((self.dest / 'main.py').read_text(), '# 0.8.0')

    def test_missing_maixvision_is_not_created(self):
        updater.update(self.stage, self.dest, True)
        self.assertFalse(self.vision.exists())
        self.assertEqual((self.dest / 'main.py').read_text(), '# 0.8.0')

    def test_refuses_unrelated_project_before_changing_either(self):
        self.project(self.vision, '0.7.0', 'other')
        with self.assertRaisesRegex(SystemExit, 'Not a verified'):
            updater.update(self.stage, self.dest, True)
        self.assertEqual((self.dest / 'main.py').read_text(), '# 0.6.6')
        self.assertEqual((self.vision / 'main.py').read_text(), '# 0.7.0')
        self.assertEqual(self.info.read_bytes(), self.before)

    def test_running_either_prevents_changes(self):
        self.project(self.vision, '0.7.0')
        process = self.proc / '123'
        process.mkdir()
        for folder in [self.dest, self.vision]:
            with self.subTest(folder=folder):
                (process / 'cmdline').write_bytes(b'python3\0-u\0' + str(folder / 'main.py').encode() + b'\0')
                with self.assertRaisesRegex(SystemExit, 'running'):
                    updater.update(self.stage, self.dest, True)
                self.assertEqual((self.dest / 'main.py').read_text(), '# 0.6.6')
                self.assertEqual((self.vision / 'main.py').read_text(), '# 0.7.0')

    def test_both_originals_restored_on_registry_failure(self):
        self.project(self.vision, '0.7.0')
        with patch.object(updater.os, 'replace', side_effect=OSError('test failure')):
            with self.assertRaisesRegex(SystemExit, 'original apps retained'):
                updater.update(self.stage, self.dest, True)
        self.assertEqual((self.dest / 'main.py').read_text(), '# 0.6.6')
        self.assertEqual((self.vision / 'main.py').read_text(), '# 0.7.0')
        self.assertEqual(self.info.read_bytes(), self.before)
        self.assertFalse((self.dest / 'app.info.before').exists())
        self.assertFalse((self.vision / 'voice_archive.py').exists())
        self.assertFalse((self.dest / 'voice_archive.py').exists())

    def test_second_backup_failure_restores_first(self):
        self.project(self.vision, '0.7.0')
        original = Path.rename

        def fail_second(folder, target):
            if folder == self.vision:
                raise OSError('simulated second failure')
            return original(folder, target)

        with patch.object(Path, 'rename', fail_second):
            with self.assertRaisesRegex(SystemExit, 'original apps retained'):
                updater.update(self.stage, self.dest, True)
        self.assertEqual((self.dest / 'main.py').read_text(), '# 0.6.6')
        self.assertEqual((self.vision / 'main.py').read_text(), '# 0.7.0')
        self.assertEqual(self.info.read_bytes(), self.before)
