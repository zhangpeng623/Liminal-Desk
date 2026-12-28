"""Manage the local speech-transcription worker process."""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from collections import deque
from pathlib import Path


def audio_directory():
    """Prefer volatile storage for the short-lived local transcription files."""
    return '/dev/shm' if os.access('/dev/shm', os.W_OK | os.X_OK) else tempfile.gettempdir()


def _deliver(callbacks, text):
    callback = callbacks.popleft() if callbacks else None
    if callback is not None:
        try:
            callback(text)
        except Exception:
            pass

FILLERS = re.compile(r'^(?:嗯|啊|呃|额|哦|诶|哎)+[\s,，。]*')
PUNCT = re.compile(r'[\s，。！？、,.!?~～…]+')
CJK = re.compile(r'[\u4e00-\u9fff]')
CN_DIGITS = {'零': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4,
             '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}
CN_UNITS = {'十': 10, '百': 100, '千': 1000}
CN_NUMBER = r'[零一二两三四五六七八九十百千]+'
POINT_SUFFIX = r'(?:半|分|钟|整|一刻|三刻)'
POINT_FOLLOW = r'(?=[，,。！？!?\s]|$|开|见|到|有|提|去|来|走|出发|结束|开始|会议|上课|下课|上班|下班|吃药|吃饭|睡觉|起床|约|碰头|集合)'
TIME_PHRASE = re.compile(
    r'半(?:个)?小时'
    r'|' + CN_NUMBER + r'个半(?:小时|钟头)'
    r'|' + CN_NUMBER + r'刻钟'
    r'|' + CN_NUMBER + r'点(?:' + POINT_SUFFIX + r'|' + POINT_FOLLOW + r')'
    r'|' + CN_NUMBER + r'(?:分钟|秒钟|个小时|个钟头|小时|钟头|秒)')
UNITS = ('分钟', '秒钟', '个小时', '个钟头', '小时', '钟头', '秒')


def _cn_number(text):
    total = 0
    current = 0
    seen = False
    for char in text:
        if char in CN_DIGITS:
            current = CN_DIGITS[char]
            seen = True
        elif char in CN_UNITS:
            total += (current or 1) * CN_UNITS[char]
            current = 0
            seen = True
        else:
            return None
    return total + current if seen else None


def _time_phrase(match):
    text = match.group(0)
    if text in ('半小时', '半个小时'):
        return '30分钟'
    if text.endswith(('个半小时', '个半钟头')):
        value = _cn_number(text[:-4])
        return str(value * 60 + 30) + '分钟' if value is not None else text
    if text.endswith('刻钟'):
        value = _cn_number(text[:-2])
        return str(value * 15) + '分钟' if value is not None else text
    if '点' in text:
        prefix, suffix = text.split('点', 1)
        value = _cn_number(prefix)
        if value is None or (prefix == '一' and not suffix):
            return text
        return str(value) + '点' + suffix
    for unit in UNITS:
        if text.endswith(unit):
            value = _cn_number(text[:-len(unit)])
            return str(value) + unit if value is not None else text
    return text


def normalize_text(text):
    """Convert Chinese numerals in time phrases to Arabic digits."""
    if not isinstance(text, str) or not text:
        return ''
    text = TIME_PHRASE.sub(_time_phrase, text)
    for wrong in ('倒记时', '到计时'):
        text = text.replace(wrong, '倒计时')
    if (any(unit in text for unit in ('秒', '分钟', '小时', '钟头'))
            or '提醒' in text or '提示' in text):
        text = text.replace('到几时', '倒计时').replace('倒几时', '倒计时')
    return text


def clean_text(text):
    """Drop filler sounds, punctuation-only output and single-character noise."""
    if not isinstance(text, str):
        return ''
    text = PUNCT.sub(' ', text.strip()).strip()
    text = FILLERS.sub('', text).strip()
    compact = text.replace(' ', '')
    if len(compact) < 2 or len(set(compact)) == 1:
        return ''
    if CJK.search(text):
        text = re.sub(r'\s+', '', text)
    else:
        text = re.sub(r'\s+', ' ', text)
    return normalize_text(text)


def _percentile(values, percent):
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = max(0, min(len(ordered) - 1, int(round((len(ordered) - 1) * percent / 100.0))))
    return float(ordered[index])


def speech_windows(rms, hop, frame, total, rate=16000):
    """Keep quiet edges and separate phrases across sustained silence."""
    if not rms:
        return []
    floor = _percentile(rms, 10)
    gate = max(0.003, min(0.02, floor * 2.5))
    if max(rms) > floor * 1.6:
        gate = min(gate, max(0.003, floor * 1.5))
    active = [index for index, value in enumerate(rms) if value > gate]
    if not active:
        return []
    lead, tail = int(0.20 * rate), int(0.50 * rate)
    windows = []
    start = max(0, active[0] * hop - lead)
    previous = active[0]
    for index in active[1:]:
        end = previous * hop + frame
        if index * hop - end >= int(0.85 * rate):
            windows.append((start, end + tail))
            start = index * hop - lead
        previous = index
    windows.append((start, min(total, previous * hop + frame + tail)))
    return windows


def trim_window(rms, hop, frame, total, rate=16000):
    windows = speech_windows(rms, hop, frame, total, rate)
    return (windows[0][0], windows[-1][1]) if windows else None


def pick_text(pieces):
    """Pick the most complete transcript from incremental LVCSR callbacks."""
    best = ''
    best_length = -1
    for piece in pieces or ():
        if not isinstance(piece, str):
            continue
        cleaned = clean_text(piece)
        if cleaned and len(cleaned) >= best_length:
            best, best_length = cleaned, len(cleaned)
    return best


class AsrController:
    def __init__(self, script=None, python=None, callback=None):
        self.script = Path(script) if script else Path(__file__).with_name('asr_worker.py')
        self.python = python or sys.executable
        self.callback = callback
        self.proc = None
        self.reader = None
        self.ready = False
        self.status = ''
        self.lock = threading.RLock()

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def idle(self):
        return not getattr(self, 'callbacks', None)

    def start(self):
        with self.lock:
            if self.running():
                return True
            self.ready = False
            self.status = '转写启动中'
            try:
                self.proc = subprocess.Popen(
                    [self.python, '-B', str(self.script)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, text=True, bufsize=1)
            except OSError:
                self.proc = None
                self.status = '转写不可用'
                return False
            self.callbacks = deque()
            self.reader = threading.Thread(target=self._read, args=(self.proc, self.callbacks), daemon=True)
            self.reader.start()
            return True

    def _read(self, proc, callbacks):
        try:
            for line in proc.stdout:
                text = line.strip()
                if text == 'READY':
                    self.ready = True
                    self.status = ''
                elif text.startswith('TEXT '):
                    try:
                        value = json.loads(text[5:])
                    except ValueError:
                        value = ''
                    _deliver(callbacks, value.strip() if isinstance(value, str) else '')
                elif text.startswith('ERROR'):
                    self.status = '转写不可用'
        except (OSError, ValueError):
            pass
        finally:
            # A worker that exits before producing TEXT must release the
            # associated temporary files, even if a new worker already started.
            while callbacks:
                _deliver(callbacks, '')
            if self.proc is proc:
                self.ready = False

    def request(self, path, callback=None):
        with self.lock:
            if not self.running() and not self.start():
                return False
            if len(self.callbacks) >= 4:
                return False
            try:
                self.callbacks.append(callback or self.callback)
                self.proc.stdin.write(str(path) + '\n')
                self.proc.stdin.flush()
                return True
            except (OSError, ValueError, AttributeError):
                self.stop()
                return False

    def stop(self):
        with self.lock:
            proc = self.proc
            self.proc = None
            self.ready = False
            self.status = ''
            if proc is None:
                return
            try:
                if proc.stdin:
                    proc.stdin.write('QUIT\n')
                    proc.stdin.flush()
                    proc.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                try:
                    proc.terminate()
                    proc.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            if self.reader is not None and self.reader.is_alive():
                self.reader.join(timeout=1)
            self.reader = None
            try:
                if proc.stdout:
                    proc.stdout.close()
            except (OSError, ValueError):
                pass
