"""Held-out small controls rendered entirely in memory, with inclusive hit boxes."""
from random import Random

import numpy as np
from PIL import Image, ImageDraw

if __package__:
    from .scenes import W, H, _font
else:
    from scenes import W, H, _font


COUNT = 24
VOCAB = tuple("Refresh Replace Options Details Preview Compare Publish Restore Forward Settings "
              "Tools Format More Insert Sync Align Group Browse Rotate Split".split())

FRESH = tuple("Archive Bundle Catalog Convert Design Extract Freeze History Invite Labels "
              "Layout Members Mirror Palette Reload Resize Styles Themes Track Unlock".split())

# Window, panel, toolbar, divider, primary text, secondary text, selected row.
_LIGHT = ("#dfe4eb", "#ffffff", "#f2f4f7", "#c8cdd4", "#151a21", "#586475", "#d9eaff")
_DARK = ("#17191d", "#262a31", "#30353d", "#464d59", "#fafbfc", "#b3bcc9", "#264c77")


def _table(draw, bounds, colors, rng):
    """Noninteractive content beneath the menu to provide realistic visual clutter."""
    x, y, r, b = bounds
    _, _, bar, line, _, muted, _ = colors
    font = _font("Arial", 14)
    columns = [x+20, x+round((r-x)*.4), x+round((r-x)*.64), r-108]
    step = rng.randint(30, 42)
    draw.rectangle((x, y, r, y+step), fill=bar)
    for j, top in enumerate(range(y, b-step, step)):
        if j:
            name = rng.choice(("Notes", "Draft", "Records", "Report", "Schedule", "Dataset"))
            fields = (f"{name} {j:02}", rng.choice(("Alex", "Quinn", "Sam", "Riley")),
                      f"10/{rng.randint(1,28):02}/2026", f"{rng.randint(14,920)} KB")
        else:
            fields = ("Name", "Owner", "Modified", "Size")
        for left, value in zip(columns, fields):
            draw.text((left, top+step//2), value, font=font, anchor="lm", fill=muted)
        draw.line((x, top+step, r, top+step), fill=line)


def scene(i: int, *, fresh=False) -> tuple[np.ndarray, list[tuple[str, int, int, int, int]]]:
    """Draw a toolbar and a vertical menu. Target order is independent of layout."""
    if not 0 <= i < COUNT:
        raise ValueError("Compact scene index out of range")
    seed = f"fresh:39203:{i}" if fresh else str(i)
    rng = Random(f"compact-ui-v1:{seed}")
    n = rng.randint(8, 12)
    horizontal = rng.randint(max(4, n-6), min(n-4, 7))
    words = Random(f"compact-words-v1:{seed}").sample(FRESH if fresh else VOCAB, n)
    colors = _DARK if i % 4 in (1, 2) else _LIGHT
    bg, panel, bar, line, ink, muted, selection = colors
    image = Image.new("RGB", (W, H), bg)
    draw = ImageDraw.Draw(image)
    x, y = rng.randint(8, 104), rng.randint(8, 66)
    r, b = W-rng.randint(9, 100), H-rng.randint(9, 70)
    draw.rounded_rectangle((x, y, r, b), radius=9, fill=panel, outline=line)
    draw.text((x+18, y+18), "Workspace", font=_font("Arial Bold", 14), anchor="lm", fill=muted)
    draw.line((x, y+36, r, y+36), fill=line)
    size = 12 + (3*i) % 7
    font = _font(rng.choice(("Verdana", "Arial", "Trebuchet MS Bold")), size)
    height = size + rng.randint(10, 16)
    bottom = rng.choice((True, False))
    ty = b-height-12 if bottom else y+45
    body = (x+1, y+37 if bottom else ty+height+8, r-1, ty-9 if bottom else b-9)
    _table(draw, body, colors, rng)
    labels = []

    def label(word, left, top, width, *, centered):
        right, end = left+width-1, top+height-1
        l, t, u, v = font.getbbox(word)
        tx = (left+right+1-l-u)//2 if centered else left+12-l
        draw.text((tx, (top+end+1-t-v)//2), word, font=font, fill=ink)
        labels.append((word, left, top, right, end))

    # Each row uses a mixture of flat and outlined controls.
    toolbar, menu = words[:horizontal], words[horizontal:]
    gap = rng.randint(3, 8)
    widths = [round(font.getlength(w))+rng.randint(20, 32) for w in toolbar]
    total = sum(widths) + gap*(horizontal-1)
    tx = rng.choice((x+14, r-total-14, (x+r-total)//2))
    draw.rectangle((x+1, ty-8, r-1, ty+height+7), fill=bar)
    selected = rng.randrange(horizontal)
    for j, (word, width) in enumerate(zip(toolbar, widths)):
        if j == selected or rng.randrange(2):
            draw.rounded_rectangle((tx, ty, tx+width-1, ty+height-1), radius=5,
                                   fill=selection if j == selected else panel, outline=line)
        label(word, tx, ty, width, centered=True)
        tx += width + gap

    # The popup may cover content, never another labelled control.
    mw = rng.randint(130, 186)
    mh = len(menu)*height+14
    mx = rng.randint(x+14, r-mw-14)
    my = rng.randint(body[1]+6, body[3]-mh-6)
    draw.rounded_rectangle((mx+3, my+4, mx+mw+2, my+mh+3), radius=8, fill=line)
    draw.rounded_rectangle((mx, my, mx+mw-1, my+mh-1), radius=8, fill=panel, outline=line)
    split = rng.randint(1, len(menu)-1)
    for j, word in enumerate(menu):
        top = my+6+j*height
        if j >= split:
            top += 2
        if j == split:
            draw.line((mx+9, top-2, mx+mw-10, top-2), fill=line)
        label(word, mx+5, top, mw-10, centered=False)
    Random(f"compact-order-v1:{seed}").shuffle(labels)
    return np.asarray(image), labels
