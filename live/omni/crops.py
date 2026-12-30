"""Single, private local VPM worker for regions of the current Live frame."""
import os
from pathlib import Path
import socket
import struct
import subprocess
import threading
import time

import numpy as np


class Crops:
    def __init__(self, program):
        self.program = Path(program).resolve(strict=True)
        self.lock = threading.Lock()
        self.process = None

    def __enter__(self):
        self.sock, child = socket.socketpair()
        try:
            with child:
                model = Path(os.environ["OMNI_MODEL"]).resolve() / "vision/MiniCPM-o-5_5-vision-F16.gguf"
                self.process = subprocess.Popen([self.program, model], stdin=child, stdout=child,
                                                stderr=subprocess.DEVNULL, close_fds=True,
                                                env={k: os.environ[k] for k in ("HOME", "PATH", "LANG")
                                                     if k in os.environ})
        except BaseException:
            self.sock.close()
            raise
        return self

    def __exit__(self, *args):
        self.sock.close()
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def __call__(self, image, *, timeout=2.5):
        if not 0 < len(image) <= 16*1024*1024:
            raise ValueError("bad_crop_size")
        with self.lock:
            until = time.monotonic()+timeout

            def receive(size):
                buf = bytearray()
                while len(buf) < size:
                    self.sock.settimeout(max(.001, until-time.monotonic()))
                    part = self.sock.recv(size-len(buf))
                    if not part:
                        raise ConnectionError("crop_worker_exited")
                    buf.extend(part)
                return buf

            try:
                self.sock.settimeout(timeout)
                self.sock.sendall(struct.pack("<I", len(image))+image)
                rows, cols, dim = struct.unpack("<III", receive(12))
                if not 1 <= rows*cols <= 256 or dim != 2048:
                    raise RuntimeError("crop_shape")
                raw = receive(rows*cols*dim*4)
                grid = np.frombuffer(raw, "<f4").reshape(rows, cols, dim)
                if not np.isfinite(grid).all():
                    raise RuntimeError("crop_values")
                return grid
            except (OSError, RuntimeError) as exc:
                # Never let the next request consume a partial previous response.
                self.sock.close()
                raise RuntimeError("crop_encoder_unavailable") from exc
