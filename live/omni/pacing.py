"""Sample the latest desktop frame when the typed-only O5 decoder is ready."""


class TypedPacer:
    """One outstanding input, measured through response.unit.committed.

    The server consumes each append serially. With synthetic silence there
    is no audio to catch up on, so a missed slot needs no queue or replay.
    All times use the receiver's monotonic clock in milliseconds.
    """

    PERIOD_MS = 1000
    MAX_FRAME_AGE_MS = 1200
    COMMIT_TIMEOUT_MS = 30_000

    def __init__(self, start_ms):
        self._last_sent = start_ms

    def wait_ms(self, now_ms, pending, *, blocked=False):
        """Return a delay interruptible by commit, cancellation or receipt.

        Call before selecting a frame or doing any JPEG / accessibility work.
        A GUI delivery has its own receipt watchdog in the session.
        """
        elapsed = now_ms - self._last_sent
        if pending:
            remaining = self.COMMIT_TIMEOUT_MS - elapsed
            if remaining <= 0:
                raise TimeoutError("missing O5 commit")
            return min(self.PERIOD_MS, remaining)
        if blocked:
            return 100  # Live sends unchanged-screen updates at about 10 Hz.
        return max(0, self.PERIOD_MS - elapsed)

    @classmethod
    def fresh(cls, now_ms, received_ms):
        """Recheck after asynchronous work, before assigning an input ID."""
        return 0 <= now_ms - received_ms <= cls.MAX_FRAME_AGE_MS

    def sent(self, now_ms):
        # Never advance a historical deadline: that would burst after a stall.
        self._last_sent = now_ms
