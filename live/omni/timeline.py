"""Align the Mac's monotonic media timestamps and retain compact source-frame checks."""
from collections import deque
from dataclasses import dataclass
import math
import struct

import numpy as np

from .protocol import INPUT_RATE, SILENCE

PACKET = struct.Struct("<Id")
PLAY = struct.Struct("<dI")
ACTION = struct.Struct("<d")
# Keep each 20 ms playback block in a single Live datagram.
BLOCK = 960


class AudioWindow:
    def __init__(self):
        self.since = None
        self.packets = deque()
        self.last = None
        self.end = None
        self.gaps = 0
        self.dropped = 0

    def listen(self, enabled, timestamp):
        self.since = timestamp if enabled else None
        self.packets.clear()
        self.last = self.end = None

    def push(self, data):
        if self.since is None:
            return
        count = (len(data) - PACKET.size) // 2
        if len(data) % 2 or not 0 < count <= INPUT_RATE:
            raise ValueError("invalid PCM packet")
        n, end_ms = PACKET.unpack_from(data)
        if not math.isfinite(end_ms) or end_ms < self.since or (
                self.last is not None and n <= self.last):
            self.dropped += 1
            return
        stop = round(end_ms * (INPUT_RATE / 1000))
        # Keep consecutive packets sample-contiguous despite callback jitter.
        if self.last is not None:
            if n != self.last + 1:
                self.gaps += n - self.last - 1
            elif abs(stop - self.end - count) < INPUT_RATE // 20:
                stop = self.end + count
        self.end, self.last = stop, n
        self.packets.append((stop - count, stop, data[PACKET.size:]))
        while self.packets and self.packets[0][1] < stop - INPUT_RATE * 3:
            self.packets.popleft()
            self.dropped += 1

    def take(self, end_ms):
        if self.since is None:
            return SILENCE
        stop = round(end_ms * (INPUT_RATE / 1000))
        start = stop - INPUT_RATE
        left = max(start, round(self.since * (INPUT_RATE / 1000)))
        out = bytearray(len(SILENCE))
        while self.packets:
            a, b, data = self.packets[0]
            if a >= stop:
                break
            lo, hi = max(left, a), min(stop, b)
            if lo < hi:
                out[2*(lo-start):2*(hi-start)] = data[2*(lo-a):2*(hi-a)]
            if b > stop:
                break
            self.packets.popleft()
        return bytes(out)


def pixels(frame):
    return np.frombuffer(frame.raw, np.uint8).reshape(frame.h, frame.w, 3)


@dataclass(slots=True)
class Source:
    frame: int
    captured: float
    received: float
    acted: int
    intent: float
    size: tuple
    thumbnail: np.ndarray
    marks: dict | None = None
    overview: np.ndarray | None = None
    icon_target: str | None = None

    @classmethod
    def capture(cls, frame, intent):
        return cls(frame.n, frame.t, frame.at, frame.acted, intent, (frame.w, frame.h),
                   pixels(frame)[::4, ::4].copy())

    def changed_near(self, other, x, y):
        if self.size != other.size:
            return True
        # Compare a small region around the proposal in the 1/4 scale thumbnail.
        i, j = y//4, x//4
        roi = np.s_[max(i-4, 0):i+5, max(j-4, 0):j+5]
        diff = np.abs(self.thumbnail[roi].astype(np.int16) - other.thumbnail[roi])
        return bool(np.any(diff > 24))

    def change(self, other):
        if self.size != other.size:
            return 1.
        diff = np.abs(self.thumbnail.astype(np.int16) - other.thumbnail)
        return float(np.count_nonzero(diff > 24) / diff.size)


class Repetition:
    """Prevent unbounded identical, visibly ineffective inputs."""
    def __init__(self):
        self.action = None
        self.count = 0

    def observe(self, program, changed):
        self.count = 0 if changed else (self.count + 1 if self.action == program else 1)
        self.action = program

    def blocked(self, program):
        return self.count >= 2 and self.action == program
