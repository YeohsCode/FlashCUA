"""Unit tests for the lightweight background Chrome CDP client and Planner integration."""

import asyncio
import json
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "live"))
import backends
import server
import session
import wire
from backends.cdp import (
    detect_captcha,
    is_safe_loopback_cdp,
    is_safe_nav_url,
    normalize_url_candidate,
)
from backends.mlx_planner import _parse_plan_steps, _planner_prompt_verify

mlx = backends.load("mlx")


class FakeCDP:
    def __init__(self, page=None):
        self.ready = True
        self.calls = []
        self.page = page or {
            "url": "https://example.com/shanghai",
            "title": "Shanghai Avg Temps",
            "text": "Jan 5C Feb 7C Mar 11C",
            "captcha": False,
        }

    def available(self):
        return self.ready

    async def navigate(self, url, wait_s=0.0):
        self.calls.append(("navigate", url))
        return {"frameId": "1"}

    async def insert_text(self, text):
        self.calls.append(("insert_text", text))
        return True

    async def press_enter(self):
        self.calls.append(("press_enter", ""))
        return True

    async def read_page_text(self, max_chars=1500):
        self.calls.append(("read_page_text", max_chars))
        return dict(self.page)


class RecordingLink:
    def __init__(self):
        self.actions = []
        self.controls = []

    def recv(self, ms):
        time.sleep(0.01)

    def send(self, kind, body):
        if kind == wire.TOKENS:
            self.actions.extend(wire.parse_tokens(body))
        elif kind == wire.LOG:
            self.controls.append(json.loads(body))


class FakeEngine:
    pad = 1000

    def __init__(self, worker, planner_replies, executor_replies):
        self.worker = worker
        self.tokenizer = self
        self.planner_replies = list(planner_replies)
        self.executor_replies = list(executor_replies)

    def __deepcopy__(self, memo):
        return self

    def encode(self, text, add_special_tokens=False):
        return [self.pad] if text == "<|image_pad|>" else list(text.encode())

    def generate(self, ids, at, prefixes, slot, limit, *, effort, grammar, check, **kw):
        if not limit:
            return
        text = self.planner_replies.pop(0) if slot == "planner" else self.executor_replies.pop(0)
        yield (text, [2], True, "stop", 0, len(ids), 1)


class CDPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.worker = ThreadPoolExecutor(1)

    async def asyncTearDown(self):
        self.worker.shutdown()

    def test_security_and_url_helpers(self):
        self.assertTrue(is_safe_loopback_cdp("http://127.0.0.1:9222"))
        self.assertTrue(is_safe_loopback_cdp("http://localhost:9222"))
        self.assertFalse(is_safe_loopback_cdp("http://192.168.1.5:9222"))
        self.assertTrue(is_safe_nav_url("https://www.timeanddate.com/weather/china/shanghai/historic"))
        self.assertFalse(is_safe_nav_url("file:///etc/passwd"))
        self.assertFalse(is_safe_nav_url("javascript:alert(1)"))
        self.assertEqual(
            normalize_url_candidate("timeanddate.com/weather/china/shanghai"),
            "https://timeanddate.com/weather/china/shanghai",
        )
        self.assertIsNone(normalize_url_candidate("Shanghai monthly average temperature"))
        self.assertTrue(detect_captcha("Our systems have detected unusual traffic / reCAPTCHA"))
        self.assertTrue(detect_captcha("https://example.com/?__cf_chl_rt_tk=abc\nJust a moment…\nRay ID: 123"))
        self.assertFalse(detect_captcha("Shanghai monthly temperature averages"))
        self.assertEqual(server.timings([{"cdp_actions": 2, "secret": "x"}]), [{"cdp_actions": 2}])

    def test_parse_plan_steps_with_url_and_verify_prompt(self):
        steps, apps, urls = _parse_plan_steps([
            {"step": "Open climate site", "app": "com.google.chrome", "url": "https://example.com"},
            {"step": "Bad URL", "app": "com.google.chrome", "url": "javascript:alert(1)"},
            "Plain step",
        ])
        self.assertEqual(steps, ["Open climate site", "Bad URL", "Plain step"])
        self.assertEqual(apps, ["com.google.chrome", "com.google.chrome", ""])
        self.assertEqual(urls, ["https://example.com", "", ""])
        prompt = _planner_prompt_verify(
            "Collect temps", steps, 0, "turn_budget", [],
            page_info={"url": "https://example.com", "title": "Check", "text": "reCAPTCHA", "captcha": True},
        )
        self.assertIn("Active browser page (read via CDP)", prompt)
        self.assertIn("Do NOT solve or bypass it", prompt)

    async def test_planner_routes_chrome_actions_through_cdp_without_touching_foreground(self):
        fake_cdp = FakeCDP()
        planner_replies = [
            json.dumps({"steps": [
                {"step": "Open temps page", "app": "com.google.chrome", "url": "https://example.com/temps"},
                {"step": "Open Excel", "app": "com.microsoft.excel"},
            ]}),
            json.dumps({"status": "continue", "note": "data read"}),
        ]
        executor_replies = ["done!»"]
        engine = FakeEngine(self.worker, planner_replies, executor_replies)
        link = RecordingLink()
        cls, frames = mlx.bind(engine, {"planner": True})
        s = cls(engine, link, frames, {
            "planner": True, "small": [],
            "frontmost_fn": lambda: "com.openai.codex",
            "cdp_client": fake_cdp,
        })
        try:
            f1 = session.Frame(1, 100, 64, 32, 0, "f1", (), 200, view=1, raw=bytes(6144))
            s.latest = f1
            s._say(0, 0, "Collect temps")
            await s._plan_initial(f1)
            await asyncio.sleep(0)
            self.assertIn(("navigate", "https://example.com/temps"), fake_cdp.calls)
            # Confirm background binding and verify direct URL / text / Enter / Cmd+L go through CDP.
            s._control(0, {"bound_window": "com.google.chrome", "bound_ok": True})
            self.assertTrue(s._should_block_program('«type!"www.timeanddate.com"»'))
            self.assertTrue(s._should_block_program('«type!"Shanghai avg"»'))
            self.assertTrue(s._should_block_program("«key!return»"))
            self.assertTrue(s._should_block_program("«key!cmd,l»"))
            await asyncio.sleep(0)
            self.assertIn(("navigate", "https://www.timeanddate.com"), fake_cdp.calls)
            self.assertIn(("insert_text", "Shanghai avg"), fake_cdp.calls)
            self.assertIn(("press_enter", ""), fake_cdp.calls)
            # VERIFY reads page text via CDP.
            await s._verify_step(f1, "done")
            self.assertTrue(any(c[0] == "read_page_text" for c in fake_cdp.calls))
            self.assertGreaterEqual(sum(r.get("cdp_actions", 0) for r in s.log), 4)
        finally:
            s.closed = True


if __name__ == "__main__":
    unittest.main()
