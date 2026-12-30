"""Local macOS read-only grounding. No mouse, clipboard or AX action APIs."""
import ctypes
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


@dataclass(frozen=True)
class Hit:
    bundle: str
    role: str
    box: tuple[int, int, int, int]
    parent: bool = False
    binding: str = ""


def project(record, size):
    """Map primary-display points to Live frame pixels, independently per axis."""
    x, y, w, h = record["box"]
    dw, dh = record["display"]
    if (not all(math.isfinite(n) for n in (x, y, w, h, dw, dh)) or
            not (dw >= w >= 4 and dh >= h >= 4 and w/2 <= x <= dw-w/2 and h/2 <= y <= dh-h/2)):
        raise ValueError("ax_invalid_bounds")
    sx, sy = (size[0]-1)/(dw-1), (size[1]-1)/(dh-1)
    box = (round(x*sx), round(y*sy), round(w*sx), round(h*sy))
    if min(box[2:]) < 3:
        raise ValueError("ax_too_small")
    return Hit(record["bundle"], record["role"], box, record.get("parent", False), record.get("binding", ""))


EDITORS = frozenset({"AXTextField", "AXTextArea", "AXComboBox", "AXTextView"})


def focus_status(state, size, field, bundle, binding=""):
    """Verify the actual keyboard destination. Use geometry for visual clicks."""
    if state.get("status") != "ok" or (bundle and state.get("bundle") != bundle):
        return "wrong_app"
    if not state.get("window") or state.get("protected", True):
        return "protected_window"
    if state.get("secure", True):
        return "secure"
    if binding:
        if state.get("binding") != binding:
            return "target_changed"
        if not state.get("sameWindow"):
            return "wrong_window"
    if state.get("focus") not in EDITORS:
        return "not_editing"
    if binding and not state.get("sameEditor"):
        return "wrong_editor"
    try:
        focused = project(dict(state, box=state["focusBox"], role=state["focus"]), size)
    except (KeyError, TypeError, ValueError):
        return "invalid_bounds"
    if not binding:
        x, y = field[:2]
        u, v, w, h = focused.box
        if abs(x-u) > w/2 or abs(y-v) > h/2:
            return "wrong_editor"
    return "ready"


def _load():
    folder = Path(__file__).resolve().parent
    sources = [folder / name for name in ("AXBridge.swift", "AXVisible.swift")]
    lib = folder.parent / "mac/.build/libLiveAX.dylib"
    if not lib.exists() or any(s.stat().st_mtime_ns > lib.stat().st_mtime_ns for s in sources):
        lib.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=lib.parent) as d:
            tmp = Path(d) / lib.name
            subprocess.run(["/usr/bin/swiftc", "-O", "-emit-library", "-module-name", "LiveAX",
                            *sources, "-o", tmp], check=True, timeout=60)
            tmp.replace(lib)
    f = ctypes.CDLL(str(lib)).live_ax_inspect
    f.argtypes = [ctypes.c_char_p]*3 + [ctypes.c_void_p, ctypes.c_int32]
    f.restype = ctypes.c_int32
    return f


class DesktopAX:
    def __init__(self, bridge, scope=""):
        self.bridge, self.scope = bridge, scope.lower()
        self.lock = threading.Lock()
        self.protected = False

    def read(self, operation, target="", bundle=""):
        if bundle and self.scope and bundle.lower() != self.scope:
            return {"status": "outside_scope"}
        if not target.isprintable() or len(target) > 96:
            raise ValueError("ax_invalid_query")
        out = ctypes.create_string_buffer(8192)
        with self.lock:
            n = self.bridge(operation.encode(), target.encode(), (bundle or self.scope).encode(),
                            out, len(out))
        if not 0 < n <= len(out):
            raise ValueError("ax_unavailable")
        return json.loads(out.raw[:n])

    def locate(self, operation, target, size):
        row = self.read(operation, target)
        if row["status"] == "missing":
            return None
        if row["status"] != "ok":
            raise ValueError("ax_" + row["status"])
        return project(row, size)


def local_desktop():
    if sys.platform != "darwin":
        return None
    try:
        reader = DesktopAX(_load(), os.environ.get("LIVE_DESKTOP_APP", ""))
        if reader.read("check")["status"] == "ok":
            if os.environ.get("LIVE_PROTECT_OPEN") == "1":
                if reader.read("protect")["status"] != "ok":
                    raise RuntimeError("Cannot establish protected AX window set")
                reader.protected = True
            print("o5 accessibility=ready", flush=True)
            return reader
    except (OSError, subprocess.SubprocessError, AttributeError, ValueError):
        pass
    if os.environ.get("LIVE_PROTECT_OPEN") == "1":
        raise RuntimeError("AX protection unavailable")
    print("o5 accessibility=unavailable using visual grounding", flush=True)
    return None
