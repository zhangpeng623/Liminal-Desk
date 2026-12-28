import math
import socket
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

try:
    import daily, privacy, voice_archive
    from chatlog import (add_message as add_session_message, new_session,
                         update_user_text as update_session_text)
    from core import Agenda, Posture, feature, describe_note, DrinkDetector, CameraWatch, CupVision
    from memo import today as today_notes
    from chat import Chat, chime
    from activity import Activity
    from reminders import Settings, ReminderState, quiet, weather_alert
    from speech import WAKE_REPLY, speak, precache
    from wake import WakeController
    from weather import weather
    from voice_runtime.realtime import LAG_ERROR
except ImportError:
    from . import daily, privacy, voice_archive
    from .chatlog import (add_message as add_session_message, new_session,
                          update_user_text as update_session_text)
    from .core import Agenda, Posture, feature, describe_note, DrinkDetector, CameraWatch, CupVision
    from .memo import today as today_notes
    from .chat import Chat, chime
    from .activity import Activity
    from .reminders import Settings, ReminderState, quiet, weather_alert
    from .speech import WAKE_REPLY, speak, precache
    from .wake import WakeController
    from .weather import weather
    from .voice_runtime.realtime import LAG_ERROR

CAL_OPEN = '摄像头已打开，请坐直，正在校准坐姿'
CAL_START = '现在开始校准坐姿，请自然坐直。'
CAL_MOVE = '检测到机位变化，请坐直，正在重新校准'
CAL_DONE = '校准完成，已恢复坐姿监测'
GREETING_INTRO = '你好，我是艾米，你的办公助手。'
STARTUP_CAL_PENDING = 'pending'
STARTUP_CAL_DONE = 'done'
STARTUP_CAL_SKIPPED = 'skipped'
VISION_INTERVAL = 0.35
LOOP_DELAY = 0.06
VOICE_LOOP_DELAY = 0.08
DRAW_INTERVAL = 0.06
VOICE_DRAW_INTERVAL = 0.15
VOICE_RETRY_DELAYS = (1.0, 2.0, 4.0, 8.0)
VOICE_STABLE_SECONDS = 10.0
VOICE_RETRY_EXHAUSTED = '语音积压，自动重连失败，请点聊天重试'

RIGHT_X = 520
MAIN_X = 0
MAIN_W = RIGHT_X
HISTORY_PAGE_SIZE = 6
HISTORY_TOP = 92
HISTORY_ROW_H = 54
HISTORY_ROW_ACTIVE = 48
HISTORY_BTN_Y = 50
HISTORY_BTN_H = 40
HISTORY_BTN_W = 44
HISTORY_PREV_X = 344
HISTORY_PAGE_X = 392
HISTORY_PAGE_W = 64
HISTORY_NEXT_X = 460
MEMO_CARD = (16, 104, 488, 306)
MEMO_OLDER = (200, 52, 100, 42)
MEMO_BACK = (304, 52, 96, 42)
MEMO_NEWER = (404, 52, 100, 42)
DAILY_PAGE = -1
DAILY_OPEN = (174, 386, 172, 46)
DAILY_STATS = (20, 334, 224, 48)
DAILY_ASR = (266, 334, 224, 48)
MEMO_DONE = (186, 414, 148, 46)
CAM_BTN_Y = 8
CAM_BTN_H = 40
CAM_BTN_W = 112
CAM_CALIBRATE_X = 392
CAM_BACK_X = 512
WATER_PILL = (76, 4, 160, 40)
PANEL_X = RIGHT_X + 8
PANEL_W = 104
CHAT_CHIP = (244, 8, 140, 32)
WEATHER_CHIP = (388, 8, 124, 32)
SCROLL_TOP_RECT = (408, 58, 100, 24)
HISTORY_ROW_X = 16
HISTORY_ROW_W = 488

PALETTE = [
    (12, 29, 40),    # 0 ink
    (245, 249, 248), # 1 white
    (109, 231, 191), # 2 mint
    (255, 203, 118), # 3 amber
    (167, 196, 208), # 4 muted
    (38, 58, 70),    # 5 bubble
    (44, 116, 92),   # 6 bubble_user
    (52, 78, 94),    # 7 line
    (24, 46, 60),    # 8 surface
    (120, 148, 162), # 9 dim
    (232, 122, 110), # 10 danger
]

ERROR_TEXT = {
    '语音连接失败，请检查网络或绑定': '语音连接失败，点聊天重试',
    '连接失败，请检查网络与绑定': '语音连接失败，点聊天重试',
    '请检查面壁账户额度': '语音额度不足，请稍后重试',
    '语音已断开，请检查网络后重开': '语音已断开，点聊天重连',
    '外放调节失败，请重新开麦': '外放调节失败，重开聊天',
}


class VoiceRecovery:
    """Back off and reconnect only after the realtime audio backlog error."""
    def __init__(self, delays=VOICE_RETRY_DELAYS, stable_after=VOICE_STABLE_SECONDS):
        self.delays = tuple(float(delay) for delay in delays)
        self.stable_after = float(stable_after)
        self.reset()

    def reset(self):
        self.retry_at = None
        self.attempts = 0
        self.handled = False
        self.connected_since = None
        self.notice = ''

    def cancel(self):
        self.retry_at = None
        self.connected_since = None
        self.notice = ''
        self.handled = True

    def update(self, now, active, connected, error, microphone_disabled=False, can_retry=True):
        if microphone_disabled:
            self.cancel()
            return None
        if active:
            self.retry_at = None
            self.notice = ''
            self.handled = False
            if connected:
                if self.connected_since is None:
                    self.connected_since = now
                elif now - self.connected_since >= self.stable_after:
                    self.attempts = 0
            else:
                self.connected_since = None
            return None
        self.connected_since = None
        if self.retry_at is not None:
            if now < self.retry_at or not can_retry:
                return None
            self.retry_at = None
            return 'retry'
        if error == LAG_ERROR and not self.handled:
            self.handled = True
            if self.attempts >= len(self.delays):
                self.notice = VOICE_RETRY_EXHAUSTED
                return 'exhausted'
            delay = self.delays[self.attempts]
            self.attempts += 1
            self.retry_at = now + delay
            seconds = int(delay) if delay.is_integer() else delay
            self.notice = '语音积压，%s秒后自动重连' % seconds
            return 'scheduled'
        return None


def panel_layout():
    return dict(chat_y=10, chat_h=46,
                mute_y=62, mute_h=44,
                memo_y=112, memo_h=44,
                camera_y=162, camera_h=44,
                volume_label_y=216,
                volume_y=234, volume_h=42, volume_w=50, volume_gap=4,
                exit_y=284, exit_h=44,
                status_y=338, status_h=134)


def rect_contains(rect, x, y):
    rx, ry, rw, rh = rect
    return rx <= x < rx + rw and ry <= y < ry + rh


def panel_hit(x, y, layout=None):
    layout = panel_layout() if layout is None else layout
    if not (PANEL_X <= x < PANEL_X + PANEL_W):
        return None
    for name in ('chat', 'memo', 'mute', 'camera'):
        if layout[name + '_y'] <= y < layout[name + '_y'] + layout[name + '_h']:
            return name
    if layout['volume_y'] <= y < layout['volume_y'] + layout['volume_h']:
        vw = layout.get('volume_w', 50)
        vg = layout.get('volume_gap', 4)
        if PANEL_X <= x < PANEL_X + vw:
            return 'vol-'
        if PANEL_X + vw + vg <= x < PANEL_X + 2 * vw + vg:
            return 'vol+'
        return None
    if layout['exit_y'] <= y < layout['exit_y'] + layout['exit_h']:
        return 'exit'
    return None


def camera_page_hit(x, y):
    if rect_contains((CAM_CALIBRATE_X, CAM_BTN_Y, CAM_BTN_W, CAM_BTN_H), x, y):
        return 'calibrate'
    if rect_contains((CAM_BACK_X, CAM_BTN_Y, CAM_BTN_W, CAM_BTN_H), x, y):
        return 'back'
    return None


def history_page_state(sessions, scroll, page_size=HISTORY_PAGE_SIZE):
    sessions = list(sessions or [])
    pages = max(1, (len(sessions) + page_size - 1) // page_size)
    scroll = max(0, min(int(scroll or 0), pages - 1))
    start = scroll * page_size
    return dict(
        pages=pages,
        scroll=scroll,
        start=start,
        count=len(sessions),
        items=sessions[start:start + page_size],
        page_text='%d / %d' % ((scroll + 1, pages) if sessions else (0, 0)),
        prev_enabled=bool(sessions) and scroll > 0,
        next_enabled=bool(sessions) and (scroll + 1) * page_size < len(sessions),
    )


def history_hit(x, y, sessions, scroll):
    if y < 48:
        return None
    state = history_page_state(sessions, scroll)
    if rect_contains((HISTORY_PREV_X, HISTORY_BTN_Y, HISTORY_BTN_W, HISTORY_BTN_H), x, y):
        return 'prev' if state['prev_enabled'] else None
    if rect_contains((HISTORY_NEXT_X, HISTORY_BTN_Y, HISTORY_BTN_W, HISTORY_BTN_H), x, y):
        return 'next' if state['next_enabled'] else None
    if (HISTORY_TOP <= y < HISTORY_TOP + HISTORY_PAGE_SIZE * HISTORY_ROW_H and
            HISTORY_ROW_X <= x < HISTORY_ROW_X + HISTORY_ROW_W):
        index = (y - HISTORY_TOP) // HISTORY_ROW_H
        if y - (HISTORY_TOP + index * HISTORY_ROW_H) < HISTORY_ROW_ACTIVE:
            pos = state['scroll'] * HISTORY_PAGE_SIZE + index
            if 0 <= pos < state['count']:
                return ('select', pos)
    return None


def memo_page_state(notes, page):
    notes = list(notes or [])
    total = len(notes)
    try:
        page = int(page or 1)
    except (TypeError, ValueError):
        page = 1
    page = min(max(1, page), max(total, 1))
    return dict(
        notes=notes,
        total=total,
        page=page,
        note=notes[-page] if total else None,
        page_text='%d / %d' % ((page, total) if total else (0, 0)),
    )


def memo_button_hit(x, y):
    if rect_contains(MEMO_OLDER, x, y):
        return 'older'
    if rect_contains(MEMO_BACK, x, y):
        return 'back'
    if rect_contains(MEMO_NEWER, x, y):
        return 'newer'
    return None


def weather_summary(data):
    """Return (text, ready) for the top-bar weather chip."""
    if not isinstance(data, dict):
        return '天气获取中', False
    if data.get('error'):
        return '天气不可用', False
    city = str(data.get('city') or data.get('label') or '')
    low, high = data.get('min'), data.get('max')
    current = data.get('current_temp')
    if city and current is not None:
        try:
            short_city = city if len(city) <= 4 else city[:3] + '…'
            return ('%s %g℃' % (short_city, float(current)), True)
        except (TypeError, ValueError):
            pass
    if city and low is not None and high is not None:
        try:
            short_city = city if len(city) <= 4 else city[:3] + '…'
            return ('%s %d~%d℃' % (
                short_city, int(round(float(low))), int(round(float(high)))), True)
        except (TypeError, ValueError):
            return '天气不可用', False
    return '天气获取中', False


def memo_alert_payload(hits):
    parts = []
    kinds = set()
    for note in hits:
        kind = note.get('kind')
        kinds.add(kind)
        prefix = {'timer': '倒计时到了：', 'meeting': '会议提醒：'}.get(kind, '备忘录：')
        parts.append(prefix + note['text'])
    if kinds == {'timer'}:
        fallback = '时间到了'
    elif kinds & {'meeting', 'note'}:
        fallback = '备忘录时间到了'
    else:
        fallback = '有新的提醒'
    return '；'.join(parts), fallback


def due_alert_fallback(text):
    return '该喝水了' if '喝' in text else '休息一下'


def is_flashing(flash, key, now):
    return bool(flash) and flash[0] == key and now < flash[1]


def color_at(colors, index, fallback):
    return colors[index] if len(colors) > index else fallback


def text_width(text, scale):
    units = 0.0
    for ch in str(text):
        units += 0.55 if ord(ch) < 128 else 1.0
    return units * 23.0 * scale


def fit_text(text, max_chars):
    text = str(text)
    if len(text) <= max_chars:
        return text
    return text[:max_chars - 1] + '…'


def fit_width(text, max_px, scale):
    text = str(text)
    if text_width(text, scale) <= max_px:
        return text
    while text and text_width(text + '…', scale) > max_px:
        text = text[:-1]
    return text + '…'


def friendly_error(text):
    text = str(text or '')
    return ERROR_TEXT.get(text, text)


def pose_color(text, mint, amber, danger, dim):
    text = str(text or '')
    if any(key in text for key in ('超时', '不可用', '关闭')):
        return danger
    if any(key in text for key in ('完成', '接近基准')):
        return mint
    if any(key in text for key in ('采样', '准备', '偏低', '前倾', '下沉', '暂停', '请坐', '保持', '校准')):
        return amber
    return dim


def draw_rect(frame, x, y, w, h, c, thickness=-1):
    if w <= 0 or h <= 0:
        return
    frame.draw_rect(int(x), int(y), int(w), int(h), c, thickness=thickness)


def draw_circle(frame, x, y, r, c, thickness=-1):
    if r <= 0:
        return
    frame.draw_circle(int(x), int(y), int(r), c, thickness=thickness)


def draw_line(frame, x1, y1, x2, y2, c, thickness=1):
    x1, y1, x2, y2 = int(x1), int(y1), int(x2), int(y2)
    try:
        frame.draw_line(x1, y1, x2, y2, c, thickness=int(thickness))
        return
    except Exception:
        pass
    try:
        frame.draw_line(x1, y1, x2, y2, c)
    except Exception:
        pass


def round_box(frame, x, y, w, h, r, c):
    x, y, w, h = int(x), int(y), int(w), int(h)
    if w <= 0 or h <= 0:
        return
    r = max(0, min(int(r), w // 2, h // 2))
    if r <= 0:
        frame.draw_rect(x, y, w, h, c, thickness=-1)
        return
    frame.draw_rect(x + r, y, w - 2 * r, h, c, thickness=-1)
    frame.draw_rect(x, y + r, w, h - 2 * r, c, thickness=-1)
    for cx, cy in ((x + r, y + r), (x + w - r, y + r),
                   (x + r, y + h - r), (x + w - r, y + h - r)):
        frame.draw_circle(cx, cy, r, c, thickness=-1)


def round_panel(frame, x, y, w, h, r, fill, border):
    round_box(frame, x, y, w, h, r, border)
    round_box(frame, x + 1, y + 1, w - 2, h - 2, max(0, r - 1), fill)


def outline_box(frame, x, y, w, h, c, t=2):
    frame.draw_rect(x, y, w, t, c, thickness=-1)
    frame.draw_rect(x, y + h - t, w, t, c, thickness=-1)
    frame.draw_rect(x, y, t, h, c, thickness=-1)
    frame.draw_rect(x + w - t, y, t, h, c, thickness=-1)


def icon_mic(frame, ix, iy, c):
    draw_circle(frame, ix + 9, iy + 4, 3, c)
    draw_rect(frame, ix + 6, iy + 4, 6, 6, c)
    draw_circle(frame, ix + 9, iy + 10, 3, c)
    draw_line(frame, ix + 2, iy + 9, ix + 2, iy + 12, c, 2)
    draw_line(frame, ix + 2, iy + 12, ix + 16, iy + 12, c, 2)
    draw_line(frame, ix + 16, iy + 9, ix + 16, iy + 12, c, 2)
    draw_line(frame, ix + 9, iy + 12, ix + 9, iy + 16, c, 2)
    draw_line(frame, ix + 5, iy + 16, ix + 13, iy + 16, c, 2)


def icon_stop(frame, ix, iy, c):
    draw_rect(frame, ix + 4, iy + 4, 10, 10, c)


def icon_note(frame, ix, iy, c):
    frame.draw_rect(ix + 3, iy + 2, 12, 14, c, thickness=2)
    draw_line(frame, ix + 6, iy + 6, ix + 12, iy + 6, c, 1)
    draw_line(frame, ix + 6, iy + 9, ix + 12, iy + 9, c, 1)
    draw_line(frame, ix + 6, iy + 12, ix + 12, iy + 12, c, 1)


def icon_back(frame, ix, iy, c):
    draw_line(frame, ix + 11, iy + 4, ix + 4, iy + 9, c, 2)
    draw_line(frame, ix + 4, iy + 9, ix + 11, iy + 14, c, 2)
    draw_line(frame, ix + 4, iy + 9, ix + 15, iy + 9, c, 2)


def icon_speaker(frame, ix, iy, c):
    draw_rect(frame, ix + 2, iy + 7, 3, 4, c)
    draw_rect(frame, ix + 5, iy + 5, 2, 8, c)
    draw_rect(frame, ix + 7, iy + 3, 2, 12, c)
    draw_line(frame, ix + 11, iy + 6, ix + 13, iy + 9, c, 1)
    draw_line(frame, ix + 13, iy + 9, ix + 11, iy + 12, c, 1)


def icon_speaker_muted(frame, ix, iy, c):
    draw_rect(frame, ix + 2, iy + 7, 3, 4, c)
    draw_rect(frame, ix + 5, iy + 5, 2, 8, c)
    draw_rect(frame, ix + 7, iy + 3, 2, 12, c)
    draw_line(frame, ix + 11, iy + 6, ix + 15, iy + 12, c, 2)
    draw_line(frame, ix + 15, iy + 6, ix + 11, iy + 12, c, 2)


def icon_camera(frame, ix, iy, c):
    frame.draw_rect(ix + 1, iy + 5, 14, 9, c, thickness=2)
    draw_circle(frame, ix + 8, iy + 9, 2, c)
    draw_rect(frame, ix + 5, iy + 3, 5, 2, c)


def icon_clock(frame, ix, iy, c):
    frame.draw_circle(ix + 9, iy + 9, 7, c, thickness=2)
    draw_line(frame, ix + 9, iy + 9, ix + 9, iy + 5, c, 2)
    draw_line(frame, ix + 9, iy + 9, ix + 12, iy + 10, c, 2)


def icon_power(frame, ix, iy, c):
    frame.draw_circle(ix + 9, iy + 10, 6, c, thickness=2)
    draw_line(frame, ix + 9, iy + 2, ix + 9, iy + 9, c, 2)


def icon_target(frame, ix, iy, c):
    frame.draw_circle(ix + 9, iy + 9, 6, c, thickness=2)
    draw_line(frame, ix + 9, iy + 1, ix + 9, iy + 4, c, 2)
    draw_line(frame, ix + 9, iy + 14, ix + 9, iy + 17, c, 2)
    draw_line(frame, ix + 1, iy + 9, ix + 4, iy + 9, c, 2)
    draw_line(frame, ix + 14, iy + 9, ix + 17, iy + 9, c, 2)


def icon_arrow_left(frame, ix, iy, c):
    draw_line(frame, ix + 10, iy + 4, ix + 5, iy + 9, c, 2)
    draw_line(frame, ix + 5, iy + 9, ix + 10, iy + 14, c, 2)


def icon_arrow_right(frame, ix, iy, c):
    draw_line(frame, ix + 8, iy + 4, ix + 13, iy + 9, c, 2)
    draw_line(frame, ix + 13, iy + 9, ix + 8, iy + 14, c, 2)


def icon_minus(frame, ix, iy, c):
    draw_rect(frame, ix + 3, iy + 8, 12, 3, c)


def icon_plus(frame, ix, iy, c):
    draw_rect(frame, ix + 3, iy + 8, 12, 3, c)
    draw_rect(frame, ix + 8, iy + 3, 3, 13, c)


def icon_drop(frame, x, y, c):
    draw_circle(frame, x + 5, y + 8, 4, c)
    draw_rect(frame, x + 3, y + 1, 4, 5, c)


def draw_button(frame, x, y, w, h, text, state, icon, label, colors,
                flash=False, r=10, align='left', scale=.74):
    ink, white, mint, amber, muted, bubble, line_c, surface, dim, danger = colors
    if state == 'primary':
        fill, fg, border = mint, ink, None
    elif state == 'active':
        fill, fg, border = amber, ink, None
    elif state == 'disabled':
        fill, fg, border = surface, dim, line_c
    elif state == 'danger':
        fill, fg, border = surface, danger, line_c
    else:
        fill, fg, border = bubble, white, line_c
    if border is None:
        round_box(frame, x, y, w, h, r, fill)
    else:
        round_panel(frame, x, y, w, h, r, fill, border)
    if state == 'active':
        draw_rect(frame, x + 6, y + 10, 4, h - 20, ink)
    ty = int(y + (h - 23 * scale) / 2)
    if not text:
        if icon is not None:
            icon(frame, x + (w - 18) // 2, y + (h - 18) // 2, fg)
    elif icon is not None:
        tw = text_width(text, scale)
        if align == 'center':
            ix = int(x + (w - 18 - 8 - tw) / 2)
        else:
            ix = x + 14
        icon(frame, ix, y + (h - 18) // 2, fg)
        label(ix + 26, ty, text, fg, scale)
    else:
        tw = text_width(text, scale)
        label(int(x + (w - tw) / 2), ty, text, fg, scale)
    if flash:
        outline_box(frame, x, y, w, h, white, 2)


def wrap_text(text, width=16, max_lines=None):
    lines = []
    for paragraph in str(text).splitlines() or ['']:
        if paragraph == '':
            lines.append('')
            continue
        while paragraph:
            lines.append(paragraph[:width])
            paragraph = paragraph[width:]
    lines = lines or ['']
    if max_lines and len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][:-1] + '…' if lines[-1] else '…'
    return lines


def layout_messages(messages, scroll, top, bottom, line_width=22):
    """Lay out visible chat bubbles top-to-bottom without drawing."""
    if not messages:
        return []
    scroll = min(scroll, max(0, len(messages) - 1))
    max_lines = max(1, (bottom - top - 32) // 22)
    selected = []
    total = 0
    index = len(messages) - 1 - scroll
    while index >= 0:
        message = messages[index]
        if not isinstance(message, dict):
            message = {}
        role = message.get('role', 'assistant')
        lines = wrap_text(message.get('text', ''), line_width, max_lines)
        when = message.get('time') if isinstance(message.get('time'), str) else ''
        height = (32 if when else 14) + len(lines) * 22
        gap = 0
        if selected:
            gap = 10 if selected[-1]['role'] != role else 4
        if selected and total + gap + height > bottom - top:
            break
        selected.append(dict(role=role, lines=lines, height=height, when=when))
        total += gap + height
        index -= 1
    if not selected:
        return []
    bubbles = []
    y = max(top, bottom - total)
    prev_role = None
    for item in reversed(selected):
        role, lines, height, when = (item['role'], item['lines'],
                                     item['height'], item['when'])
        if prev_role is not None:
            y += 10 if prev_role != role else 4
        est = 0.0
        for line_text in lines:
            est = max(est, sum(1.0 if ord(ch) > 127 else 0.55 for ch in line_text))
        width = min(372, max(96, int(round(est * 15.2 + 24))))
        x = 468 - width if role == 'user' else 50
        bubbles.append(dict(role=role, lines=lines, height=height, when=when,
                            x=x, y=y, width=width, show_avatar=role != prev_role))
        prev_role = role
        y += height
    return bubbles


def greeting_followup_text(data, notes=None):
    if weather_available(data):
        parts = []
        city = data.get('city') or data.get('label') or ''
        if city:
            parts.append('今天' + city)
        current = data.get('current_temp')
        if current is not None:
            try:
                parts.append('现在气温%g度' % float(current))
            except (TypeError, ValueError):
                pass
        low, high = data.get('min'), data.get('max')
        if low is not None and high is not None:
            parts.append('全天预报%g到%g度' % (low, high))
        advice = []
        if data.get('rain'):
            advice.append(data.get('rain_text') or '有雨，出门记得带伞')
        if data.get('cold'):
            advice.append(data.get('cold_text') or '天气偏冷，注意添衣')
        text = '，'.join(parts)
        if advice:
            text += '，' + '，'.join(advice)
        text += '。'
    else:
        text = ''
    items = []
    if isinstance(notes, (list, tuple)):
        for note in notes:
            if not isinstance(note, dict) or note.get('status') not in (None, 'pending'):
                continue
            if note.get('fired_at'):
                continue
            remind = note.get('remind_at')
            if not isinstance(remind, str) or 'T' not in remind:
                continue
            when = remind.split('T', 1)[1][:5]
            if len(when) != 5:
                continue
            content = str(note.get('text') or '').strip().replace('\n', ' ')
            if not content:
                continue
            if len(content) > 12:
                content = content[:11] + '…'
            items.append('%s %s' % (when, content))
            if len(items) >= 3:
                break
    if items:
        prefix = text.rstrip('。')
        text = (prefix + '，' if prefix else '') + '注意：' + '；'.join(items)
    return text


def greeting_text(data, notes=None):
    return GREETING_INTRO + greeting_followup_text(data, notes)


def weather_available(data):
    return (isinstance(data, dict) and not data.get('error') and
            bool(data.get('city') or data.get('label') or data.get('min') is not None))


def pc_online():
    try:
        from bridge import ask as ask_pc
    except ImportError:
        try:
            from .bridge import ask as ask_pc
        except ImportError:
            return False
    try:
        return 'error' not in (ask_pc('time') or {})
    except Exception:
        return False


def _mixer_playback_level(level):
    try:
        from voice_runtime import mixer
    except ImportError:
        from .voice_runtime import mixer
    try:
        mixer.playback_level(level)
    except Exception:
        pass


def pose_people(result):
    """Copy MaixPy Objects while their native owner is still alive."""
    people = []
    for item in result:
        pts = list(item.points)
        if len(pts) != 34 or not all(math.isfinite(v) for v in pts):
            raise ValueError('expected 17 finite keypoint pairs, got %d values' % len(pts))
        people.append(SimpleNamespace(points=pts))
    return people


def pose_hint(people, pair):
    if not people:
        return '未检出，请稍微退后'
    if len(people) > 1:
        return '请单人入镜'
    pts = people[0].points
    if not (0 < pts[1] < 480 and 0 < pts[0] < 640):
        return '请露出鼻尖'
    if not all(0 < pts[i] < 640 and 0 < pts[i+1] < 480 for i in (10, 12)):
        return '请露出双肩'
    width = abs(pts[10] - pts[12])
    if width < 80:
        return '肩宽 %dpx，请靠近' % width
    if pair is None:
        if abs(pts[11]-pts[13]) > .50*width:
            return '双肩倾斜过大'
        return '请调整镜头高度'
    if abs(pair[2]) > .35:
        return '侧身已识别 · 肩宽 %dpx' % width
    return '已识别 · 肩宽 %dpx' % width


def draw_messages(frame, ui, top, bottom, colors, label, box, messages):
    ink, white, mint, amber, muted = colors[:5]
    bubble = color_at(colors, 5, muted)
    bubble_user = color_at(colors, 6, mint)
    bubbles = layout_messages(messages, getattr(ui, 'scroll', 0), top, bottom)
    if not bubbles:
        return

    def rbox(x, y, w, h, r, c):
        r = max(0, min(r, w // 2, h // 2))
        if r <= 0:
            box(x, y, w, h, c)
            return
        box(x + r, y, w - 2 * r, h, c)
        box(x, y + r, w, h - 2 * r, c)
        for cx, cy in ((x + r, y + r), (x + w - r, y + r),
                       (x + r, y + h - r), (x + w - r, y + h - r)):
            frame.draw_circle(cx, cy, r, c, thickness=-1)

    for item in bubbles:
        role, lines, when = item['role'], item['lines'], item['when']
        x, y = item['x'], item['y']
        width, height = item['width'], item['height']
        if item['show_avatar']:
            if role == 'user':
                frame.draw_circle(490, y + 16, 14, amber, thickness=-1)
                label(482, y + 8, '我', ink, .68)
            else:
                frame.draw_circle(28, y + 16, 14, mint, thickness=-1)
                label(20, y + 8, '艾', ink, .68)
        if role == 'user':
            rbox(x, y, width, height, 10, bubble_user)
        else:
            rbox(x, y, width, height, 10, bubble)
        for i, line_text in enumerate(lines):
            label(x + 12, y + 10 + i * 22, line_text, white, .66)
        if when:
            stamp = when[:5]
            tw = text_width(stamp, .52)
            label(int(x + width - 12 - tw), y + height - 20, stamp,
                  white if role == 'user' else muted, .52)


def _centered(label, cx, y, text, c, scale):
    label(int(cx - text_width(text, scale) / 2), y, text, c, scale)


def _notice_geometry(ui, now, x, w, bottom):
    notice = getattr(ui, 'notice', '')
    if now >= getattr(ui, 'until', 0) or not notice:
        return None
    lines = wrap_text(notice, 28, 2)
    h = 14 + 20 * len(lines)
    return dict(x=x, y=bottom - h, w=w, h=h, lines=lines,
                kind=getattr(ui, 'notice_kind', 'info') or 'info')


def _draw_notice(frame, notice, pal, label):
    ink, white, mint, amber, muted, bubble, line_c, surface, dim, danger = pal
    kind = notice['kind']
    accent = {'success': mint, 'warning': amber, 'error': danger}.get(kind, mint)
    x, y, w, h = notice['x'], notice['y'], notice['w'], notice['h']
    round_box(frame, x, y, w, h, 10, bubble)
    round_box(frame, x + 8, y + 8, 4, h - 16, 2, accent)
    cx, cy = x + 30, y + 18
    frame.draw_circle(cx, cy, 9, accent, thickness=-1)
    if kind == 'success':
        draw_line(frame, cx - 4, cy, cx - 1, cy + 4, ink, 2)
        draw_line(frame, cx - 1, cy + 4, cx + 5, cy - 3, ink, 2)
    elif kind in ('warning', 'error'):
        draw_rect(frame, cx - 1, cy - 5, 3, 7, ink)
        draw_rect(frame, cx - 1, cy + 3, 3, 3, ink)
    else:
        draw_rect(frame, cx - 1, cy - 4, 3, 2, ink)
        draw_rect(frame, cx - 1, cy - 1, 3, 6, ink)
    for i, line_text in enumerate(notice['lines']):
        label(x + 48, y + 8 + i * 20, line_text, white, .64)


def _draw_topbar(frame, ui, now, pal, label, flash):
    ink, white, mint, amber, muted, bubble, line_c, surface, dim, danger = pal
    frame.draw_rect(0, 0, MAIN_W, 48, surface, thickness=-1)
    frame.draw_rect(0, 47, MAIN_W, 1, line_c, thickness=-1)
    frame.draw_circle(18, 24, 5, mint, thickness=-1)
    label(28, 13, '艾米', mint, .86)
    px, py, pw, ph = WATER_PILL
    round_panel(frame, px, py, pw, ph, 10, bubble, line_c)
    if is_flashing(flash, 'water', now):
        outline_box(frame, px, py, pw, ph, white, 2)
    icon_drop(frame, px + 12, py + 15, mint)
    remain = max(0, int(ui.agenda.water - now + .99))
    label(px + 26, py + 12, '喝水 %02d:%02d' % divmod(remain, 60), white, .66)
    round_box(frame, px + 118, py + 7, 28, 26, 6, amber)
    label(px + 125, py + 13, '试', ink, .62)

    chat = ui.chat
    live = chat.active()
    error = str(getattr(chat, 'error', '') or '')
    cx, cy, cw, ch = CHAT_CHIP
    if live and error:
        chip_fill, chip_border, dot_c, text_c = danger, None, ink, ink
        chip_text = fit_width(friendly_error(error), cw - 36, .62)
    elif live:
        left = max(0, int(getattr(chat, 'until', 0) - now))
        status = getattr(chat, 'status', '') or '聊天中'
        chip_text = status + (
            ' %02d:%02d' % divmod(left, 60) if left else '')
        chip_text = fit_width(chip_text, cw - 36, .62)
        chip_fill, chip_border, dot_c, text_c = mint if status == '请说话' else amber, None, ink, ink
    elif error:
        chip_fill, chip_border, dot_c, text_c = bubble, danger, danger, danger
        chip_text = fit_width(friendly_error(error), cw - 36, .62)
    else:
        status = getattr(chat, 'status', '') or ''
        wake = getattr(ui, 'wake', None)
        if status == '语音关闭' and wake is not None and getattr(wake, 'ready', False):
            chip_text = '待命'
        else:
            chip_text = '语音关闭' if status == '语音关闭' else '待命'
        chip_fill, chip_border, dot_c, text_c = bubble, line_c, dim, dim
    if chip_border is None:
        round_box(frame, cx, cy, cw, ch, 10, chip_fill)
    else:
        round_panel(frame, cx, cy, cw, ch, 10, chip_fill, chip_border)
    frame.draw_circle(cx + 14, cy + 16, 4, dot_c, thickness=-1)
    label(cx + 24, cy + 9, chip_text, text_c, .62)

    wx, wy, ww, wh = WEATHER_CHIP
    round_panel(frame, wx, wy, ww, wh, 10, bubble, line_c)
    data = getattr(ui, 'weather_data', None)
    weather_text, weather_ready = weather_summary(data)
    weather_c = white if weather_ready else dim
    label(wx + 8, wy + 10, fit_width(weather_text, ww - 16, .56), weather_c, .56)


def _draw_right_panel(frame, ui, now, pal, layout, label, flash):
    ink, white, mint, amber, muted, bubble, line_c, surface, dim, danger = pal
    bx, bw = PANEL_X, PANEL_W
    frame.draw_rect(RIGHT_X, 0, 1, 480, line_c, thickness=-1)

    chat = ui.chat
    live = chat.active()
    tone = getattr(ui, 'tone', None)
    tone_busy = tone is not None and not tone.done()
    if live:
        chat_state = 'active'
    elif tone_busy:
        chat_state = 'disabled'
    else:
        chat_state = 'primary'
    draw_button(frame, bx, layout['chat_y'], bw, layout['chat_h'],
                '关麦' if live else '聊天', chat_state,
                icon_stop if live else icon_mic, label, pal,
                flash=is_flashing(flash, 'chat', now))
    draw_button(frame, bx, layout['memo_y'], bw, layout['memo_h'],
                '返回' if ui.page else '备忘录', 'active' if ui.page else 'normal',
                icon_back if ui.page else icon_note, label, pal,
                flash=is_flashing(flash, 'memo', now))
    draw_button(frame, bx, layout['mute_y'], bw, layout['mute_h'],
                '开声音' if chat.silent else '静音',
                'active' if chat.silent else 'normal',
                icon_speaker_muted if chat.silent else icon_speaker,
                label, pal, flash=is_flashing(flash, 'mute', now))
    draw_button(frame, bx, layout['camera_y'], bw, layout['camera_h'],
                '摄像头', 'normal', icon_camera, label, pal,
                flash=is_flashing(flash, 'camera', now))
    label(bx, layout['volume_label_y'], '音量 %d%%' % chat.volume, white, .58)
    vy, vh = layout['volume_y'], layout['volume_h']
    vw = layout.get('volume_w', 50)
    vg = layout.get('volume_gap', 4)
    draw_button(frame, bx, vy, vw, vh, '',
                'disabled' if chat.volume <= 0 else 'normal',
                icon_minus, label, pal, flash=is_flashing(flash, 'vol-', now))
    draw_button(frame, bx + vw + vg, vy, vw, vh, '',
                'disabled' if chat.volume >= 100 else 'normal',
                icon_plus, label, pal, flash=is_flashing(flash, 'vol+', now))
    draw_button(frame, bx, layout['exit_y'], bw, layout['exit_h'],
                '退出', 'danger', icon_power, label, pal,
                flash=is_flashing(flash, 'exit', now))

    sx, sy, sw, sh = bx, layout['status_y'], bw, layout['status_h']
    round_panel(frame, sx, sy, sw, sh, 8, surface, line_c)
    dot_x, tx = sx + 9, sx + 18
    wake = getattr(ui, 'wake', None)
    if chat.active():
        wake_text = getattr(chat, 'status', '') or '聊天中'
        wake_c = mint if wake_text == '请说话' else amber
    elif getattr(ui, 'microphone_disabled', False):
        wake_text, wake_c = '麦克风已关闭', dim
    elif wake is None:
        wake_text, wake_c = '唤醒未启用', dim
    elif not getattr(wake, 'enabled', True):
        wake_text, wake_c = '唤醒已关闭', dim
    elif not getattr(wake, 'ready', False):
        wake_text, wake_c = (getattr(wake, 'status', '') or '唤醒启动中'), amber
    else:
        wake_text, wake_c = '唤醒就绪', mint
    label(tx, sy + 6, fit_text(wake_text, 6), white, .56)
    frame.draw_circle(dot_x, sy + 13, 4, wake_c, thickness=-1)
    activity = str(getattr(ui, 'activity', '') or '')
    tracker = getattr(ui, 'tracker', None)
    present = bool(getattr(tracker, 'present', False)) if tracker is not None else False
    label(tx, sy + 26, fit_text(activity, 6), white, .56)
    frame.draw_circle(dot_x, sy + 33, 4, mint if present else amber, thickness=-1)
    draw_line(frame, sx + 8, sy + 48, sx + sw - 8, sy + 48, line_c, 1)
    if not getattr(ui, 'enabled', False):
        pose_text, pose_c = '摄像头关闭', danger
    else:
        pose_text = str(getattr(ui.pose, 'status', '') or '')
        pose_c = pose_color(pose_text, mint, amber, danger, dim)
    for i, line_text in enumerate(wrap_text(pose_text, 6, 2)):
        label(tx, sy + 54 + i * 18, line_text, pose_c, .56)
    frame.draw_circle(dot_x, sy + 61, 4, pose_c, thickness=-1)


def _draw_chat_page(frame, ui, now, pal, label, flash):
    ink, white, mint, amber, muted, bubble, line_c, surface, dim, danger = pal
    round_panel(frame, 4, 52, 512, 424, 12, ink, line_c)
    # Text-only status page. Local ASR text is intentionally not rendered:
    # it is only a diagnostic aid and can be wrong while the cloud voice turn
    # is still correct.
    _centered(label, 260, 142, '艾米', mint, 1.55)
    mode = '云端语音' if ui.chat.active() else '语音待命'
    if getattr(ui, 'microphone_disabled', False):
        mode = '麦克风已关'
    camera = '镜头本地处理' if getattr(ui, 'camera_ready', False) else '镜头未启用'
    _centered(label, 260, 232, camera + '  ·  ' + mode, muted, .62)

    chat = ui.chat
    tone = getattr(ui, 'tone', None)
    wake = getattr(ui, 'wake', None)
    if chat.active():
        status = getattr(chat, 'status', '') or '聊天中'
        if status == '请说话':
            detail = '语音已连接云端，请直接说'
        elif status == '回答中':
            detail = '正在回答，请稍等'
        else:
            detail = '正在连接语音'
        status_color = mint if status == '请说话' else amber
    elif tone is not None and not tone.done():
        status, detail, status_color = '正在播报提醒', '请稍等', amber
    elif getattr(ui, 'microphone_disabled', False):
        status, detail, status_color = '麦克风已关闭', '点右侧「聊天」重新打开麦克风', dim
    elif wake is not None and getattr(wake, 'ready', False):
        status, detail, status_color = '艾米待命', '说「你好艾米」唤醒我', mint
    elif wake is not None and getattr(wake, 'enabled', True):
        status, detail, status_color = '唤醒准备中', '也可以点右侧「聊天」', amber
    else:
        status, detail, status_color = '艾米待命', '点右侧「聊天」开始说话', muted
    round_panel(frame, 146, 282, 228, 46, 14, surface, line_c)
    _centered(label, 260, 294, status, status_color, .82)
    _centered(label, 260, 348, detail, muted, .60)
    notice = _notice_geometry(ui, now, 16, 488, 470)
    if notice:
        _draw_notice(frame, notice, pal, label)
    else:
        draw_button(frame, *DAILY_OPEN, '今日总结', 'normal', None, label, pal,
                    align='center', scale=.72)


def _draw_daily(frame, ui, now, pal, label):
    ink, white, mint, amber, muted, bubble, line_c, surface, dim, danger = pal
    data = ui.report
    label(24, 72, '今日总结', white, 1.02)
    label(144, 82, data['date'], muted, .62)
    draw_button(frame, *MEMO_NEWER, '返回', 'normal', None, label, pal,
                align='center', scale=.70)
    for i, (title, key) in enumerate((('今日新增', 'created'), ('今日完成', 'completed'),
                                      ('今日到期待办', 'pending_today'))):
        x = 24 + 160*i
        round_panel(frame, x, 122, 148, 88, 12, bubble, line_c)
        label(x+14, 134, title, muted, .62)
        label(x+14, 159, str(data[key]), mint if i == 1 else white, 1.14)
    if data['presence_seconds'] is None:
        label(24, 236, '在座、饮水动作与坐姿提醒统计已关闭', muted, .72)
    else:
        label(24, 236, '在座 %d 分钟    饮水动作 %d 次    坐姿提醒 %d 次' %
              (data['presence_seconds']//60, data['drinks'], data['posture_alerts']), white, .68)
    label(24, 279, '在座不等于工时。开启统计后仅在本机保存当天累计值。', muted, .59)
    active = ui.prefs['stats_enabled']
    draw_button(frame, *DAILY_STATS, '行为统计' + (' · 已开' if active else ' · 已关'),
                'active' if active else 'normal', None, label, pal, align='center', scale=.68)
    cloud = ui.prefs.get('cloud_asr', False)
    draw_button(frame, *DAILY_ASR, '云端转写' + (' · 已开' if cloud else ' · 已关'),
                'active' if cloud else 'normal', None, label, pal, align='center', scale=.68)
    notice = _notice_geometry(ui, now, 16, 488, 470)
    if notice:
        _draw_notice(frame, notice, pal, label)
    else:
        label(24, 414, '语音对话和朗读备忘录会使用云端服务。', muted, .60)


def _draw_history_page(frame, ui, now, pal, label, flash):
    ink, white, mint, amber, muted, bubble, line_c, surface, dim, danger = pal
    frame.draw_rect(0, 48, MAIN_W, 432, ink, thickness=-1)
    label(16, 58, '历史会话', mint, .82)
    sessions = list(getattr(ui, 'sessions', []) or [])
    state = history_page_state(sessions, getattr(ui, 'history_scroll', 0))
    page_text = state['page_text']
    prev_on = state['prev_enabled']
    next_on = state['next_enabled']

    draw_button(frame, HISTORY_PREV_X, HISTORY_BTN_Y, HISTORY_BTN_W, HISTORY_BTN_H,
                '', 'normal' if prev_on else 'disabled', icon_arrow_left,
                label, pal, flash=is_flashing(flash, 'hist-prev', now))
    round_panel(frame, HISTORY_PAGE_X, 52, HISTORY_PAGE_W, 36, 8, bubble, line_c)
    _centered(label, HISTORY_PAGE_X + HISTORY_PAGE_W // 2, 63, page_text, white, .56)
    draw_button(frame, HISTORY_NEXT_X, HISTORY_BTN_Y, HISTORY_BTN_W, HISTORY_BTN_H,
                '', 'normal' if next_on else 'disabled', icon_arrow_right,
                label, pal, flash=is_flashing(flash, 'hist-next', now))
    if not sessions:
        frame.draw_circle(260, 176, 24, line_c, thickness=3)
        draw_line(frame, 260, 176, 260, 162, muted, 3)
        draw_line(frame, 260, 176, 273, 184, muted, 3)
        _centered(label, 260, 218, '还没有历史会话', white, .72)
        _centered(label, 260, 248, '和艾米聊过的内容会自动保存在这里', dim, .56)
    else:
        view_id = getattr(ui, 'view_id', None)
        for i, session in enumerate(state['items']):
            row_y = HISTORY_TOP + i * HISTORY_ROW_H
            row_x, row_w, row_h = HISTORY_ROW_X, HISTORY_ROW_W, HISTORY_ROW_ACTIVE
            current = session.get('id') == view_id
            round_panel(frame, row_x, row_y, row_w, row_h, 10,
                        bubble if current else surface, line_c)
            if current:
                draw_rect(frame, row_x + 8, row_y + 10, 4, 28, mint)
            title = fit_text(session.get('title') or '新会话', 14)
            label(row_x + 16, row_y + 6, title, white, .68)
            when = str(session.get('time') or '')
            if when:
                stamp = when[:5]
                tw = text_width(stamp, .52)
                label(int(row_x + row_w - 24 - tw), row_y + 8, stamp, muted, .52)
            msgs = session.get('messages') or []
            preview = ''
            if msgs:
                last = msgs[-1]
                preview = ('我：' if last.get('role') == 'user' else '艾：') + str(last.get('text') or '')
            preview = fit_text(preview.replace('\n', ' '), 28) or '（暂无消息）'
            label(row_x + 16, row_y + 27, preview, muted, .56)
            draw_line(frame, row_x + 470, row_y + 18, row_x + 476, row_y + 24, muted, 2)
            draw_line(frame, row_x + 476, row_y + 24, row_x + 470, row_y + 30, muted, 2)
            if is_flashing(flash, 'hist-row%d' % i, now):
                outline_box(frame, row_x, row_y, row_w, row_h, white, 2)
    notice = _notice_geometry(ui, now, 16, 488, 470)
    if notice:
        _draw_notice(frame, notice, pal, label)


def _draw_memo_page(frame, ui, now, pal, label, flash):
    ink, white, mint, amber, muted, bubble, line_c, surface, dim, danger = pal
    frame.draw_rect(0, 48, MAIN_W, 432, ink, thickness=-1)
    label(16, 58, '本机备忘录', mint, .82)
    notes = list(getattr(ui.agenda, 'notes', []) or [])
    state = memo_page_state(notes, getattr(ui, 'page', 1))
    total = state['total']
    page = state['page']
    page_text = state['page_text']
    round_panel(frame, 104, 58, 68, 24, 8, bubble, line_c)
    _centered(label, 104 + 34, 63, page_text, white, .56)

    if not total:
        frame.draw_rect(240, 146, 40, 48, line_c, thickness=3)
        draw_line(frame, 248, 162, 272, 162, muted, 2)
        draw_line(frame, 248, 176, 272, 176, muted, 2)
        draw_line(frame, 248, 190, 264, 190, muted, 2)
        _centered(label, 260, 216, '还没有备忘录', white, .72)
        _centered(label, 260, 246, '对艾米说「帮我记一下，明天下午三点交报告」', dim, .56)
        _centered(label, 260, 270, '或说「10 分钟后提醒我泡面」', dim, .56)
    else:
        note = state['note'] if isinstance(state['note'], dict) else {}
        draw_button(frame, MEMO_OLDER[0], MEMO_OLDER[1], MEMO_OLDER[2], MEMO_OLDER[3],
                    '上一条', 'normal' if page < total else 'disabled',
                    icon_arrow_left, label, pal,
                    flash=is_flashing(flash, 'memo-older', now),
                    align='center', scale=.70)
        draw_button(frame, MEMO_BACK[0], MEMO_BACK[1], MEMO_BACK[2], MEMO_BACK[3],
                    '返回', 'normal', None, label, pal,
                    flash=is_flashing(flash, 'memo-back', now),
                    align='center', scale=.70)
        draw_button(frame, MEMO_NEWER[0], MEMO_NEWER[1], MEMO_NEWER[2], MEMO_NEWER[3],
                    '下一条', 'normal' if page > 1 else 'disabled',
                    icon_arrow_right, label, pal,
                    flash=is_flashing(flash, 'memo-newer', now),
                    align='center', scale=.70)
        cx, cy, cw, ch = MEMO_CARD
        round_panel(frame, cx, cy, cw, ch, 12, bubble, line_c)
        kind = note.get('kind')
        if kind == 'timer':
            tag_text, tag_c = '倒计时', amber
        elif kind == 'meeting':
            tag_text, tag_c = '会议', amber
        else:
            tag_text, tag_c = '备忘录', mint
        round_box(frame, 32, 118, 64, 24, 8, surface)
        _centered(label, 64, 123, tag_text, tag_c, .54)
        status = note.get('status')
        if status == 'done':
            st_text, st_fill, st_c = '已完成', mint, ink
        elif status == 'expired':
            st_text, st_fill, st_c = '已过期', surface, dim
        elif note.get('fired_at'):
            st_text, st_fill, st_c = '已触发', mint, ink
        elif note.get('remind_at'):
            st_text, st_fill, st_c = '待提醒', amber, ink
        else:
            st_text, st_fill, st_c = '仅记录', surface, muted
        round_box(frame, 432, 118, 56, 24, 8, st_fill)
        _centered(label, 460, 123, st_text, st_c, .54)
        body = str(note.get('text') or '')
        for i, line_text in enumerate(wrap_text(body, 27, 8)):
            label(32, 148 + i * 25, line_text, white, .68)
        meta_parts = []
        remind = note.get('remind_at')
        if isinstance(remind, str) and len(remind) >= 16:
            meta_parts.append(remind[5:16].replace('T', ' ') + ' 提醒')
            if note.get('early_minutes'):
                try:
                    meta_parts.append('提前 %d 分钟' % int(note['early_minutes']))
                except (TypeError, ValueError):
                    pass
            repeat = note.get('repeat') or 'none'
            repeat_label = {'daily': '每天重复', 'weekly': '每周重复',
                            'weekdays': '工作日重复'}.get(repeat)
            if repeat_label:
                meta_parts.append(repeat_label)
        if meta_parts:
            for i, line_text in enumerate(wrap_text(' · '.join(meta_parts), 27, 2)):
                label(32, 350 + i * 20, line_text, muted, .56)
    notice = _notice_geometry(ui, now, 16, 488, 470)
    if notice:
        _draw_notice(frame, notice, pal, label)
    elif total and note.get('status') == 'pending' and note.get('repeat', 'none') == 'none':
        draw_button(frame, *MEMO_DONE, '标记完成', 'normal', None, label, pal,
                    align='center', scale=.69)


def _draw_camera_page(frame, ui, now, pal, label, flash):
    ink, white, mint, amber, muted, bubble, line_c, surface, dim, danger = pal
    enabled = bool(getattr(ui, 'enabled', False))
    pts = getattr(ui, 'points', None)
    if enabled and pts and len(pts) >= 26:
        def point(index):
            try:
                x, y = float(pts[2 * index]), float(pts[2 * index + 1])
            except (TypeError, ValueError, IndexError):
                return None
            if not (math.isfinite(x) and math.isfinite(y)):
                return None
            return int(round(x)), int(round(y))

        def inside(p):
            return p is not None and 0 <= p[0] < 640 and 0 <= p[1] < 480

        for a, b in ((5, 6), (11, 12), (5, 7), (7, 9), (6, 8), (8, 10)):
            pa, pb = point(a), point(b)
            if inside(pa) and inside(pb):
                draw_line(frame, pa[0], pa[1], pb[0], pb[1], line_c, 1)
        for index, c in ((0, amber), (5, mint), (6, mint),
                         (9, amber), (10, amber), (11, mint), (12, mint)):
            p = point(index)
            if inside(p):
                frame.draw_circle(p[0], p[1], 6, ink, thickness=-1)
                frame.draw_circle(p[0], p[1], 4, c, thickness=-1)
    for bx, by, bw, bh in getattr(ui, 'vessels', ()):
        frame.draw_rect(int(bx), int(by), int(bw), int(bh), mint, thickness=2)
    frame.draw_rect(0, 0, 640, 56, ink, thickness=-1)
    frame.draw_rect(0, 55, 640, 1, line_c, thickness=-1)
    label(16, 16, '摄像头', mint, .86)
    activity = str(getattr(ui, 'activity', '') or '')
    if enabled:
        dot_c = mint
    elif '重连' in activity:
        dot_c = amber
    else:
        dot_c = danger
    frame.draw_circle(90, 27, 5, dot_c, thickness=-1)
    label(102, 19, getattr(ui, 'pose_hint', '实时预览') if enabled else '等待连接', muted, .58)
    draw_button(frame, CAM_CALIBRATE_X, CAM_BTN_Y, CAM_BTN_W, CAM_BTN_H,
                '校准', 'normal' if enabled else 'disabled', icon_target, label, pal,
                flash=is_flashing(flash, 'cam-cal', now), align='center')
    draw_button(frame, CAM_BACK_X, CAM_BTN_Y, CAM_BTN_W, CAM_BTN_H,
                '返回', 'normal', icon_back, label, pal,
                flash=is_flashing(flash, 'cam-back', now), align='center')
    frame.draw_rect(0, 416, 640, 64, ink, thickness=-1)
    frame.draw_rect(0, 416, 640, 1, line_c, thickness=-1)
    tracker = getattr(ui, 'tracker', None)
    present = bool(getattr(tracker, 'present', False)) if tracker is not None else False
    frame.draw_circle(22, 434, 4, mint if (present and enabled) else amber, thickness=-1)
    if enabled and (getattr(ui.pose, 'calibrating', False) or getattr(ui.pose, 'rechecking', False)):
        activity = '坐姿校准中 · 请保持自然坐直'
    label(34, 424, fit_text(activity or '等待画面', 22), white, .70)
    if not enabled:
        pose_text, pose_c = '摄像头不可用，正在重试', danger
    else:
        pose_text = str(getattr(ui.pose, 'status', '') or '')
        pose_c = pose_color(pose_text, mint, amber, danger, dim)
    label(34, 448, fit_text(pose_text, 22), pose_c, .60)
    delta = getattr(ui.pose, 'delta', None)
    if delta and enabled:
        label(410, 451, '头%+d 肩%+d px' % delta, muted, .52)
    frame.draw_circle(456, 436, 4, amber, thickness=-1)
    label(464, 429, '鼻/腕', muted, .52)
    frame.draw_circle(514, 436, 4, mint, thickness=-1)
    label(522, 429, '肩/髋', muted, .52)
    if not enabled:
        round_panel(frame, 160, 160, 320, 140, 12, bubble, line_c)
        frame.draw_rect(282, 180, 28, 20, muted, thickness=2)
        frame.draw_circle(296, 190, 5, danger, thickness=-1)
        frame.draw_rect(288, 176, 10, 4, muted, thickness=-1)
        draw_line(frame, 278, 204, 314, 176, danger, 3)
        _centered(label, 320, 224, '摄像头不可用', white, .78)
        _centered(label, 320, 254, '正在自动重试，每 5 秒一次', dim, .56)
    notice = _notice_geometry(ui, now, 76, 488, 408)
    if notice:
        _draw_notice(frame, notice, pal, label)


def draw(frame, ui, now):
    colors = ui.colors
    ink, white, mint, amber, muted = colors[:5]
    bubble = color_at(colors, 5, muted)
    line_c = color_at(colors, 7, muted)
    surface = color_at(colors, 8, bubble)
    dim = color_at(colors, 9, muted)
    danger = color_at(colors, 10, amber)
    pal = (ink, white, mint, amber, muted, bubble, line_c, surface, dim, danger)
    flash = getattr(ui, 'flash', (None, 0)) or (None, 0)

    def label(x, y, text, c=white, size=.86):
        frame.draw_string(x, y, text, c, scale=size)

    if ui.camera_page:
        _draw_camera_page(frame, ui, now, pal, label, flash)
        return
    frame.draw_rect(0, 0, 640, 480, ink, thickness=-1)
    _draw_right_panel(frame, ui, now, pal, panel_layout(), label, flash)
    _draw_topbar(frame, ui, now, pal, label, flash)
    if ui.page == DAILY_PAGE:
        _draw_daily(frame, ui, now, pal, label)
    elif ui.page:
        _draw_memo_page(frame, ui, now, pal, label, flash)
    else:
        _draw_chat_page(frame, ui, now, pal, label, flash)


class CalibrationControl:
    def __init__(self):
        self.peer = None
        self.previous = None
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        # Linux abstract address disappears automatically on exit.
        self.sock.bind(b'\0liminal.desk.calibrate')

    def poll(self, ui, now):
        try:
            data, addr = self.sock.recvfrom(64)
        except BlockingIOError:
            return
        if not addr or data != b'calibrate':
            return
        if not ui.enabled or self.peer or (ui.pose.calibrating and not ui.pose.rechecking):
            reason = '摄像头未就绪' if not ui.enabled else '正在校准，请稍后再试'
            try:
                self.sock.sendto(('ERR ' + reason).encode(), addr)
            except OSError:
                pass
            return
        self.peer, self.previous = addr, None
        if not ui.pose.calibrating:
            ui.start_calibration(now)

    def report(self, ui):
        if not self.peer:
            return
        pose = ui.pose
        if not ui.enabled:
            msg = 'ERR 摄像头已断开'
        elif pose.calibrating:
            msg = 'RUN ' + pose.status
        else:
            msg = ('OK ' if pose.base else 'ERR ') + pose.status
        if msg != self.previous:
            try:
                self.sock.sendto(msg.encode(), self.peer)
                self.previous = msg
            except OSError:
                self.peer = None
        if not msg.startswith('RUN '):
            self.peer = None


class Desk:
    def __init__(self, agenda, colors, pool):
        self.agenda, self.colors, self.pool = agenda, colors, pool
        self.settings = agenda.settings
        agenda.interval = self.settings.data['water_minutes'] * 60
        agenda.move = self.settings.data['walk_minutes'] * 60
        now = time.monotonic()
        agenda.water = now + agenda.interval
        agenda.walk = now + agenda.move
        self.chat = Chat(agenda)
        self.chat.local_asr = True
        self.archive = voice_archive.Recorder(agenda.path.parent)
        self.restart_voice = False
        self.voice_recovery = VoiceRecovery()
        self.activity = '摄像头启动中'
        self.tracker = Activity()
        self.pose = Posture(hold=self.settings.data['posture_hold_seconds'],
                            repeat=self.settings.data['posture_repeat_seconds'])
        self.pose.auto = False
        self.drink = DrinkDetector()
        self.view = CameraWatch()
        self.cups = CupVision()
        self.vessels = []
        self.moved = False
        self.view_retry = 0
        self.state = ReminderState()
        self.weather_data = {}
        self.weather_stop = threading.Event()
        self.was_present = True
        self.pending_audio = []
        self.next_memo_check = 0
        self.next_agenda_check = 0
        self.resume_chat = False
        self.alert_interrupting = False
        self.pc_online = False
        self.later_greeting = ''
        self.later_greeted = False
        self.wake = None
        self.sessions = [new_session()]
        self.prefs = privacy.read(agenda.path.parent)
        self.chat.dictation.enabled = self.prefs['cloud_asr']
        self.confirm_pref = None
        self.report = None
        self.next_prefs = 0
        self.session_id = self.sessions[0]['id']
        self.view_id = self.session_id
        self.scroll = 0
        self.swipe_start = None
        self.page = self.until = 0
        self.history = False
        self.history_scroll = 0
        self.camera_page = False
        self.camera_disabled = False
        self.points = None
        self.enabled = False
        self.camera_ready = False
        self.camera_retry_at = 0
        self.calibration_silent = False
        self.startup_calibration = STARTUP_CAL_PENDING
        self.startup_calibration_since = None
        self.microphone_disabled = False
        self.microphone_close_pending = False
        self.microphone_close_after = 0
        self.microphone_close_deadline = 0.0
        self.greeting_ready = None
        self.greeting_done = False
        self.followup_greeting = ''
        self.followup_greeting_ready = False
        self.followup_greeting_done = False
        self.exit_requested = False
        self.notice = ''
        self.notice_kind = 'info'
        self.flash = (None, 0)
        self.tone = None

    def current_messages(self):
        for session in self.sessions:
            if session.get('id') == self.view_id:
                visible = []
                for message in session.get('messages') or []:
                    text = message.get('text', '')
                    if len(text) <= 220 and '\n' not in text:
                        visible.append(message)
                        continue
                    lines = wrap_text(text, 22)
                    for start in range(0, len(lines), 10):
                        visible.append(dict(message, text='\n'.join(lines[start:start + 10])))
                return visible
        return []

    def start_new_session(self):
        if self.sessions and not self.sessions[0].get('messages'):
            self.session_id = self.view_id = self.sessions[0]['id']
        else:
            session = new_session()
            self.sessions.insert(0, session)
            self.sessions = self.sessions[:30]
            self.session_id = self.view_id = session['id']
        self.scroll = 0

    def add_message(self, role, text, turn=None):
        if not any(s.get('id') == self.session_id for s in self.sessions):
            self.start_new_session()
        add_session_message(self.sessions, self.session_id, role, text, turn=turn)
        self.view_id = self.session_id
        self.scroll = 0

    def update_user_text(self, text, turn=None):
        update_session_text(self.sessions, self.session_id, text, turn)
        if self.view_id == self.session_id:
            self.scroll = 0

    def start_weather(self):
        def refresh():
            while not self.weather_stop.is_set():
                try:
                    result = weather()
                    if isinstance(result, dict) and result.get('message'):
                        self.weather_data = result
                    elif isinstance(result, dict) and result.get('error'):
                        self.weather_data = result
                except Exception:
                    self.weather_data = dict(error='天气不可用')
                self.weather_stop.wait(300)

        def warm_voice():
            try:
                precache()
            except Exception:
                pass

        threading.Thread(target=refresh, daemon=True).start()
        threading.Thread(target=warm_voice, daemon=True).start()

    def start_greeting(self):
        self.greeting_ready = GREETING_INTRO

        def wait():
            try:
                start = time.monotonic()
                while not self.weather_stop.is_set() and not self.weather_data:
                    if time.monotonic() - start >= 15:
                        break
                    self.weather_stop.wait(0.5)
                data = self.weather_data
                try:
                    notes = today_notes(self.agenda.path, time.time())
                except Exception:
                    notes = []
                text = greeting_followup_text(data, notes)
                self.followup_greeting = text
                self.followup_greeting_ready = True
                online = False
                deadline = time.monotonic() + 5
                while not self.weather_stop.is_set() and not online and time.monotonic() < deadline:
                    online = pc_online()
                    if not online:
                        self.weather_stop.wait(0.5)
                self.pc_online = online
            except Exception:
                self.followup_greeting = ''
                self.followup_greeting_ready = True

        threading.Thread(target=wait, daemon=True).start()

    def start_pc_watch(self):
        def watch():
            while not self.weather_stop.is_set():
                online = pc_online()
                if (online and not self.pc_online and self.greeting_done and
                        self.followup_greeting_done and not self.later_greeted):
                    suffix = ''
                    try:
                        notes = today_notes(self.agenda.path, time.time())
                    except Exception:
                        notes = []
                    if notes:
                        suffix = '，今天有%d项待办' % len(notes)
                    self.later_greeting = '电脑已连接' + suffix
                    self.later_greeted = True
                self.pc_online = online
                self.weather_stop.wait(15)

        threading.Thread(target=watch, daemon=True).start()

    def start_wake(self):
        self.wake = WakeController(enabled=self.settings.data.get('wake_enabled', True),
                                   keyword=self.settings.data.get('wake_keyword'))
        if self.wake.enabled:
            self.wake.start()

    def in_chat_area(self, x, y):
        # The transcript panel is gone; there is nothing to swipe on the icon page.
        return False

    def scroll_by(self, delta):
        if self.history:
            return
        messages = self.current_messages()
        self.scroll = max(0, min(max(0, len(messages) - 1), self.scroll + delta))

    def voice_priority(self):
        return self.chat.active() or self.restart_voice or self.voice_recovery.retry_at is not None

    def update_voice_session(self, now):
        active = self.chat.active()
        if self.chat.rotate_session(now, force=not active):
            self.apply_ui_action('home', now)
            self.voice_recovery.reset()
            if active and not self.chat.stop.is_set():
                self.restart_voice = True
                self.chat.toggle()
        if self.restart_voice:
            if self.microphone_disabled or not self.chat.microphone_enabled or self.exit_requested:
                self.restart_voice = False
            elif not active and not self.pending_audio and self.tone is None and not self.alert_interrupting:
                self.restart_voice = False
                self.chat.reset_turn()
                self.chat.toggle()

    def update_voice_recovery(self, now):
        active = self.chat.active()
        microphone_disabled = (self.microphone_disabled or
                               not getattr(self.chat, 'microphone_enabled', True))
        action = self.voice_recovery.update(
            now, active, bool(getattr(self.chat, 'connected', False)),
            str(getattr(self.chat, 'error', '') or ''), microphone_disabled,
            can_retry=(self.tone is None and not self.alert_interrupting and
                       not self.pending_audio))
        if action == 'scheduled':
            self.chat.error = self.voice_recovery.notice
            print('Voice reconnect scheduled delay=%.1f attempts=%d' % (
                self.voice_recovery.delays[self.voice_recovery.attempts - 1],
                self.voice_recovery.attempts), flush=True)
        elif action == 'retry':
            self.chat.error = None
            print('Voice reconnect attempt=%d' % self.voice_recovery.attempts, flush=True)
            self.chat.toggle()
        elif action == 'exhausted':
            self.chat.error = self.voice_recovery.notice
            print('Voice reconnect exhausted attempts=%d' % self.voice_recovery.attempts,
                  flush=True)

    def announce(self, text, volume, fallback=None):
        if self.settings.data.get('voice_enabled', True):
            try:
                if speak(text, volume=volume, fallback=fallback):
                    return True
            except Exception:
                pass
        return chime(volume)

    def alert(self, now, text, sound=False, speak=False, fallback=None, kind=None,
              interrupt=False):
        self.notice, self.until = text, now + (12 if sound else 3)
        self.notice_kind = kind or ('warning' if sound else 'info')
        if sound and not self.chat.silent:
            if interrupt and self.chat.active():
                # The vendor audio process owns the ALSA device. Stop that
                # session, play the time-critical alert on the freed device,
                # then reopen the conversation after the alert has finished.
                if not self.alert_interrupting:
                    self.alert_interrupting = True
                    self.resume_chat = True
                    self.chat.toggle()
                if len(self.pending_audio) < 8:
                    self.pending_audio.append((text, speak, fallback))
            elif self.tone is None and not self.chat.active():
                self._play(text, speak, fallback)
            elif len(self.pending_audio) < 8:
                self.pending_audio.append((text, speak, fallback))

    def _play(self, text, speak, fallback=None):
        task = ((lambda: self.announce(text, self.chat.volume, fallback)) if speak
                else (lambda: chime(self.chat.volume)))
        self.tone = self.pool.submit(task)

    def _finish_microphone_close(self):
        self.microphone_close_pending = False
        self.microphone_disabled = True
        self.chat.microphone_enabled = False
        self.chat.mic_muted = True
        if self.wake is not None:
            self.wake.enabled = False
            if self.wake.running():
                self.wake.stop()
        if self.chat.active():
            self.resume_chat = False
            self.alert_interrupting = False
            self.voice_recovery.cancel()
            self.chat.toggle()

    def refresh_privacy(self):
        prefs = privacy.read(self.agenda.path.parent)
        if not prefs['stats_enabled'] and self.prefs['stats_enabled']:
            self.chat.daily.sample(False)
        self.prefs = prefs
        if prefs['cloud_asr']:
            self.chat.dictation.enabled = True
        elif self.chat.dictation.enabled:
            self.chat.dictation.disable()

    def toggle_preference(self, key, now):
        self.refresh_privacy()
        before = self.prefs[key]
        if not self.confirm_pref or self.confirm_pref[:2] != (key, before) or now > self.confirm_pref[2]:
            self.confirm_pref = (key, before, now + 6)
            text = '再点一次，关闭并清除统计' if before else '再点一次，记录当天在座和动作总数'
            if key == 'cloud_asr':
                text = '再点一次，改用本地转写' if before else '再点确认，语音重发面壁并消耗额度'
            self.alert(now, text)
            return
        self.confirm_pref = None
        try:
            privacy.update(self.agenda.path.parent, **{key: not before})
            if key == 'stats_enabled' and before:
                daily.clear_stats(self.agenda.path.parent)
            self.alert(now, '设置已更新')
        except OSError:
            self.alert(now, '保存或清理失败，请检查设备存储', kind='error')
        self.refresh_privacy()
        self.report = self.chat.today_report()

    def tick(self, now, pair, people=None, fresh_pose=True):
        now_wall = time.time()
        quiet_now = quiet(now_wall, self.settings.data)
        if now >= self.next_prefs:
            self.next_prefs = now + 1
            self.refresh_privacy()
            if self.page == DAILY_PAGE:
                self.report = self.chat.today_report()
            if not self.camera_ready and self.prefs['stats_enabled']:
                self.chat.daily.sample(False, enabled=True)
        self.chat.camera_enabled = bool(self.enabled and not self.camera_disabled)
        if self.tone and self.tone.done():
            try:
                played = self.tone.result()
            except Exception:
                played = False
            if not played:
                self.notice += ' · 提示音失败'
                self.notice_kind = 'error'
                self.until = max(self.until, now + 12)
            self.tone = None
        if self.notice == WAKE_REPLY and self.tone is None:
            self.until = min(self.until, now)
        if self.pending_audio and self.tone is None and not self.chat.active() and not self.chat.silent:
            text, speak, fallback = self.pending_audio.pop(0)
            self._play(text, speak, fallback)
        if (self.alert_interrupting and not self.chat.active() and
                self.tone is None and not self.pending_audio):
            should_resume = self.resume_chat and not self.chat.silent
            self.alert_interrupting = False
            self.resume_chat = False
            if should_resume:
                self.chat.toggle()
        self.update_voice_session(now)
        if not self.restart_voice:
            self.update_voice_recovery(now)
        calibration_busy = not self.calibration_silent and (
            self.pose.calibrating or (self.notice == CAL_DONE and now < self.until))
        if self.greeting_ready and not self.greeting_done and not calibration_busy:
            self.greeting_done = True
            text = self.greeting_ready
            self.greeting_ready = None
            if quiet_now:
                self.notice, self.until = text, now + 8
                self.notice_kind = 'info'
            else:
                self.alert(now, text, sound=True, speak=True)
        if (self.followup_greeting_ready and not self.followup_greeting_done and
                self.greeting_done and not calibration_busy):
            self.followup_greeting_done = True
            text = self.followup_greeting
            self.followup_greeting = ''
            if text:
                if quiet_now:
                    self.notice, self.until = text, now + 8
                    self.notice_kind = 'info'
                else:
                    self.alert(now, text, sound=True, speak=True)
                    if weather_available(self.weather_data):
                        weather_alert(self.weather_data, now_wall, self.state)
        if (self.later_greeting and self.followup_greeting_done and
                not calibration_busy):
            text = self.later_greeting
            self.later_greeting = ''
            if quiet_now:
                self.notice, self.until = text, now + 8
                self.notice_kind = 'info'
            else:
                self.alert(now, text, sound=True, speak=True, fallback='电脑已连接')
        if self.wake is not None:
            if self.wake.poll():
                self.wake.stop()
                if not self.chat.active():
                    self.voice_recovery.reset()
                    self.alert(now, WAKE_REPLY, sound=self.tone is None, speak=True)
                    self.chat.toggle(wake_playback=self.tone)
            busy = self.voice_priority() or self.tone is not None
            if busy:
                if self.wake.running():
                    self.wake.stop()
            elif self.wake.enabled and not self.wake.running():
                self.wake.start()
        # The paired desktop owns the history. CAM only buffers unconfirmed text.
        self.archive.drain(self.chat.events)
        while True:
            try:
                target = self.chat.ui_actions.get_nowait()
            except queue.Empty:
                break
            self.apply_ui_action(target, now)
        if (self.microphone_close_pending and
                (self.chat.reply_count > self.microphone_close_after or
                 now >= self.microphone_close_deadline)):
            self._finish_microphone_close()
        if not self.chat.active():
            self.chat.reset_turn()
            if not self.voice_priority():
                self.chat.release_idle_asr()
        present = self.tracker.present if self.camera_ready else True
        if present != self.was_present:
            if present:
                self.agenda.resume(now)
            else:
                self.agenda.pause(now)
            self.was_present = present
        self.update_startup_calibration(now, present, quiet_now)
        if self.agenda.latest:
            self.agenda.latest = ''
            self.alert(now, '备忘录已保存，点备忘录查看', kind='success')
        if now >= self.next_memo_check:
            self.next_memo_check = now + 1
            if not quiet_now:
                try:
                    hits = self.agenda.memo_due(now_wall)
                except OSError:
                    hits = []
                if hits:
                    text, fallback = memo_alert_payload(hits)
                    self.alert(now, text, sound=True, speak=True, fallback=fallback,
                               interrupt=True)
        if fresh_pose and self.enabled:
            self.update_vision(now, pair, people, present, quiet_now)
        if now >= self.next_agenda_check:
            self.next_agenda_check = now + 1
            if not quiet_now and present:
                due = self.agenda.due(now)
                if due:
                    self.alert(now, due, True, True,
                               fallback=due_alert_fallback(due), interrupt=True)
            if (not quiet_now and self.followup_greeting_done and self.weather_data and
                    self.state.allow_extra(now_wall, self.settings.data)):
                extra = weather_alert(self.weather_data, now_wall, self.state)
                if extra:
                    self.state.record_extra(now_wall, self.settings.data)
                    self.alert(now, extra, True, True, fallback='有新的提醒',
                               interrupt=True)

    def calibration_notice(self, now, text, quiet_now):
        # Discard stale queued prompts when the speaker was busy.
        self.pending_audio[:] = [item for item in self.pending_audio
                                 if item[0] not in (CAL_OPEN, CAL_START, CAL_MOVE, CAL_DONE)]
        done = text == CAL_DONE
        self.alert(now, text, not quiet_now, True, kind='success' if done else 'info')
        self.until = now + (3 if done else 4)
        print('Desk calibration:', text, flush=True)

    def skip_startup_calibration(self):
        if self.startup_calibration == STARTUP_CAL_PENDING:
            self.startup_calibration = STARTUP_CAL_SKIPPED
            self.startup_calibration_since = None
            self.pose.auto = False

    def update_startup_calibration(self, now, present, quiet_now):
        if self.startup_calibration != STARTUP_CAL_PENDING:
            return
        ready = (self.enabled and self.camera_ready and present and
                 self.greeting_done and self.followup_greeting_done and
                 self.tone is None and not self.pending_audio and not self.chat.active())
        if not ready:
            self.startup_calibration_since = None
            return
        if self.startup_calibration_since is None:
            self.startup_calibration_since = now
            return
        if now - self.startup_calibration_since < 5:
            return
        self.startup_calibration = STARTUP_CAL_DONE
        self.startup_calibration_since = None
        self.view.reset()
        self.drink.reset()
        self.moved = False
        self.calibration_silent = False
        self.pose.begin_auto(now)
        self.calibration_notice(now, CAL_START, quiet_now)

    def camera_opened(self, now, reconnect=False, announce=True):
        self.startup_calibration = STARTUP_CAL_DONE
        self.startup_calibration_since = None
        if not self.enabled or self.camera_disabled:
            return
        # Opening the preview or restoring the stream is not a calibration request.
        if self.pose.base is not None or self.pose.calibrating:
            return
        self.view.reset()
        self.drink.reset()
        self.moved = False
        self.calibration_silent = not announce
        self.pose.begin_auto(now)
        if announce:
            self.calibration_notice(now, CAL_OPEN, quiet(time.time(), self.settings.data))

    def update_vision(self, now, pair, people, present, quiet_now):
        # Process each inference exactly once. A raised cup can change apparent
        # shoulder width and nose height, so exclude it from posture samples.
        recorded = self.drink.update(now, people, self.vessels)
        drinking = (self.drink.last_contact is not None and
                    now - self.drink.last_contact < .8)
        if recorded:
            self.agenda.water = now + self.agenda.interval
            self.activity = '已记录饮水 · 喝水提醒已重新计时'
            self.alert(now, '检测到饮水动作，重新计时', kind='success')
        elif now < self.cups.retry and not self.cups.pattern_hit:
            self.activity = '杯瓶模型不可用，稍后重试'
        elif now < self.drink.ready_at:
            self.activity = '饮水已记录 · %d秒后再识别' % int(self.drink.ready_at-now+.99)
        elif self.drink.status:
            self.activity = self.drink.status

        sample = None if drinking else pair
        if self.pose.check_view(now, sample, self.moved):
            self.view.reset()
            if not self.calibration_silent:
                self.calibration_notice(now, CAL_MOVE, quiet_now)
        self.moved = False
        previous_base = self.pose.base
        posture = self.pose.update(now, sample, allow_alert=present and not quiet_now and self.pose.view_since is None)
        if posture:
            self.alert(now, '注意坐姿，试着坐直、放松肩膀', True, True,
                       fallback='注意坐姿', interrupt=True)
        if drinking and (self.pose.base or self.pose.calibrating or self.pose.auto):
            self.pose.status = '饮水中，放下杯子后继续' if self.pose.base else '请放下杯子后校准'
        if previous_base is None and self.pose.base:
            self.pose.rechecking = False
            self.view.reset()
            if self.calibration_silent:
                self.calibration_silent = False
            else:
                self.calibration_notice(now, CAL_DONE, quiet_now)

        self.chat.daily.sample(bool(self.camera_ready and present and len(people or []) == 1),
                               enabled=self.prefs['stats_enabled'], drink=recorded, posture=posture)

    def start_calibration(self, now):
        self.startup_calibration = STARTUP_CAL_DONE
        self.startup_calibration_since = None
        self.flash = ('cam-cal', now + 0.15)
        self.view.reset()
        self.drink.reset()
        self.moved = False
        self.calibration_silent = False
        self.pose.calibrate(now)

    def apply_ui_action(self, target, now):
        if target == 'camera':
            self.camera_disabled = False
            self.camera_retry_at = 0
            self.page = 0
            self.camera_page = True
            self.camera_opened(now)
        elif target == 'camera-on':
            self.camera_disabled = False
            self.camera_retry_at = 0
            self.chat.camera_enabled = True
            self.page = 0
            self.camera_page = True
            self.camera_opened(now)
        elif target == 'camera-off':
            self.camera_disabled = True
            self.skip_startup_calibration()
            self.calibration_silent = False
            self.camera_page = False
            self.camera_ready = False
            self.enabled = False
            self.points = None
            self.vessels = []
            self.activity = '摄像头已关闭'
            self.chat.pose = (now, '镜头关闭')
            self.chat.camera_enabled = False
            self.agenda.resume(now)
            self.was_present = True
        elif target == 'microphone-off':
            self.restart_voice = False
            self.voice_recovery.cancel()
            self.microphone_disabled = True
            self.microphone_close_pending = True
            self.microphone_close_after = self.chat.reply_count
            self.microphone_close_deadline = now + 4.0
            self.chat.microphone_enabled = False
            self.chat.mic_muted = True
            if self.wake is not None:
                self.wake.enabled = False
                if self.wake.running():
                    self.wake.stop()
        elif target == 'microphone-on':
            self.microphone_disabled = False
            self.microphone_close_pending = False
            self.chat.microphone_enabled = True
            self.chat.mic_muted = False
            if self.wake is not None:
                self.wake.enabled = True
        elif target == 'daily':
            self.camera_page = False
            self.report = self.chat.today_report()
            self.page = DAILY_PAGE
            self.confirm_pref = None
        elif target == 'memo':
            self.camera_page = False
            self.agenda.refresh()
            self.page = 1
        elif target == 'home':
            self.camera_page = False
            self.page = 0
        elif target == 'exit':
            if self.camera_page or self.page:
                self.camera_page = False
                self.page = 0
            else:
                self.exit_requested = True

    def tap(self, x, y, now):
        def flash(key):
            self.flash = (key, now + 0.15)

        if self.camera_page:
            hit = camera_page_hit(x, y)
            if hit == 'calibrate':
                if self.enabled:
                    self.start_calibration(now)
            elif hit == 'back':
                flash('cam-back')
                self.camera_page = False
            return
        if x >= RIGHT_X:
            action = panel_hit(x, y)
            if action == 'chat':
                flash('chat')
                self.restart_voice = False
                self.voice_recovery.reset()
                self.microphone_disabled = False
                self.microphone_close_pending = False
                self.chat.microphone_enabled = True
                self.chat.mic_muted = False
                if self.wake is not None:
                    self.wake.enabled = True
                if self.chat.active():
                    self.resume_chat = False
                    self.alert_interrupting = False
                    self.chat.toggle()
                elif self.tone is None:
                    self.chat.toggle()
                else:
                    self.resume_chat = False
                    self.alert_interrupting = False
                    self.alert(now, '等提示音结束后再点聊天')
            elif action == 'memo':
                flash('memo')
                self.agenda.refresh()
                self.page = 0 if self.page else 1
            elif action == 'mute':
                flash('mute')
                self.chat.set_speaker(self.chat.silent)
            elif action == 'camera':
                flash('camera')
                self.camera_disabled = False
                self.camera_retry_at = 0
                self.camera_page = True
                self.camera_opened(now)
                self.page = 0
            elif action == 'vol-':
                flash('vol-')
                if self.chat.volume > 0:
                    level = self.chat.adjust_volume(-5)
                    if self.tone and not self.tone.done():
                        _mixer_playback_level(0 if self.chat.silent else level)
            elif action == 'vol+':
                flash('vol+')
                if self.chat.volume < 100:
                    level = self.chat.adjust_volume(5)
                    if self.chat.silent and level:
                        self.chat.set_speaker(True)
                    if self.tone and not self.tone.done():
                        _mixer_playback_level(0 if self.chat.silent else level)
            elif action == 'exit':
                flash('exit')
                self.exit_requested = True
            return
        if rect_contains(WATER_PILL, x, y):
            flash('water')
            self.agenda.water = now + 10
            self.alert(now, '10 秒后试响，之后恢复 %d 分钟' % self.settings.data['water_minutes'])
            return
        if rect_contains(CHAT_CHIP, x, y):
            error = str(getattr(self.chat, 'error', '') or '')
            if error and not self.chat.active():
                self.alert(now, friendly_error(error))
            return
        if self.page == DAILY_PAGE:
            if rect_contains(MEMO_NEWER, x, y):
                self.page = 0
            elif rect_contains(DAILY_STATS, x, y):
                self.toggle_preference('stats_enabled', now)
            elif rect_contains(DAILY_ASR, x, y):
                self.toggle_preference('cloud_asr', now)
            return
        if not self.page and rect_contains(DAILY_OPEN, x, y) and now >= self.until:
            self.apply_ui_action('daily', now)
            return
        if self.page:
            if y < 48:
                return
            if rect_contains(MEMO_DONE, x, y) and now >= self.until:
                note = memo_page_state(self.agenda.notes, self.page)['note']
                if note and note['status'] == 'pending' and note['repeat'] == 'none':
                    result = self.agenda.invoke('desk_note_done', {'id': note['id']})
                    self.alert(now, result.get('error', '已标记完成，计入今日总结' if note['kind'] != 'timer' else '已完成'))
                    return
            self.agenda.refresh()
            notes = self.agenda.notes
            if not notes:
                self.page = 0
                return
            state = memo_page_state(notes, self.page)
            page = state['page']
            hit = memo_button_hit(x, y)
            if hit == 'older':
                flash('memo-older')
                self.page = min(len(notes), page + 1)
            elif hit == 'back':
                flash('memo-back')
                self.page = 0
            elif hit == 'newer':
                flash('memo-newer')
                self.page = max(1, page - 1)
            else:
                self.page = page
            return


def main():
    print('Desk vision: reusing posture calibration until manual reset or camera movement', flush=True)
    from maix import app, camera, display, image, nn, touchscreen
    image.load_font('desk', '/maixapp/share/font/SourceHanSansCN-Regular.otf', size=23)
    image.set_default_font('desk')
    screen, touch = display.Display(), touchscreen.TouchScreen()
    colors = [image.Color.from_rgb(*c) for c in PALETTE]
    agenda = Agenda(Path('/root/.config/liminal-desk/notes.json'), time.monotonic())
    down = True
    cam = model = None
    with ThreadPoolExecutor(max_workers=1) as pool:
        ui = Desk(agenda, colors, pool)
        ui.start_weather()
        ui.start_greeting()
        ui.start_pc_watch()
        ui.start_wake()
        ui.chat.prefetch()
        last_detect = 0.0
        last_draw = 0.0
        people, pair = [], None
        last_pose_error = None
        control = None
        try:
            control = CalibrationControl()
        except OSError as exc:
            print('Calibration control unavailable:', exc, flush=True)
        try:
            while not app.need_exit():
                now = time.monotonic()
                if ui.camera_disabled:
                    if cam is not None:
                        try:
                            cam.close()
                        except Exception:
                            pass
                        cam = None
                    ui.camera_ready = ui.enabled = False
                    ui.skip_startup_calibration()
                    ui.points = None
                    people, pair = [], None
                    ui.vessels = []
                    ui.activity = '摄像头已关闭'
                    ui.chat.pose = (now, '镜头关闭')
                if cam is None and not ui.camera_disabled and now >= ui.camera_retry_at:
                    try:
                        cam = camera.Camera(640, 480, image.Format.FMT_RGB888)
                        if model is None:
                            model = nn.YOLO11(model='/root/models/yolo11n_pose.mud', dual_buff=False)
                        last_detect = 0.0
                        ui.pose_hint = '等待画面'
                        ui.activity = '等待画面'
                        ui.chat.pose = (now, '等待画面')
                    except Exception:
                        if cam is not None:
                            try:
                                cam.close()
                            except Exception:
                                pass
                        cam = None
                        ui.camera_ready = ui.enabled = False
                        ui.skip_startup_calibration()
                        ui.points = None
                        people, pair = [], None
                        ui.activity = '摄像头不可用'
                        ui.chat.pose = (now, '镜头关闭或画面不可用')
                        ui.camera_retry_at = now + 5
                fresh_pose = False
                frame = None
                if cam is not None:
                    try:
                        frame = cam.read()
                    except Exception:
                        frame = None
                    if frame is None:
                        try:
                            cam.close()
                        except Exception:
                            pass
                        cam = None
                        ui.camera_ready = ui.enabled = False
                        ui.skip_startup_calibration()
                        ui.points = None
                        people, pair = [], None
                        ui.activity = '摄像头重连中'
                        ui.chat.pose = (now, '镜头关闭或画面不可用')
                        ui.camera_retry_at = now + 2
                    else:
                        voice_priority = ui.voice_priority()
                        # Drink confirmation needs three fresh frames in 1.65 s,
                        # including while chat is connected or reconnecting.
                        frame_ready = now - last_detect >= VISION_INTERVAL
                    if cam is not None and frame is not None and frame_ready:
                        if not ui.camera_ready:
                            ui.camera_ready = ui.enabled = True
                            if ui.startup_calibration == STARTUP_CAL_DONE:
                                ui.camera_opened(time.monotonic(), reconnect=True, announce=False)
                        fresh_pose = True
                        ui.moved = False
                        ui.vessels = []
                        rgb = None
                        try:
                            rgb = image.image2cv(frame, ensure_bgr=False, copy=False)
                            if not voice_priority and now >= ui.view_retry:
                                ui.moved = ui.view.update(now, ui.view.edges(rgb))
                        except Exception as exc:
                            ui.view_retry = now + 30
                            print('Frame analysis unavailable:', str(exc)[:120], flush=True)
                        last_detect = now
                        try:
                            raw = model.detect(frame, conf_th=.5, keypoint_th=.5)
                            people = pose_people(raw)
                            pair = feature(people)
                            if people:
                                ui.vessels = ui.cups.boxes(now, frame, people, nn, rgb=rgb)
                            else:
                                ui.cups.pattern_hit = False
                            ui.pose_hint = pose_hint(people, pair)
                            ui.points = people[0].points if len(people) == 1 else None
                            ui.activity = ui.tracker.update(people)
                            ui.chat.pose = (now, ui.activity)
                            last_pose_error = None
                        except Exception as exc:
                            error = type(exc).__name__
                            if error != last_pose_error:
                                print('Pose failure:', error, str(exc)[:160], flush=True)
                            last_pose_error = error
                            people, pair = [], None
                            ui.points = None
                            ui.tracker.update([])
                            ui.activity = '姿态识别异常'
                            ui.pose_hint = error[:22]
                            ui.chat.pose = (now, ui.activity)
                if frame is None:
                    ui.vessels = []
                    frame = image.Image(640, 480, bg=colors[0])
                try:
                    x, y, pressed = touch.read()
                except Exception as exc:
                    print('Touch failure:', type(exc).__name__, flush=True)
                    # A failed touch read must not skip vision, audio or rendering.
                    ui.swipe_start = None
                    x, y, pressed = 0, 0, False
                try:
                    if pressed and not down:
                        if ui.in_chat_area(x, y):
                            ui.swipe_start = y
                        else:
                            ui.tap(x, y, now)
                    elif pressed and down and ui.swipe_start is not None:
                        if abs(y - ui.swipe_start) >= 28:
                            ui.scroll_by(1 if y > ui.swipe_start else -1)
                            ui.swipe_start = y
                    if not pressed:
                        ui.swipe_start = None
                except Exception as exc:
                    print('Tap failure:', type(exc).__name__, flush=True)
                    ui.swipe_start = None
                down = pressed
                if ui.exit_requested:
                    break
                try:
                    if control:
                        control.poll(ui, time.monotonic())
                    ui.tick(time.monotonic(), pair, people, fresh_pose)
                    if control:
                        control.report(ui)
                except Exception as exc:
                    print('Tick failure:', type(exc).__name__, flush=True)
                try:
                    draw_now = time.monotonic()
                    draw_interval = (VOICE_DRAW_INTERVAL if ui.voice_priority()
                                     else DRAW_INTERVAL)
                    if draw_now - last_draw >= draw_interval:
                        draw(frame, ui, draw_now)
                        screen.show(frame)
                        last_draw = draw_now
                except Exception as exc:
                    print('Draw failure:', type(exc).__name__, flush=True)
                time.sleep(VOICE_LOOP_DELAY if ui.voice_priority() else LOOP_DELAY)
        finally:
            if control:
                control.sock.close()
            ui.weather_stop.set()
            if ui.wake is not None:
                ui.wake.stop()
            ui.chat.daily.flush()
            ui.chat.close()
            ui.archive.drain(ui.chat.events, final=True)
            if cam is not None:
                try:
                    cam.close()
                except Exception:
                    pass
            touch.close()


if __name__ == '__main__':
    main()
