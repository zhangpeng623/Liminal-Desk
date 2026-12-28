"""Local desktop conversations. CAM events can be replayed after reconnecting."""
import json
import math
import sqlite3
import threading
import time
import uuid
from pathlib import Path


def _key(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and bool(value.strip())


class History:
    def __init__(self, directory: Path):
        directory = Path(directory)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(directory / 'history.sqlite3', check_same_thread=False)
        self._db.executescript("""
            PRAGMA foreign_keys = ON;
            PRAGMA secure_delete = ON;
            CREATE TABLE IF NOT EXISTS threads (
                id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                title TEXT,
                updated REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS messages (
                thread TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
                id TEXT NOT NULL,
                role TEXT NOT NULL,
                text TEXT NOT NULL,
                memo INTEGER NOT NULL,
                sent REAL NOT NULL,
                edited REAL NOT NULL,
                PRIMARY KEY (thread, id)
            );
            CREATE INDEX IF NOT EXISTS chronology ON messages(thread, sent);
            CREATE TABLE IF NOT EXISTS seen (id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS removed (id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS memo_cache (
                id INTEGER PRIMARY KEY CHECK(id=1),
                notes TEXT NOT NULL
            );
        """)

    def close(self):
        with self._lock:
            self._db.close()

    def cached_notes(self):
        with self._lock:
            row = self._db.execute('SELECT notes FROM memo_cache WHERE id=1').fetchone()
            return json.loads(row[0]) if row else None

    def save_notes(self, notes):
        """Only the latest notes, no report, camera data or connection settings."""
        with self._lock, self._db:
            self._db.execute('INSERT OR REPLACE INTO memo_cache VALUES(1,?)',
                             (json.dumps(notes, ensure_ascii=False),))

    def threads(self) -> list[dict]:
        """Return every thread, including voice sessions waiting for transcription."""
        result = {}
        with self._lock:
            rows = self._db.execute("""
                SELECT t.id,t.title,t.source,m.id,m.role,m.text,m.memo
                FROM threads t LEFT JOIN messages m ON t.id=m.thread
                ORDER BY t.updated DESC,t.rowid DESC,m.sent,m.rowid
            """)
            for thread, title, source, mid, role, text, memo in rows:
                if thread not in result:
                    result[thread] = dict(id=thread, title=title, source=source, messages=[])
                item = result[thread]
                if mid is not None:
                    item['messages'].append(dict(id=mid, role=role, text=text, memo=bool(memo)))
                    if not item['title'] and role == 'user' and text not in ('语音消息', '（语音未识别）'):
                        item['title'] = ' '.join(text.split())[:60]
        for item in result.values():
            if not item['title']:
                item['title'] = '松果 CAM 语音会话' if item['source'] == 'cam' else '新聊天'
        return list(result.values())

    def _removed(self, thread):
        return self._db.execute('SELECT 1 FROM removed WHERE id=?', (thread,)).fetchone() is not None

    def committed(self, events):
        """Acknowledge only committed events or deliberately discarded threads."""
        result = []
        with self._lock:
            for event in events:
                if not isinstance(event, dict):
                    continue
                eid, thread = event.get('id'), event.get('thread')
                if not _key(eid) or not _key(thread) or len(eid) > 36:
                    continue
                if self._removed(thread) or self._db.execute(
                        'SELECT 1 FROM seen WHERE id=?', (eid,)).fetchone():
                    result.append(eid)
        return result

    def _create(self, thread, source, stamp):
        return self._db.execute(
            'INSERT OR IGNORE INTO threads(id,source,updated) VALUES(?,?,?)',
            (thread, source, stamp)).rowcount == 1

    def _message(self, thread, mid, role, text, memo, stamp):
        # The first event anchors a turn. A later transcript must not move the
        # question behind its reply, bump the thread, or erase a newer edit.
        inserted = self._db.execute("""
            INSERT OR IGNORE INTO messages(thread,id,role,text,memo,sent,edited)
            VALUES(?,?,?,?,?,?,?)
        """, (thread, mid, role, text, memo, stamp, stamp)).rowcount
        if inserted:
            self._db.execute('UPDATE threads SET updated=max(updated,?) WHERE id=?',
                             (stamp, thread))
        else:
            self._db.execute("""
                UPDATE messages SET sent=min(sent,?),
                    text=CASE WHEN edited<=? THEN ? ELSE text END, edited=max(edited,?)
                WHERE thread=? AND id=? AND role=?
            """, (stamp, stamp, text, stamp, thread, mid, role))

    def append(self, thread_id: str, role: str, text: str, memo: bool = False) -> str:
        if not _key(thread_id) or role not in ('user', 'assistant'):
            raise ValueError('会话编号或角色不正确')
        if not isinstance(text, str) or not text.strip() or type(memo) is not bool:
            raise ValueError('消息格式不正确')
        with self._lock, self._db:
            if self._removed(thread_id):
                raise ValueError('会话已删除，请新建聊天')
            stamp = time.time()
            mid = str(uuid.uuid4())
            self._create(thread_id, 'pc', stamp)
            self._message(thread_id, mid, role, text, memo, stamp)
            return mid

    def rename(self, thread_id: str, title: str):
        if not _key(thread_id) or not isinstance(title, str) or not title.strip():
            raise ValueError('请填写会话名称')
        with self._lock, self._db:
            if not self._db.execute('UPDATE threads SET title=? WHERE id=?',
                                    (title.strip(), thread_id)).rowcount:
                raise ValueError('找不到这条会话')

    def remove(self, thread_id: str):
        if not _key(thread_id):
            raise ValueError('会话编号不正确')
        with self._lock, self._db:
            if self._db.execute('DELETE FROM threads WHERE id=?', (thread_id,)).rowcount:
                # Keep only the identifier: future device events for this
                # conversation must not recreate a deleted local thread.
                self._db.execute('INSERT OR IGNORE INTO removed VALUES(?)', (thread_id,))

    def ingest(self, events: list[dict]) -> str | None:
        """Merge a batch in emission order. Only newly created CAM threads count."""
        if not isinstance(events, list):
            raise ValueError('会话事件需要列表')
        newest = None
        with self._lock, self._db:
            for event in events:
                if not isinstance(event, dict):
                    continue
                eid, thread = event.get('id'), event.get('thread')
                kind, stamp = event.get('kind'), event.get('time')
                mid, text = event.get('message'), event.get('text')
                if not _key(eid) or not _key(thread) or kind not in ('start', 'user', 'assistant'):
                    continue
                if type(stamp) not in (float, int) or not 0 <= stamp < 1e12 or not math.isfinite(stamp):
                    continue
                if kind != 'start' and (not _key(mid) or not isinstance(text, str)):
                    continue
                if self._removed(thread):
                    continue
                if not self._db.execute('INSERT OR IGNORE INTO seen VALUES(?)', (eid,)).rowcount:
                    continue
                if self._create(thread, 'cam', stamp):
                    if newest is None or stamp >= newest[0]:
                        newest = (stamp, thread)
                elif self._db.execute('SELECT source FROM threads WHERE id=?',
                                      (thread,)).fetchone()[0] != 'cam':
                    continue
                if kind != 'start':
                    self._message(thread, mid, kind, text, False, stamp)
        return newest[1] if newest else None
