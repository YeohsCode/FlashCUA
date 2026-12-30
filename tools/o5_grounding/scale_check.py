"""Measure the frozen head's scale sensitivity on paired synthetic source frames."""
from collections import defaultdict
import json

import numpy as np
from PIL import Image

from encoder import Encoder, WORK
from evaluate import query_set, score
from omni.pointer import Pointer
from omni.protocol import jpeg
from scenes import scene, W, H, WORDS
import spelling


def reduce_frame(rgb, labels, vocab, divisor):
    """Nearest enclosing box after shrinking all controls together, without aspect stretch."""
    if W % 32 or H % 32:
        raise ValueError("expected the 40:23 synthetic source")
    units = round(32/divisor)
    size = (40*units, 23*units)
    image = Image.fromarray(rgb)
    dx, dy = ((a-b)//2 for a, b in zip(image.size, size))
    canvas = Image.new("RGB", image.size, image.getpixel((0, 0)))
    canvas.paste(image.resize(size, Image.Resampling.LANCZOS), (dx, dy))
    rows = []
    for word, l, t, r, b in labels:
        lo = np.floor(np.array([l, t])*units/32).astype(int) + [dx, dy]
        hi = np.ceil(np.array([r+1, b+1])*units/32).astype(int) + [dx-1, dy-1]
        rows.append([vocab.index(word), *lo, *hi])
    return np.asarray(canvas), np.array(rows)


def main():
    net = Pointer(WORK / "spelling.npz")
    with np.load(WORK / "query.npz", allow_pickle=False) as data:
        vocab = tuple(data["vocab"])
    known = query_set(vocab, "query.npz", net.version)[[vocab.index(w) for w in WORDS]]
    blind = query_set(spelling.BLIND, "blind-queries.npz", net.version)
    with Encoder() as enc:
        for group, terms, queries in (("known", WORDS, known), ("blind", spelling.BLIND, blind)):
            for divisor in (1, 2, 3):
                report = defaultdict(int, runtime_ms=[])
                for i in range(24):
                    rgb, labels = scene("test", 2*i+1) if group == "known" else spelling.scene("blind", i)
                    small, rows = reduce_frame(rgb, labels, terms, divisor)
                    score(report, net, enc(jpeg(small)).astype(np.float16), queries, rows)
                del report["runtime_ms"]
                print(json.dumps(dict(split=group, scale=round(32/divisor)/32, **report)), flush=True)


if __name__ == "__main__":
    main()
