"""Memo storage with optional reminders and explicit completion timestamps.

Works both on the CAM (flat imports) and in tests (package imports).
"""
import argparse
import json
import os
import re
import secrets
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))
MAX_NOTES = 100
DEFAULT_PATH = Path('/root/.config/liminal-desk/notes.json')
REPEATS = ('none', 'daily', 'weekly', 'weekdays')
KINDS = ('note', 'timer', 'meeting')
STATUSES = ('pending', 'done', 'cancelled', 'expired')
SOURCES = ('local', 'calendar')
REPEAT_LABELS = {'daily': '每天', 'weekly': '每周', 'weekdays': '工作日'}

_CN_DIGITS = {
    '零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4,
    '五': 5, '六': 6, '七': 7, '八': 8, '九': 9,
}
_NUMBER = r'(?:\d{1,3}|[零〇一二两三四五六七八九十]{1,3})'
_RELATIVE_DAY = re.compile(r'(大后天|后天|明天|明早|明晚|今晚|今天|今日)')
_WEEK_DAY = re.compile(r'(下周|下星期|本周|这周|周|星期)([一二三四五六日天])')
_MONTH_DAY = re.compile(
    rf'(?:(?P<year>\d{{4}})\s*年\s*)?(?P<month>{_NUMBER})\s*月\s*(?P<day>{_NUMBER})\s*[日号]?')
_TIME = re.compile(
    rf'(?P<period>凌晨|清晨|早上|早晨|上午|中午|下午|傍晚|晚上|夜里|夜间)?\s*'
    rf'(?P<hour>{_NUMBER})\s*(?:[:：]\s*(?P<minute1>\d{{1,2}})|'
    rf'[点时](?P<tail>半|一刻|三刻|(?P<minute2>{_NUMBER})\s*分?)?)')


def _number(text):
    text = (text or '').strip()
    if text.isdigit():
        return int(text)
    if text in _CN_DIGITS:
        return _CN_DIGITS[text]
    if '十' in text:
        left, right = text.split('十', 1)
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    if text and all(ch in _CN_DIGITS for ch in text):
        return int(''.join(str(_CN_DIGITS[ch]) for ch in text))
    raise ValueError('时间数字不正确')


def _spoken_time(value, now_epoch=None):
    """Parse common Chinese calendar expressions without guessing dates."""
    text = value.strip()
    time_match = _TIME.search(text)
    if time_match is None:
        return None
    hour = _number(time_match.group('hour'))
    minute = 0
    if time_match.group('minute1') is not None:
        minute = int(time_match.group('minute1'))
    else:
        tail = time_match.group('tail')
        if tail == '半':
            minute = 30
        elif tail == '一刻':
            minute = 15
        elif tail == '三刻':
            minute = 45
        elif time_match.group('minute2') is not None:
            minute = _number(time_match.group('minute2'))
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise ValueError('时间格式不正确')

    period = time_match.group('period')
    relative = _RELATIVE_DAY.search(text)
    relative_word = relative.group(1) if relative else ''
    if period is None and relative_word in ('今晚', '明晚'):
        period = '晚上'
    if period is None and relative_word == '明早':
        period = '早上'
    roll_day = False
    if period in ('晚上', '夜里', '夜间') and hour == 12:
        hour = 0
        roll_day = True
    elif period in ('下午', '傍晚', '晚上', '夜里', '夜间') and hour < 12:
        hour += 12
    elif period == '中午' and hour < 11:
        hour += 12
    elif period == '凌晨' and hour == 12:
        hour = 0

    stamp = time.time() if now_epoch is None else float(now_epoch)
    current = datetime.fromtimestamp(stamp, TZ)
    today = current.date()
    date_match = _MONTH_DAY.search(text)
    week_match = _WEEK_DAY.search(text)
    explicit_date = False
    if date_match is not None:
        explicit_date = True
        year = int(date_match.group('year')) if date_match.group('year') else current.year
        month, day = _number(date_match.group('month')), _number(date_match.group('day'))
        try:
            selected = datetime(year, month, day, hour, minute, tzinfo=TZ).date()
        except ValueError:
            raise ValueError('日期格式不正确')
        if date_match.group('year') is None:
            candidate = datetime(selected.year, selected.month, selected.day,
                                 hour, minute, tzinfo=TZ)
            if candidate <= current:
                try:
                    selected = selected.replace(year=selected.year + 1)
                except ValueError:
                    raise ValueError('日期格式不正确')
        base = selected
    elif relative is not None:
        offsets = {'今天': 0, '今日': 0, '今晚': 0, '明天': 1,
                   '明早': 1, '明晚': 1, '后天': 2, '大后天': 3}
        base = today + timedelta(days=offsets[relative_word])
    elif week_match is not None:
        prefix, weekday_text = week_match.groups()
        weekday = '一二三四五六日天'.index(weekday_text)
        monday = today - timedelta(days=today.weekday())
        if prefix in ('下周', '下星期'):
            monday += timedelta(days=7)
        base = monday + timedelta(days=weekday)
        if prefix in ('本周', '这周') and base < today:
            raise ValueError('这个日期已经过去')
        if prefix in ('周', '星期'):
            if base < today:
                base += timedelta(days=7)
    else:
        base = today

    if roll_day:
        base += timedelta(days=1)
    candidate = datetime(base.year, base.month, base.day, hour, minute, tzinfo=TZ)
    if candidate <= current:
        if explicit_date or relative_word in ('今天', '今日', '今晚') or week_match is not None:
            raise ValueError('提醒时间已经过去')
        candidate += timedelta(days=1)
    return candidate


def now_iso(stamp=None):
    return datetime.fromtimestamp(time.time() if stamp is None else stamp, TZ).isoformat(timespec='seconds')


def after(seconds, now=None):
    stamp = time.time() if now is None else now
    return datetime.fromtimestamp(stamp + float(seconds), TZ).isoformat()


def parse_time(value, now_epoch=None):
    if value is None or value == '':
        return None
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError('时间格式不正确')
    text = value.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        moment = _spoken_time(text, now_epoch)
        if moment is None:
            raise ValueError('时间格式不正确，请用带日期的具体时间')
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=TZ)
    else:
        moment = moment.astimezone(TZ)
    return moment.isoformat()


def stamp_of(iso):
    return datetime.fromisoformat(iso).timestamp()


def new_id(stamp=None):
    return 'n-' + time.strftime('%Y%m%d-%H%M%S', time.localtime(time.time() if stamp is None else stamp)) + '-' + secrets.token_hex(2)


@contextmanager
def _locked(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.with_suffix('.lock').open('a') as lock:
        if os.name == 'posix':
            try:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
            except (ImportError, OSError):
                pass
        yield


def normalize(items):
    result = []
    if not isinstance(items, list):
        return result
    for index, item in enumerate(items):
        if isinstance(item, str) and item.strip():
            result.append(dict(id='legacy-%d' % (index + 1), text=item.strip(), created_at='', completed_at=None,
                               remind_at=None, status='pending', fired_at=None, kind='note',
                               repeat='none', early_minutes=0, source='local', external_id=None,
                               snoozed_at=None))
        elif isinstance(item, dict) and isinstance(item.get('text'), str) and item['text'].strip():
            status = item.get('status')
            remind = item.get('remind_at')
            try:
                remind = parse_time(remind) if remind else None
            except ValueError:
                remind = None
            repeat = item.get('repeat')
            early = item.get('early_minutes')
            kind = item.get('kind')
            source = item.get('source')
            external = item.get('external_id')
            external = external.strip() if isinstance(external, str) and external.strip() else None
            snoozed = item.get('snoozed_at') if isinstance(item.get('snoozed_at'), str) else None
            completed = item.get('completed_at') if status == 'done' else None
            result.append(dict(id=str(item.get('id') or new_id()), text=item['text'].strip(),
                               created_at=item.get('created_at') or '',
                               completed_at=completed if isinstance(completed, str) else None,
                               remind_at=remind,
                               status=status if status in STATUSES else 'pending',
                               fired_at=item.get('fired_at'),
                               kind=kind if kind in KINDS else 'note',
                               repeat=repeat if repeat in REPEATS else 'none',
                               early_minutes=early if type(early) is int and 0 <= early <= 120 else 0,
                               source=source if source in SOURCES else 'local',
                               external_id=external, snoozed_at=snoozed))
    return result[-MAX_NOTES:]


def load(path):
    path = Path(path)
    try:
        return normalize(json.loads(path.read_text('utf8')))
    except (OSError, ValueError):
        return []


def save(path, notes):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix('.tmp')
    with os.fdopen(os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), 'w', encoding='utf8') as handle:
        json.dump(normalize(notes), handle, ensure_ascii=False, indent=1)
    os.replace(temporary, path)


def clear(path):
    """Remove every local memo and timer record under the same file lock."""
    with _locked(path):
        notes = load(path)
        count = len(notes)
        save(path, [])
    return count, []


def delete(path, ident):
    """Permanently remove one record and its pending reminder."""
    if not isinstance(ident, str) or not ident:
        raise ValueError('需要备忘录编号')
    with _locked(path):
        notes = load(path)
        for index, note in enumerate(notes):
            if note['id'] == ident:
                removed = notes.pop(index)
                save(path, notes)
                return removed, notes
    return None, notes


def add(path, text, remind_at=None, now=None, kind='note', repeat='none', early_minutes=0,
        source='local', external_id=None, completed=False):
    text = (text or '').strip() if isinstance(text, str) else ''
    if not 1 <= len(text) <= 100:
        raise ValueError('请用一到一百字记录')
    if type(completed) is not bool or (completed and (
            kind != 'note' or remind_at or repeat != 'none' or early_minutes)):
        raise ValueError('已完成的工作不能设置提醒')
    if kind not in KINDS:
        raise ValueError('提醒类型不正确')
    if repeat not in REPEATS:
        raise ValueError('重复方式不正确')
    if source not in SOURCES:
        raise ValueError('提醒来源不正确')
    if external_id is not None:
        if not isinstance(external_id, str) or not external_id.strip():
            raise ValueError('外部编号不正确')
        external_id = external_id.strip()
    if type(early_minutes) is not int or not 0 <= early_minutes <= 120:
        raise ValueError('提前提醒时间需为 0 到 120 分钟的整数')
    remind = parse_time(remind_at, now)
    if repeat != 'none' and not remind:
        raise ValueError('重复提醒需要设置提醒时间')
    if kind == 'meeting' and not remind:
        raise ValueError('会议提醒需要设置提醒时间')
    if kind == 'timer' and not remind:
        raise ValueError('倒计时需要设置提醒时间')
    with _locked(path):
        notes = load(path)
        created_at = now_iso(now)
        note = dict(id=new_id(now), text=text, created_at=created_at, remind_at=remind,
                    status='done' if completed else 'pending',
                    completed_at=created_at if completed else None, fired_at=None, kind=kind,
                    repeat=repeat, early_minutes=early_minutes,
                    source=source, external_id=external_id, snoozed_at=None)
        notes.append(note)
        save(path, notes)
    return note, notes


def upsert(path, text, external_id, remind_at=None, now=None, kind='note', repeat='none',
           early_minutes=0, source='local'):
    """Create or update a note keyed by external_id."""
    text = (text or '').strip() if isinstance(text, str) else ''
    if not 1 <= len(text) <= 100:
        raise ValueError('请用一到一百字记录')
    if not isinstance(external_id, str) or not external_id.strip():
        raise ValueError('需要外部编号')
    external_id = external_id.strip()
    if kind not in KINDS:
        raise ValueError('提醒类型不正确')
    if repeat not in REPEATS:
        raise ValueError('重复方式不正确')
    if source not in SOURCES:
        raise ValueError('提醒来源不正确')
    if type(early_minutes) is not int or not 0 <= early_minutes <= 120:
        raise ValueError('提前提醒时间需为 0 到 120 分钟的整数')
    remind = parse_time(remind_at, now)
    if repeat != 'none' and not remind:
        raise ValueError('重复提醒需要设置提醒时间')
    if kind == 'meeting' and not remind:
        raise ValueError('会议提醒需要设置提醒时间')
    if kind == 'timer' and not remind:
        raise ValueError('倒计时需要设置提醒时间')
    with _locked(path):
        notes = load(path)
        note = next((item for item in notes if item.get('external_id') == external_id), None)
        if note is None:
            note = dict(id=new_id(now), text=text, created_at=now_iso(now), remind_at=remind,
                        status='pending', completed_at=None, fired_at=None, kind=kind,
                        repeat=repeat, early_minutes=early_minutes,
                        source=source, external_id=external_id, snoozed_at=None)
            notes.append(note)
        else:
            if note.get('snoozed_at'):
                note.update(text=text, kind=kind, repeat=repeat,
                            source=source, external_id=external_id)
            else:
                note.update(text=text, remind_at=remind, kind=kind, repeat=repeat,
                            early_minutes=early_minutes, source=source, external_id=external_id)
            if note.get('status') == 'cancelled':
                note['status'] = 'pending'
                note['fired_at'] = None
        save(path, notes)
    return note, notes


def cancel_missing(path, source, keep_ids, now_epoch=None):
    """Cancel pending notes from source whose external_id is not in keep_ids."""
    keep = set(keep_ids or ())
    cancelled = []
    with _locked(path):
        notes = load(path)
        changed = False
        for note in notes:
            if (note.get('source') != source or note.get('status') != 'pending'
                    or not note.get('external_id') or note['external_id'] in keep
                    or note.get('snoozed_at')):
                continue
            if now_epoch is not None:
                if not note.get('remind_at'):
                    continue
                try:
                    when = stamp_of(note['remind_at'])
                except ValueError:
                    continue
                if when < now_epoch:
                    continue
            note['status'] = 'cancelled'
            changed = True
            cancelled.append(note)
        if changed:
            save(path, notes)
    return cancelled, notes


def done(path, ident, now=None):
    if not isinstance(ident, str) or not ident:
        raise ValueError('需要备忘录编号')
    with _locked(path):
        notes = load(path)
        for note in notes:
            if note['id'] == ident:
                # A repeated request (including one for an old, undated
                # completion) must never count yesterday's work again today.
                if note['status'] != 'done':
                    note.update(status='done', completed_at=now_iso(now))
                    save(path, notes)
                return note, notes
    return None, notes


def recent(path, count=5):
    return [note for note in load(path) if note.get('status') != 'cancelled'][-count:]


def _next_repeat(moment, repeat, now_epoch):
    if repeat == 'daily':
        step = timedelta(days=1)
    elif repeat == 'weekly':
        step = timedelta(days=7)
    elif repeat == 'weekdays':
        step = timedelta(days=1)
    else:
        return None
    nxt = moment + step
    if repeat == 'weekdays':
        while nxt.weekday() >= 5:
            nxt += timedelta(days=1)
    while nxt.timestamp() <= now_epoch:
        nxt += step
        if repeat == 'weekdays':
            while nxt.weekday() >= 5:
                nxt += timedelta(days=1)
    return nxt


def due(path, now_epoch):
    with _locked(path):
        notes = load(path)
        hits = []
        changed = False
        for note in notes:
            if note.get('status') == 'pending' and note.get('remind_at') and not note.get('fired_at'):
                try:
                    when = stamp_of(note['remind_at'])
                except ValueError:
                    continue
                early = note.get('early_minutes') or 0
                if when - early * 60 > now_epoch:
                    continue
                changed = True
                repeat = note.get('repeat') or 'none'
                if when < now_epoch - 86400:
                    if repeat == 'none':
                        note['status'] = 'expired'
                        note['fired_at'] = now_iso(now_epoch)
                    else:
                        moment = datetime.fromisoformat(note['remind_at'])
                        nxt = _next_repeat(moment, repeat, now_epoch)
                        if nxt is not None:
                            note['remind_at'] = nxt.isoformat(timespec='seconds')
                        note['fired_at'] = None
                    continue
                if repeat == 'none':
                    note['fired_at'] = now_iso(now_epoch)
                    hits.append(note)
                else:
                    hits.append(dict(note))
                    moment = datetime.fromisoformat(note['remind_at'])
                    nxt = _next_repeat(moment, repeat, now_epoch)
                    if nxt is not None:
                        note['remind_at'] = nxt.isoformat(timespec='seconds')
                    note['fired_at'] = None
                    note['status'] = 'pending'
        if changed:
            save(path, notes)
    return hits, notes


def snooze(path, ident, minutes, now=None):
    if not isinstance(ident, str) or not ident:
            raise ValueError('需要备忘录编号')
    if type(minutes) is not int or not 1 <= minutes <= 240:
        raise ValueError('延后时间需为 1 到 240 分钟的整数')
    stamp = time.time() if now is None else now
    with _locked(path):
        notes = load(path)
        for note in notes:
            if note['id'] == ident and note.get('status') == 'pending':
                moment = datetime.fromtimestamp(float(stamp) + minutes * 60, TZ)
                note['remind_at'] = moment.isoformat(timespec='seconds')
                note['fired_at'] = None
                note['early_minutes'] = 0
                note['snoozed_at'] = now_iso(stamp)
                save(path, notes)
                return note, notes
    return None, notes


def today(path, now_epoch):
    day = datetime.fromtimestamp(now_epoch, TZ).date()
    result = []
    for note in load(path):
        if note.get('status') != 'pending' or not note.get('remind_at') or note.get('fired_at'):
            continue
        try:
            moment = datetime.fromisoformat(note['remind_at'])
        except ValueError:
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=TZ)
        if moment.astimezone(TZ).date() == day:
            result.append(note)
    result.sort(key=lambda n: stamp_of(n['remind_at']))
    return result


def describe(note):
    if not isinstance(note, dict):
        return str(note)
    text = note.get('text', '')
    if note.get('kind') == 'timer':
        text = '倒计时：' + text
    elif note.get('kind') == 'meeting':
        text = '会议：' + text
    if note.get('remind_at'):
        when = note['remind_at'][5:16].replace('T', ' ')
        extras = []
        if note.get('early_minutes'):
            extras.append('提前%d分钟' % note['early_minutes'])
        repeat = note.get('repeat') or 'none'
        if repeat in REPEAT_LABELS:
            extras.append(REPEAT_LABELS[repeat] + '重复')
        text = '%s（%s%s）' % (text, when, ('，' + '，'.join(extras)) if extras else '')
    if note.get('status') == 'done':
        text += ' ✓'
    elif note.get('status') == 'expired':
        text += '（已过期）'
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(description='Liminal Desk memo CLI')
    parser.add_argument('--path', default=str(DEFAULT_PATH))
    sub = parser.add_subparsers(dest='command', required=True)
    listing = sub.add_parser('list')
    listing.add_argument('--json', action='store_true')
    add_parser = sub.add_parser('add')
    add_parser.add_argument('task')
    add_parser.add_argument('--remind-at')
    add_parser.add_argument('--repeat', default='none')
    add_parser.add_argument('--early-minutes', type=int, default=0)
    add_parser.add_argument('--kind', default='note')
    add_parser.add_argument('--json', action='store_true')
    done_parser = sub.add_parser('done')
    done_parser.add_argument('id')
    done_parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.command == 'list':
            notes = recent(args.path, 5)
            if args.json:
                print(json.dumps(notes, ensure_ascii=False))
            else:
                print('\n'.join(describe(note) for note in reversed(notes)) or '没有备忘录')
        elif args.command == 'add':
            note, _ = add(args.path, args.task, args.remind_at,
                          kind=args.kind, repeat=args.repeat, early_minutes=args.early_minutes)
            if args.json:
                print(json.dumps(note, ensure_ascii=False))
            else:
                print('已保存：' + describe(note))
        else:
            note, _ = done(args.path, args.id)
            if note is None:
                raise ValueError('没有这条备忘录')
            if args.json:
                print(json.dumps(note, ensure_ascii=False))
            else:
                print('已完成：' + note['text'])
    except ValueError as exc:
        if getattr(args, 'json', False):
            print(json.dumps(dict(error=str(exc)), ensure_ascii=False))
        else:
            print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
