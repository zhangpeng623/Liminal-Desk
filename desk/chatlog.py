"""Persistent local chat history for the Desk conversation window."""
import json
import os
import secrets
import time
from pathlib import Path

MAX_MESSAGES = 60
MAX_SESSIONS = 30


def load(path):
    try:
        data = json.loads(Path(path).read_text('utf8'))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    result = []
    for item in data:
        if isinstance(item, dict) and item.get('role') in ('user', 'assistant') and isinstance(item.get('text'), str):
            result.append(dict(role=item['role'], text=item['text'][:500],
                               time=item.get('time') if isinstance(item.get('time'), str) else ''))
    return result[-MAX_MESSAGES:]


def save(path, messages):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix('.tmp')
    with os.fdopen(os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), 'w', encoding='utf8') as handle:
        json.dump(messages[-MAX_MESSAGES:], handle, ensure_ascii=False, indent=1)
    os.replace(temporary, path)


def append(path, messages, role, text, now=None):
    if role not in ('user', 'assistant') or not isinstance(text, str) or not text.strip():
        return messages
    messages = list(messages)
    messages.append(dict(role=role, text=text.strip()[:500],
                         time=time.strftime('%H:%M', time.localtime(time.time() if now is None else now))))
    messages = messages[-MAX_MESSAGES:]
    try:
        save(path, messages)
    except OSError:
        pass
    return messages


def _message(role, text, now=None):
    return dict(role=role, text=text.strip()[:500],
                time=time.strftime('%H:%M', time.localtime(time.time() if now is None else now)))


def new_session(now=None):
    stamp = time.time() if now is None else now
    return dict(id='s-' + time.strftime('%Y%m%d-%H%M%S', time.localtime(stamp)) + '-' + secrets.token_hex(2),
                title='新会话', time=time.strftime('%H:%M', time.localtime(stamp)), messages=[])


def load_sessions(path):
    try:
        data = json.loads(Path(path).read_text('utf8'))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    result = []
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str):
            continue
        messages = []
        for message in item.get('messages') or []:
            if isinstance(message, dict) and message.get('role') in ('user', 'assistant') and isinstance(message.get('text'), str):
                messages.append(dict(role=message['role'], text=message['text'][:500],
                                     time=message.get('time') if isinstance(message.get('time'), str) else ''))
        result.append(dict(id=item['id'], title=str(item.get('title') or '新会话')[:20],
                           time=str(item.get('time') or ''), messages=messages[-MAX_MESSAGES:]))
    return result[:MAX_SESSIONS]


def save_sessions(path, sessions):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix('.tmp')
    with os.fdopen(os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), 'w', encoding='utf8') as handle:
        json.dump(sessions[:MAX_SESSIONS], handle, ensure_ascii=False, indent=1)
    os.replace(temporary, path)


def add_message(sessions, session_id, role, text, now=None, turn=None):
    if role not in ('user', 'assistant') or not isinstance(text, str) or not text.strip():
        return sessions
    for session in sessions:
        if session.get('id') == session_id:
            session.setdefault('messages', []).append(_message(role, text, now))
            if role == 'user' and turn is not None:
                session['messages'][-1]['turn'] = turn
            session['messages'] = session['messages'][-MAX_MESSAGES:]
            if session.get('title') in ('新会话', '语音消息'):
                if role == 'assistant' or text.strip() != '语音消息':
                    session['title'] = text.strip()[:10]
            return sessions
    return sessions


def update_user_text(sessions, session_id, text, turn=None):
    if not isinstance(text, str) or not text.strip():
        return sessions
    for session in sessions:
        if turn is None and session.get('id') != session_id:
            continue
        for message in reversed(session.get('messages') or []):
            if turn is not None and message.get('turn') != turn:
                continue
            if message.get('role') == 'user' and message.get('text') == '语音消息':
                message['text'] = text.strip()[:500]
                message.pop('turn', None)
                if session.get('title') in ('新会话', '语音消息'):
                    session['title'] = text.strip()[:10]
                return sessions
    return sessions
