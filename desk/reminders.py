"""Proactive reminder settings, quiet hours and weather-based daily alerts."""
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))
DEFAULTS = dict(
    water_minutes=45,
    walk_minutes=60,
    posture_hold_seconds=12,
    posture_repeat_seconds=60,
    quiet_start='22:30',
    quiet_end='07:30',
    proactive_min_gap_minutes=20,
    proactive_daily_max=6,
    voice_enabled=True,
    wake_enabled=True,
    wake_keyword='ni3 hao3 ai4 mi3',
    ai_care_enabled=False,
)
INT_RANGES = dict(water_minutes=(1, 240), walk_minutes=(1, 240), posture_hold_seconds=(3, 120),
                  posture_repeat_seconds=(15, 3600), proactive_min_gap_minutes=(1, 240),
                  proactive_daily_max=(1, 50))


def _minutes(text):
    if not isinstance(text, str) or len(text) != 5 or text[2] != ':':
        return None
    try:
        hour, minute = int(text[:2]), int(text[3:])
    except ValueError:
        return None
    if not (0 <= hour < 24 and 0 <= minute < 60):
        return None
    return hour * 60 + minute


class Settings:
    def __init__(self, path):
        self.path = Path(path)
        self.data = dict(DEFAULTS)
        self.load()

    def load(self):
        try:
            raw = json.loads(self.path.read_text('utf8'))
        except (OSError, ValueError):
            raw = {}
        data = dict(DEFAULTS)
        if isinstance(raw, dict):
            for key, default in DEFAULTS.items():
                value = raw.get(key, default)
                if isinstance(default, bool):
                    data[key] = value if isinstance(value, bool) else default
                elif isinstance(default, int):
                    low, high = INT_RANGES.get(key, (0, 10 ** 6))
                    if type(value) is int and low <= value <= high:
                        data[key] = value
                elif isinstance(default, str):
                    if key == 'wake_keyword':
                        if isinstance(value, str) and re.fullmatch(r'[a-z0-9 ]{1,80}', value):
                            data[key] = value
                    elif _minutes(value) is not None:
                        data[key] = value
        self.data = data
        return data

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self.path.with_suffix('.tmp')
        with os.fdopen(os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), 'w', encoding='utf8') as handle:
            json.dump(self.data, handle, ensure_ascii=False, indent=1)
        os.replace(temporary, self.path)


def local_time(now_epoch):
    return datetime.fromtimestamp(now_epoch, TZ)


def quiet(now_epoch, settings):
    current = local_time(now_epoch)
    minute = current.hour * 60 + current.minute
    start = _minutes(settings.get('quiet_start', DEFAULTS['quiet_start']))
    end = _minutes(settings.get('quiet_end', DEFAULTS['quiet_end']))
    if start is None or end is None or start == end:
        return False
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def day_of(now_epoch):
    return local_time(now_epoch).strftime('%Y-%m-%d')


class ReminderState:
    def __init__(self):
        self.day = ''
        self.count = 0
        self.last = 0.0
        self.rain_date = ''
        self.cold_date = ''

    def allow_extra(self, now_epoch, settings):
        today = day_of(now_epoch)
        if self.day != today:
            self.day, self.count = today, 0
        if quiet(now_epoch, settings):
            return False
        if self.count >= settings.get('proactive_daily_max', DEFAULTS['proactive_daily_max']):
            return False
        gap = settings.get('proactive_min_gap_minutes', DEFAULTS['proactive_min_gap_minutes']) * 60
        return now_epoch - self.last >= gap

    def record_extra(self, now_epoch, settings):
        today = day_of(now_epoch)
        if self.day != today:
            self.day, self.count = today, 0
        self.count += 1
        self.last = now_epoch


def weather_alert(data, now_epoch, state):
    if not isinstance(data, dict) or data.get('error'):
        return ''
    today = day_of(now_epoch)
    parts = []
    if data.get('rain') and state.rain_date != today:
        parts.append(data.get('rain_text') or '今天有雨，出门记得带伞')
        state.rain_date = today
    if data.get('cold') and state.cold_date != today:
        parts.append(data.get('cold_text') or '天气偏冷，注意添衣')
        state.cold_date = today
    return '；'.join(parts)
