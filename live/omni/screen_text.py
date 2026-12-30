"""Optional exact match of a model-chosen string against original Live pixels."""
import ctypes
from functools import lru_cache
from pathlib import Path

import numpy as np


@lru_cache(maxsize=2)
def load(word=False):
    library = Path(__file__).resolve().parents[1] / "mac/.build/libLiveScreenText.dylib"
    if not library.is_file():
        raise FileNotFoundError("Build libLiveScreenText.dylib before enabling --screen-text")
    dylib = ctypes.CDLL(str(library))
    f = dylib.live_find_word if word else dylib.live_find_label
    f.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_char_p,
                  ctypes.POINTER(ctypes.c_int32)]
    f.restype = ctypes.c_int32
    return f


def requested(call, execute):
    name = "click_label" if execute else "propose_label"
    if (type(call) is not dict or set(call) != {"name", "arguments"} or call.get("name") != name
            or type(call["arguments"]) is not dict or set(call["arguments"]) != {"label"}):
        raise ValueError("invalid_label")
    label = call["arguments"]["label"]
    if type(label) is not str or not label.strip() or len(label) > 96 or not label.isprintable():
        raise ValueError("invalid_label")
    return label


def find(rgb, label, *, word=False):
    if (rgb.ndim != 3 or rgb.shape[2] != 3 or rgb.dtype != np.uint8 or
            not rgb.flags.c_contiguous or not 64 <= min(rgb.shape[:2]) <= max(rgb.shape[:2]) <= 8192):
        raise ValueError("invalid_rgb")
    h, w = rgb.shape[:2]
    rect = (ctypes.c_int32 * 4)()
    reader = load(True) if word else load()
    hits = reader(rgb.ctypes.data, w, h, label.encode(), rect)
    if hits != 1:
        if hits < 0:
            raise RuntimeError("screen_text_unavailable")
        raise ValueError("label_ambiguous" if hits else "label_missing")
    x, y, a, b = rect
    if not (0 <= x < w and 0 <= y < h and 0 < a <= w and 0 < b <= h):
        raise ValueError("invalid_bounds")
    return x, y, a, b


def fixed_point(box, original, final, current):
    """Require an unchanged target across the call and after recognition."""
    if (original is None or final is None or current is None or not
            original.shape == final.shape == current.shape):
        raise ValueError("stale_label")
    h, w = original.shape[:2]
    x, y, a, b = box
    if not (0 <= x < w and 0 <= y < h and 0 < a <= w and 0 < b <= h):
        raise ValueError("stale_label")
    dx, dy = (a+1)//2 + 3, (b+1)//2 + 3
    crop = np.s_[max(0,y-dy):y+dy, max(0,x-dx):x+dx]
    first = original[crop].astype(np.int16)
    for other in (final, current):
        if not first.size or np.mean(np.abs(first - other[crop]) > 24) > .015:
            raise ValueError("stale_label")
    return dict(x=x, y=y)
