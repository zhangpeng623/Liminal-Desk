"""Pure state machine. Times are monotonic seconds, coordinates in camera pixels."""
import math
import re
import threading
import time
from pathlib import Path
from statistics import median
from typing import NamedTuple

try:
    from asr import normalize_text
    from memo import add as add_note, after as after_time, clear as clear_notes
    from memo import delete as delete_note
    from memo import done as done_note, describe as describe_note
    from memo import due as due_notes, load as load_notes, parse_time as parse_reminder_time
    from memo import recent as recent_notes, snooze as snooze_note
    from reminders import INT_RANGES, Settings
    import calendar_sync
except ImportError:
    from .asr import normalize_text
    from .memo import add as add_note, after as after_time, clear as clear_notes
    from .memo import delete as delete_note
    from .memo import done as done_note, describe as describe_note
    from .memo import due as due_notes, load as load_notes, parse_time as parse_reminder_time
    from .memo import recent as recent_notes, snooze as snooze_note
    from .reminders import INT_RANGES, Settings
    from . import calendar_sync


TIMER_WORDS = ('倒计时', '倒记时', '到计时', '到几时', '倒几时', '定时', '计时', '闹钟')
REMIND_VERBS = ('提醒我', '提示我', '叫我', '喊我', '到点提醒')
DURATION_RE = re.compile(r'(\d+(?:\.\d+)?)\s*(秒钟|秒|分钟|个小时|个钟头|小时|钟头|分)')
UNIT_SECONDS = {'秒': 1, '秒钟': 1, '分': 60, '分钟': 60,
                '小时': 3600, '个小时': 3600, '钟头': 3600, '个钟头': 3600}


def _normalize_duration(text):
    norm = normalize_text(text)
    return (norm.replace('半分钟', '30秒').replace('半个小时', '30分钟')
            .replace('半小时', '30分钟').replace('一刻钟', '15分钟').replace('三刻钟', '45分钟'))


def duration_seconds(text):
    """Parse a spoken/typed countdown duration into seconds, or None."""
    if not isinstance(text, str):
        return None
    norm = _normalize_duration(text)
    total = 0.0
    found = False
    for value, unit in DURATION_RE.findall(norm):
        total += float(value) * UNIT_SECONDS[unit]
        found = True
    return total if found and 1 <= total <= 86400 else None


def is_timer_request(text, kind=None):
    if kind == 'timer':
        return True
    if not isinstance(text, str):
        return False
    norm = _normalize_duration(text)
    if any(word in norm for word in TIMER_WORDS):
        return True
    return duration_seconds(norm) is not None and any(verb in norm for verb in REMIND_VERBS)


def timer_label(text):
    """Remove duration and command words so only the reminder content remains."""
    if not isinstance(text, str):
        return '倒计时'
    content = re.split('|'.join(REMIND_VERBS), text, maxsplit=1)
    if len(content) == 2:
        label = content[1].strip(' ，。！？、,.!?~～…')
        if label and not duration_seconds(label):
            return label[:100]
    norm = DURATION_RE.sub('', _normalize_duration(text))
    for word in TIMER_WORDS + REMIND_VERBS:
        norm = norm.replace(word, '')
    for word in ('帮我', '帮忙', '请', '设置了', '设置', '设个', '定个', '定一个', '一个',
                 '到点', '之后', '以后', '后'):
        norm = norm.replace(word, '')
    norm = re.sub(r'[\s，。！？、,.!?~～…]+', '', norm).strip('的')
    return norm[:100] or '倒计时'


def feature(people):
    if len(people) != 1:
        return None
    pts = people[0].points
    if len(pts) < 14:
        return None
    nose, left, right = [tuple(pts[i:i+2]) for i in (0, 10, 12)]
    if any(not (0 < x < 640 and 0 < y < 480) for x, y in (nose, left, right)):
        return None
    width = abs(left[0] - right[0])
    if width < 80:
        return None
    offset = (nose[0] - (left[0] + right[0])/2) / width
    tilt = (left[1] - right[1]) / (left[0] - right[0])
    if abs(tilt) > .50:
        return None
    gap = ((left[1] + right[1])/2 - nose[1])/width
    return (gap, width, offset, tilt, (left[1]+right[1])/2) if -.25 < gap < 1.2 else None


class CameraWatch:
    """Compare fixed background edge tiles, ignoring the central desk user."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.reference = self.previous = self.changed_at = None

    @staticmethod
    def edges(rgb):
        import cv2
        small = cv2.resize(rgb, (160, 120), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
        return cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 35, 90)

    @staticmethod
    def changed(old, new):
        import cv2
        # Match edges within one downscaled pixel. Ignore textureless tiles.
        mask = cv2.dilate(new, None)
        counts = [0, 0]
        for side, x in enumerate((0, 128)):
            for y in (0, 30, 60):
                a = old[y:y+30, x:x+32]
                b = mask[y:y+30, x:x+32]
                if cv2.countNonZero(a) >= 20 and cv2.countNonZero(a & b) < .48*cv2.countNonZero(a):
                    counts[side] += 1
        return counts

    def update(self, now, edges):
        if self.reference is None:
            self.previous = self.reference = edges
            return False
        change = self.changed(self.reference, edges)
        moving = self.changed(self.previous, edges)
        self.previous = edges
        if sum(change) < 3 or sum(moving) >= 2:
            self.changed_at = None
        elif self.changed_at is None:
            self.changed_at = now
        elif now-self.changed_at >= (1.2 if min(change) else 4):
            self.reset()
            return True
        return False


class ThermosBox(NamedTuple):
    """Bottle localized by the lid, neck and body profile at the mouth."""
    x: int
    y: int
    w: int
    h: int


class ThermosPattern:
    """Sparse colour/shape template for the user's open flip-top bottle."""

    # Reference rim (252,162), shoulder span 256. Each row samples one patch:
    # lid, neck, dark body, transition, frosted base, beside lid, below body.
    PATCHES = (
        ((212,84), (228,84), (216,100), (232,100), (216,116), (230,116)),
        ((216,144), (232,144), (222,160), (240,160), (224,176), (242,176)),
        ((156,177), (183,160), (202,175), (189,190), (170,200), (154,212)),
        ((132,171), (120,184), (134,194), (118,207), (138,214), (126,225)),
        ((72,191), (93,191), (72,208), (93,208), (72,225), (93,225)),
        ((170,88), (190,88), (174,108), (190,108), (158,122), (178,122)),
        ((168,238), (185,228), (201,217), (220,204), (216,220), (195,231)),
    )

    # With the base pointing at the camera the apparent length shrinks,
    # and the hinged lid moves past the neck instead of above the body.
    # Sample relative to the neck, at a reference shoulder span of 352 px.
    END_PATCHES = (
        ((24, -40), (40, -52), (49, -30), (34, -23)),     # lid
        ((-15, -10), (-2, -4), (-17, 9), (2, 12)),       # neck
        ((-65, -12), (-50, -4), (-48, 12), (-65, 17)),   # body
        ((-115, -15), (-145, -20), (-112, 12), (-140, 14)),  # base
        ((-159, 17), (-153, 32), (-128, 43), (-87, 29)),  # frosted rim
        ((79, -24), (71, 3), (41, 13), (22, 30)),         # outside lid
        ((-106, 74), (-76, 68), (-48, 62), (-25, 54)),    # below bottle
    )

    def __init__(self):
        self.offsets = self._variants(
            self.PATCHES, [(8, 186), (222, 120), (258, 170), (35, 280)],
            (252, 162), 256, (0, -14, 14), range(-48, 1, 12), range(-36, 13, 12))
        self.end_offsets = self._variants(
            self.END_PATCHES, [(-185, -56), (-185, 56), (20, -36), (20, 36)],
            (0, 0), 352, (-38, -22, -8, 7, 22), range(-42, 22, 21), range(-55, 30, 21))

    @staticmethod
    def _variants(patches, corners, origin, span, angles, xs, ys):
        import numpy as np
        # Precompute mirrored poses and small variations in tilt, scale and
        # nose-to-rim distance. No camera frames are kept between inferences.
        points = np.vstack((np.reshape(patches, (-1, 2)), corners)) - origin
        variants = []
        for side in (1, -1):
            for angle in angles:
                c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
                rotated = points @ [[c, s], [-s, c]]
                for scale in (.8, 1., 1.2):
                    for dx in xs:
                        for dy in ys:
                            variants.append((rotated * scale + (dx, dy)) * (side, 1))
        return np.asarray(variants, dtype=np.float32) / span

    def match(self, rgb, geom):
        import cv2
        small = cv2.resize(rgb, (80, 60), interpolation=cv2.INTER_AREA)
        return (self._match_view(small, geom, self.offsets, end_on=False)
                or self._match_view(small, geom, self.end_offsets, end_on=True))

    @staticmethod
    def _match_view(small, geom, offsets, end_on):
        import cv2
        import numpy as np
        mx, my, span = geom
        coords = offsets * span + np.float32([mx, my])
        grid = coords[:, :-4] / 8 - .5
        pixels = cv2.remap(small, grid, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        patches = pixels.reshape(len(grid), 7, -1, 3).astype(np.float32)
        light = (patches[..., 0] + patches[..., 1] + patches[..., 2]) / 3
        lid, neck, body, middle, base, beside, below = light.mean(axis=2).T
        colour = patches[:, :, :, 0] - patches[:, :, :, 2]
        neutral = np.abs(colour[:, :5]).mean(axis=(1, 2))
        # Don't let the replicated image border supply a missing lid or base.
        bottle = grid[:, :5 * patches.shape[2]]
        inside = ((bottle[:, :, 0] >= 0) & (bottle[:, :, 0] < 79)
                  & (bottle[:, :, 1] >= 0) & (bottle[:, :, 1] < 59))
        valid = ((inside.mean(axis=1) >= .9) & (neutral < 16)
                 & (np.abs(lid - neck) < 32) & (coords[:, -4:, 1].max(axis=1) >= my))
        if end_on:
            # The exposed base has a brighter ring. Also require a colour
            # boundary around the neutral bottle to reject plain dark objects.
            boundary = colour[:, 5:].mean(axis=(1, 2)) - colour[:, :5].mean(axis=(1, 2))
            valid &= ((base - neck > 46) & (beside - lid > 32) & (below - neck > 18)
                      & (middle - body > 8) & (body - neck > 5) & (base - middle > 6)
                      & (boundary > 10))
            anchor = neck
            profile = np.float32([-.1, 0, .35, .72, 1, .58, .48])
        else:
            valid &= ((base - body > 50) & (beside - lid > 35) & (below - body > 20)
                      & (middle - body > .12 * (base - body)) & (neck < body + 22)
                      & (base - middle > .18 * (base - body)))
            anchor = body
            profile = np.float32([-.1, -.1, 0, .35, 1, 1, .48])
        if not valid.any():
            return None
        # Only score surviving poses. Most frames contain no plausible cup.
        light = light[valid]
        contrast = (base - anchor)[valid]
        target = anchor[valid, None] + contrast[:, None] * profile
        error = np.abs(light - target[:, :, None]).mean(axis=(1, 2))
        score = error / contrast
        score[light[:, :5].std(axis=2).mean(axis=1) >= 21] = np.inf
        best = np.argmin(score)
        if score[best] > (.20 if end_on else .22):
            return None
        corners = coords[valid, -4:][best]
        x, y = np.maximum(0, corners.min(axis=0).round()).astype(int)
        right, bottom = np.minimum((640, 480), corners.max(axis=0).round()).astype(int)
        return ThermosBox(int(x), int(y), int(right - x), int(bottom - y))


class CupVision:
    CLASS_IDS = (39, 40, 41)
    FULL_CONF = .18
    LOCAL_CONF = .12
    LOCAL_INTERVAL = .30
    IDLE_INTERVAL = .9
    # Check tilted thermoses on either side before exact quarter turns.
    LOCAL_ANGLES = (0, 260, 100, 270, 90)

    def __init__(self):
        self.model = None
        self.retry = 0
        self.last_local = None
        self.local_count = None
        self.last_candidate = None
        self.local_angle = 0
        self.pattern = None
        self.pattern_hit = False
        self.pattern_retry = 0

    @staticmethod
    def _mouth_roi(geom, angle):
        nx, mouth_y, width = geom
        if angle in (260, 100):
            # A stable 4:3 crop leaves room for the base beyond the gripping hand.
            w = min(640, round(1.6 * width / 64) * 64)
            h = w * 3 // 4
            x = round((nx - (.68 if angle == 260 else .32) * w) / 8) * 8
            y = round((mouth_y - h / 2) / 8) * 8
            return max(0, min(640 - w, x)), max(0, min(480 - h, y)), w, h
        if angle:
            # Include the bottle body on the side opposite its rim.
            w = min(640, round(1.6 * width / 16) * 16)
            h = min(480, round(width / 16) * 16)
            cx = nx + (-.16 if angle == 270 else .16) * width
            x = max(0, min(640 - w, round(cx - w / 2)))
            y = max(0, min(480 - h, round(mouth_y - .12 * width - h / 2)))
            return x, y, w, h
        # Near-4:3 crops (e.g. 373x279) can fail in MaixPy letterboxing.
        # Shift at the image boundary instead of truncating the aspect ratio.
        w = min(640, round(1.6 * width / 8) * 8)
        h = w * 3 // 4
        x = max(0, min(640 - w, int(nx - w / 2)))
        y = max(0, min(480 - h, int(mouth_y - h / 2)))
        return x, y, w, h

    def _detect(self, image, conf):
        objects = self.model.detect(image, conf_th=conf)
        return [(o.x, o.y, o.w, o.h) for o in objects
                if o.class_id in self.CLASS_IDS and o.w > 0 and o.h > 0]

    def _local_boxes(self, frame, geom, angle):
        x, y, w, h = self._mouth_roi(geom, angle)
        region = frame.crop(x, y, w, h)
        if angle:
            region = region.rotate(angle)
        boxes = self._detect(region, self.LOCAL_CONF)
        # MaixPy rotates counterclockwise. Undo the turn before translating.
        if angle == 270:
            return [(x + v, y + h - u - bw, bh, bw) for u, v, bw, bh in boxes]
        if angle == 90:
            return [(x + w - v - bh, y + u, bh, bw) for u, v, bw, bh in boxes]
        if angle and boxes:
            # MaixPy expands the canvas on a tilt. Invert the rotation about
            # its actual centre and bound the four corners in the source crop.
            c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
            mapped = []
            for u, v, bw, bh in boxes:
                du = u + bw / 2 - region.width() / 2
                dv = v + bh / 2 - region.height() / 2
                cx, cy = w / 2 + c * du - s * dv, h / 2 + s * du + c * dv
                dx = (abs(c) * bw + abs(s) * bh) / 2
                dy = (abs(s) * bw + abs(c) * bh) / 2
                left, top = max(0, round(cx - dx)), max(0, round(cy - dy))
                right, bottom = min(w, round(cx + dx)), min(h, round(cy + dy))
                if right > left and bottom > top:
                    mapped.append((x + left, y + top, right - left, bottom - top))
            return mapped
        return [(x + u, y + v, bw, bh) for u, v, bw, bh in boxes]

    def boxes(self, now, frame, people, nn, rgb=None):
        self.local_count = None
        self.pattern_hit = False
        if len(people) != 1:
            return []
        pts = people[0].points
        geom = DrinkDetector.mouth_geometry(pts)
        if geom and rgb is not None and now >= self.pattern_retry:
            try:
                if self.pattern is None:
                    self.pattern = ThermosPattern()
                box = self.pattern.match(rgb, geom)
                if box and DrinkDetector.contact_box(pts, [box]):
                    self.pattern_hit = True
                    self.last_candidate = now
                    return [box]
            except Exception as exc:
                self.pattern_retry = now + 5
                print('Thermos pattern unavailable:', str(exc)[:120], flush=True)
        if now < self.retry:
            return []
        try:
            if self.model is None:
                try:
                    self.model = nn.YOLO11(model='/root/models/yolo11n.mud', dual_buff=False)
                except Exception:
                    self.model = nn.YOLO11(model='/root/models/yolo11s.mud', dual_buff=False)
            full = self._detect(frame, self.FULL_CONF)
        except Exception as exc:
            self.retry = now + 30
            print('Cup detector unavailable:', str(exc)[:120], flush=True)
            return []

        if full and DrinkDetector.contact_box(pts, full):
            self.last_candidate = now
            return full
        if frame is None or not geom:
            return full
        mx, my, width = geom
        raised = any(0 < pts[i] < 640 and abs(pts[i] - mx) < .8 * width
                     and 0 < pts[i+1] < min(480, my + .6 * width) for i in (18, 20))
        recent = self.last_candidate is not None and now - self.last_candidate <= 1.1
        interval = self.LOCAL_INTERVAL if recent or raised else self.IDLE_INTERVAL
        if self.last_local is not None and now - self.last_local < interval:
            return full

        # At most one extra inference per frame. Keep the successful view
        # during a sip so it can accumulate independent confirmations.
        self.last_local = now
        try:
            mapped = self._local_boxes(frame, geom, self.local_angle)
        except Exception as exc:
            print('Cup local check failed:', self.local_angle, str(exc)[:120], flush=True)
            mapped = []
            recent = False
        else:
            self.local_count = len(mapped)
            if DrinkDetector.contact_box(pts, mapped):
                self.last_candidate = now
                return full + mapped
        if not recent and hasattr(frame, 'rotate'):
            angles = self.LOCAL_ANGLES
            self.local_angle = angles[(angles.index(self.local_angle) + 1) % len(angles)]
        return full + mapped


class DrinkDetector:
    """Track mouth contact directly, including horizontal and wrist-occluded vessels."""
    def __init__(self, hold=.65, cooldown=30):
        self.hold, self.cooldown = hold, cooldown
        self.ready_at = 0
        self.last_contact = None
        self.recorded = False
        self.reset()

    def reset(self):
        self.hits = []
        self.last_box = None
        self.status = ''

    @staticmethod
    def mouth_geometry(pts):
        if len(pts) < 22 or not all(
                0 < pts[j] < 640 and 0 < pts[j + 1] < 480 for j in (0, 10, 12)):
            return None
        width = abs(pts[10] - pts[12])
        if width < 80:
            return None
        return pts[0], pts[1] + .17 * width, width

    @staticmethod
    def contact_box(pts, vessels):
        geom = DrinkDetector.mouth_geometry(pts)
        if not geom:
            return False
        mx, my, width = geom
        for box in vessels:
            x, y, w, h = box
            if not .30 * width <= max(w, h) <= 1.9 * width or min(w, h) < .12 * width:
                continue
            if not (mx - .20 * width <= x + w and x <= mx + .20 * width
                    and my - .48 * width <= y <= my + .16 * width
                    and y + h >= my):
                continue
            # The template already checks the rim location and the distinct
            # bottle profile. A hidden/lowered wrist must not veto this match.
            if isinstance(box, ThermosBox):
                return box
            horizontal = w >= 1.15 * h
            wrist_visible = False
            for i in (18, 20):
                wx, wy = pts[i:i + 2]
                if not (0 < wx < 640 and 0 < wy < 480):
                    continue
                wrist_visible = True
                if ((horizontal or wy > pts[1] + .28 * width)
                        and abs(wx - pts[0]) <= .95 * width
                        and x - .20 * width <= wx <= x + w + .20 * width
                        and y - .15 * width <= wy <= y + h + (.72 if horizontal else .53) * width):
                    return x, y, w, h
            # With both wrists hidden, require a large vessel over the mouth.
            if (not wrist_visible and max(w, h) >= .45 * width
                    and x <= mx <= x + w and y <= my <= y + h):
                return x, y, w, h
        return False

    @staticmethod
    def contact(pts, vessels):
        return bool(DrinkDetector.contact_box(pts, vessels))

    def update(self, now, people, vessels=()):
        if not people or len(people) != 1:
            self.reset()
            return False
        self.hits = [t for t in self.hits if now-t <= 1.65]
        box = self.contact_box(people[0].points, vessels)
        if not box:
            self.status = '已识别杯瓶，等待靠近嘴部' if vessels else ''
            return False
        if self.last_box:
            x, y, w, h = box
            a, b, c, d = self.last_box
            overlap = max(0, min(x+w, a+c)-max(x, a)) * max(0, min(y+h, b+d)-max(y, b))
            if overlap < .25 * min(w*h, c*d):
                self.hits.clear()
        self.last_box = box
        # One continuous hold is one drink even if it outlasts the cooldown.
        if self.last_contact is not None and now-self.last_contact > 1.1:
            self.hits.clear()
            self.recorded = False
        self.last_contact = now
        if now < self.ready_at or self.recorded:
            self.reset()
            return False
        self.hits.append(now)
        self.status = '杯瓶靠近嘴部 · 确认中'
        if len(self.hits) >= 3 and now-self.hits[0]+1e-6 >= self.hold:
            self.ready_at = now+self.cooldown
            self.recorded = True
            self.reset()
            return True
        return False


class Posture:
    def __init__(self, hold=12, repeat=60, recovery=3):
        self.hold, self.repeat, self.recovery = hold, repeat, recovery
        self.base = self.since = self.last = None
        self.samples = []
        self.next_reminder = self.normal_since = None
        self.calibrating = False
        self.auto = True
        self.status = '自然坐直，等待校准'
        self.delta = None
        self.shoulder = None
        self.angle = (0., 0.)
        self.window = []
        self.missing = None
        self.view_since = self.view_last = None
        self.rechecking = False

    def view_changed(self, pair):
        if not self.base or not pair:
            return False
        angle_changed = (len(pair) >= 4 and
                         (abs(pair[2]-self.angle[0]) > .30 or abs(pair[3]-self.angle[1]) > .20))
        return angle_changed or not .75 <= pair[1]/self.base[1] <= 1.35

    def check_view(self, now, pair, moved=False):
        # Use the same geometry as the on-screen warning, even on plain walls.
        if (self.rechecking or self.calibrating) and moved:
            self.samples.clear()
            self.start = now + 4
            self.calibrating = True
            self.status = '镜头移动中，请稳住摄像头'
        if not self.view_changed(pair):
            self.view_since = None
        elif self.view_since is None or now-self.view_last > 1.1:
            self.view_since = now
        self.view_last = now
        # A head-only turn while slumping can move the nose sideways. Do not
        # learn the slumped position as normal without camera-motion evidence.
        if (not moved and self.base and pair and len(pair) >= 5 and pair[4] is not None
                and self.shoulder is not None and .85 <= pair[1]/self.base[1] <= 1.15
                and abs(pair[3]-self.angle[1]) <= .20
                and pair[4]-pair[0]*pair[1] - (self.shoulder-self.base[0]*self.base[1]) >= .12*self.base[1]
                and pair[4]-self.shoulder >= .05*self.base[1]):
            self.view_since = None
        if self.base and (moved or (self.view_since is not None and now-self.view_since >= 4)):
            self.begin_auto(now, moved=True)
            return True
        return False

    def begin_auto(self, now, moved=False):
        self.calibrate(now)
        self.rechecking = True
        self.start = now + 4
        self.status = '机位变化，请坐直，重新校准中' if moved else '请自然坐直，准备校准'

    def calibrate(self, now):
        self.delta = None
        self.base = self.since = self.missing = None
        self.window.clear()
        self.samples.clear()
        self.next_reminder = self.normal_since = None
        self.rechecking = False
        self.view_since = self.view_last = None
        self.start = now + 2
        self.calibrating = True
        self.auto = False
        self.status = '准备校准，请自然坐直'

    def _sample(self, now, pair):
        if self.calibrating:
            if now < self.start:
                self.status = '请坐直 · %d秒后采样' % max(1, int(self.start-now+.99))
                return
            if now > self.start + 15:
                self.calibrating = False
                self.samples.clear()
                if self.rechecking:
                    self.auto = True
                    self.status = '等待稳定坐姿，继续校准'
                else:
                    self.status = '校准超时，请重新校准'
                return
        if not pair:
            self.samples.clear()
            self.status = '请单人入镜，露出鼻尖和双肩'
            return
        self.samples.append((now, *pair))
        duration = 2 if self.calibrating else 3
        progress = min((now-self.samples[0][0])/duration, len(self.samples)/6)
        self.status = '保持坐直 · 采样 %d%%' % min(99, int(progress*100))
        if len(self.samples) < 6 or now - self.samples[0][0] < duration:
            return
        _, gaps, widths, offsets, tilts, shoulders = zip(*self.samples)
        gap, width = median(gaps), median(widths)
        unstable_shoulder = (None not in shoulders and max(shoulders)-min(shoulders) > .10*width)
        if (unstable_shoulder or gap < .18 or max(gaps)-min(gaps) > .12 or
                max(widths)-min(widths) > .25*width or
                max(offsets)-min(offsets) > .30 or max(tilts)-min(tilts) > .25):
            self.status = '请坐稳并抬头'
            self.samples.pop(0)
            return
        self.samples.clear()
        self.base = gap, width
        self.shoulder = median(shoulders) if None not in shoulders else None
        self.angle = median(offsets), median(tilts)
        self.status = '校准完成' if self.calibrating else '自动校准完成'
        self.calibrating = False

    def update(self, now, pair, allow_alert=True):
        if self.last is None or now - self.last > 1:
            self.since = self.missing = self.normal_since = None
            self.window.clear()
            self.samples.clear()
        previous, self.last = self.last, now
        if pair and len(pair) == 2:
            pair = (*pair, 0., 0.)
        if pair and len(pair) == 4:
            pair = (*pair, None)
        if not self.base:
            if self.calibrating or self.auto:
                self._sample(now, pair)
            return False

        gap, width = self.base
        self.delta = None
        if not pair or not .60 <= pair[1]/width <= 1.65:
            self.normal_since = None
            if self.missing is None:
                self.missing = previous if previous is not None else now
            if now - self.missing <= 2:
                self.status = '距离变化，正在确认' if pair else '正在重新识别姿态'
            else:
                self.since = None
                self.window.clear()
                self.status = '暂停判断 · 距离变化过大' if pair else '暂停判断 · 请检查入镜'
            return False
        if self.missing is not None:
            lost = now - self.missing
            if lost > 2:
                self.since = None
                self.window.clear()
            elif self.since is not None:
                self.since += lost  # Never count an occlusion as sustained low posture.
            self.missing = None

        height, size, offset, tilt, shoulder = pair
        uncertain = self.view_changed(pair)
        # Require a larger drop when perspective has changed since calibration.
        low = height <= gap - max(.08, .25*gap) * (1.35 if uncertain else 1.)
        # Fixed-camera height, independent of yaw and apparent shoulder width.
        reason = '头部偏低'
        if shoulder is not None and self.shoulder is not None:
            head = (shoulder-height*size) - (self.shoulder-gap*width)
            shoulders = shoulder-self.shoulder
            self.delta = round(head), round(shoulders)
            margin = .75 if sum(self.window) >= 2 else 1.
            if abs(head) >= max(12, .06*width)*margin or abs(shoulders) >= max(10, .05*width)*margin:
                low = True
                shift = head if abs(head) >= abs(shoulders) else shoulders
                reason = '头肩下沉' if shift > 0 else '坐姿升高'
        if (not low and not uncertain and abs(self.angle[0]) >= .20
                and offset*self.angle[0] > 0 and abs(offset)-abs(self.angle[0]) >= .07
                and gap-height >= max(.055, .115*gap)):
            low, reason = True, '头部前倾'
        self.window.append(low)
        self.window = self.window[-3:]
        if not low:
            if self.normal_since is None:
                self.normal_since = now
            if now - self.normal_since >= self.recovery:
                self.next_reminder = None
                self.since = None
                self.window.clear()
            elif self.next_reminder is None and sum(self.window) < 2:
                self.since = None
            self.status = '角度变化 · 监测中' if uncertain else '坐姿接近基准'
        else:
            self.normal_since = None
            if self.since is None:
                self.since = now
            if sum(self.window) < 2:
                self.status = '正在确认坐姿'
                return False
            self.status = reason + ' · %d 秒' % (now-self.since)
            if not allow_alert:
                self.status = reason + ' · 提醒暂停'
            elif (now - self.since >= self.hold and
                  (self.next_reminder is None or now >= self.next_reminder)):
                self.next_reminder = now + self.repeat
                return True
        if self.view_since is not None:
            self.status = '角度变化 · %d秒后重校准' % max(1, int(4.99-(now-self.view_since)))
        return False


class Agenda:
    def __init__(self, path, now, interval=None, move=None, settings=None):
        self.path = Path(path)
        self.settings = settings or Settings(self.path.with_name('settings.json'))
        self.lock = threading.Lock()
        self.interval = int(interval if interval is not None else
                            self.settings.data['water_minutes'] * 60)
        self.move = int(move if move is not None else
                        self.settings.data['walk_minutes'] * 60)
        self.water, self.walk = now + self.interval, now + self.move
        self.notes = load_notes(path)
        self.latest = ''
        self.away_since = None

    def refresh(self):
        self.notes = load_notes(self.path)
        return self.notes

    def invoke(self, name, data):
        with self.lock:
            if name == 'desk_read' and data == {}:
                notes = recent_notes(self.path)
                return dict(message='最近的备忘录（从新到旧）' + ' / '.join(
                    '%s [编号 %s]' % (describe_note(n), n['id']) for n in reversed(notes))
                            if notes else '没有备忘录')
            if name == 'desk_note_done' and isinstance(data, dict) and set(data) == {'id'}:
                try:
                    note, notes = done_note(self.path, data['id'])
                except ValueError as exc:
                    return dict(error=str(exc))
                except OSError:
                    return dict(error='备忘录保存失败')
                if note is None:
                    return dict(error='没有这条备忘录')
                self.notes = notes
                return dict(message='已完成：' + note['text'])
            if name == 'desk_note_delete' and isinstance(data, dict) and set(data) == {'id'}:
                try:
                    note, notes = delete_note(self.path, data['id'])
                except ValueError as exc:
                    return dict(error=str(exc))
                except OSError:
                    return dict(error='删除备忘录失败')
                if note is None:
                    return dict(error='没有这条备忘录')
                self.notes = notes
                if self.latest == note['text']:
                    self.latest = ''
                return dict(message='已删除：' + note['text'], id=note['id'])
            if name == 'desk_snooze':
                if not isinstance(data, dict) or set(data) != {'id', 'minutes'}:
                    return dict(error='需要备忘录编号和延后分钟数')
                ident = data['id']
                minutes = data['minutes']
                if not isinstance(ident, str) or not ident:
                    return dict(error='需要备忘录编号')
                if type(minutes) not in (int, float) or not 1 <= minutes <= 240:
                    return dict(error='延后时间需为 1 到 240 分钟')
                if float(minutes) != int(minutes):
                    return dict(error='延后时间需为整数分钟')
                minutes = int(minutes)
                try:
                    note, notes = snooze_note(self.path, ident, minutes)
                except ValueError as exc:
                    return dict(error=str(exc))
                except OSError:
                    return dict(error='备忘录保存失败')
                if note is None:
                    return dict(error='没有可延后的备忘录')
                self.notes = notes
                return dict(message='已延后 %d 分钟：%s' % (minutes, note['text']), id=note['id'])
            if name == 'desk_settings':
                if (not isinstance(data, dict) or not data or
                        not set(data) <= {'water_minutes', 'walk_minutes'}):
                    return dict(error='请说明要修改的喝水或活动间隔')
                changes = {}
                for key in ('water_minutes', 'walk_minutes'):
                    if key not in data:
                        continue
                    value = data[key]
                    if type(value) not in (int, float) or float(value) != int(value):
                        return dict(error='提醒间隔需为整数分钟')
                    value = int(value)
                    low, high = INT_RANGES[key]
                    if not low <= value <= high:
                        return dict(error='提醒间隔需为 %d 到 %d 分钟' % (low, high))
                    changes[key] = value
                previous = dict(self.settings.data)
                self.settings.data.update(changes)
                try:
                    self.settings.save()
                except OSError:
                    self.settings.data = previous
                    return dict(error='设置保存失败')
                now = time.monotonic()
                self.away_since = None
                parts = []
                if 'water_minutes' in changes:
                    minutes = changes['water_minutes']
                    self.interval = minutes * 60
                    self.water = now + self.interval
                    parts.append('喝水提醒改为每 %d 分钟一次' % minutes)
                if 'walk_minutes' in changes:
                    minutes = changes['walk_minutes']
                    self.move = minutes * 60
                    self.walk = now + self.move
                    parts.append('活动提醒改为每 %d 分钟一次' % minutes)
                return dict(message='好的，已把%s；从现在开始计时。' % '，'.join(parts))
            if name == 'desk_clear_memos':
                if not isinstance(data, dict) or data:
                    return dict(error='清空备忘录不需要参数')
                try:
                    count, notes = clear_notes(self.path)
                except OSError:
                    return dict(error='清空备忘录失败')
                self.notes = notes
                self.latest = ''
                if count:
                    return dict(message='好的，已清空 %d 条备忘录和提醒。' % count)
                return dict(message='备忘录本来就是空的。')
            if name == 'desk_timer':
                if not isinstance(data, dict) or not set(data) <= {'minutes', 'seconds', 'label'}:
                    return dict(error='需要倒计时时长')
                total = 0.0
                for key, factor in (('minutes', 60), ('seconds', 1)):
                    value = data.get(key)
                    if value is None:
                        continue
                    if type(value) not in (int, float) or value <= 0:
                        return dict(error='倒计时时长必须是正数')
                    total += float(value) * factor
                if not 1 <= total <= 86400:
                    return dict(error='倒计时范围是 1 秒到 24 小时')
                label = data.get('label') or '倒计时'
                if not isinstance(label, str) or not 1 <= len(label.strip()) <= 100:
                    return dict(error='请用一到一百字说明提醒内容')
                return self._create_timer(total, label)
            if name == 'desk_calendar':
                if not isinstance(data, dict) or not set(data) <= {'path'}:
                    return dict(error='日历同步参数不正确')
                path = data.get('path')
                if path is not None:
                    if not isinstance(path, str) or not path.strip():
                        return dict(error='日历路径不正确')
                    path = path.strip()
                try:
                    result = calendar_sync.sync(path=path, memo_path=self.path)
                except Exception:
                    return dict(error='日历同步失败')
                if result.get('error'):
                    return dict(error=result['error'])
                self.refresh()
                return dict(message=result.get('message', '日历同步完成'),
                            imported=result.get('imported', 0),
                            updated=result.get('updated', 0),
                            skipped=result.get('skipped', 0),
                            cancelled=result.get('cancelled', 0))
            if (name != 'desk_note' or not isinstance(data, dict) or
                    not set(data) <= {'task', 'remind_at', 'repeat', 'early_minutes', 'kind'} or
                    'task' not in data):
                return dict(error='需要一条备忘录内容')
            task = data['task']
            repeat = data.get('repeat', 'none')
            early = data.get('early_minutes', 0)
            kind = data.get('kind')
            if repeat is None:
                repeat = 'none'
            if early is None:
                early = 0
            if kind is None:
                meeting = isinstance(task, str) and ('会议' in task or '开会' in task)
                kind = 'meeting' if meeting else 'note'
            if type(early) in (int, float) and float(early) == int(early):
                early = int(early)
            remind_at = data.get('remind_at')
            task_text = task if isinstance(task, str) else ''
            if not remind_at:
                seconds = duration_seconds(task_text)
                if kind == 'timer' or is_timer_request(task_text, kind):
                    if seconds is not None:
                        return self._create_timer(seconds, timer_label(task_text))
                    return dict(error='这是倒计时或定时提醒请求：请调用 desk_timer，把用户说的时长填入 minutes 或 seconds，提醒内容填入 label；如果用户没说时间，请先追问具体时间，不要保存成没有闹钟的备忘录')
                try:
                    parsed_time = parse_reminder_time(task_text)
                except ValueError:
                    parsed_time = None
                if parsed_time:
                    remind_at = parsed_time
                elif any(verb in task_text for verb in REMIND_VERBS):
                    return dict(error='这看起来是定时提醒请求：请调用 desk_timer 并填写时长（minutes/seconds）和 label；如果用户没说时间，请先追问具体时间，不要保存成没有闹钟的备忘录')
            try:
                note, new = add_note(self.path, task, remind_at,
                                     kind=kind, repeat=repeat, early_minutes=early)
            except ValueError as exc:
                return dict(error=str(exc))
            except OSError:
                return dict(error='备忘录保存失败')
            self.notes = new
            self.latest = note['text']
            if note.get('remind_at'):
                message = '已保存：%s，将在 %s 提醒你' % (
                    note['text'], note['remind_at'][5:16].replace('T', ' '))
                if note.get('early_minutes'):
                    message += '，提前 %d 分钟' % note['early_minutes']
                if note.get('repeat') and note['repeat'] != 'none':
                    label = {'daily': '每天', 'weekly': '每周', 'weekdays': '工作日'}.get(
                        note['repeat'], note['repeat'])
                    message += '，%s重复' % label
                return dict(message=message)
            return dict(message='已保存备忘录：%s' % note['text'])

    def _create_timer(self, total, label):
        label = label.strip() if isinstance(label, str) else ''
        label = label[:100] or '倒计时'
        try:
            note, new = add_note(self.path, label, after_time(total), kind='timer')
        except ValueError as exc:
            return dict(error=str(exc))
        except OSError:
            return dict(error='备忘录保存失败')
        self.notes = new
        minutes, seconds = divmod(total, 60)
        span = ('%d分钟' % minutes if minutes else '') + ('%g秒' % seconds if seconds else '')
        if label == '倒计时':
            return dict(message='好的，已设置%s倒计时' % span)
        return dict(message='好的，%s后提醒你%s' % (span, note['text']))

    def due(self, now):
        if now >= self.water:
            self.water = now + self.interval
            return '休息一下，喝口水吧'
        if now >= self.walk:
            self.walk = now + self.move
            return '到活动时间了，起来走走吧'
        return ''

    def memo_due(self, now_epoch):
        with self.lock:
            hits, notes = due_notes(self.path, now_epoch)
            self.notes = notes
            return hits

    def pause(self, now):
        if self.away_since is None:
            self.away_since = now

    def resume(self, now):
        if self.away_since is None:
            return
        away = max(0.0, now - self.away_since)
        self.water += away
        self.walk += away
        self.away_since = None
