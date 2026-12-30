"""Offline UI grounding examples. Boxes are inclusive in source RGB pixels.

Even indices show icons, odd indices show commands. Each split samples distinct
scenes from the same vocabulary. Only OOD changes the layout and rendering family.
No screen capture, event delivery, or target markers are involved.
"""
from functools import lru_cache
from math import cos, pi, sin
from random import Random

import numpy as np
from PIL import Image, ImageDraw, ImageFont


W, H = 1280, 736
_SEEDS = {"train": 50209, "dev": 91373, "test": 17881, "ood": 64037}
_COLORS = {
    "红色": ("#e51c31", "#ce2028", "#fa3539"),
    "黄色": ("#ffcf00", "#ffdf24", "#f5d90c"),
    "蓝色": ("#2165ee", "#0a7be6", "#2b58ff"),
    "绿色": ("#12aa58", "#00a240", "#18bc54"),
    "紫色": ("#943ce0", "#8b30d3", "#ae4af2"),
}
_SHAPES = ("圆形", "方形", "三角形", "五角星")
ICONS = tuple(c + s for c in _COLORS for s in _SHAPES)
WORDS = tuple("Open Save Print Select Send Share Close Create Copy Paste Undo Redo "
              "Delete Export Import Edit Search Cancel Update Help".split())
VOCAB = ICONS + WORDS


def _targets(rng, n, icons, words):
    if not icons:
        return rng.sample(words, n)
    # The first three guarantee both a same-colour and a same-shape distractor.
    # Shuffle before assigning slots so their role cannot predict a location.
    a, b = rng.sample(tuple(_COLORS), 2)
    x, y = rng.sample(_SHAPES, 2)
    labels = [a + x, b + x, a + y]
    labels += rng.sample([s for s in ICONS if s not in labels], n - 3)
    rng.shuffle(labels)
    return labels


@lru_cache(maxsize=64)
def _font(family, size):
    # System fonts on macOS, with equivalents on Linux hosts.
    for path in (f"/System/Library/Fonts/Supplemental/{family}.ttf",
                 "DejaVuSerif-Bold.ttf" if family == "Georgia Bold" else
                 "DejaVuSansMono-Bold.ttf" if family == "Courier New Bold" else "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    raise OSError("Install the system fonts or DejaVu Sans, Serif and Sans Mono")


def _box(x, y, w, h):
    left, top = round(x - (w - 1) / 2), round(y - (h - 1) / 2)
    return left, top, left + w - 1, top + h - 1


def _layout(rng, sizes, ood):
    """Allocate slots before drawing any label, using only anonymous sizes."""
    n = len(sizes)
    if ood and rng.randrange(2):
        # Hold out ring arrangements with a continuous random rotation.
        start = rng.random() * 2 * pi
        return [_box(W/2 + 487*cos(start + i*2*pi/n), H/2 + 272*sin(start + i*2*pi/n), w, h)
                for i, (w, h) in enumerate(sizes)]
    if not ood and rng.randrange(2):
        slots = []
        for w, h in sizes:
            for _ in range(150):
                x = rng.randint(22, W - w - 22)
                y = rng.randint(22, H - h - 22)
                if all(x + w + 16 <= a or c + 17 <= x or y + h + 16 <= b or d + 17 <= y
                       for a, b, c, d in slots):
                    slots.append((x, y, x + w - 1, y + h - 1))
                    break
            else:
                break
        if len(slots) == n:
            return slots
    # Ordinary rows have varied lengths and offsets. OOD uses two vertical menus.
    bands = 2 if ood else rng.randint(2, 3)
    across, down = (H, W) if ood else (W, H)
    slots = []
    for j in range(bands):
        count = n // bands + int(j < n % bands)
        offset = rng.uniform(-.18, .18)
        for k in range(count):
            w, h = sizes[len(slots)]
            u = (k + .5 + rng.uniform(-.08, .08)) * across / count
            v = (j + .5 + offset) * down / bands
            slots.append(_box(v, u, w, h) if ood else _box(u, v, w, h))
    return slots


def _icon(draw, name, box, ink, shade):
    left, top, right, bottom = box
    color, shape = name[:2], name[2:]
    style = dict(fill=_COLORS[color][shade], outline=ink, width=2)
    if shape == "圆形":
        draw.ellipse(box, **style)
    elif shape == "方形":
        draw.rectangle(box, **style)
    elif shape == "三角形":
        draw.polygon([((left + right)//2, top), (left, bottom), (right, bottom)], **style)
    else:
        # Normalize both axes to make the annotation tight at the outer tips.
        angles = [i*pi/5 for i in range(10)]
        xs = [sin(t) * (.44 if i % 2 else 1) for i, t in enumerate(angles)]
        ys = [-cos(t) * (.44 if i % 2 else 1) for i, t in enumerate(angles)]
        def axis(values, lo, hi):
            return [lo + round((v-min(values))*(hi-lo)/(max(values)-min(values))) for v in values]
        draw.polygon(list(zip(axis(xs, left, right), axis(ys, top, bottom))), **style)


def scene(split: str, i: int) -> tuple[np.ndarray, list[tuple[str, int, int, int, int]]]:
    """Return a 736×1280 uint8 RGB image and 4–8 uniquely named click targets."""
    if split not in _SEEDS or i < 0:
        raise ValueError("Expected train/dev/test/ood and a nonnegative index")
    return _render(f"{_SEEDS[split]}:{i}", icons=i % 2 == 0, ood=split == "ood", words=WORDS)


def _render(seed, *, icons, ood, words):
    """Use the same visual sampling process for standard and held-out vocabularies."""
    rng = Random(seed)
    n = rng.randint(4, 8)
    labels = _targets(Random("labels:" + seed), n, icons, words)
    if icons:
        sizes = [(s, s) for s in (rng.randint(60, 106) for _ in range(n))]
    else:
        families = ("Georgia Bold", "Courier New Bold") if ood else ("Arial Bold", "Verdana", "Trebuchet MS Bold")
        font = _font(rng.choice(families), rng.randint(34, 44))
        # Reserve space for *every* word regardless of the sampled subset.
        widest = max(font.getbbox(word)[2] - font.getbbox(word)[0] for word in words)
        sizes = [(widest + rng.randint(34, 72), rng.randint(68, 98)) for _ in range(n)]
    slots = _layout(rng, sizes, ood)
    dark = rng.choice((True, False))
    backgrounds = ("#241b32", "#153433") if ood else ("#172333", "#22242b", "#202c3d")
    if not dark:
        backgrounds = ("#fff2d8", "#e9f7eb") if ood else ("#f5f7fa", "#ffffff", "#e8edf4")
    image = Image.new("RGB", (W, H), rng.choice(backgrounds))
    draw = ImageDraw.Draw(image)
    ink = "#f6f8ff" if dark else "#1c2330"
    radius = 0 if ood else rng.choice((9, 16, 36))
    for label, box in zip(labels, slots):
        if icons:
            _icon(draw, label, box, ink, 2 if ood else rng.randrange(2))
            continue
        if ood:
            draw.rectangle(tuple(v + 5 for v in box), fill="#88919c")
        fill = rng.choice(("#194c96", "#284158", "#6d399b", "#006b60", "#9b343e", "#fafafa"))
        text = "#182234" if fill == "#fafafa" else "#ffffff"
        draw.rounded_rectangle(box, radius=radius, fill=fill, outline=ink, width=2)
        x0, y0, x1, y1 = box
        l, t, r, b = font.getbbox(label)
        draw.text(((x0+x1+1-l-r)//2, (y0+y1+1-t-b)//2), label, font=font, fill=text)
    return np.asarray(image), [(name, *box) for name, box in zip(labels, slots)]
