"""Opt-in tests with local weights. No desktop capture, network or input events."""

import asyncio
import os
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "live"))
import backends
import session
from server import Quiet


@unittest.skipUnless(os.environ.get("MLX_MODEL"), "set MLX_MODEL to run on Apple Silicon")
class LocalWeights(unittest.IsolatedAsyncioTestCase):
    async def test_vision_and_reuse(self):
        import numpy as np
        backend = backends.load("mlx")
        async with backend.client([]) as engine:
            cls, frames = backend.bind(engine, {})
            s = cls(engine, Quiet(), frames, {
                "sampling": {"temperature": 0.0}, "small": [],
            })
            try:
                await self.exercise(engine, s, np)
            finally:
                s.closed = True
                s.prefixes.clear()

    async def exercise(self, engine, s, np):
        import xgrammar as xgr
        from backends.mlx_model import RIL, identity
        import mlx.core as mx

        def check_budget():
            # Eight tokens leave two for the answer after six reasoning tokens.
            gate = RIL(engine, True, 8)
            logits = mx.zeros((1, engine.vocab))
            for _ in range(6):
                self.assertIs(gate(mx.array([0]), logits), logits)
            constrained = gate(mx.array([0]), logits)
            self.assertEqual(mx.argmax(constrained).item(), engine.mark)
            self.assertEqual(mx.sum(mx.isfinite(constrained)).item(), 1)
            gate(mx.array([engine.mark]), logits)
            self.assertFalse(gate.thinking)

        await asyncio.get_running_loop().run_in_executor(engine.worker, check_budget)

        for w, h in ((1280, 736), (1920, 1088), (1344, 896), (960, 544), (448, 256), (736, 1280)):
            f = session.Frame(0, 0, w, h, 0, "grid", (), 0, raw=bytes(3 * h * w))
            patches, _ = await asyncio.get_running_loop().run_in_executor(engine.worker, engine.pixels, [f])
            self.assertEqual(patches.shape[0], 4 * len(s.frames.tokens(w, h)))

        for command in ("key!cmd,n", "key!return", "keydown!shift", "keyup!",
                        "click!40,34,(shift,)", "scroll!-3,500,500,(ctrl,)", "click!1,2>key!cmd,n"):
            with self.subTest(command=command):
                self.assertFalse(xgr.GrammarMatcher(engine.grammar).accept_string(f"«{command}»"))

        # The grammar must accept Unicode text and reject a partial command.
        matcher = xgr.GrammarMatcher(engine.grammar)
        self.assertTrue(matcher.accept_string('«type!"海面🌊'))
        self.assertFalse(matcher.is_completed())
        self.assertTrue(matcher.accept_string('"»'))
        self.assertTrue(matcher.is_completed())

        def frame(n, x):
            pixels = np.full((736, 1280, 3), 245, np.uint8)
            pixels[290:446, x - 78:x + 78] = [0, 180, 0]
            return session.Frame(n, 100 * n, 1280, 736, 0, str(n), (), session.now(),
                                 view=n, raw=pixels.tobytes())

        first, second = frame(1, 280), frame(2, 1000)
        s.latest = first
        start = time.perf_counter()
        await s.prime(first)
        prefix = s.prefixes["prime"]
        pos = prefix.images[0][0]
        self.assertTrue(prefix.matches(prefix.ids, (identity(pos, first),)))
        self.assertFalse(prefix.matches(prefix.ids, (identity(pos, second),)))
        print(f"MLX prime {len(prefix.ids)} tokens, {time.perf_counter()-start:.2f}s", flush=True)

        for i, (f, center) in enumerate(((first, 280), (second, 1000))):
            s.latest = f
            s._say(session.now(), f.t, "Click the center of the green square.")
            await s.turn(f)
            row = s.log[-1]
            print(f"MLX image {i+1}, {row['cached']}/{row['prompt']} cached, "
                  f"first token {row['first']-row['p']:.0f} ms, "
                  f"end {row['end']-row['p']:.0f} ms, {row['text']!r}", flush=True)
            self.assertEqual(row["cached"], len(prefix.ids))
            prefix = s.prefixes["live"]
            with self.subTest(frame=i + 1):
                self.assertRegex(row["text"], r'^«click![0-9]+,[0-9]+»$')
                x, y = map(int, row["text"][7:-1].split(","))
                self.assertLess(abs(x - center), 78)
                self.assertLess(abs(y - 368), 78)

        # Cancel a long prefill from the asyncio side while Metal is busy.
        s._say(session.now(), second.t, "Click the center of the green square.")
        inflight = asyncio.create_task(s.turn(frame(3, 640)))
        await asyncio.sleep(.05)
        self.assertFalse(inflight.done())
        s._control(session.now(), {"stop": True})
        start = time.perf_counter()
        await inflight
        print(f"MLX stop {time.perf_counter()-start:.2f}s", flush=True)
        self.assertEqual(len(s.ctx.turns), 2)
        self.assertTrue(s.resting)


if __name__ == "__main__":
    unittest.main()
