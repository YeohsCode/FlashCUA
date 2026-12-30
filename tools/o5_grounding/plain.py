"""Offline spelling augmentation with mostly unboxed, regular-weight text."""
from functools import lru_cache
from random import Random

import numpy as np
from PIL import Image, ImageDraw, ImageFont

if __package__:
    from . import spelling
    from .scenes import W, H
else:
    import spelling
    from scenes import W, H


def vocabulary(split: str, first: int) -> tuple[str, ...]:
    if split not in ("plain", "plaindev"):
        raise ValueError("Expected plain or plaindev")
    return spelling.vocabulary("spell" if split == "plain" else "spelldev", first)


@lru_cache(maxsize=128)
def _font(family, size):
    try:
        return ImageFont.truetype(f"/System/Library/Fonts/Supplemental/{family}.ttf", size)
    except OSError:
        return ImageFont.truetype("DejaVuSans.ttf", size)


def _centers(rng, count):
    """Place anonymous 240×76 slots, blind to the sampled words and their lengths."""
    mode = rng.choice(("scatter", "rows", "columns"))
    if mode == "scatter":
        cells = rng.sample(range(20), count)
        return [(int((k%4+.5)*W/4) + rng.randint(-36, 36),
                 int((k//4+.5)*H/5) + rng.randint(-31, 31)) for k in cells]
    columns = mode == "columns"
    bands = rng.randint(2, 4) if columns else rng.randint((count+3)//4, 5)
    across, along = (W, H) if columns else (H, W)
    centers = []
    for b in range(bands):
        n = count//bands + int(b < count%bands)
        width, step = across/bands, along/n
        u = round((b+.5)*width + rng.uniform(-.45, .45)*(width-(240 if columns else 76)))
        for k in range(n):
            v = round((k+.5)*step + rng.uniform(-.4, .4)*(step-(76 if columns else 240)))
            centers.append((u, v) if columns else (v, u))
    return centers


def scene(split: str, i: int) -> tuple[np.ndarray, list[tuple[str, int, int, int, int]]]:
    """Render a full RGB frame and tight inclusive boxes centred on the words."""
    pool = vocabulary(split, i - i % 32)
    seed = f"plain-v1:{split}:{i}"
    rng = Random(seed)
    count = rng.randint(8, 14)
    words = Random("words:" + seed).sample(pool, count)
    centers = _centers(rng, count)
    dark = rng.choice((True, False))
    base = rng.randint(22, 62) if dark else rng.randint(215, 249)
    bg = tuple(base+rng.randint(-6, 6) for _ in range(3))
    image = Image.new("RGB", (W, H), bg)
    draw = ImageDraw.Draw(image)

    def tint(amount):
        return tuple(c + amount if dark else c - amount for c in bg)

    for _ in range(rng.randint(3, 15)):
        x, y = rng.randrange(W), rng.randrange(H)
        if rng.randrange(2):
            end = (x+rng.randint(100, W), y)
        else:
            end = (x, y+rng.randint(100, H))
        draw.line((x, y, *end), fill=tint(rng.randint(10, 40)), width=rng.randint(1, 3))

    family = rng.choice(("Arial", "Tahoma", "Verdana", "Trebuchet MS"))
    nominal = rng.randint(26, 52)
    labels = []
    for word, (cx, cy) in zip(words, centers):
        size = min(52, max(26, nominal+rng.randint(-6, 6)))
        px, py = rng.randint(5, 10), rng.randint(4, 8)
        while True:
            font = _font(family, size)
            l, t, r, b = font.getbbox(word)
            w, h = r-l+2*px, b-t+2*py
            if w <= 240 and h <= 76:
                break
            size -= 1
        x, y = cx-w//2, cy-h//2
        box = (x, y, x+w-1, y+h-1)
        style = rng.randrange(6)
        if style == 0:
            draw.rectangle(box, fill=tint(rng.randint(10, 29)))
        elif style == 1:
            draw.rectangle(box, outline=tint(rng.randint(28, 55)))
        ink = rng.randint(202, 252) if dark else rng.randint(17, 68)
        draw.text((x+px-l, y+py-t), word, font=font, fill=(ink,)*3)
        labels.append((word, *box))
    Random("order:" + seed).shuffle(labels)
    return np.asarray(image), labels
