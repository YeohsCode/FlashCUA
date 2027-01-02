"""Unit tests for the minimal Planner -> Executor MLX hierarchy."""

import asyncio
import json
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
from backends.mlx_planner import (
    PlannerSession,
    _action_signature,
    _extract_json,
    _same_action,
)

mlx = backends.load("mlx")


class RecordingLink:
    def __init__(self):
        self.actions = []
        self.controls = []

    def recv(self, ms):
        time.sleep(.01)

    def send(self, kind, body):
        if kind == wire.TOKENS:
            self.actions.extend(wire.parse_tokens(body))
        elif kind == wire.LOG:
            self.controls.append(json.loads(body))

    def rtt(self):
        return 0.1


class FakeEngine:
    pad = 1000

    def __init__(self, worker, planner_replies, executor_replies):
        self.worker = worker
        self.tokenizer = self
        self.planner_replies = list(planner_replies)
        self.executor_replies = list(executor_replies)
        self.calls = []

    def __deepcopy__(self, memo):
        return self

    def encode(self, text, add_special_tokens=False):
        return [self.pad] if text == "<|image_pad|>" else list(text.encode())

    def generate(self, ids, at, prefixes, slot, limit, *, effort, grammar, check, **kw):
        self.calls.append((slot, effort, grammar, len(ids)))
        if not limit:
            return
        if slot == "planner":
            text = self.planner_replies.pop(0)
        else:
            text = self.executor_replies.pop(0)
        yield (text, [2], True, "stop", 0, len(ids), 1)


class PlannerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.worker = ThreadPoolExecutor(1)

    async def asyncTearDown(self):
        self.worker.shutdown()

    def test_json_extraction_and_repeat_helpers(self):
        self.assertEqual(
            _extract_json('<think>plan</think>\n```json\n{"steps": ["a", "b"]}\n```'),
            {"steps": ["a", "b"]},
        )
        self.assertEqual(
            _extract_json('noise {"status": "done", "note": "ok"} tail'),
            {"status": "done", "note": "ok"},
        )
        self.assertIsNone(_extract_json("not json at all"))
        # Model omits the outer "}" after closing the "steps" array inside a fenced block.
        self.assertEqual(
            _extract_json('```json\n{"steps": ["第一步", "第二步"]\n```'),
            {"steps": ["第一步", "第二步"]},
        )
        # Nested structured {step, app} objects missing outer "}".
        self.assertEqual(
            _extract_json('```json\n{\n  "steps": [\n    {"step": "搜数据", "app": "com.google.chrome"},\n    {"step": "画图", "app": "com.microsoft.Excel"}\n  ]\n```'),
            {"steps": [{"step": "搜数据", "app": "com.google.chrome"}, {"step": "画图", "app": "com.microsoft.Excel"}]},
        )
        a = _action_signature("«click!100,200»")
        b = _action_signature("«click!105,198»")
        c = _action_signature("«click!300,200»")
        self.assertTrue(_same_action(a, b))
        self.assertFalse(_same_action(a, c))
        self.assertIsNone(_action_signature("«noop!»"))

    def test_blocks_protected_apps_but_allows_app_switching(self):
        from backends.mlx_planner import DEFAULT_BLOCKED_PREFIXES, _is_blocked_action
        self.assertTrue(_is_blocked_action('«type!"hello"»', "com.openai.codex", DEFAULT_BLOCKED_PREFIXES))
        self.assertTrue(_is_blocked_action("«key!return»", "com.apple.terminal", DEFAULT_BLOCKED_PREFIXES))
        self.assertFalse(_is_blocked_action("«key!cmd,space»", "com.openai.codex", DEFAULT_BLOCKED_PREFIXES))
        self.assertFalse(_is_blocked_action("«key!cmd,tab»", "com.openai.chat", DEFAULT_BLOCKED_PREFIXES))
        self.assertFalse(_is_blocked_action('«type!"hello"»', "com.microsoft.powerpoint", DEFAULT_BLOCKED_PREFIXES))

    async def test_blocks_leaked_reasoning_in_type_action(self):
        engine = FakeEngine(self.worker, [], [])
        link = RecordingLink()
        cls, frames = mlx.bind(engine, {"planner": True})
        s = cls(engine, link, frames, {"planner": True, "small": [], "frontmost_fn": lambda: "com.apple.Safari"})
        try:
            leaked = '«type!")</think>I see the Baidu homepage."»'
            self.assertTrue(s._should_block_program(leaked))
            self.assertEqual(sum(r.get("guard_blocked", 0) for r in s.log), 1)
            self.assertIn("reasoning tags", s._guard_notice)
            self.assertTrue(s._should_block_program("«keydown!Return»"))
            self.assertFalse(s._should_block_program("«keydown!shift»"))
            self.assertEqual(sum(r.get("guard_blocked", 0) for r in s.log), 2)
        finally:
            s.closed = True

    def test_blocks_out_of_bounds_coordinates_and_early_verifies_repeats(self):
        from backends.mlx_planner import _out_of_bounds_point
        import server
        self.assertEqual(_out_of_bounds_point("«click!336,967»", (1279, 735)), (336, 967))
        self.assertIsNone(_out_of_bounds_point("«click!336,700»", (1279, 735)))
        kept = server.timings([{"planner_ms": 1200, "planner_tokens": 90, "guard_blocked": 1, "out_of_bounds": 1, "early_verify": 4, "secret": "x"}])
        self.assertEqual(kept, [{"planner_ms": 1200, "planner_tokens": 90, "guard_blocked": 1, "out_of_bounds": 1, "early_verify": 4}])

    async def test_early_verify_on_repeated_no_change(self):
        planner_replies = [
            json.dumps({"steps": ["Click target"]}),
            json.dumps({"status": "retry", "note": "screen unchanged, try another button", "next_steps": []}),
        ]
        executor_replies = ["click!200,200»", "click!202,201»", "click!199,198»"]
        engine = FakeEngine(self.worker, planner_replies, executor_replies)
        link = RecordingLink()
        cls, frames = mlx.bind(engine, {"planner": True})
        s = cls(engine, link, frames, {
            "planner": True, "small": [], "max_step_turns": 16,
            "early_verify_repeats": 3, "frontmost_fn": lambda: "com.apple.Finder",
        })
        try:
            s._say(0, 0, "Test repeat escalation")
            for i in range(3):
                f = session.Frame(i + 1, 100 * (i + 1), 64, 32, 0, f"f{i}", (), 200 + i, view=7, raw=bytes(6144))
                s.latest = f
                await s.turn(f)
            self.assertEqual(s.step_retries, 1)
            self.assertTrue(any(r.get("early_verify") == 3 for r in s.log))
        finally:
            s.closed = True

    def test_bind_opt_in_only(self):
        engine = FakeEngine(self.worker, [], [])
        cls_default, _ = mlx.bind(engine, {})
        cls_planner, _ = mlx.bind(engine, {"planner": True})
        self.assertIs(cls_default, mlx.Session)
        self.assertIs(cls_planner, PlannerSession)

    async def test_plan_execute_verify_and_suppress_intermediate_done(self):
        planner_replies = [
            json.dumps({"steps": ["Open app", "Insert image"]}),
            json.dumps({"status": "continue", "note": "app open", "next_steps": []}),
            json.dumps({"status": "done", "note": "all visible"}),
        ]
        executor_replies = [
            "done!»",   # step 1 completes -> must be suppressed from client!
            "done!»",   # step 2 completes -> planner verifies done -> emit final!
        ]
        engine = FakeEngine(self.worker, planner_replies, executor_replies)
        link = RecordingLink()
        cls, frames = mlx.bind(engine, {"planner": True})
        s = cls(engine, link, frames, {"planner": True, "small": []})
        try:
            f1 = session.Frame(1, 100, 64, 32, 0, "f1", (), 200, view=1, raw=bytes(6144))
            f2 = session.Frame(2, 200, 64, 32, 0, "f2", (), 300, view=2, raw=bytes(6144))
            s.latest = f1
            s._say(0, 0, "Make a deck with image")
            await s.turn(f1)
            # Intermediate Executor done! must be rewritten to noop!, not done!
            self.assertFalse(any("done!" in act[3] for act in link.actions))
            self.assertEqual(s.completed_steps, ["Open app"])
            self.assertEqual(s.step_index, 1)
            self.assertFalse(s.resting)
            self.assertEqual(s.ctx.turns, [])  # fresh compact context for step 2

            s.latest = f2
            await s.turn(f2)
            self.assertTrue(s.resting)
            self.assertTrue(any('«done!"all visible"»' in act[3] for act in link.actions))
            # Verify Planner ran with effort='low' & grammar=False on isolated slot
            planner_calls = [c for c in engine.calls if c[0] == "planner"]
            exec_calls = [c for c in engine.calls if c[0] == "live"]
            self.assertEqual(len(planner_calls), 3)
            self.assertTrue(all(c[1] == "low" and c[2] is False for c in planner_calls))
            self.assertEqual(len(exec_calls), 2)
            self.assertTrue(all(c[1] == "off" and c[2] is True for c in exec_calls))
        finally:
            s.closed = True

    async def test_no_change_repeat_warning_and_budget_retry(self):
        planner_replies = [
            json.dumps({"steps": ["Click button"]}),
            json.dumps({"status": "retry", "note": "use menu instead", "next_steps": []}),
        ]
        executor_replies = ["click!93,337»", "click!94,336»"]
        engine = FakeEngine(self.worker, planner_replies, executor_replies)
        link = RecordingLink()
        cls, frames = mlx.bind(engine, {"planner": True})
        s = cls(engine, link, frames, {"planner": True, "small": [], "max_step_turns": 2})
        try:
            f1 = session.Frame(1, 100, 64, 32, 0, "f1", (), 200, view=5, raw=bytes(6144))
            f2 = session.Frame(2, 200, 64, 32, 0, "f2", (), 300, view=5, raw=bytes(6144))
            s.latest = f1
            s._say(0, 0, "Do something")
            await s.turn(f1)
            self.assertEqual(s._repeat_no_change, 1)
            self.assertNotIn("Warning:", s._action_status(f1))

            s.latest = f2
            await s.turn(f2)
            # Budget=2 hit -> Planner called with retry -> context & tracker reset
            self.assertEqual(s.step_retries, 1)
            self.assertIn("use menu instead", s.said[0])
            # Directly verify repeat warning triggers when view stays unchanged
            s._last_sig = ("click", 93, 337)
            s._last_view = 5
            s._repeat_no_change = 2
            self.assertIn("did not change after repeating", s._action_status(f2))
        finally:
            s.closed = True

    async def test_proxy_deduplicates_oob_and_retries_invalid_planner_json(self):
        # First planner call returns malformed text; retry with effort='off' succeeds.
        planner_replies = [
            "broken non-json",
            json.dumps({"steps": ["Single step"]}),
            json.dumps({"status": "done", "note": "ok"}),
        ]
        executor_replies = ["click!230,778»"]
        engine = FakeEngine(self.worker, planner_replies, executor_replies)
        link = RecordingLink()
        cls, frames = mlx.bind(engine, {"planner": True})
        s = cls(engine, link, frames, {
            "planner": True, "small": [], "frontmost_fn": lambda: "com.apple.Finder",
        })
        try:
            # Simulate Session._send() retransmitting the same finished action id 3 times.
            packet = wire.tokens([(99, 1, True, b"\xc2\xabclick!230,778\xc2\xbb")])
            s.link.send(wire.TOKENS, packet)
            s.link.send(wire.TOKENS, packet)
            s.link.send(wire.TOKENS, packet)
            self.assertEqual(sum(r.get("out_of_bounds", 0) for r in s.log), 1)
            self.assertEqual(s._oob_streak, 1)

            f1 = session.Frame(1, 100, 64, 32, 0, "f1", (), 200, view=1, raw=bytes(6144))
            s.latest = f1
            s._say(0, 0, "Retry JSON")
            await s._plan_initial(f1)
            self.assertEqual(s.steps, ["Single step"])
            planner_calls = [c for c in engine.calls if c[0] == "planner"]
            self.assertEqual([c[1] for c in planner_calls], ["low", "off"])
        finally:
            s.closed = True

    async def test_verify_prompt_separates_current_step_and_normalizes_status(self):
        from backends.mlx_planner import _planner_prompt_verify
        prompt = _planner_prompt_verify(
            "Build report", ["Gather data", "Make chart"], 0, "done", ["click!1,1"]
        )
        self.assertIn("CURRENT STEP ONLY", prompt)
        self.assertIn("NEVER pick \"retry\" just because later steps remain", prompt)
        planner_replies = [
            json.dumps({"steps": ["Gather data", "Make chart"]}),
            json.dumps({"status": " Continue ", "note": "step 1 done", "next_steps": []}),
            json.dumps({"status": "DONE", "note": "finished"}),
        ]
        executor_replies = ["done!»", "done!»"]
        engine = FakeEngine(self.worker, planner_replies, executor_replies)
        link = RecordingLink()
        cls, frames = mlx.bind(engine, {"planner": True})
        s = cls(engine, link, frames, {"planner": True, "small": []})
        try:
            f1 = session.Frame(1, 100, 64, 32, 0, "f1", (), 200, view=1, raw=bytes(6144))
            f2 = session.Frame(2, 200, 64, 32, 0, "f2", (), 300, view=2, raw=bytes(6144))
            s.latest = f1
            s._say(0, 0, "Build report")
            await s.turn(f1)
            self.assertEqual(s.step_index, 1)
            self.assertEqual(s.completed_steps, ["Gather data"])
            s.latest = f2
            await s.turn(f2)
            self.assertTrue(s.resting)
        finally:
            s.closed = True

    async def test_retry_exhaustion_replans_without_dropping_completed_steps(self):
        planner_replies = [
            json.dumps({"steps": ["Step 1", "Step 2"]}),
            json.dumps({"status": "continue", "note": "step 1 ok"}),
            json.dumps({"status": "retry", "note": "still stuck"}),
            json.dumps({"steps": ["Step 2a", "Step 2b"]}),
        ]
        executor_replies = ["done!»", "fail!»"]
        engine = FakeEngine(self.worker, planner_replies, executor_replies)
        link = RecordingLink()
        cls, frames = mlx.bind(engine, {"planner": True})
        s = cls(engine, link, frames, {"planner": True, "small": [], "max_step_retries": 0})
        try:
            f1 = session.Frame(1, 100, 64, 32, 0, "f1", (), 200, view=1, raw=bytes(6144))
            f2 = session.Frame(2, 200, 64, 32, 0, "f2", (), 300, view=2, raw=bytes(6144))
            s.latest = f1
            s._say(0, 0, "Complex goal")
            await s.turn(f1)
            self.assertEqual(s.completed_steps, ["Step 1"])
            s.latest = f2
            await s.turn(f2)
            self.assertEqual(s.completed_steps, ["Step 1"])
            self.assertEqual(s.step_index, 1)
            self.assertEqual(s.steps, ["Step 1", "Step 2a", "Step 2b"])
        finally:
            s.closed = True

    def test_executor_instruction_includes_macos_shortcut_hint(self):
        from unittest import mock
        from backends.mlx_planner import _executor_instruction
        with mock.patch("backends.mlx_planner.sys.platform", "darwin"):
            instr = _executor_instruction("Copy table", [], ["Copy table"], 0)
            self.assertIn("cmd+c copy", instr)
            self.assertIn("not ctrl", instr)
        with mock.patch("backends.mlx_planner.sys.platform", "linux"):
            instr = _executor_instruction("Copy table", [], ["Copy table"], 0)
            self.assertNotIn("Platform is macOS", instr)

    def test_planner_prompts_prevent_fabrication_and_repeat_clicks(self):
        from backends.mlx_planner import _planner_prompt_plan, _planner_prompt_verify
        plan_p = _planner_prompt_plan("收集上海过去一年的平均气温")
        self.assertIn("Never fabricate", plan_p)
        verify_p = _planner_prompt_verify(
            "Make chart", ["Dismiss banner"], 0, "repeated_same_action", ["click!975,208"]
        )
        self.assertIn("different control or keyboard shortcut", verify_p)

    async def test_ax_hints_injected_only_for_unprotected_apps_when_stuck(self):
        import server
        from backends.mlx_planner import _planner_prompt_verify
        controls = [{"role": "button", "label": "No", "x": 763, "y": 211}]
        prompt = _planner_prompt_verify("Make chart", ["Dismiss"], 0, "repeated_same_action", [], ax_controls=controls)
        self.assertIn("Visible interactive controls", prompt)
        self.assertIn('"label": "No"', prompt)
        self.assertEqual(server.timings([{"ax_hints": 1, "secret": "x"}]), [{"ax_hints": 1}])

        called = []
        planner_replies = [
            json.dumps({"steps": ["Dismiss banner"]}),
            json.dumps({"status": "retry", "note": "click No at 763,211"}),
        ]
        executor_replies = ["click!975,208»"]
        engine = FakeEngine(self.worker, planner_replies, executor_replies)
        link = RecordingLink()
        cls, frames = mlx.bind(engine, {"planner": True})

        def fake_ax(units, blocked):
            called.append((units, bool(blocked)))
            return controls

        s = cls(engine, link, frames, {
            "planner": True, "small": [], "max_step_turns": 1,
            "frontmost_fn": lambda: "com.microsoft.excel",
            "ax_hints_fn": fake_ax,
        })
        try:
            f1 = session.Frame(1, 100, 64, 32, 0, "f1", (), 200, view=1, raw=bytes(6144))
            s.latest = f1
            s._say(0, 0, "Make chart")
            await s.turn(f1)
            self.assertEqual(len(called), 1)
            self.assertEqual(sum(r.get("ax_hints", 0) for r in s.log), 1)
        finally:
            s.closed = True

        # Protected app must never invoke ax_hints_fn.
        called.clear()
        engine2 = FakeEngine(self.worker, list(planner_replies), list(executor_replies))
        s2 = cls(engine2, RecordingLink(), frames, {
            "planner": True, "small": [], "max_step_turns": 1,
            "frontmost_fn": lambda: "com.openai.codex",
            "ax_hints_fn": fake_ax,
        })
        try:
            f1 = session.Frame(1, 100, 64, 32, 0, "f1", (), 200, view=1, raw=bytes(6144))
            s2.latest = f1
            s2._say(0, 0, "Make chart")
            await s2.turn(f1)
            self.assertEqual(called, [])
        finally:
            s2.closed = True

    async def test_dynamic_bind_window_switches_apps_and_blocks_protected(self):
        planner_replies = [
            json.dumps({"steps": [
                {"step": "Search data", "app": "com.google.chrome"},
                {"step": "Build chart", "app": "com.microsoft.excel"},
                {"step": "Bad step", "app": "ai.opencode.desktop"},
            ]}),
            json.dumps({"status": "continue", "note": "data found"}),
            json.dumps({"status": "continue", "note": "chart done"}),
        ]
        executor_replies = ["done!»", "done!»"]
        engine = FakeEngine(self.worker, planner_replies, executor_replies)
        link = RecordingLink()
        cls, frames = mlx.bind(engine, {"planner": True})
        s = cls(engine, link, frames, {"planner": True, "small": []})
        try:
            f1 = session.Frame(1, 100, 64, 32, 0, "f1", (), 200, view=1, raw=bytes(6144))
            f2 = session.Frame(2, 200, 64, 32, 0, "f2", (), 300, view=2, raw=bytes(6144))
            s.latest = f1
            s._say(0, 0, "Collect data and chart")
            await s.turn(f1)
            self.assertEqual([c.get("bind_window") for c in link.controls if "bind_window" in c], ["com.google.chrome", "com.microsoft.excel"])
            s.latest = f2
            await s.turn(f2)
            # Protected app ai.opencode.desktop must be blocked from bind_window.
            self.assertEqual([c.get("bind_window") for c in link.controls if "bind_window" in c], ["com.google.chrome", "com.microsoft.excel"])
            self.assertEqual(sum(r.get("guard_blocked", 0) for r in s.log), 1)
        finally:
            s.closed = True

    async def test_bound_background_app_allows_actions_while_user_uses_protected_foreground(self):
        engine = FakeEngine(self.worker, [], [])
        link = RecordingLink()
        cls, frames = mlx.bind(engine, {"planner": True})
        seen_targets = []

        def fake_ax(units, blocked, target_app=None):
            seen_targets.append(target_app)
            return [{"role": "button", "label": "Reload", "x": 40, "y": 40}]

        s = cls(engine, link, frames, {
            "planner": True, "small": [],
            "frontmost_fn": lambda: "com.openai.codex",
            "ax_hints_fn": fake_ax,
        })
        try:
            # Before binding is confirmed, foreground Codex blocks typing.
            self.assertTrue(s._should_block_program('«type!"https://example.com"»'))
            # After client confirms background Chrome binding, targeted actions are allowed.
            s._control(0, {"bound_window": "com.google.chrome", "bound_ok": True})
            # Failed lookup for a non-bundle name must not drop confirmed binding.
            s._control(0, {"bound_window": "google chrome", "bound_ok": False, "reason": "not_found"})
            self.assertTrue(s._bound_confirmed)
            self.assertFalse(s._should_block_program('«type!"https://example.com"»'))
            self.assertFalse(s._should_block_program("«key!cmd,l»"))
            # AX hints query must target background Chrome, not foreground Codex.
            s.goal = "Search"
            s.steps = ["Open URL"]
            s.engine.planner_replies = [json.dumps({"status": "retry", "note": "ok"})]
            f1 = session.Frame(1, 100, 64, 32, 0, "f1", (), 200, view=1, raw=bytes(6144))
            await s._verify_step(f1, "turn_budget")
            self.assertEqual(seen_targets, ["com.google.chrome"])
        finally:
            s.closed = True


if __name__ == "__main__":
    unittest.main()
