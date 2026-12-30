"""Synthetic RGB frames only. No application or desktop access."""
from pathlib import Path
import sys
import unittest

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "live"))
from omni import icon_strip, marks


def icons(size, side, gap, margin, count=7):
    h, w = size
    rgb = np.full((h, w, 3), (44, 69, 52), np.uint8)
    centers = []
    start = (w - count * (side + gap) + gap) // 2
    for i in range(count):
        x, y = start + i*(side+gap), margin
        center = (x+side//2, y+side//2)
        centers.append(center)
        color = (224, 86+i*8, 250-i*12)
        if i % 2:
            cv2.circle(rgb, center, side//2-1, color, -1, cv2.LINE_AA)
        else:
            rgb[y:y+side, x:x+side] = color
        cv2.circle(rgb, center, side//5, (16, 21, 61), -1)
    return rgb, centers


class IconStrip(unittest.TestCase):
    def check_row(self, rgb, centers):
        before = rgb.copy()
        out, by_id = icon_strip.sheet(rgb)
        np.testing.assert_array_equal(rgb, before)
        np.testing.assert_array_equal(out[:len(rgb)], before)
        self.assertEqual(out.shape[1:], rgb.shape[1:])
        self.assertGreater(out.shape[0], rgb.shape[0])
        self.assertEqual(list(by_id), list(range(1, len(centers)+1)))
        for key, (x, y) in enumerate(centers, 1):
            box = by_id[key]
            self.assertIsInstance(box, marks.Mark)
            self.assertLessEqual(max(abs(box.x-x), abs(box.y-y)), 1)
        return out, by_id

    def test_all_edges_scales_and_order(self):
        for shape, side, gap, margin in [((255, 471), 15, 1, 0),
                                         ((643, 989), 32, 1, 9),
                                         ((1081, 1357), 65, 9, 16)]:
            img, centers = icons(shape, side, gap, margin)
            for vertical in (False, True):
                for far in (False, True):
                    with self.subTest(shape=shape, vertical=vertical, far=far):
                        rgb = img[::-1] if far else img
                        xy = [(x, len(img)-1-y if far else y) for x, y in centers]
                        if vertical:
                            rgb = rgb.transpose(1, 0, 2)
                            xy = [(y, x) for x, y in xy]
                        self.check_row(rgb, xy)

    def test_numbered_gallery_preserves_tiles_and_is_deterministic(self):
        rgb, centers = icons((480, 768), 24, 1, 5, 20)
        out, boxes = self.check_row(rgb, centers)
        again, repeated = icon_strip.sheet(rgb.copy())
        self.assertEqual(boxes, repeated)
        np.testing.assert_array_equal(again, out)
        gallery = out[len(rgb):]
        labels = cv2.inRange(gallery, (255, 229, 16), (255, 229, 16))
        _, _, stats, _ = cv2.connectedComponentsWithStats(labels)
        large = [s for s in stats[1:] if s[cv2.CC_STAT_WIDTH] > 24]
        self.assertEqual(len(large), len(centers))
        for i, (x, y, w, h, _) in enumerate(large):
            self.assertTrue((gallery[y:y+h, x:x+w] == 0).all(axis=2).any())
            # The enlarged tile immediately above the number contains the
            # matching icon's colour and has no desktop coordinates of its own.
            tile = gallery[max(0, y-w):y, x:x+w]
            self.assertTrue(np.any(np.abs(tile.astype(int) - (224, 86+i*8, 250-i*12)).max(2) <= 2))

    def test_equal_luminance_blurred_icons_no_invented_mark_in_gap(self):
        rgb = np.full((520, 920, 3), (0, 116, 0), np.uint8)
        centers = []
        for i in range(11):
            if i == 4:
                continue
            x = 130+i*44
            rgb[12:50, x:x+38] = (228, 0, 0)
            rgb[17:45, x+5:x+33] = (0, 66, 128)
            centers.append((x+19, 31))
        self.check_row(cv2.GaussianBlur(rgb, (5, 5), .85), centers)

    def test_no_strip_from_text_singletons_or_interior_grid(self):
        for count, margin in ((0, 0), (1, 6), (2, 6), (7, 155)):
            rgb, _ = icons((400, 740), 23, 3, margin, count)
            cv2.putText(rgb, "File  Edit  View  Window", (70, 385),
                        cv2.FONT_HERSHEY_SIMPLEX, .55, (250, 250, 250), 1, cv2.LINE_AA)
            out, boxes = icon_strip.sheet(rgb)
            self.assertEqual(boxes, {})
            np.testing.assert_array_equal(out, rgb)


if __name__ == "__main__":
    unittest.main()
