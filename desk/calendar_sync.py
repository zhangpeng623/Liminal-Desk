"""Read-only local ICS calendar sync for Liminal Desk (stdlib only).

Imports meetings from an ICS file into memo notes (kind='meeting'). Repeating
events are expanded into one memo per occurrence inside the sync window, so
RRULE INTERVAL/BYDAY/COUNT/UNTIL are handled without touching the calendar.
Notes are keyed by a stable external_id (UID + occurrence start in UTC) and
updated in place on later syncs. Events removed from the calendar have their
still-pending future notes marked 'cancelled' (local notes are never touched).
"""
import argparse
import hashlib
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import memo
except ImportError:
    from . import memo

DEFAULT_PATH = Path('/root/.config/liminal-desk/calendar.ics')
TZ = timezone(timedelta(hours=8))
DEFAULT_EARLY_MINUTES = 10
MAX_SUMMARY = 100
MAX_OCCURRENCES_PER_EVENT = 500
WEEKDAYS = {'MO': 0, 'TU': 1, 'WE': 2, 'TH': 3, 'FR': 4, 'SA': 5, 'SU': 6}
_FIXED_ZONES = {
    'asia/shanghai': 8, 'asia/chongqing': 8, 'asia/harbin': 8, 'asia/urumqi': 8,
    'asia/hong_kong': 8, 'asia/macau': 8, 'asia/taipei': 8, 'asia/singapore': 8,
    'prc': 8, 'china standard time': 8, 'asia/tokyo': 9, 'asia/seoul': 9,
    'utc': 0, 'gmt': 0, 'etc/utc': 0, 'z': 0, 'europe/london': 0,
    'europe/paris': 1, 'europe/berlin': 1, 'america/new_york': -5,
    'america/los_angeles': -8,
}
_DURATION_RE = re.compile(
    r'^([+-])?P(?:(\d+)W|(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?)$', re.I)


def _resolve_tz(tzid):
    if not tzid:
        return TZ
    text = str(tzid).strip().strip('"').strip("'")
    key = text.lower()
    if key in _FIXED_ZONES:
        return timezone(timedelta(hours=_FIXED_ZONES[key]))
    match = re.fullmatch(r'(?:utc|gmt)?([+-])(\d{1,2})(?::?(\d{2}))?', key)
    if match:
        sign = 1 if match.group(1) == '+' else -1
        hours = int(match.group(2))
        minutes = int(match.group(3) or 0)
        return timezone(sign * timedelta(hours=hours, minutes=minutes))
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(text)
    except Exception:
        return TZ


def _parse_dt(value, params=None):
    """Parse ICS basic or common ISO datetime; returns (aware datetime, is_date_only)."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError('时间为空')
    text = value.strip()
    params = params or {}
    tzid = params.get('TZID')
    match = re.fullmatch(r'(\d{4})(\d{2})(\d{2})', text)
    if match:
        year, month, day = (int(part) for part in match.groups())
        return datetime(year, month, day, tzinfo=_resolve_tz(tzid)), True
    match = re.fullmatch(r'(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})?(Z)?', text, re.I)
    if match:
        year, month, day, hour, minute = (int(part) for part in match.groups()[:5])
        second = int(match.group(6) or 0)
        zone = timezone.utc if match.group(7) else _resolve_tz(tzid)
        return datetime(year, month, day, hour, minute, second, tzinfo=zone), False
    iso = text[:-1] + '+00:00' if text.endswith(('Z', 'z')) else text
    moment = None
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError:
        for fmt in ('%Y/%m/%d %H:%M:%S', '%Y/%m/%d %H:%M', '%Y-%m-%d %H:%M',
                    '%Y/%m/%d', '%Y-%m-%d'):
            try:
                moment = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if moment is None:
        raise ValueError('无法解析时间')
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_resolve_tz(tzid))
    return moment, False


def _unescape(value):
    def replace(match):
        token = match.group(1)
        return '\n' if token in ('n', 'N') else token
    return re.sub(r'\\([\\;,nN])', replace, value or '')


def _unfold(text):
    lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    result = []
    for line in lines:
        if line.startswith((' ', '\t')) and result:
            result[-1] += line[1:]
        else:
            result.append(line)
    return result


def _split_line(line):
    in_quotes = False
    split_at = -1
    for index, char in enumerate(line):
        if char == '"':
            in_quotes = not in_quotes
        elif char == ':' and not in_quotes:
            split_at = index
            break
    if split_at < 0:
        return None, None, None
    head, value = line[:split_at], line[split_at + 1:]
    parts = []
    buf = ''
    in_quotes = False
    for char in head:
        if char == '"':
            in_quotes = not in_quotes
        elif char == ';' and not in_quotes:
            parts.append(buf)
            buf = ''
        else:
            buf += char
    parts.append(buf)
    name = parts[0].strip().upper()
    params = {}
    for part in parts[1:]:
        if '=' in part:
            key, val = part.split('=', 1)
            params[key.strip().upper()] = val.strip().strip('"')
        elif part.strip():
            params[part.strip().upper()] = ''
    return name, params, value


def parse_ics(text):
    """Return list of raw VEVENT dicts from ICS text."""
    events = []
    current = None
    alarm = None
    for raw in _unfold(text):
        line = raw.strip()
        if not line:
            continue
        name, params, value = _split_line(line)
        if name is None:
            continue
        if name == 'BEGIN':
            component = (value or '').strip().upper()
            if component == 'VEVENT':
                current = dict(summary='', dtstart=None, dtstart_params=None,
                               uid=None, rrule=None, alarms=[])
                alarm = None
            elif component == 'VALARM' and current is not None:
                alarm = dict(trigger=None, trigger_params=None)
            continue
        if name == 'END':
            component = (value or '').strip().upper()
            if component == 'VALARM' and alarm is not None and current is not None:
                current['alarms'].append(alarm)
                alarm = None
            elif component == 'VEVENT' and current is not None:
                events.append(current)
                current = None
                alarm = None
            continue
        if current is None:
            continue
        if alarm is not None:
            if name == 'TRIGGER':
                alarm['trigger'] = (value or '').strip()
                alarm['trigger_params'] = params
            continue
        if name == 'SUMMARY':
            current['summary'] = _unescape(value)
        elif name == 'UID':
            current['uid'] = (value or '').strip()
        elif name == 'DTSTART':
            current['dtstart'] = (value or '').strip()
            current['dtstart_params'] = params
        elif name == 'RRULE':
            current['rrule'] = (value or '').strip()
    return events


def parse_rrule(value):
    rule = {}
    for part in (value or '').split(';'):
        part = part.strip()
        if not part:
            continue
        if '=' not in part:
            raise ValueError('重复规则不正确')
        key, val = part.split('=', 1)
        rule[key.strip().upper()] = val.strip()
    freq = (rule.get('FREQ') or '').upper()
    if freq not in ('DAILY', 'WEEKLY'):
        raise ValueError('不支持的重复频率')
    interval = 1
    if 'INTERVAL' in rule:
        interval = int(rule['INTERVAL'])
        if interval < 1:
            raise ValueError('重复间隔不正确')
    byday = None
    if 'BYDAY' in rule:
        days = set()
        for token in rule['BYDAY'].split(','):
            match = re.fullmatch(r'([+-]?\d+)?(MO|TU|WE|TH|FR|SA|SU)',
                                 token.strip().upper())
            if not match:
                raise ValueError('重复星期不正确')
            days.add(WEEKDAYS[match.group(2)])
        if not days:
            raise ValueError('重复星期不正确')
        byday = sorted(days)
    count = None
    if 'COUNT' in rule:
        count = int(rule['COUNT'])
        if count < 1:
            raise ValueError('重复次数不正确')
    until = None
    if 'UNTIL' in rule:
        until = _parse_dt(rule['UNTIL'])
    return dict(freq=freq, interval=interval, byday=byday, count=count, until=until)


def parse_duration_minutes(value):
    match = _DURATION_RE.fullmatch((value or '').strip())
    if not match or not any(match.group(i) for i in range(2, 7)):
        raise ValueError('时长格式不正确')
    sign = -1 if match.group(1) == '-' else 1
    weeks = int(match.group(2) or 0)
    days = int(match.group(3) or 0)
    hours = int(match.group(4) or 0)
    minutes = int(match.group(5) or 0)
    seconds = int(match.group(6) or 0)
    total = ((weeks * 7 + days) * 24 + hours) * 60 + minutes + seconds / 60.0
    return sign * total


def _alarm_early_minutes(alarms):
    early = None
    for alarm in alarms or []:
        if not alarm.get('trigger'):
            continue
        params = alarm.get('trigger_params') or {}
        if (params.get('VALUE') or '').upper() == 'DATE-TIME':
            continue
        try:
            minutes = parse_duration_minutes(alarm['trigger'])
        except ValueError:
            continue
        if minutes < 0:
            value = min(int(math.ceil(-minutes)), 120)
            if value > 0:
                early = value if early is None else max(early, value)
    return early


def _combine(date, moment):
    return datetime(date.year, date.month, date.day, moment.hour, moment.minute,
                    moment.second, moment.microsecond, tzinfo=moment.tzinfo)


def _daily_start_index(dtstart, step_days, byday, now):
    if byday is None:
        index = 0
        if now > dtstart:
            index = max(0, int(math.ceil(
                (now - dtstart).total_seconds() / (step_days * 86400.0))))
        return index, index
    allowed = set(byday)
    period = 7 // math.gcd(step_days, 7)
    pattern = [(dtstart.weekday() + step_days * k) % 7 for k in range(period)]
    per_period = sum(1 for weekday in pattern if weekday in allowed)
    index = 0
    if now > dtstart:
        index = max(0, int(math.ceil(
            (now - dtstart).total_seconds() / (step_days * 86400.0))))
    full, remainder = divmod(index, period)
    emitted = full * per_period + sum(1 for weekday in pattern[:remainder]
                                      if weekday in allowed)
    return index, emitted


def expand_occurrences(dtstart, rule, now, horizon_end):
    if rule is None:
        return [dtstart] if now <= dtstart <= horizon_end else []
    freq = rule['freq']
    interval = rule['interval']
    byday = rule['byday']
    count = rule['count']
    until = rule['until']
    until_dt = None
    if until is not None:
        until_dt, date_only = until
        if date_only:
            until_dt = until_dt.replace(hour=23, minute=59, second=59)
    if until_dt is not None and now > until_dt:
        return []
    results = []
    if freq == 'DAILY':
        step = timedelta(days=interval)
        allowed = set(byday) if byday is not None else None
        if count is not None:
            index, emitted = _daily_start_index(dtstart, interval, byday, now)
            if emitted >= count:
                return []
        else:
            index = max(0, (now.date() - dtstart.date()).days // interval)
            if index > 0:
                index -= 1
            emitted = 0
        current = dtstart + step * index
        guard = 0
        while current <= horizon_end and guard < MAX_OCCURRENCES_PER_EVENT:
            guard += 1
            if until_dt is not None and current > until_dt:
                break
            if allowed is None or current.weekday() in allowed:
                if count is not None:
                    if emitted >= count:
                        break
                    emitted += 1
                if now <= current <= horizon_end:
                    results.append(current)
            current += step
        return results
    week_start = dtstart.date() - timedelta(days=dtstart.weekday())
    days = byday if byday is not None else [dtstart.weekday()]
    if count is not None:
        first_week = sum(
            1 for weekday in sorted(days)
            if _combine(week_start + timedelta(days=weekday), dtstart) >= dtstart)
        if now.date() > week_start:
            weeks_delta = max(0, (now.date() - week_start).days // 7)
            week_step = max(0, weeks_delta // interval)
        else:
            week_step = 0
        emitted = 0 if week_step == 0 else first_week + (week_step - 1) * len(days)
        if emitted >= count:
            return []
        week_index = week_step * interval
    else:
        weeks_delta = max(0, (now.date() - week_start).days // 7)
        week_index = max(0, weeks_delta // interval - 1) * interval
        emitted = 0
    guard = 0
    while guard < MAX_OCCURRENCES_PER_EVENT:
        guard += 1
        ws = week_start + timedelta(days=7 * week_index)
        if ws > horizon_end.date() + timedelta(days=7):
            break
        for weekday in sorted(days):
            day = ws + timedelta(days=weekday)
            occurrence = _combine(day, dtstart)
            if occurrence < dtstart:
                continue
            if until_dt is not None and occurrence > until_dt:
                return results
            if count is not None:
                if emitted >= count:
                    return results
                emitted += 1
            if now <= occurrence <= horizon_end:
                results.append(occurrence)
        week_index += interval
    return results


def _prepare_event(raw):
    if not raw.get('dtstart'):
        raise ValueError('缺少开始时间')
    dtstart, _ = _parse_dt(raw['dtstart'], raw.get('dtstart_params'))
    dtstart = dtstart.astimezone(TZ)
    rule = parse_rrule(raw['rrule']) if raw.get('rrule') else None
    summary = (raw.get('summary') or '').strip() or '未命名会议'
    if len(summary) > MAX_SUMMARY:
        summary = summary[:MAX_SUMMARY]
    early = _alarm_early_minutes(raw.get('alarms'))
    if early is None:
        early = DEFAULT_EARLY_MINUTES
    uid = (raw.get('uid') or '').strip()
    return dict(summary=summary, dtstart=dtstart, rule=rule, early=early, uid=uid,
                raw_start=raw['dtstart'])


def _external_id(event, occurrence):
    stamp = occurrence.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    if event['uid']:
        return 'ics:%s:%s' % (event['uid'], stamp)
    seed = '|'.join((event['uid'], event['raw_start'], event['summary'], stamp))
    digest = hashlib.sha1(seed.encode('utf8')).hexdigest()[:16]
    return 'ics:nouid:' + digest


def _coerce_now(now):
    if now is None:
        return datetime.now(TZ)
    if isinstance(now, datetime):
        moment = now
    elif isinstance(now, (int, float)) and not isinstance(now, bool):
        moment = datetime.fromtimestamp(float(now), TZ)
    elif isinstance(now, str):
        moment, _ = _parse_dt(now)
    else:
        raise ValueError('时间格式不正确')
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=TZ)
    return moment.astimezone(TZ)


def sync(path=None, now=None, horizon_days=30, memo_path=None):
    calendar_path = Path(path) if path else DEFAULT_PATH
    notes_path = Path(memo_path) if memo_path else calendar_path.with_name('notes.json')
    result = dict(path=str(calendar_path), imported=0, updated=0, unchanged=0,
                  skipped=0, cancelled=0, events=0, parse_errors=0, out_of_range=0)
    try:
        now_dt = _coerce_now(now)
    except ValueError:
        result['error'] = '时间格式不正确'
        result['message'] = result['error']
        return result
    try:
        horizon = float(horizon_days)
        if horizon <= 0:
            raise ValueError
    except (TypeError, ValueError):
        result['error'] = '同步天数需为正数'
        result['message'] = result['error']
        return result
    horizon_end = now_dt + timedelta(days=horizon)
    try:
        text = calendar_path.read_text('utf-8-sig')
    except OSError:
        result['error'] = '找不到日历文件：%s' % calendar_path
        result['message'] = result['error']
        return result
    if not text.strip():
        result['error'] = '日历文件是空的'
        result['message'] = result['error']
        return result
    raw_events = parse_ics(text)
    if not raw_events and 'BEGIN:VCALENDAR' not in text.upper().replace(' ', ''):
        result['error'] = '日历文件格式不正确'
        result['message'] = result['error']
        return result
    result['events'] = len(raw_events)
    existing = memo.load(notes_path)
    existing_by_external = {note['external_id']: note for note in existing
                            if note.get('external_id')}
    desired = {}
    for raw in raw_events:
        try:
            event = _prepare_event(raw)
        except ValueError:
            result['skipped'] += 1
            result['parse_errors'] += 1
            continue
        occurrences = expand_occurrences(event['dtstart'], event['rule'], now_dt, horizon_end)
        if not occurrences:
            result['skipped'] += 1
            result['out_of_range'] += 1
            continue
        for occurrence in occurrences:
            external_id = _external_id(event, occurrence)
            if external_id in desired:
                continue
            desired[external_id] = dict(
                text=event['summary'],
                remind_at=occurrence.isoformat(timespec='seconds'),
                early_minutes=event['early'],
                kind='meeting', repeat='none', source='calendar')
    for external_id, spec in sorted(desired.items(),
                                    key=lambda item: (item[1]['remind_at'], item[0])):
        old = existing_by_external.get(external_id)
        if old is not None:
            if old.get('snoozed_at'):
                same = old.get('text') == spec['text'] and old.get('status') != 'cancelled'
            else:
                same = (old.get('text') == spec['text']
                        and old.get('remind_at') == spec['remind_at']
                        and old.get('kind') == spec['kind']
                        and old.get('repeat') == spec['repeat']
                        and old.get('early_minutes') == spec['early_minutes']
                        and old.get('source') == spec['source']
                        and old.get('status') != 'cancelled')
            if same:
                result['unchanged'] += 1
                continue
        try:
            note, _ = memo.upsert(notes_path, spec['text'], external_id, spec['remind_at'],
                                  now=now_dt.timestamp(), kind=spec['kind'],
                                  repeat=spec['repeat'], early_minutes=spec['early_minutes'],
                                  source=spec['source'])
        except (ValueError, OSError):
            result['skipped'] += 1
            continue
        existing_by_external[external_id] = note
        if old is None:
            result['imported'] += 1
        else:
            result['updated'] += 1
    cancelled, _ = memo.cancel_missing(notes_path, 'calendar', desired.keys(),
                                       now_epoch=now_dt.timestamp())
    result['cancelled'] = len(cancelled)
    message = '日历同步完成：导入 %d 条，更新 %d 条，跳过 %d 条' % (
        result['imported'], result['updated'], result['skipped'])
    if result['cancelled']:
        message += '，取消 %d 条' % result['cancelled']
    result['message'] = message
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description='Liminal Desk calendar sync CLI')
    parser.add_argument('--path')
    parser.add_argument('--memo-path')
    parser.add_argument('--now')
    parser.add_argument('--horizon-days', type=int, default=30)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        result = sync(args.path, now=args.now, horizon_days=args.horizon_days,
                      memo_path=args.memo_path)
    except Exception as exc:
        result = dict(error=str(exc), imported=0, updated=0, skipped=0)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif result.get('error'):
        print(result['error'], file=sys.stderr)
    else:
        print(result.get('message', ''))
    return 1 if result.get('error') else 0


if __name__ == '__main__':
    sys.exit(main())
