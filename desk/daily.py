"""On-device work review. Only opt-in daily counters are stored separately.

The report is derived from existing memos. Its title lists are for local display
only. Pass just the summary string to the voice model.
"""
import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path

if __package__:
    from . import memo
else:
    import memo


_COUNTERS = ('presence_seconds', 'drinks', 'posture_alerts')
_FILE = 'daily.json'
_FLUSH_SECONDS = 60
_MAX_SAMPLE_GAP = 5  # Normal sampling interval is 0.35 s, or 2 s while chatting.


def _date(now):
    return datetime.fromtimestamp(now, memo.TZ).date().isoformat()


def _on_day(value, day):
    if not isinstance(value, str) or not value:
        return False
    try:
        moment = datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=memo.TZ)
        return moment.astimezone(memo.TZ).date().isoformat() == day
    except (ValueError, OverflowError):
        return False


def _totals(day, data):
    if not isinstance(data, dict) or data.get('date', day) != day:
        data = {}
    counts = {}
    for key in _COUNTERS:
        value = data.get(key)
        counts[key] = value if type(value) is int and 0 <= value <= 86400 else 0
    return counts


def report(notes, stats=None, now=None):
    """Summarize retained notes, UTC+8. Reminder delivery is not completion."""
    day = _date(time.time() if now is None else now)
    created = pending = 0
    completed_titles, pending_titles = [], []
    seen = set()
    for note in notes:
        if not isinstance(note, dict) or note.get('kind') == 'timer':
            continue
        ident = note.get('id')
        if ident:
            if ident in seen:
                continue
            seen.add(ident)
        status = note.get('status', 'pending')
        if status == 'cancelled':
            continue
        created += int(_on_day(note.get('created_at'), day))
        if status == 'done' and _on_day(note.get('completed_at'), day):
            completed_titles.append(note['text'])
        elif status == 'pending':
            pending += 1
            if _on_day(note.get('remind_at'), day):
                pending_titles.append(note['text'])

    completed, due = len(completed_titles), len(pending_titles)
    counts = dict.fromkeys(_COUNTERS) if stats is None else _totals(day, stats)
    parts = ['今天新增%d项任务，标记完成了%d项。' % (created, completed)]
    if stats is not None:
        seconds = counts['presence_seconds']
        if seconds:
            duration = '%d分钟' % (seconds // 60) if seconds >= 60 else '不到1分钟'
            parts.append('检测到在座%s。' % duration)
        if counts['drinks']:
            parts.append('检测到%d次饮水动作。' % counts['drinks'])
        if counts['posture_alerts']:
            parts.append('坐姿提醒共%d次。' % counts['posture_alerts'])
    if due:
        parts.append('今天到期的任务还有%d项待办，建议优先核对。' % due)
    elif pending:
        parts.append('还有%d项待办，可以选一项安排下次处理。' % pending)
    elif created or completed:
        parts.append('目前没有待办，可以收尾了。')
    else:
        parts.append('目前没有待办。可以告诉我今天完成了哪些工作，我会帮你记下来。')
    return dict(date=day, created=created, completed=completed, pending=pending,
                pending_today=due, completed_titles=completed_titles,
                pending_titles=pending_titles, summary=''.join(parts), **counts)


def read_stats(directory, now=None):
    """Read the latest checkpoint. Call only when aggregate tracking is enabled."""
    day = _date(time.time() if now is None else now)
    try:
        data = json.loads((Path(directory) / _FILE).read_text('utf8'))
    except (OSError, ValueError):
        data = {}
    return dict(date=day, **_totals(day, data))


def clear_stats(directory):
    """Invalidate even a running tracker's unsaved counters, without touching notes."""
    path = Path(directory) / _FILE
    with memo._locked(path):
        path.unlink(missing_ok=True)
        path.with_suffix('.tmp').unlink(missing_ok=True)


def _version(path):
    try:
        stat = path.stat()
        return stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns
    except FileNotFoundError:
        return None


class Tracker:
    """One writer on the CAM. No frame data, event times or history on disk.

    `allowed` optionally rechecks the persisted opt-in before reads and writes.
    All timestamps are Unix seconds, not the UI's monotonic clock.
    """
    def __init__(self, directory, allowed=None):
        self.path = Path(directory) / _FILE
        self.allowed = allowed or (lambda: True)
        self.lock = threading.RLock()
        self._reset()

    def _reset(self):
        self.stats = None
        self.previous = None
        self.version = None
        self.fraction = 0.
        self.dirty = False

    def _current(self, now):
        return (self.stats is not None and self.stats['date'] == _date(now)
                and self.version == _version(self.path))

    def _write(self, now):
        temporary = self.path.with_suffix('.tmp')
        with os.fdopen(os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600),
                       'w', encoding='utf8') as stream:
            json.dump(self.stats, stream)
        os.replace(temporary, self.path)
        self.version = _version(self.path)
        self.dirty = False
        self.last_write = now

    def _begin(self, now):
        self._reset()
        with memo._locked(self.path):
            if not self.allowed():
                return
            self.stats = read_stats(self.path.parent, now)
            # Establish a new file identity even before the first counter
            # increments so an external clear invalidates this partial minute.
            self._write(now)

    def sample(self, present, *, enabled=False, drink=False, posture=False, now=None):
        """Pass True only for fresh, unambiguous single-user observations."""
        now = time.time() if now is None else now
        with self.lock:
            if not enabled:
                self._reset()
                return
            try:
                if not self._current(now):
                    self._begin(now)
                    if self.stats is None:
                        return
                if present is True:
                    if self.previous is not None and 0 < now - self.previous <= _MAX_SAMPLE_GAP:
                        self.fraction += now - self.previous
                        whole = int(self.fraction)
                        self.fraction -= whole
                        self.stats['presence_seconds'] += whole
                        self.dirty |= whole > 0
                    if drink:
                        self.stats['drinks'] += 1
                        self.dirty = True
                    if posture:
                        self.stats['posture_alerts'] += 1
                        self.dirty = True
                self.previous = now if present is True else None
                if self.dirty and now - self.last_write >= _FLUSH_SECONDS:
                    self.flush(now)
            except OSError:
                self._reset()  # Optional statistics must not interrupt the UI.

    def snapshot(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            try:
                if self._current(now) and self.allowed():
                    return dict(self.stats)
            except OSError:
                pass
            self._reset()
            return None

    def flush(self, now=None):
        """Also safe on shutdown after a desktop clear or privacy change."""
        now = time.time() if now is None else now
        with self.lock:
            if not self.dirty:
                return
            try:
                with memo._locked(self.path):
                    if self._current(now) and self.allowed():
                        self._write(now)
                    else:
                        self._reset()
            except OSError:
                self._reset()
