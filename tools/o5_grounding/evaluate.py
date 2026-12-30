"""Score a frozen head on held-out scenes. Ground truth never enters the head."""
import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import numpy as np

from encoder import Encoder, ROOT, WORK, descriptions
from scenes import VOCAB, W, H
from unseen import UNSEEN, scene as novel
from extract import COUNTS, EXTRA, CHUNK, labels_for
from spelling import BLIND
sys.path.insert(0, str(ROOT / "tests"))
from bench_omni_tools import synthetic, targets
from omni.protocol import jpeg
from omni.pointer import Pointer, describe


def access(split):
    for first in range(0, (COUNTS | EXTRA)[split], CHUNK):
        with np.load(WORK / f"{split}-{first:04}.npz", allow_pickle=False) as data:
            if tuple(data["vocab"]) != labels_for(split, first):
                raise ValueError("annotation vocabulary changed")
            grid, rows, hashes = data["grid"], data["rows"], data["digest"]
            for i, digest in enumerate(hashes):
                yield first+i, digest, grid[i], rows[rows[:, 0] == i, 1:]


def inside(points, box):
    return ((box[:, :2] <= points) & (points <= box[:, 2:])).all(-1)


def score(report, net, grid, queries, rows):
    # Compute predictions for the full set independently. Only afterwards
    # use the annotations to identify present/absent targets and measure error.
    started = time.perf_counter()
    points, coarse, probability = net.predict(grid, queries, (W, H))
    report["runtime_ms"].append(1000*(time.perf_counter()-started))
    ids, boxes = rows[:, 0], rows[:, 1:]
    hit = inside(points[ids], boxes)
    accept = probability >= .5
    absent = np.ones(len(points), dtype=bool)
    absent[ids] = False
    report["scenes"] += 1
    report["queries"] += len(ids)
    report["hit"] += int(hit.sum())
    report["center"] += int(inside(coarse[ids], boxes).sum())
    report["shifted"] += int(inside(points[np.roll(ids, 1)], boxes).sum())
    report["accepted"] += int(accept[ids].sum())
    report["accepted_hit"] += int((accept[ids] & hit).sum())
    similar = absent.copy()
    if len(points) == len(VOCAB):
        # The ordinary vocabulary consists of 20 icons and 20 text labels.
        similar &= (np.arange(len(points)) < 20) == (ids[0] < 20)
    report["same_class_absent"] += int(similar.sum())
    report["same_class_fp"] += int(accept[similar].sum())
    report["absent"] += int(absent.sum())
    report["false_positive"] += int(accept[absent].sum())
    center = (boxes[:, :2]+boxes[:, 2:])*.5
    report["distance"] += float(np.linalg.norm(points[ids]-center, axis=1).sum())


def query_set(vocab, filename, version):
    path = WORK / filename
    if not path.exists():
        np.savez(path, vocab=vocab, query=descriptions(vocab))
    with np.load(path, allow_pickle=False) as data:
        if tuple(data["vocab"]) != vocab:
            raise ValueError("query vocabulary changed")
        return describe(vocab, data["query"], version)


def evaluate(head):
    net = Pointer(head)
    seen = set()
    out = defaultdict(lambda: defaultdict(int))
    for name in ("test_icons", "test_text", "ood_icons", "ood_text", "unseen", "blind"):
        out[name]["runtime_ms"] = []
    queries = query_set(VOCAB, "query.npz", net.version)
    blind = query_set(BLIND, "blind-queries.npz", net.version)
    q = query_set(UNSEEN, "new-queries.npz", net.version)
    for split in (COUNTS | EXTRA):
        for i, digest, grid, rows in access(split):
            if digest in seen:
                raise ValueError("a frame was used twice")
            seen.add(digest)
            if split in ("test", "ood"):
                score(out[split+("_text" if i%2 else "_icons")], net, grid, queries, rows)
            elif split == "blind":
                score(out["blind"], net, grid, blind, rows)
    old = []
    with Encoder() as enc:
        for i in range(64):
            rgb, labels = novel(i)
            image = jpeg(rgb)
            key = hashlib.sha256(image).hexdigest()
            if key in seen:
                raise ValueError("unseen example repeated")
            seen.add(key)
            rows = np.array([(UNSEEN.index(t), *bounds) for t, *bounds in labels])
            score(out["unseen"], net, enc(image).astype(np.float16), q, rows)
        for x, y in targets(SimpleNamespace(seed=42165, cases=9)):
            grid = enc(jpeg(synthetic(x, y)))
            p, _, conf = net.predict(grid, queries[[VOCAB.index("红色圆形")]], (W, H))
            error = float(np.linalg.norm(p[0]-[x, y]))
            old.append(dict(target=[x, y], point=p[0].tolist(), error=round(error, 2),
                            hit=error <= 32, accepted=bool(conf[0] >= .5)))
    for row in out.values():
        row["mean_distance"] = round(row.pop("distance")/row["queries"], 2)
        row["median_batch_ms"] = round(float(np.median(row.pop("runtime_ms"))), 3)
    out["regression"] = old
    out["checkpoint"] = hashlib.sha256(head.read_bytes()).hexdigest()
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--head", type=Path, default=WORK / "pointer.npz")
    os.umask(0o077)
    print(json.dumps(evaluate(parser.parse_args().head), indent=2))
