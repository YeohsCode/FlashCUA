"""Use a frozen pointer at native and finer scales of one immutable source frame."""
from dataclasses import dataclass
import math

import numpy as np
from PIL import Image

from .pointer import DIM, describe, unpack
from .protocol import jpeg


@dataclass(frozen=True)
class Window:
    x: int
    y: int
    w: int
    h: int

    @classmethod
    def around(cls, size, point, zoom):
        width, height = size
        w, h = max(1, round(width/zoom)), max(1, round(height/zoom))
        x, y = point
        # Snap to a lattice, not to the desired point. Keep genuine context at edges.
        sx, sy = max(1, w//4), max(1, h//4)
        left, top = round((x-w/2)/sx)*sx, round((y-h/2)/sy)*sy
        return cls(min(max(0, left), width-w), min(max(0, top), height-h), w, h)

    def render(self, rgb):
        # Resize an isotropic crop, with no desktop interaction or screen zoom.
        crop = Image.fromarray(rgb[self.y:self.y+self.h, self.x:self.x+self.w])
        scale = 1280/max(self.w, self.h)
        size = max(1, round(self.w*scale)), max(1, round(self.h*scale))
        return jpeg(np.asarray(crop.resize(size, Image.Resampling.LANCZOS)))


@dataclass(frozen=True)
class Vote:
    x: int
    y: int
    score: float

    @property
    def point(self):
        return self.x, self.y

    def distance(self, other):
        return math.hypot(self.x-other.x, self.y-other.y)


def vote(head, grid, word, window):
    p, _, conf = head.predict(grid, word[None], (window.w, window.h))
    x, y = map(int, p[0])
    if not (0 <= x < window.w and 0 <= y < window.h and 0 <= conf[0] <= 1):
        raise ValueError("invalid_prediction")
    return Vote(window.x+x, window.y+y, float(conf[0]))


class Pyramid:
    def __init__(self, head, encode, rgb, grid, word):
        h, w = rgb.shape[:2]
        self.size = (w, h)
        self.head, self.encode, self.rgb, self.word = head, encode, rgb, word
        self.coarse = vote(head, grid, word, Window(0, 0, w, h))
        self.cache = {}

    def local(self, point, zoom):
        box = Window.around(self.size, point, zoom)
        if box not in self.cache:
            self.cache[box] = vote(self.head, self.encode(box.render(self.rgb)), self.word, box)
        return self.cache[box]

    def refine(self):
        # A weak coarse prediction still defines a search area. Never apply
        # its confidence threshold before looking at higher-resolution patches.
        mid = self.local(self.coarse.point, 2)
        anchor = mid if mid.score >= self.coarse.score else self.coarse
        fine = self.local(anchor.point, 3.2)
        return mid, fine

    def fused(self):
        mid, fine = self.refine()
        good = [p for p in (self.coarse, mid, fine) if p.score >= .5]
        if not good:
            return None
        close = lambda a, b: a.distance(b) <= max(8, self.size[0]*.015)
        # Prefer the finer member of an agreeing pair. A competing high-score
        # location with no agreement is ambiguous.
        for j in range(len(good)-1, 0, -1):
            if any(close(good[j], p) for p in good[:j]):
                return good[j]
        return good[0] if len(good) == 1 else None

    def verified(self, box):
        x, y, w, h = box
        # OCR is a separate identity check. A text box alone never authorizes
        # input. Request a fresh local prediction if the search missed it.
        p = self.fused()
        def supports(p):
            return (p is not None and p.score >= .5 and abs(x-p.x) <= w/2 + 2
                    and abs(y-p.y) <= h/2 + 2)
        if not supports(p):
            zoom = min(5., max(1.25, self.size[0]/1280 * 34/max(1, h)))
            p = self.local((x, y), zoom)
        if not supports(p):
            return None
        return p


def text_region(rgb, target):
    """Try a full label first, then a bounded high-resolution word search."""
    from .screen_text import find
    try:
        return find(rgb, target)
    except ValueError as exc:
        if str(exc) != "label_missing" or not target.isascii() or " " in target:
            raise
    h, w = rgb.shape[:2]
    scale = min(3, 4096//max(w, h))
    if scale < 1:
        raise ValueError("label_missing")
    # A small replicated border gives edge controls the same OCR context as
    # interior controls. Map the four outputs back to the original frame.
    image = np.pad(rgb, ((8, 8), (8, 8), (0, 0)), mode="edge")
    enlarged = Image.fromarray(image).resize(((w+16)*scale, (h+16)*scale), Image.Resampling.LANCZOS)
    x, y, width, height = find(np.asarray(enlarged), target, word=True)
    x, y = x//scale-8, y//scale-8
    if not (0 <= x < w and 0 <= y < h):
        raise ValueError("label_missing")
    return x, y, math.ceil(width/scale), math.ceil(height/scale)


def confirm_text(rgb, target, box):
    """Require an independent high-detail reading of an isolated label."""
    from .screen_text import find
    x, y, w, h = box
    if w < 6 or h < 5 or len(target.strip()) < 2:
        raise ValueError("pointer_disagrees")
    # Isolate the word and ask accurate Vision for the complete label again.
    # No guessed words, substring matching, or nearest-neighbour correction.
    dx, dy = math.ceil(w/2)+4, math.ceil(h/2)+3
    left, top = max(x-dx, 0), max(y-dy, 0)
    patch = rgb[top:y+dy, left:x+dx]
    margin = max(10, h//2)
    patch = np.pad(patch, ((margin, margin), (margin, margin), (0, 0)), mode="edge")
    factor = min(5, max(2, round(44/h)), 2048//max(patch.shape[:2]))
    if factor < 1:
        raise ValueError("pointer_disagrees")
    enlarged = Image.fromarray(patch).resize((patch.shape[1]*factor, patch.shape[0]*factor),
                                            Image.Resampling.LANCZOS)
    try:
        u, v, a, b = find(np.asarray(enlarged), target)
    except ValueError:
        raise ValueError("pointer_disagrees") from None
    u, v = left+u//factor-margin, top+v//factor-margin
    if (abs(u-x) > max(3, w*.2) or abs(v-y) > max(3, h*.25)
            or not .55 <= a/(factor*w) <= 1.7 or not .5 <= b/(factor*h) <= 1.8):
        raise ValueError("pointer_disagrees")
    return u, v


def locate(head, encode, rgb, grid, query, target, *, verify_text=False):
    from .screen_text import find
    if grid is None:
        raise ValueError("missing_overview")
    word = unpack(query, (DIM,))
    if not np.any(word):
        raise ValueError("empty_query")
    word = describe([target], word[None], head.version)[0]
    search = Pyramid(head, encode, rgb, grid, word)
    search.refine()
    box = text_region(rgb, target) if verify_text else find(rgb, target)
    p = search.verified(box)
    if p is None and verify_text:
        x, y = confirm_text(rgb, target, box)
        print("o5 verified_by=local_text", flush=True)
        return x, y, box
    if p is None:
        raise ValueError("pointer_disagrees")
    print("o5 verified_by=pointer", flush=True)
    return p.x, p.y, box


def tooltip(rgb, previous, point, wanted, label):
    """Accept only a newly visible nearby tip for the previously requested icon."""
    from .screen_text import find
    a, b = wanted.casefold().strip(), label.casefold().strip()
    if not (a == b or b.endswith(" "+a) or a.endswith(" "+b)):
        raise ValueError("hover_name_changed")
    x, y = point
    h, w = rgb.shape[:2]
    dx, dy = max(110, w//6), max(64, w//14)
    left, top = max(0, x-dx), max(0, y-dy)
    crop = rgb[top:min(h, y+dy), left:min(w, x+dx)]
    enlarged = Image.fromarray(crop).resize((crop.shape[1]*2, crop.shape[0]*2), Image.Resampling.LANCZOS)
    try:
        u, v, width, height = find(np.asarray(enlarged), label)
    except ValueError as error:
        if str(error) != "label_missing":
            raise
        u, v, width, height = find(np.ascontiguousarray(crop), label)
        u, v, width, height = u*2, v*2, width*2, height*2
    cx, cy = left+u//2, top+v//2
    if abs(cx-x) > width/4+w/32 or abs(cy-y) > w/16:
        raise ValueError("hover_too_far")
    if not previous.changed_near(CurrentThumbnail(rgb), cx, cy):
        raise ValueError("no_new_tip")
    return x, y, (cx, cy, (width+1)//2, (height+1)//2)


class CurrentThumbnail:
    def __init__(self, rgb):
        self.size = rgb.shape[1], rgb.shape[0]
        self.thumbnail = rgb[::4, ::4]
