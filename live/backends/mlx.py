"""A local Qwen4 vision engine for Live's ordinary video / RIL session."""

import asyncio
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path

import session
import wire
from . import Delta
from .rgb import RGBFrames

retry_warmup = False

# Batch the history resize for the local GPU. Live owns action scheduling.
# Disable thinking by default for responsive local actions, and keep the
# collapse window compact so prepare() builds the next cut before `full`.
DEFAULTS = dict(effort="off", full_keep=4, keep=[12, 32], full=32768, dump=False)


class Interrupted(Exception):
    """An unfinished action belongs to an earlier instruction."""


class Frames(RGBFrames):
    model = "qwen4"

    def __init__(self, engine):
        super().__init__(engine)
        self.tokenizer = engine.tokenizer

    def tokens(self, w, h):
        if min(w, h) <= 0 or w % 32 or h % 32:
            raise ValueError(f"Qwen4 requires 32-pixel alignment, got {w}x{h}")
        return (self.engine.pad,) * ((w // 32) * (h // 32))


@asynccontextmanager
async def client(argv):
    if argv or not os.environ.get("MLX_MODEL"):
        raise ValueError("Set MLX_MODEL to a local Qwen4 MLX directory")
    path = Path(os.environ["MLX_MODEL"]).expanduser().resolve(strict=True)
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")

    def load():
        # Import MLX on the Metal worker too. Its default streams are thread-local.
        from .mlx_model import Engine
        return Engine(path, worker)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="live-mlx") as worker:
        engine = await asyncio.get_running_loop().run_in_executor(worker, load)
        try:
            yield engine
        finally:
            from mlx_vlm._stream_cleanup import clear_mlx_streams
            await asyncio.get_running_loop().run_in_executor(worker, clear_mlx_streams)


def bind(engine, options, previous=None):
    if options.get("planner"):
        from .mlx_planner import PlannerSession
        return PlannerSession, Frames(engine)
    return Session, Frames(engine)


class Session(session.Session):
    optional_audio = True
    timestamp_logs = True

    def __init__(self, engine, link, frames, o):
        self.prefixes = {}
        self.cancel = threading.Event()
        self.primed_view = None
        self._prefill_slot = "history"
        self._prepare_cut = None
        super().__init__(engine, link, frames, {**DEFAULTS, **o})

    @classmethod
    async def warm(cls, engine, frames, sizes, options, quiet):
        # Wait for an actual vision turn. Compilation on a cold Mac can exceed
        # the three seconds covered by the upstream rolling warm-up frames.
        for w, h in sizes:
            frames.tokens(w, h)
            settings = {**options, "sizes": [[w, h]], "max_tokens": 48,
                        "effort": options.get("effort", DEFAULTS["effort"]), "dump": False}
            s = cls(engine, quiet, frames, settings)
            try:
                raw = bytes([128]) * (w * h * 3)
                t = session.now()
                f = session.Frame(0, t, w, h, 0, "warm", (), t, raw=raw)
                s._say(t, t, "Click the middle of the screen.")
                await s.turn(f)
                if not s.log or not s.log[-1].get("tokens"):
                    raise RuntimeError("MLX warm-up did not finish a turn")
                print(f"warm-up {w}x{h}: first token {s.log[-1]['first'] - t:.0f} ms", flush=True)
            finally:
                s.closed = True
                s.prefixes.clear()

    def _settings(self):
        if int(self.o.get("max_tokens", 1500)) <= 1:
            raise ValueError("Live reserves max_tokens=1 for prefill")
        super()._settings()
        if self.ctx.format != "qwen4" or self.ctx.pad != self.frames.engine.pad:
            raise ValueError("MLX requires Qwen4 chat and vision tokens")
        self.link.send(wire.LOG, wire.ctrl(units=self.units, after_input_ms=self.settle))

    def _say(self, t, t_mac, text):
        self.cancel.set()
        self.log.append(dict(submitted=t_mac, at=t))
        super()._say(t, t_mac, text)

    def _control(self, t, message):
        if "stop" in message or "options" in message:
            self.cancel.set()
        if "stop" in message:
            self.log.append(dict(stopped=t))
        super()._control(t, message)

    async def prime(self, f):
        # Timestamp-only frames have identical image tokens.
        if f.view == self.primed_view:
            self.primed = f.n
            return
        self.primed_view = f.view
        await super().prime(f)

    async def _generate_turn(self, f, say, heard, small, t_turn):
        try:
            await super()._generate_turn(f, say, heard, small, t_turn)
            row = self.log[-1]
            action = row.get("text", "").partition("«")[2].partition("!")[0]
            row["key_action"] = int(action in {"key", "keydown", "keyup"})
            row["pointer_action"] = int(action in {"click", "right", "middle", "double", "triple",
                                                   "move", "drag", "scroll"})
            row["text_action"] = int(action == "type")
            if self.o.get("trace_pointer") and row["pointer_action"]:
                coords = re.fullmatch(r"«([a-z]+)!(-?[0-9,]+)»", row["text"])
                if coords:
                    print(f"frame {row['frame']}, {coords[1]} {coords[2]}", flush=True)
        except Interrupted:
            # Session.swift advances acknowledgements in order. Retire this
            # sequence number without completing or resending a partial event.
            if self.acts and not self.acts[-1][2]:
                self.acts[-1][2:] = [True, ""]
                if not self.closed:
                    self._send()
            if not self.closed and not self.stopped:
                if say:
                    self.said.insert(0, say)
                    self.sentences[:0] = heard
                if f is not None:
                    self.used = f.n - 1
                self.wake.set()

    def _compact_history(self):
        before = self.ctx.cut
        super()._compact_history()
        if self.ctx.cut != before:
            prepared = self.prefixes.pop("prepare", None)
            if prepared is not None and self._prepare_cut == self.ctx.cut:
                self.prefixes["history"] = prepared
            self._prepare_cut = None

    async def prepare(self):
        # Keep the next-cut cache separate from ahead()/shrink_ahead() so
        # background progress on the future cut is never overwritten.
        previous = self._prefill_slot
        self._prefill_slot = "prepare"
        try:
            await super().prepare()
        finally:
            self._prefill_slot = previous
        if self.next is not None:
            self._prepare_cut = self.next[0]

    async def _request(self, ids, at, max_tokens):
        """Serve one prompt. Video and control traffic keep flowing during prefill."""
        prefill = max_tokens == 1
        self.cancel = cancel = threading.Event()

        def check(*_):
            if cancel.is_set() or self.closed:
                raise Interrupted

        if self.said or (not prefill and getattr(self, "stopped", False)):
            cancel.set()
        # Prefixes for the *next* shrink must not evict the live stream.
        slot = "live"
        if prefill:
            slot = "prime" if self.resting else self._prefill_slot
        stream = self.engine.generate(
            ids, at, self.prefixes, slot, 0 if prefill else max_tokens,
            sample=dict(self.sample), never=self.never, effort=self.ctx.effort,
            grammar=self.one and not self.words, check=check,
        )
        run = self.loop.run_in_executor
        try:
            while True:
                out = await run(self.engine.worker, next, stream, None)
                check()
                if out is None:
                    break
                delta = Delta(*out)
                if delta.finish_reason == "length":
                    # session.program(over=True) repairs unclosed delimiters.
                    # A truncated coordinate must not become a click.
                    self.resting = self.stopped = True
                    self.log.append(dict(token_limit=max_tokens, at=session.now()))
                    self.link.send(wire.LOG, wire.ctrl(stuck=True, token_limit=max_tokens))
                    raise Interrupted
                yield delta
        except Interrupted:
            if not prefill:
                raise
        except asyncio.CancelledError:
            cancel.set()
            raise
        finally:
            await run(self.engine.worker, stream.close)
