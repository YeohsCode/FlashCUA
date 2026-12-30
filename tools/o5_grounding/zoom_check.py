"""Paired offline ablation on fixed frames. No desktop, executor or GUI mock."""
import argparse
import json
from random import Random
import time

from encoder import Encoder, WORK
from scale_check import reduce_frame
from evaluate import query_set
from scenes import VOCAB, scene
from spelling import scene as spell, BLIND
import compact
from omni.pointer import Pointer
from omni.protocol import jpeg
from omni.zoom import Pyramid, confirm_text, text_region
from omni.screen_text import find


def inputs(split, i):
    if split in ("compact", "fresh"):
        return compact.scene(i, fresh=split == "fresh")
    vocab = BLIND if split == "blind" else VOCAB
    rgb, boxes = spell("blind", i) if split == "blind" else scene("test", 2*i+1)
    rgb, rows = reduce_frame(rgb, boxes, vocab, 3)
    return rgb, [(vocab[row[0]], *map(int, row[1:])) for row in rows]


def run(args):
    head = Pointer(args.head)
    with Encoder() as enc:
        for split in args.groups:
            vocab, filename = {"compact": (compact.VOCAB, "compact-queries.npz"),
                               "fresh": (compact.FRESH, "fresh-queries.npz"),
                               "blind": (BLIND, "blind-queries.npz"),
                               "known": (VOCAB, "query.npz")}[split]
            q = query_set(vocab, filename, head.version)
            for i in range(compact.COUNT):
                rgb, labels = inputs(split, i)
                grid = enc(jpeg(rgb))
                missing = [w for w in vocab if w not in {t[0] for t in labels}]
                requests = [labels[0][0]]
                if split in ("compact", "fresh"):
                    requests.append(Random(f"negative:{i}").choice(missing))
                for name in requests:
                    start = time.perf_counter()
                    search = Pyramid(head, enc, rgb, grid, q[vocab.index(name)])
                    base = search.coarse
                    raw = search.fused()
                    box = verified = None
                    try:
                        box = find(rgb, name)
                    except ValueError as error:
                        if str(error) not in ("label_ambiguous", "label_missing"):
                            raise
                    if box:
                        verified = search.verified(box)
                    extended = verified.point if verified else None
                    if args.zoom_text and not extended:
                        try:
                            candidate = box or text_region(rgb, name)
                            refined = search.verified(candidate)
                            extended = refined.point if refined else confirm_text(rgb, name, candidate)
                        except ValueError as error:
                            if str(error) not in ("label_missing", "label_ambiguous", "pointer_disagrees"):
                                raise
                    result = dict(base=base.point if base.score >= .5 else None,
                                  zoom=raw.point if raw else None, text=box[:2] if box else None,
                                  both=verified.point if verified else None)
                    if args.zoom_text:
                        result["extended"] = extended
                    # Only the scorer receives the expected box.
                    expected = next((r[1:] for r in labels if r[0] == name), None)
                    def grade(pt):
                        if pt is None:
                            return "abstain"
                        if expected is None:
                            return "wrong"
                        l, t, r, b = expected
                        return "hit" if l <= pt[0] <= r and t <= pt[1] <= b else "wrong"
                    print(json.dumps(dict(split=split, i=i, present=bool(expected), crops=len(search.cache),
                                          ms=round((time.perf_counter()-start)*1000),
                                          **{k: grade(v) for k, v in result.items()})), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--head", default=WORK / "spelling.npz")
    p.add_argument("--zoom-text", action="store_true")
    p.add_argument("groups", nargs="+", choices=["known", "blind", "compact", "fresh"])
    run(p.parse_args())
