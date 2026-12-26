import unittest
from types import SimpleNamespace

from desk.activity import Activity
from desk.core import feature, Posture
from desk.main import pose_hint, pose_people


class Objects:
    def __init__(self, *items):
        self.items = items

    def __iter__(self):
        return iter(self.items)


def result(nose=140):
    return Objects(SimpleNamespace(points=iter([320, nose] + [0]*8 + [420, 220, 220, 220] + [0]*20)))


class PosePipelineTest(unittest.TestCase):
    def test_angle_warning_triggers_recheck_and_new_baseline(self):
        for changed in ((.45, 200, -.38, 0), (.45, 200, 0, .25), (.45, 275, 0, 0)):
            p = Posture()
            p.base = (.45, 200)
            starts = []
            for i in range(40):
                now = i*.4
                if p.check_view(now, changed):
                    starts.append(i)
                p.update(now, changed)
                if i == 5:
                    self.assertIn('重校准', p.status)
            self.assertEqual(starts, [10])
            self.assertEqual(p.angle, changed[2:])
            self.assertEqual(p.base, changed[:2])

    def test_turning_back_or_losing_tracking_cancels_countdown(self):
        p = Posture()
        p.base = (.45, 200)
        for i in range(12):
            pair = {3: (.45, 200, 0, 0), 7: None}.get(i, (.45, 200, .45, 0))
            self.assertFalse(p.check_view(i, pair))
        self.assertFalse(p.check_view(18, (.45, 200, .45, 0)))

    def test_dec26_side_height_and_jitter(self):
        def sample(nx, ny, left, right):
            pts = [nx, ny]+[0]*8+list(left)+list(right)+[0]*20
            return feature([SimpleNamespace(points=pts)])
        normal = sample(289, 81, (521,259), (300,230))
        bent = sample(265, 119, (503,274), (316,245))
        self.assertIsNotNone(bent)
        for current, expected in ((bent, True), (sample(289,81,(521,274),(300,245)),True),
                                  (sample(289,65,(521,259),(300,230)),True),
                                  (sample(289,86,(521,264),(300,235)),False)):
            p = Posture()
            for i in range(12):
                p.update(i*.4, normal)
            self.assertEqual([i for i in range(40) if p.update(5+i*.4,current)], [30] if expected else [])

    def test_dec26_low_wrist_bottle_and_coffee(self):
        from desk.core import DrinkDetector, CupVision
        for nose, shoulders, wrist, box in (
            ([266,92],[499,204,272,228],[153,380],(64,117,247,172)),
            ([248,106],[503,236,276,232],[225,396],(123,132,170,189)),
        ):
            pts = nose+[0]*8+shoulders+[0]*4+wrist+[0]*14
            people = [SimpleNamespace(points=pts)]
            vision = CupVision()
            obj = SimpleNamespace(class_id=41,x=box[0],y=box[1],w=box[2],h=box[3])
            vision.model = SimpleNamespace(detect=lambda *a, **kw: [obj])
            detector = DrinkDetector()
            events = [i for i in range(6) if detector.update(i*.35, people,
                      vision.boxes(i*.35,None,people,None))]
            self.assertEqual(events, [2])

    def test_move_and_retry_after_absence(self):
        p = Posture()
        p.base = (.5, 210)
        self.assertTrue(p.check_view(0, None, moved=True))
        self.assertFalse(p.check_view(1, None, moved=True))
        self.assertTrue(p.rechecking)
        p.update(22, None)
        self.assertTrue(p.auto)
        for i in range(12):
            p.update(23+i*.4, (.4, 170, -.65, .08, 230))
        self.assertEqual(p.base, (.4, 170))

    def test_scale_change_requires_persistence(self):
        p = Posture()
        p.base = (.5, 300)
        for t in range(4):
            self.assertFalse(p.check_view(t, (.5, 170)))
        self.assertTrue(p.check_view(4, (.5, 170)))
        for i in range(18):
            p.update(4+i*.4, (.5, 170))
        self.assertEqual(p.base, (.5, 170))

    def test_forward_without_shoulder_drop(self):
        p = Posture()
        for i in range(11):
            p.update(i*.4, (.6, 200, -.34, .02, 220))
        alarms = [i for i in range(40)
                  if p.update(5+i*.4, (.51, 200, -.46, .03, 220))]
        self.assertEqual(alarms, [30])
        self.assertIn('头肩下沉', p.status)

    def test_nose_touch_requires_repeated_vessel_at_face(self):
        from desk.core import DrinkDetector
        cup = [(220, 150, 95, 120)]
        for evidence, expected in (([[]]*4, False), ([cup, [], [], []], False),
                                   ([[(0, 330, 80, 100)]]*4, False), ([cup]*4, True)):
            d = DrinkDetector()
            # Latest nose-touch preview, converted to the 640x480 sensor.
            pts = [301,150]+[0]*8+[520,239,350,228]+[0]*20
            body = SimpleNamespace(points=pts)
            for i, boxes in enumerate([[]]+evidence+[[]]):
                pts[18:20] = [300,380] if i in (0,5) else [296,252]
                self.assertEqual(d.update(i*.4, [body], boxes), expected and i == 3)

    def test_seated_slump_from_three_previews(self):
        # Each preview has a different window origin. Coordinates in 640x480.
        def frame(nose, shoulders):
            pts = list(nose) + [0]*8 + list(shoulders) + [0]*20
            return feature([SimpleNamespace(points=pts)])
        baseline = frame((257,118), (449,260,233,248))
        for current, expected in (
            (frame((244,157), (449,270,238,259)), True),
            (frame((245,145), (450,271,234,254)), True),
            (baseline, False),
            (frame((245,136), (449,260,233,248)), True),  # sustained head drop
            (frame((257,145), (449,287,233,275)), True),  # sustained seat shift
        ):
            with self.subTest(current=current):
                pose = Posture()
                pose.calibrate(0)
                for i in range(12):
                    pose.update(i*.4, baseline)
                alerts = [i for i in range(40) if pose.update(5+i*.4, current)]
                self.assertEqual(alerts, [30] if expected else [])
                if expected:
                    self.assertIn('头肩下沉', pose.status)

    def test_side_view_from_preview(self):
        # Approximate screenshot coordinates mapped back to 640x480.
        pts = [244, 189] + [0]*8 + [454, 303, 267, 286] + [0]*20
        people = [SimpleNamespace(points=pts)]
        pair = feature(people)
        self.assertIn('侧身已识别', pose_hint(people, pair))
        pose = Posture()
        pose.calibrate(0)
        for i in range(15):
            pose.update(i*.4, pair)
        self.assertAlmostEqual(pose.angle[0], -.62, places=2)
        self.assertAlmostEqual(pose.angle[1], .09, places=2)
        self.assertEqual(pose.status, '坐姿接近基准')
        pts[1] += 45
        self.assertEqual([i for i in range(6, 22) if pose.update(i, feature(people))], [18])
        pts[0] = 200
        self.assertIsNotNone(feature(people))

    def test_view_change_and_calibration_stability(self):
        pose = Posture()
        for i in range(12):
            pose.update(i*.4, (.4, 200, .5*(-1)**i, .1))
        self.assertIsNone(pose.base)
        pose.calibrate(4.5)
        for i in range(12, 24):
            pose.update(i*.4, (.4, 200, .5, .1))
        self.assertEqual(pose.angle, (.5, .1))
        for i in range(24, 65):
            self.assertFalse(pose.update(i*.4, (.29, 200, 0, .1)))
        self.assertIn('监测中', pose.status)

    def test_native_container_to_alert(self):
        tracker, pose = Activity(), Posture()
        for i in range(12):
            people = pose_people(result())
            tracker.update(people)
            self.assertFalse(pose.update(i*.4, feature(people)))
        self.assertTrue(tracker.present)
        self.assertIsNotNone(pose.base)
        self.assertIn('200px', pose_hint(people, feature(people)))
        low = feature(pose_people(result(190)))
        for i in range(30):
            self.assertFalse(pose.update(5+i*.4, low))
        self.assertTrue(pose.update(17, low))

    def test_empty_and_invalid_are_different(self):
        self.assertEqual(pose_people(Objects()), [])
        for pts in ([], [1]*33, [float('nan')]*34):
            with self.assertRaises(ValueError):
                pose_people(Objects(SimpleNamespace(points=pts)))

    def test_missing_shoulder_does_not_hide_person(self):
        people = pose_people(result())
        people[0].points[10] = -1
        self.assertIsNone(feature(people))
        self.assertIn('双肩', pose_hint(people, None))
        self.assertIn('单人', pose_hint(people*2, None))

    def test_copies_native_data(self):
        original = [1]*34
        people = pose_people([SimpleNamespace(points=original)])
        original.clear()
        self.assertEqual(len(people[0].points), 34)
