"""Manage the wake-word worker process (pure controller, no maix import)."""
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path


WAKE_PATTERNS = (
    re.compile(r'你[好号][啊呀]?[艾爱哎唉挨阿][米咪蜜迷密觅谜莉丽民敏明命名]'),
    re.compile(r'你[好号][啊呀]?[艾爱哎唉挨阿][你泥]'),
    re.compile(r'你[还海孩害][艾爱哎唉挨阿][米咪蜜迷密觅谜莉丽民敏明命名]'),
    re.compile(r'你[好号]?[艾爱哎唉挨阿][米咪蜜迷密觅谜莉丽民敏明命名]'),
)


def matches_wake(text):
    """Recognise the wake phrase from a noisy offline transcript."""
    if not isinstance(text, str):
        return False
    compact = re.sub(r'[\s，。！？、,.!?~～…]+', '', text)
    return any(pattern.search(compact) for pattern in WAKE_PATTERNS)


def matches_wake_pieces(pieces):
    """Accept a complete callback or a phrase split across consecutive callbacks."""
    recent = []
    for piece in pieces:
        if not isinstance(piece, str) or not piece.strip():
            continue
        recent.append(piece)
        recent = recent[-6:]
        if matches_wake(''.join(recent)):
            return True
    return False


class WakeController:
    def __init__(self, script=None, python=None, enabled=True, keyword=None):
        self.script = Path(script) if script else Path(__file__).with_name('wake_worker.py')
        self.python = python or sys.executable
        self.enabled = enabled
        self.keyword = keyword
        self.proc = None
        self.reader = None
        self.ready = False
        self.status = ''
        self.last_error = ''
        self.event = threading.Event()
        self.lock = threading.Lock()
        self.retry_at = 0.0
        self.woke = False

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        with self.lock:
            if not self.enabled or self.running():
                return self.running()
            if self.event.is_set() or (self.reader and self.reader.is_alive()):
                return False
            if time.monotonic() < self.retry_at:
                return False
            self.ready = False
            self.status = '唤醒启动中'
            self.last_error = ''
            self.event.clear()
            self.woke = False
            try:
                env = None
                if self.keyword:
                    env = dict(os.environ)
                    env['LIMINAL_WAKE_KEYWORD'] = str(self.keyword)
                self.proc = subprocess.Popen(
                    [self.python, '-B', str(self.script)],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, bufsize=1, env=env)
            except OSError as exc:
                self.proc = None
                self.retry_at = time.monotonic() + 3.0
                self.last_error = type(exc).__name__
                self.status = '唤醒不可用'
                return False
            self.reader = threading.Thread(target=self._read, args=(self.proc,), daemon=True)
            self.reader.start()
            return True

    def _read(self, proc):
        try:
            for line in proc.stdout:
                if proc is not self.proc:
                    break
                text = line.strip()
                if text == 'READY':
                    self.ready = True
                    self.status = ''
                elif text == 'WAKE':
                    self.ready = False
                    self.status = '在呢'
                    self.woke = True
                    self.event.set()
                elif text.startswith('ERROR'):
                    self.last_error = text[:60]
                    self.status = '唤醒不可用'
        except (OSError, ValueError):
            pass
        finally:
            try:
                proc.stdout.close()
            except (OSError, AttributeError):
                pass
            if self.proc is proc:
                self.ready = False
                if not self.event.is_set() and not self.woke:
                    self.status = '唤醒不可用'
                    self.retry_at = time.monotonic() + 3.0

    def stop(self, timeout=1.5):
        proc = self.proc
        self.proc = None
        self.ready = False
        self.event.clear()
        self.status = ''
        self.retry_at = 0.0
        if proc is None:
            return
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        if self.reader is not None and self.reader.is_alive():
            self.reader.join(timeout=1)
        self.reader = None

    def poll(self):
        if self.event.is_set():
            self.event.clear()
            return True
        return False

    def toggle(self):
        self.enabled = not self.enabled
        if not self.enabled:
            self.stop()
        else:
            self.start()
        return self.enabled
