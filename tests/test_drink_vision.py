import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from desk.core import CupVision, DrinkDetector

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = np = None


class FakeFrame:
    def __init__(self):
        self.crops = []

    def crop(self, x, y, w, h):
        self.crops.append((x, y, w, h))
        return ('crop', x, y, w, h)


class FakeModel:
    def __init__(self, full=(), local=(), local_error=False):
        self.full = list(full)
        self.local = list(local)
        self.local_error = local_error
        self.calls = []

    def detect(self, image, conf_th=.18):
        self.calls.append((image, conf_th))
        if isinstance(image, tuple):
            if self.local_error:
                raise RuntimeError('local failure')
            return list(self.local)
        if self.full and isinstance(self.full[0], list):
            return list(self.full.pop(0))
        return list(self.full)


def det(cls, x, y, w, h):
    return SimpleNamespace(class_id=cls, x=x, y=y, w=w, h=h)


def person(wrist=(287, 329), other_wrist=(0, 0)):
    pts = [0] * 34
    pts[0:2] = [316, 153]
    pts[10:14] = [254, 284, 499, 290]
    pts[18:20] = wrist
    pts[20:22] = other_wrist
    return SimpleNamespace(points=pts)


class DrinkVisionTest(unittest.TestCase):
    def test_boxes_prefers_yolo11n_model(self):
        nn = Mock()
        frame = FakeFrame()
        nn.YOLO11.return_value.detect.return_value = [det(39, 156, 145, 244, 105)]

        vision = CupVision()
        self.assertEqual(vision.boxes(0, frame, [person()], nn), [(156, 145, 244, 105)])

        nn.YOLO11.assert_called_once_with(
            model='/root/models/yolo11n.mud', dual_buff=False
        )
        nn.YOLO11.return_value.detect.assert_called_once_with(frame, conf_th=.18)

    def test_boxes_falls_back_to_yolo11s_when_yolo11n_load_fails(self):
        nn = Mock()
        frame = FakeFrame()
        fallback_model = Mock()
        fallback_model.detect.return_value = [det(39, 156, 145, 244, 105)]
        nn.YOLO11.side_effect = [RuntimeError('failed to load yolo11n.mud'), fallback_model]

        vision = CupVision()
        self.assertEqual(vision.boxes(0, frame, [person()], nn), [(156, 145, 244, 105)])

        self.assertEqual(nn.YOLO11.call_count, 2)
        self.assertEqual(
            [call_item.kwargs for call_item in nn.YOLO11.call_args_list],
            [
                {'model': '/root/models/yolo11n.mud', 'dual_buff': False},
                {'model': '/root/models/yolo11s.mud', 'dual_buff': False},
            ],
        )
        fallback_model.detect.assert_called_once_with(frame, conf_th=.18)

    def test_local_crop_maps_horizontal_cup_to_frame(self):
        vision = CupVision()
        frame = FakeFrame()
        model = FakeModel(local=[det(41, 36, 98, 244, 105)])
        vision.model = model
        self.assertEqual(vision.boxes(0, frame, [person()], None),
                         [(156, 145, 244, 105)])
        self.assertEqual(frame.crops, [(120, 47, 392, 294)])
        self.assertEqual(len(model.calls), 2)
        self.assertIs(model.calls[0][0], frame)
        self.assertEqual(model.calls[1][0], ('crop', 120, 47, 392, 294))
        self.assertLess(model.calls[1][1], model.calls[0][1])

    def test_full_frame_mouth_vessel_skips_local_recheck(self):
        vision = CupVision()
        frame = FakeFrame()
        model = FakeModel(full=[det(41, 156, 145, 244, 105)], local_error=True)
        vision.model = model
        self.assertEqual(vision.boxes(0, frame, [person()], None),
                         [(156, 145, 244, 105)])
        self.assertEqual(frame.crops, [])
        self.assertEqual(len(model.calls), 1)

    def test_local_recheck_is_rate_limited(self):
        vision = CupVision()
        frame = FakeFrame()
        model = FakeModel(local=[det(41, 36, 98, 244, 105)])
        vision.model = model
        people = [person()]
        self.assertEqual(vision.boxes(0, frame, people, None),
                         [(156, 145, 244, 105)])
        self.assertEqual(vision.boxes(.1, frame, people, None), [])
        self.assertEqual(vision.boxes(.31, frame, people, None),
                         [(156, 145, 244, 105)])
        self.assertEqual(frame.crops, [(120, 47, 392, 294)] * 2)

    def test_no_cup_or_wrong_class_does_not_count_as_drinking(self):
        vision = CupVision()
        frame = FakeFrame()
        vision.model = FakeModel(local=[det(67, 36, 98, 244, 105)])
        people = [person((315, 193))]
        detector = DrinkDetector()
        for i in range(9):
            now = i * .35
            boxes = vision.boxes(now, frame, people, None)
            self.assertEqual(boxes, [])
            self.assertFalse(detector.update(now, people, boxes))
        self.assertIsNone(detector.last_contact)

    def test_idle_rechecks_are_less_frequent(self):
        vision = CupVision()
        vision.model = FakeModel()
        frame = FakeFrame()
        for i in range(9):
            vision.boxes(i * .35, frame, [person((290, 430))], None)
        self.assertEqual(len(frame.crops), 3)

    def test_horizontal_thermos_in_both_quarter_turns(self):
        # Local boxes from a replay of the 640x480 preview, in rotated pixels.
        for angle, raw, expected, hit in (
            (270, det(41, 35, 69, 104, 130), (154, 146, 130, 104), 5),
            (90, det(39, 89, 141, 119, 242), (164, 134, 242, 119), 6),
        ):
            with self.subTest(angle=angle):
                frame = Mock()
                frame.crop.return_value.rotate.side_effect = lambda a: a
                vision = CupVision()
                vision.model = Mock()
                vision.model.detect.side_effect = lambda img, conf_th: [raw] if img == angle else []
                people = [person()]
                detector = DrinkDetector()
                events = []
                for i in range(7):
                    boxes = vision.boxes(i * .35, frame, people, None)
                    if boxes:
                        self.assertEqual(boxes, [expected])
                    if detector.update(i * .35, people, boxes):
                        events.append(i)
                self.assertEqual(events, [hit])
                self.assertEqual(vision.model.detect.call_count, 14)

    def test_tilted_thermos_board_box_and_mirror(self):
        # MaixCAM2 returns a 350x428 canvas from a 384x288 crop.
        for angle, nose, wrist, u, expected in (
            (260, 316, 287, 123, (146, 122, 146, 137)),
            (100, 324, 353, 110, (348, 122, 146, 137)),
        ):
            with self.subTest(angle=angle):
                body = person((wrist, 329))
                body.points[0] = nose
                frame, rotated = Mock(), Mock()
                rotated.width.return_value = 350
                rotated.height.return_value = 428
                frame.crop.return_value.rotate.side_effect = lambda a: rotated if a == angle else None
                vision, detector = CupVision(), DrinkDetector()
                vision.model = Mock()
                vision.model.detect.side_effect = lambda img, conf_th: (
                    [det(41, u, 122, 117, 128)] if img is rotated else [])
                events = []
                for i in range(9):
                    boxes = vision.boxes(i * .35, frame, [body], None)
                    if boxes:
                        self.assertEqual(boxes, [expected])
                    if detector.update(i * .35, [body], boxes):
                        events.append(i)
                self.assertEqual(events, [3 if angle == 260 else 4])

    def test_upright_crop_matches_model_ratio_even_at_edges(self):
        for nx, my in ((323, 186), (1, 3), (638, 475)):
            x, y, w, h = CupVision._mouth_roi((nx, my, 233), 0)
            self.assertEqual(w * 3, h * 4)
            self.assertTrue(0 <= x <= nx < x + w <= 640)
            self.assertTrue(0 <= y <= my < y + h <= 480)

    def test_crop_error_does_not_block_next_angle_when_hand_rises(self):
        vision = CupVision()
        vision.model = Mock()
        vision.model.detect.side_effect = [[], RuntimeError('bad crop'), [], []]
        frame = Mock()
        vision.boxes(0, frame, [person((290, 430))], None)
        vision.boxes(.35, frame, [person()], None)
        frame.crop.return_value.rotate.assert_called_once_with(260)
        self.assertEqual(vision.local_count, 0)

    def test_missed_local_frame_during_sip_does_not_slow_confirmation(self):
        vision = CupVision()
        frame = FakeFrame()
        vision.model = FakeModel()
        people = [person()]
        detector = DrinkDetector()
        for i in range(4):
            vision.model.local = [] if i == 1 else [det(41, 36, 98, 244, 105)]
            boxes = vision.boxes(i * .35, frame, people, None)
            self.assertEqual(detector.update(i * .35, people, boxes), i == 3)

    def test_crop_stays_inside_frame_and_requires_one_person(self):
        vision = CupVision()
        frame = FakeFrame()
        vision.model = FakeModel()
        body = person()
        for people in ([], [body, body]):
            self.assertEqual(vision.boxes(0, frame, people, None), [])
        self.assertFalse(vision.model.calls)
        for t, nose in enumerate(((2, 4), (638, 475))):
            body.points[:2] = nose
            vision.boxes(t, frame, [body], None)
            x, y, w, h = frame.crops[-1]
            self.assertTrue(0 <= x < x + w <= 640 and 0 <= y < y + h <= 480)

    def test_local_failure_keeps_full_results_and_retry_clear(self):
        vision = CupVision()
        frame = FakeFrame()
        far = (10, 300, 60, 90)
        model = FakeModel(
            full=[[det(41, *far)], [det(41, 156, 145, 244, 105)]],
            local_error=True,
        )
        vision.model = model
        people = [person()]
        self.assertEqual(vision.boxes(0, frame, people, None), [far])
        self.assertEqual(vision.retry, 0)
        self.assertEqual(vision.boxes(.1, frame, people, None),
                         [(156, 145, 244, 105)])
        self.assertEqual(vision.retry, 0)
        self.assertEqual(len(frame.crops), 1)

    def test_horizontal_cup_allows_low_and_occluded_wrists(self):
        cup = [(156, 145, 244, 105)]
        for wrist, other in (((287, 329), (0, 0)),
                             ((287, 410), (0, 0)),
                             ((0, 0), (0, 0))):
            detector = DrinkDetector()
            body = person(wrist, other)
            events = [i for i in range(3)
                      if detector.update(i * .35, [body], cup)]
            self.assertEqual(events, [2], (wrist, other))

    def test_occluded_wrist_needs_strong_vessel_at_mouth(self):
        body = person((0, 0), (0, 0))
        for boxes in ([(310, 260, 80, 110)],
                      [(5, 150, 80, 110)],
                      [(300, 180, 20, 20)]):
            detector = DrinkDetector()
            for i in range(4):
                self.assertFalse(detector.update(i * .35, [body], boxes))

    def test_missing_vessel_frames_do_not_reset_hits(self):
        body = person((0, 0), (0, 0))
        cup = [(156, 145, 244, 105)]
        detector = DrinkDetector()
        evidence = [cup, [], cup, [], cup]
        events = [i for i, boxes in enumerate(evidence)
                  if detector.update(i * .35, [body], boxes)]
        self.assertEqual(events, [4])

    def test_local_detection_keeps_multiframe_and_cooldown(self):
        vision = CupVision()
        frame = FakeFrame()
        vision.model = FakeModel(local=[det(41, 36, 98, 244, 105)])
        detector = DrinkDetector(hold=.65, cooldown=30)
        people = [person((0, 0), (0, 0))]
        times = (0, .35, .7, 1.05, 30.0, 30.35, 30.7, 31.05, 31.4)
        events = [t for t in times
                  if detector.update(t, people, vision.boxes(t, frame, people, None))]
        self.assertEqual(events, [.7, 31.4])


@unittest.skipIf(cv2 is None, 'requires the CAM OpenCV and NumPy dependencies')
class ThermosPatternTest(unittest.TestCase):
    def setUp(self):
        # Synthetic flip-top bottle. No camera image is needed in the project.
        self.rgb = np.full((480, 640, 3), 150, np.uint8)
        body = np.int32([(0, 192), (221, 117), (258, 171), (31, 283)])
        cv2.fillConvexPoly(self.rgb, body, (40, 40, 40))
        for x in range(165):
            shade = np.clip(int(152 - 1.5 * (x - 82)), 41, 150)
            self.rgb[:, x][self.rgb[:, x, 0] == 40] = shade
        cv2.rectangle(self.rgb, (202, 63), (241, 133), (42, 42, 42), -1)
        cv2.rectangle(self.rgb, (214, 135), (252, 182), (41, 41, 41), -1)
        cv2.line(self.rgb, (129, 254), (224, 200), (128, 95, 81), 23)
        self.body = person((121, 344), (275, 344))
        self.body.points[:2] = [292, 141]
        self.body.points[10:14] = [218, 260, 474, 311]
        self.vision = CupVision()
        self.vision.model = FakeModel()

    def test_low_wrists_and_missed_model_still_confirm_once(self):
        detector = DrinkDetector()
        events = []
        for i in range(8):
            now = i * .35
            boxes = self.vision.boxes(now, FakeFrame(), [self.body], None, rgb=self.rgb)
            self.assertTrue(self.vision.pattern_hit)
            if detector.update(now, [self.body], boxes):
                events.append(i)
        self.assertEqual(events, [2])
        self.assertEqual(self.vision.model.calls, [])

    def test_hidden_wrists_mirrored_bottle_and_model_retry(self):
        self.body.points[18:22] = [-1] * 4
        self.body.points[0] = 348
        self.vision.retry = 30
        boxes = self.vision.boxes(1, FakeFrame(), [self.body], None, rgb=cv2.flip(self.rgb, 1))
        self.assertTrue(DrinkDetector.contact(self.body.points, boxes))
        self.assertFalse(DrinkDetector.contact(self.body.points, [tuple(boxes[0])]))

    def test_end_on_bottle_in_motion_with_a_missed_frame(self):
        # Approximate the recording with primitives, including the base facing
        # the lens and the lid on the far side of the neck.
        rgb = np.full_like(self.rgb, 180)
        cv2.ellipse(rgb, (328, 130), (100, 96), 0, 0, 360, (133, 95, 80), -1)
        cv2.line(rgb, (149, 230), (307, 173), (130, 91, 82), 56)
        empty = rgb.copy()
        cv2.fillConvexPoly(rgb, np.int32([(191, 81), (323, 111), (327, 171), (185, 195)]),
                           (72, 74, 75))
        cv2.ellipse(rgb, (190, 140), (61, 60), 0, 0, 360, (133, 133, 136), -1)
        cv2.ellipse(rgb, (190, 140), (41, 39), 0, 0, 360, (96, 96, 100), -1)
        cv2.ellipse(rgb, (315, 143), (31, 38), 0, 0, 360, (44, 46, 49), -1)
        cv2.circle(rgb, (355, 96), 34, (39, 35, 34), -1)
        self.body.points[:2] = [314, 106]
        self.body.points[10:14] = [212, 293, 564, 327]
        self.body.points[18:22] = [98, 305, -1, -1]
        detector = DrinkDetector()
        events = []
        for i, angle in enumerate([None] * 4 + [8, 0, None, -8, -16, 0] + [None] * 4):
            now = i * .4
            sample = empty if angle is None else cv2.warpAffine(
                rgb, cv2.getRotationMatrix2D((315, 143), angle, 1), (640, 480))
            boxes = self.vision.boxes(now, FakeFrame(), [self.body], None, rgb=sample)
            self.assertEqual(self.vision.pattern_hit, angle is not None, (i, angle))
            if detector.update(now, [self.body], boxes):
                events.append(i)
        self.assertEqual(events, [7])

    def test_hand_and_unrelated_objects_do_not_trigger_template(self):
        hand = np.full_like(self.rgb, 150)
        cv2.line(hand, (99, 299), (221, 143), (156, 100, 91), 58)
        phone = np.full_like(self.rgb, 150)
        cv2.fillConvexPoly(phone, np.int32([(100,186), (221,72), (264,121), (144,242)]),
                           (42, 42, 42))
        no_lid = self.rgb.copy()
        no_lid[45:130, 192:250] = 150
        lowered = np.full_like(self.rgb, 150)
        lowered[105:] = self.rgb[:-105]
        for i, rgb in enumerate((hand, phone, no_lid, lowered, np.zeros_like(hand))):
            self.assertFalse(self.vision.boxes(i, FakeFrame(), [self.body], None, rgb=rgb))
            self.assertFalse(self.vision.pattern_hit)
        self.assertEqual(self.vision.pattern_retry, 0)


if __name__ == '__main__':
    unittest.main()
