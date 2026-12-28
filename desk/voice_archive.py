"""Private text outbox for the paired PC. No audio or desktop history is stored here."""
import os
import queue
import sqlite3
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path


UNKNOWN = '（语音未识别）'
_FILE = 'voice-outbox.sqlite3'


@contextmanager
def _database(directory, timeout=2):
    path = Path(directory) / _FILE
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    os.close(fd)
    if os.name == 'posix' and path.stat().st_mode & 0o077:
        path.chmod(0o600)
    # This database has its own interprocess transaction locks, independent of memos.
    conn = sqlite3.connect(str(path), timeout=timeout)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA secure_delete=ON')
        conn.execute('''CREATE TABLE IF NOT EXISTS outbox (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
            thread TEXT NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL,
            text TEXT NOT NULL, time REAL NOT NULL)''')
        with conn:
            yield conn
    finally:
        conn.close()


def pending(directory, limit=80):
    """Read an ordered batch. Only an acknowledgement removes rows."""
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError('语音同步批次大小无效')
    if not (Path(directory) / _FILE).exists():
        return []
    with _database(directory) as conn:
        rows = conn.execute('SELECT id,thread,kind,message,text,time FROM outbox ORDER BY seq LIMIT ?',
                            (limit,))
        return [dict(row) for row in rows]


def ack(directory, ids):
    """Repeated acknowledgements are safe, including after subsequent ASR updates."""
    if not isinstance(ids, list) or len(ids) > 200 or any(
            not isinstance(item, str) or not 1 <= len(item) <= 36 for item in ids):
        raise ValueError('语音事件编号无效')
    if not ids or not (Path(directory) / _FILE).exists():
        return 0
    with _database(directory) as conn:
        removed = conn.executemany('DELETE FROM outbox WHERE id=?', ((item,) for item in ids))
        return removed.rowcount


def _id():
    return str(uuid.uuid4())


class Recorder:
    """Single consumer on the CAM UI thread, separate from the live audio relay."""
    def __init__(self, directory):
        self.directory = Path(directory)
        self.thread = None
        self.turns = OrderedDict()
        self.batch = []
        self.retry_at = 0
        self.last_time = 0

    def _stage(self, kind, text, thread=None, message=None):
        self.last_time = max(time.time(), self.last_time + 0.000001)
        self.batch.append((_id(), thread or self.thread, kind, message or _id(),
                           text[:4096], self.last_time))

    def _consume(self, event):
        kind = event[0]
        if kind == 'user_text':
            _, text, turn = event
            identity = self.turns.pop(turn, None)
            if identity and text.strip():
                self._stage('user', text.strip(), *identity)
            return
        if kind == 'start' or self.thread is None:
            self.thread = _id()
            self._stage('start', '')
        if kind == 'user':
            turn = event[2]
            if turn not in self.turns:
                if len(self.turns) >= 64:
                    self.turns.popitem(last=False)
                identity = (self.thread, _id())
                self.turns[turn] = identity
                self._stage('user', UNKNOWN, *identity)
        elif kind == 'assistant' and event[1].strip():
            self._stage('assistant', event[1].strip())

    def drain(self, events, final=False):
        """Persist each batch atomically. Keep failed writes for a later tick."""
        if not final and self.retry_at and time.monotonic() < self.retry_at:
            return
        try:
            while final or len(self.batch) < 128:
                self._consume(events.get_nowait())
        except queue.Empty:
            pass
        if not self.batch:
            return
        try:
            with _database(self.directory, timeout=2 if final else 0.02) as conn:
                conn.executemany('''INSERT OR IGNORE INTO outbox
                    (id,thread,kind,message,text,time) VALUES (?,?,?,?,?,?)''', self.batch)
        except (OSError, sqlite3.Error) as exc:
            if not self.retry_at or final:
                print('Voice sync pending:', type(exc).__name__, flush=True)
            self.retry_at = time.monotonic() + 1
            return
        self.retry_at = 0
        self.batch.clear()
