"""Find a row of adjacent icons from a single RGB frame, without UI metadata."""
import math

import cv2
import numpy as np

from .marks import Mark


def _boxes(band):
    # Keep a one-pixel gap wide enough for two distinct Canny edges. Colour
    # gradients also preserve boundaries between icons of equal luminance.
    image = cv2.resize(band, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)
    edges = cv2.Canny(image, 36, 90)
    # Close cropped outlines where the visible icon touches the screen edge.
    edges[0] = 255
    edges[:, [0, -1]] = 255
    # Recover softly blurred outlines in a second pass. Preserve the raw
    # pass because closing gaps can also join two neighbours.
    radius = max(1, band.shape[0] // 40)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (2*radius+1,)*2)
    closed = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel)
    boxes = set()
    fine = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    for mask in (edges, fine, closed):
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for c in contours:
            x, y, w, h = cv2.boundingRect(c)
            side = min(w, h)
            if (side < max(12, band.shape[0] / 10) or side < .73 * max(w, h)
                    or y > 1.8 * side or cv2.contourArea(c) < .52 * w * h):
                continue
            boxes.add(Mark((x+w//2)//2, (y+h//2)//2, (w+1)//2, (h+1)//2))
    return sorted(boxes, key=lambda b: (b.x, b.y, -b.w, -b.h))


def _rows(band):
    boxes = _boxes(band)
    for seed in boxes:
        side = max(seed.w, seed.h)
        row = []
        for b in boxes:
            if abs(b.y-seed.y) > .22*side or not .73*side <= max(b.w, b.h) <= 1.33*side:
                continue
            # Allow a divider or a few missed outlines, without inventing
            # marks for the intervening space.
            if row and b.x-row[-1].x > 5*side:
                if len(row) >= 3:
                    yield row
                row = []
            if row and b.x-row[-1].x < .65*side:
                # Nested contours refer to the same icon. Adjacent icons
                # should stay separate regardless of the screen resolution.
                if b.w*b.h > row[-1].w*row[-1].h:
                    row[-1] = b
            else:
                row.append(b)
        if len(row) >= 3:
            yield row


def _strip(rgb):
    depth = round(min(rgb.shape[:2]) / 4)
    if depth < 6:
        return []
    best, score = [], 0
    for vertical, view in ((False, rgb), (True, rgb.transpose(1, 0, 2))):
        for far in (False, True):
            band = (view[::-1] if far else view)[:depth]
            for row in _rows(band):
                # Avoid tightly packed letters and widely scattered shapes.
                pitch = (row[-1].x - row[0].x) / (len(row)-1)
                height = sum(b.h for b in row) / len(row)
                if not .94*height <= pitch <= 2.5*height:
                    continue
                # Prefer a long, tightly aligned strip close to the edge.
                weight = sum(b.h*b.h / (b.h + b.y) for b in row)
                if weight <= score:
                    continue
                score, best = weight, []
                for b in row:
                    y = view.shape[0]-1-b.y if far else b.y
                    best.append(Mark(y, b.x, b.h, b.w) if vertical else Mark(b.x, y, b.w, b.h))
    return best


def sheet(rgb):
    """Return the intact desktop above numbered enlargements and original-frame marks."""
    marks = dict(enumerate(_strip(rgb), 1))
    if not marks:
        return rgb, marks
    h, w = rgb.shape[:2]
    cols = math.ceil(math.sqrt(len(marks)*1.6))
    rows = math.ceil(len(marks)/cols)
    tile = w//cols
    line = max(1, round(.36*tile))
    out = np.full((h + rows*(tile+line), w, 3), 38, np.uint8)
    out[:h] = rgb
    for key, box in marks.items():
        row, col = divmod(key-1, cols)
        x, y = col*tile, h + row*(tile+line)
        r = max(box.w, box.h)//2 + 1
        roi = rgb[max(0, box.y-r):box.y+r, max(0, box.x-r):box.x+r]
        pad = max(1, tile//40)
        size = max(1, tile-2*pad)
        out[y+pad:y+pad+size, x+pad:x+pad+size] = cv2.resize(
            roi, (size, size), interpolation=cv2.INTER_CUBIC)
        font, scale, thickness = cv2.FONT_HERSHEY_SIMPLEX, line/31, max(1, round(tile*.032))
        (tw, th), _ = cv2.getTextSize(str(key), font, scale, thickness)
        out[y+tile:y+tile+line, x+pad:x+pad+size] = (255, 229, 16)
        cv2.putText(out, str(key), (x+(tile-tw)//2, y+tile+(line+th)//2),
                    font, scale, (0, 0, 0), thickness, cv2.LINE_AA)
    return out, marks
