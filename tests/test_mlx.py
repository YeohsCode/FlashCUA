"""Exercise the native Live session boundary without Metal or a window."""

import asyncio
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "live"))
import backends
import session
import wire

mlx = backends.load("mlx")


class Link:
    def __init__(self):
        self.actions = []

    def recv(self, ms):
        time.sleep(.01)

    def send(self, kind, body):
        if kind == wire.TOKENS:
            self.actions.extend(wire.parse_tokens(body))

    def rtt(self):
        return 0.1


class Engine:
    """Controllable worker for checking the scheduler, not model quality."""
    pad = 1000

    def __init__(self, worker):
        self.worker = worker
        self.tokenizer = self
        self.entered = threading.Event()
        self.release = threading.Event()
        self.threads = set()
        self.prefix = ""
        self.terminal = ("done!»", "stop")
        self.requests = []

    def __deepcopy__(self, memo):
        return self

    def encode(self, text, add_special_tokens=False):
        return [self.pad] if text == "<|image_pad|>" else list(text.encode())

    def generate(self, ids, at, prefixes, slot, limit, *, check, **kw):
        self.threads.add(threading.get_ident())
        self.requests.append((slot, limit, len(at)))
        try:
            check()
            if not limit:
                return
            yield (self.prefix, [1], False, None, 0, len(ids), 1)
            self.entered.set()
            while not self.release.wait(.01):
                check()
            check()
            yield (self.terminal[0], [2], True, self.terminal[1], 0, len(ids), 2)
        finally:
            self.threads.add(threading.get_ident())


class MLXTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.worker = ThreadPoolExecutor(1)
        self.engine = Engine(self.worker)
        self.link = Link()
        cls, self.frames = mlx.bind(self.engine, {})
        self.s = cls(self.engine, self.link, self.frames, {"small": []})
        self.frame = session.Frame(3, 100, 64, 32, 0, "first", (), 200, view=1, raw=bytes(6144))
        self.s.latest = self.frame

    async def asyncTearDown(self):
        self.s.closed = True
        self.engine.release.set()
        self.worker.shutdown()

    def test_native_prompt(self):
        self.assertIsInstance(self.s, session.Session)
        self.assertEqual(len(self.frames.tokens(1280, 736)), 920)
        self.assertEqual(len(self.frames.tokens(448, 256)), 112)
        with self.assertRaises(ValueError):
            self.frames.tokens(1280, 720)
        ids, at, end = self.s.ctx.prompt(0, 0, self.frame, "hello")
        pos, frame = at[0]
        self.assertIs(frame, self.frame)
        self.assertEqual(ids[pos:pos + 2], [1000, 1000])
        self.assertLess(pos, end)
        self.assertFalse(self.s.o["dump"])
        self.assertEqual(self.s.units, (1279, 735))

    def test_uses_live_prompt_and_respects_options(self):
        import models
        # MLX defaults to effort="off" (no thinking), while keeping explicit
        # overrides working. Neither window nor desktop adds task hints.
        self.assertEqual(self.s.ctx.effort, "off")
        self.assertEqual(self.s.o["full_keep"], 4)
        self.assertEqual(self.s.o["keep"], [12, 32])
        for desktop in (False, True):
            self.s._control(1, {"options": {"desktop": desktop}})
            expected = session.Context(self.frames)
            models.configure(expected, "qwen4", {"desktop": desktop, "effort": "off"})
            self.assertEqual(self.s.ctx.head, expected.head)
            self.assertIn("Reasoning effort is set to off.", bytes(self.s.ctx.head).decode())
            self.assertIn("key!ctrl,a", bytes(self.s.ctx.head).decode())
        self.s._control(1, {"options": {"effort": "low"}})
        self.assertEqual(self.s.ctx.effort, "low")
        self.assertIn("Reasoning effort is set to low.", bytes(self.s.ctx.head).decode())
        self.s._control(1, {"options": {"words": True, "one": False, "system": "custom"}})
        self.assertFalse(self.s.one)
        self.assertTrue(self.s.words)
        self.assertIn("custom", bytes(self.s.ctx.head).decode())

    async def test_prepare_uses_isolated_slot_and_promotes_on_cut(self):
        self.s.o.update(keep=[2, 4], full_keep=1)
        self.s._settings()
        self.s.resting = False
        self.s.need = 1
        for i in range(3):
            f = session.Frame(i, 100 * i, 64, 32, 0, f"f{i}", (), 200 + i, view=i, raw=bytes(6144))
            self.s.ctx.turns.append(session.Turn(f, "", [1], "", f))
        self.s.ctx.full_from = len(self.s.ctx.turns)
        # Ensure latest frame is not fresh so prepare() runs in the idle window.
        self.s.latest = session.Frame(3, 300, 64, 32, 0, "f3", (), 203, view=3, raw=bytes(6144))
        self.s.need_at = session.now()
        self.s.prefixes["history"] = "old-history"
        self.engine.requests.clear()

        async def stub_request(ids, at, max_tokens):
            slot = "prime" if self.s.resting else self.s._prefill_slot
            self.engine.requests.append((slot, max_tokens, len(at)))
            self.s.prefixes[slot] = f"cached-{slot}-{len(ids)}"
            if False:
                yield None

        self.s._request = stub_request
        await self.s.prepare()
        self.assertEqual(len(self.engine.requests), 1)
        self.assertEqual(self.engine.requests[0][0], "prepare")
        self.assertEqual(self.s.prefixes["history"], "old-history")
        prepared_value = self.s.prefixes["prepare"]

        # Once full_keep triggers a cut to the prepared boundary, promote it.
        f4 = session.Frame(4, 400, 64, 32, 0, "f4", (), 204, view=4, raw=bytes(6144))
        self.s.ctx.turns.append(session.Turn(f4, "", [1], "", f4))
        self.s._compact_history()
        self.assertEqual(self.s.ctx.cut, 2)
        self.assertNotIn("prepare", self.s.prefixes)
        self.assertEqual(self.s.prefixes["history"], prepared_value)

    async def test_warm_uses_configured_effort(self):
        captured = []
        original_turn = mlx.Session.turn

        async def spy_turn(inst, frame):
            captured.append(inst.ctx.effort)
            inst.log.append({"tokens": 1, "first": session.now()})

        mlx.Session.turn = spy_turn
        try:
            await mlx.Session.warm(self.engine, self.frames, [(64, 32)], {}, self.link)
            await mlx.Session.warm(self.engine, self.frames, [(64, 32)], {"effort": "low"}, self.link)
        finally:
            mlx.Session.turn = original_turn
        self.assertEqual(captured, ["off", "low"])

    async def test_keyboard_and_modifiers_reach_the_wire_unchanged(self):
        self.engine.release.set()
        for i, action in enumerate(("«key!cmd,n»", "«click!1,2,(shift,)»", "«keydown!shift»", "«keyup!»")):
            self.engine.terminal = (action[1:], "stop")
            await self.s.turn(self.frame)
            self.assertEqual(self.link.actions[-1], (i+1, self.frame.n, True, action))

    async def test_no_local_delay_for_new_views(self):
        self.assertEqual(self.s.settle, 0)
        self.assertIs(mlx.Session.fresh, session.Session.fresh)
        await self.s.prime(self.frame)
        self.frame.view += 1
        await self.s.prime(self.frame)
        self.assertEqual(len(self.engine.requests), 2)

    async def test_idle_prime_has_no_answer(self):
        await self.s.prime(self.frame)
        await self.s.prime(self.frame)
        self.assertEqual(self.engine.requests, [("prime", 0, 1)])
        self.assertEqual(self.link.actions, [])

    async def busy(self):
        self.s._say(0, 0, "original")
        task = asyncio.create_task(self.s.turn(self.frame))
        self.assertTrue(await asyncio.to_thread(self.engine.entered.wait, 2))
        self.assertFalse(task.done())
        self.assertEqual(len(self.engine.threads), 1)
        self.assertNotIn(threading.get_ident(), self.engine.threads)
        return task

    async def test_typed_correction(self):
        task = await self.busy()
        self.s._say(1, 1, "correction")
        await asyncio.wait_for(task, 1)
        self.assertEqual(self.link.actions[-1], (1, 3, True, ""))
        self.assertEqual(self.s.said, ["original", "correction"])
        self.assertEqual(self.s.ctx.turns, [])
        self.assertTrue(self.s.fresh(self.frame))
        self.engine.release.set()
        await self.s.turn(self.frame)
        self.assertEqual(self.s.ctx.turns[0].say, "original correction")
        self.assertEqual(len(self.engine.threads), 1)
        self.assertFalse(any(n == 1 and "done!" in t for n, _, _, t in self.link.actions))
        self.assertTrue(any(n == 2 and "done!" in t for n, _, _, t in self.link.actions))

    async def test_truncated_click(self):
        self.engine.release.set()
        self.engine.terminal = ("click!12,3", "length")
        await self.s.turn(self.frame)
        self.assertTrue(self.s.resting)
        self.assertFalse(self.s.ctx.turns)
        self.assertEqual(self.link.actions[-1], (1, 3, True, ""))
        self.assertFalse(any("click!" in t for _, _, _, t in self.link.actions))
        self.assertTrue(any(row.get("token_limit", 0) > 0 for row in self.s.log))

    async def test_correction_after_partial_typing_uses_live_scheduler(self):
        self.engine.prefix = 'type!"hi'
        task = await self.busy()
        self.s._say(1, 1, "correction")
        await asyncio.wait_for(task, 1)
        self.assertIs(mlx.Session._select_turn, session.Session._select_turn)
        self.assertTrue(self.s._select_turn(self.frame, 0, True)[0])

    async def test_stop(self):
        task = await self.busy()
        self.s._control(1, {"stop": True})
        await asyncio.wait_for(task, 1)
        self.assertFalse(self.s.said)
        self.assertIn({"submitted": 0, "at": 0}, self.s.log)
        self.assertIn({"stopped": 1}, self.s.log)
        self.assertFalse(self.s.ctx.turns)
        self.assertTrue(self.s.resting)
        self.assertFalse(any("done!" in t for _, _, _, t in self.link.actions))

    async def test_session_isolation(self):
        self.s.prefixes["live"] = object()
        other = mlx.Session(self.engine, Link(), self.frames, {})
        try:
            self.assertFalse(other.prefixes)
        finally:
            other.closed = True


if __name__ == "__main__":
    unittest.main()
