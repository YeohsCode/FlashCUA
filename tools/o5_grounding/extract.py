"""Generate deterministic, disjoint examples. No Live or user media input."""
import argparse
import hashlib
import json
import os
import time
from pathlib import Path
import sys

import numpy as np

from encoder import Encoder, ROOT, VPM, WORK
from scenes import scene, VOCAB
import spelling
sys.path.insert(0, str(ROOT / "live"))
from omni.protocol import jpeg

COUNTS = {"train": 1536, "dev": 160, "test": 160, "ood": 160}
EXTRA = {"spell": 1024, "spelldev": 96, "blind": 96}
PLAIN = {"plain": 1024, "plaindev": 96}
CHUNK = 32


def labels_for(split, first):
    if split in PLAIN:
        return spelling.vocabulary({"plain":"spell", "plaindev":"spelldev"}[split], first)
    return spelling.vocabulary(split, first) if split in EXTRA else VOCAB


def extract(splits):
    spec = json.loads((ROOT / "live/omni/manifest.json").read_text())
    with (Path(os.environ["OMNI_MODEL"]) / VPM).open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != spec["files"][VPM]["sha256"]:
            raise RuntimeError("unexpected vision weights")
    start = time.monotonic()
    with Encoder() as encode:
        for split in splits:
            for first in range(0, (COUNTS | EXTRA | PLAIN)[split], CHUNK):
                vocab = labels_for(split, first)
                path = WORK / f"{split}-{first:04}.npz"
                render = spelling.scene if split in EXTRA else scene
                if split in PLAIN:
                    from plain import scene as render
                images, annotations, hashes = [], [], []
                for i in range(first, first+CHUNK):
                    rgb, labels = render(split, i)
                    image = jpeg(rgb)
                    hashes.append(hashlib.sha256(image).hexdigest())
                    images.append(image)
                    annotations.extend((i-first, vocab.index(label), *box) for label, *box in labels)
                if path.exists():
                    with np.load(path, allow_pickle=False) as cache:
                        if (tuple(cache["vocab"]) != vocab or list(cache["digest"]) != hashes or
                                not np.array_equal(cache["rows"], annotations)):
                            raise ValueError(f"{path}: use a fresh cache after changing scenes")
                    continue
                features = []
                for image in images:
                    grid = encode(image)
                    if grid.shape != (6, 11, 2048):
                        raise ValueError("pinned single-slice O5 output expected")
                    features.append(grid.astype(np.float16))
                tmp = path.with_suffix(".tmp")
                with tmp.open("wb") as f:
                    np.savez(f, grid=features, rows=np.asarray(annotations, dtype=np.int32),
                             digest=hashes, vocab=vocab)
                tmp.replace(path)
                print(split, first+CHUNK, "scenes", round(time.monotonic()-start, 1), "s", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("splits", nargs="+", choices=COUNTS | EXTRA | PLAIN)
    os.umask(0o077)
    extract(parser.parse_args().splits)
