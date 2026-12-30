"""Offline multiscale geometry, point authorization and interruption tests."""
import base64
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import sys
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "live"))
import wire
from omni import gui
from omni.zoom import Window, Pyramid, Vote, vote
from omni.session import Duplex
from omni.timeline import Source
from session import now


class Zoom(unittest.TestCase):
    def test_odd_and_portrait_crops_at_borders(self):
        for w, h in [(1280, 736), (2559, 1471), (617, 1000)]:
            for x, y in [(0, 0), (w-1, h-1), (w//2+16, h//2-21)]:
                for factor in (2, 3.2, 5):
                    win = Window.around((w, h), (x, y), factor)
                    self.assertTrue(0 <= win.x <= x < win.x+win.w <= w)
                    self.assertTrue(0 <= win.y <= y < win.y+win.h <= h)
                    head = MagicMock()
                    head.predict.return_value = (np.array([[x-win.x, y-win.y]]), None, [.82])
                    result = vote(head, None, np.ones(2048), win)
                    self.assertEqual(result.point, (x, y))

    def test_no_text_only_fallback(self):
        p = Pyramid.__new__(Pyramid)
        p.size = (1280, 736)
        p.coarse = Vote(221, 102, .8)
        p.local = MagicMock(return_value=Vote(100, 100, .94))
        self.assertIsNone(p.verified((221, 103, 20, 16)))
        p.local.return_value = Vote(221, 104, .93)
        self.assertEqual(p.verified((221, 103, 20, 16)).point, (221, 104))

    def test_reject_competing_predictions(self):
        p = Pyramid.__new__(Pyramid)
        p.coarse = Vote(21, 42, .91)
        p.refine = lambda: (Vote(130, 110, .84), Vote(500, 110, .85))
        p.size = (1280, 736)
        self.assertIsNone(p.fused())

    def test_icon_needs_a_new_matching_tip(self):
        from omni.zoom import tooltip
        old = np.zeros((736, 1280, 3), np.uint8)
        frame = SimpleNamespace(n=0, t=1, at=1, acted=0, raw=old.tobytes(), w=1280, h=736)
        source = Source.capture(frame, 1.)
        mark = (640, 712)
        with patch("omni.screen_text.find", return_value=(426, 104, 120, 30)):
            with self.assertRaisesRegex(ValueError, "no_new_tip"):
                tooltip(old, source, mark, "Sample", "Sample")
            with self.assertRaisesRegex(ValueError, "hover_name_changed"):
                tooltip(old, source, mark, "Sample", "Other")
            old[668:683, 600:680] = 255
            self.assertEqual(tooltip(old, source, mark, "Sample", "App Sample")[:2], mark)

    def test_zoom_text_fails_closed_on_ambiguity_or_wrong_crop(self):
        from omni.zoom import text_region, confirm_text
        rgb = np.zeros((736, 1280, 3), np.uint8)
        with patch("omni.screen_text.find", side_effect=ValueError("label_ambiguous")) as f:
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                text_region(rgb, "Word")
            self.assertEqual(f.call_count, 1)
        with patch("omni.screen_text.find", return_value=(1, 1, 90, 26)):
            with self.assertRaisesRegex(ValueError, "pointer_disagrees"):
                confirm_text(rgb, "Word", (200, 200, 50, 15))

    def test_no_free_coordinate_tool(self):
        _, tools = gui.prompt(True, True, size=(1280, 736), pointer=True, zoom=True)
        self.assertEqual({t["function"]["name"] for t in tools},
                         {"find_app", "propose_target", "hover_icon", "type_text", "voice_intent", "finish"})
        with self.assertRaises(ValueError):
            gui.prompt(True, False, size=(1280, 736), pointer=False, zoom=True)


class ZoomSession(unittest.IsolatedAsyncioTestCase):
    def setup_session(self, legacy=False):
        self.link = MagicMock()
        cfg = dict(pointer_head="test", pointer_zoom=True, execute=True, voice=False)
        self.s = s = Duplex(SimpleNamespace(pointer_head=MagicMock(), crop_encoder=MagicMock()),
                            self.link, None, cfg)
        s._ctrl(now(), wire.ctrl(execute=True, voice=False, **(
            {"omni": 1} if legacy else {"omni": 2, "frame_size": [1280, 736]})))
        s._say(now(), 10., "test")
        raw = np.zeros((736, 1280, 3), np.uint8)
        f = SimpleNamespace(n=0, w=1280, h=736, at=now(), t=100., acted=0, raw=raw.tobytes())
        s._frame(f, f.raw)
        s.images[0] = raw
        s.units[0] = Source.capture(s.latest, 10.)
        s.units[0].overview = np.zeros((1, 1, 2048), np.float32)
        s._handle(dict(type="response.tool_call.begin", tool_call_id="a", unit_index=0))
        self.ev = dict(type="response.tool_call.done", tool_call_id="a", unit_index=0,
                       call={"name":"propose_target", "arguments":{"target":"Open"}},
                       pointer_query=base64.b64encode(np.ones(2048, "<f4")).decode())
        self.reply = (640, 420, (639, 420, 40, 14))

    def commands(self):
        return [c.args[1] for c in self.link.send.call_args_list if c.args[0] == wire.COMMAND]

    async def test_legacy_and_pixel_click_are_bound_to_the_source(self):
        for legacy in (True, False):
            self.setup_session(legacy)
            with patch("omni.zoom.locate", return_value=self.reply):
                result = await self.s._label_result(self.ev)
                self.s._handle(self.ev, result)
                self.s._handle(self.ev, result)
            self.assertEqual(len(self.commands()), 1)
            expected = gui.parse({"name":"click","arguments":{"x":640,"y":420}},
                                 size=(1280,736), legacy_wire=legacy)
            self.assertIn(expected.program, self.commands()[0])

    async def test_missing_document_control_is_not_an_application(self):
        self.setup_session()
        self.s._handle(self.ev, ("label_missing", None))
        self.assertIsNone(self.s.icon_request)
        self.s.calls["next"] = self.s.units[0]
        self.s._handle(dict(self.ev, tool_call_id="next",
                            call={"name": "find_app", "arguments": {"name": "My Editor"}}))
        self.assertEqual(self.s.icon_request, "My Editor")
        self.assertFalse(self.commands())

    async def test_index_must_follow_a_gallery_for_the_requested_app(self):
        from omni.marks import Mark
        self.setup_session()
        self.s.icon_request = "Sample"
        self.ev["call"] = dict(name="hover_icon", arguments={"id": 1})
        self.s._handle(self.ev)
        feedback = self.s.events[-1]["content"]
        self.assertEqual(feedback["status"], "wait_for_icon_sheet")
        self.assertEqual(feedback["next_tool"], "hover_icon")
        source = self.s.units[0]
        source.marks = {1: Mark(120, 600, 24, 24)}
        source.icon_target = "Other"
        self.s.calls["b"] = source
        self.s._handle(dict(self.ev, tool_call_id="b"))
        self.assertEqual(self.s.events[-1]["content"]["status"], "stale_icon")
        self.assertFalse(self.commands())

    async def test_sheet_can_only_move_the_pointer(self):
        from omni.marks import Mark
        self.setup_session()
        self.s.icon_request = "Sample"
        self.s.units[0].icon_target = "Sample"
        self.s.units[0].marks = {1: Mark(120, 600, 24, 24)}
        self.ev["call"] = dict(name="hover_icon", arguments={"id":1})
        self.s._handle(self.ev)
        self.assertEqual(len(self.commands()), 1)
        self.assertIn(b"move!120,600", self.commands()[0])
        self.assertEqual(self.s.hover, ("Sample", (120, 600)))
        # A tool call already queued on the old icon sheet cannot erase the
        # hover state while waiting for the first new video frame.
        self.s.calls["late"] = self.s.units[0]
        stale = dict(self.ev, tool_call_id="late",
                     call=dict(name="propose_target", arguments={"target":"Sample"}))
        self.s._handle(stale, ("icon_sheet", None))
        self.assertEqual(self.s.hover, ("Sample", (120, 600)))
        self.assertIsNone(self.s.icon_request)
        self.assertEqual(len(self.commands()), 1)
        self.s._say(now(), 50., "correction")
        self.assertIsNone(self.s.hover)

    async def test_hover_is_not_task_completion(self):
        self.setup_session()
        self.s.proof = SimpleNamespace(number=self.s.n, action=SimpleNamespace(kind="move"))
        self.ev.update(call=dict(name="finish", arguments={"status":"done","summary":"done"}))
        self.s._handle(self.ev)
        self.assertEqual(self.s.events[-1]["content"]["status"], "cannot_confirm_effect")
        self.assertFalse(self.s.terminal)

    async def test_recheck_after_expensive_work(self):
        for what in ("edit", "correction", "expired", "missing", "reject"):
            self.setup_session()
            with patch("omni.zoom.locate", return_value=self.reply):
                z = await self.s._label_result(self.ev)
            if what == "edit":
                changed = self.s.images[0].copy()
                changed[414:426,630:645] = 255
                self.s.latest.raw = changed.tobytes()
            elif what == "correction":
                self.s._say(now(), 20., "new request")
            elif what == "expired":
                self.s.latest.at -= 2000
            elif what == "missing":
                self.s.images.clear()
            else:
                z = ("pointer_disagrees", None)
            self.s._handle(self.ev, z)
            self.assertFalse(self.commands(), what)

    async def test_never_fall_back_to_direct_click_or_blind_type(self):
        for call in [dict(name="click", arguments={"x":10, "y":5}),
                     dict(name="type_text", arguments={"text":"hello"})]:
            self.setup_session()
            self.ev.update(call=call)
            self.s._handle(self.ev)
            self.assertFalse(self.commands())
