"""Synthetic data only. Never capture a desktop or open a Live session."""
import os
from pathlib import Path
import struct
import subprocess

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "live/.run/o5-pointer"
VPM = "vision/MiniCPM-o-5_5-vision-F16.gguf"


class Encoder:
    def __enter__(self):
        self.process = subprocess.Popen([WORK / "vpm", Path(os.environ["OMNI_MODEL"]) / VPM],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        return self

    def __exit__(self, typ, *args):
        self.process.stdin.close()
        self.process.stdout.close()
        if self.process.wait() and typ is None:
            raise RuntimeError("vision worker failed")

    def __call__(self, jpeg):
        p = self.process
        p.stdin.write(struct.pack("<I", len(jpeg)) + jpeg)
        p.stdin.flush()
        header = p.stdout.read(12)
        if len(header) != 12:
            raise RuntimeError("VPM stopped before returning a feature grid")
        rows, cols, dim = struct.unpack("<III", header)
        if dim != 2048 or not 1 <= rows*cols <= 256:
            raise ValueError(f"unexpected grid {rows}x{cols}x{dim}")
        out = np.frombuffer(p.stdout.read(rows*cols*dim*4), "<f4").reshape(rows, cols, dim)
        if not np.isfinite(out).all():
            raise ValueError("non-finite visual features")
        return out


def descriptions(names):
    from omni.engine import MODEL
    result = subprocess.run([WORK / "queries", Path(os.environ["OMNI_MODEL"]) / MODEL],
                            input=("\n".join(names)+"\n").encode(), stdout=subprocess.PIPE, check=True)
    table = np.frombuffer(result.stdout, "<f4").reshape(len(names), 2048)
    if not np.isfinite(table).all() or not np.all(np.linalg.norm(table, axis=-1) > 0):
        raise ValueError("invalid token table")
    return table
