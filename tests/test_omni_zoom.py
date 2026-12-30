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

    def test_ax_geometry_and_default_named_actions(self):
        from omni.accessibility import project
        record = dict(display=[2048., 1152.], box=[1024., 432., 90., 22.], bundle="test.editor", role="AXButton")
        hit = project(record, (1280, 736))
        self.assertEqual(hit.box, (640, 276, 56, 14))
        with self.assertRaises(ValueError):
            project(dict(record, box=[2048., 500., 90., 22.]), (1280, 736))
        with self.assertRaises(ValueError):
            project(dict(record, box=[float("nan"), 40., 90., 22.]), (1280, 736))
        for execute in (True, False):
            for zoom in (True, False):
                system, tools = gui.prompt(execute, False, size=(1280,736), pointer=zoom, zoom=zoom)
                _, tools = gui.with_accessibility(system, tools, execute)
                names = [t["function"]["name"] for t in tools]
                self.assertEqual(names.count("propose_target"), 1)
                self.assertEqual(names.count("find_app"), int(execute))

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

    async def test_dock_ax_hit_is_a_single_click_and_never_a_text_grant(self):
        from omni.accessibility import Hit
        self.setup_session()
        self.s.ax = MagicMock()
        self.s.ax.locate.return_value = Hit("test.editor", "AXDockItem", (640, 710, 40, 38))
        self.ev["call"] = dict(name="find_app", arguments={"name": "Editor"})
        result = await self.s._label_result(self.ev)
        self.s._handle(self.ev, result)
        self.assertEqual(len(self.commands()), 1)
        self.assertIn(b"click!640,710", self.commands()[0])
        self.assertEqual(self.s.ax_pending, "test.editor")
        self.s.delivery.done = 102.
        self.s.latest.n, self.s.latest.t, self.s.latest.acted = 1, 103., 1
        self.s._check_delivery()
        self.s.ax.read.return_value = dict(status="ok", window=True, protected=False, focus="AXButton")
        await self.s._ax_feedback(Source.capture(self.s.latest, self.s.intent))
        self.assertIsNotNone(self.s.ax_pending)  # Unchanged video cannot prove activation.
        self.s.latest.raw = bytes([255])*len(self.s.latest.raw)
        self.s.ax.read.return_value = dict(status="outside_scope")
        await self.s._ax_feedback(Source.capture(self.s.latest, self.s.intent))
        self.assertIsNotNone(self.s.ax_pending)
        self.s.ax.read.return_value = dict(status="ok", window=True, protected=False, focus="AXButton")
        await self.s._ax_feedback(Source.capture(self.s.latest, self.s.intent))
        self.assertIsNone(self.s.ax_pending)
        self.assertEqual(self.s.ax_launch, self.s.n)
        self.assertEqual(len(self.commands()), 1)

    async def test_hidden_control_requires_a_new_visible_item_and_same_intent(self):
        from omni.accessibility import Hit
        for scenario in ("stable", "protected", "no_change", "cancel", "wrong_application"):
            self.setup_session()
            self.s.ax = MagicMock()
            self.s.ax.locate.return_value = Hit("test.editor", "AXMenuBarItem", (110, 12, 36, 20), True)
            self.s._handle(self.ev, await self.s._label_result(self.ev))
            self.s.delivery.done = 101.
            self.s.latest.n, self.s.latest.t, self.s.latest.acted = 1, 102., 1
            if scenario != "no_change":
                rgb = self.s.images[0].copy()
                rgb[24:200, 80:290] = 255
                self.s.latest.raw = rgb.tobytes()
            self.s._check_delivery()
            new = Source.capture(self.s.latest, self.s.intent)
            bundle = "another" if scenario == "wrong_application" else "test.editor"
            self.s.ax.locate.return_value = Hit(bundle, "AXMenuItem", (156, 52, 140, 20))
            if scenario == "protected":
                self.s.ax.locate.side_effect = ValueError("ax_protected")
            if scenario == "cancel":
                self.s._say(now(), 200., "changed")
            await self.s._ax_feedback(new)
            self.assertEqual(len(self.commands()), 2 if scenario == "stable" else 1)
            if scenario == "stable":
                self.assertIn(b"click!156,52", self.commands()[1])

    async def test_ax_text_requires_the_clicked_field_not_an_unrelated_editor(self):
        for case in ("matching", "wrong_field", "wrong_app", "old", "password"):
            self.setup_session()
            self.s.ax = MagicMock()
            self.s.proof = SimpleNamespace(field=(120, 84, 88, 26), bundle="test.editor", menu="")
            self.s.ax.read.return_value = dict(status="ok", window=True, protected=case=="old",
                  secure=case=="password", focus="AXTextArea", display=[1280, 736],
                  bundle="test.editor" if case!="wrong_app" else "other",
                  focusBox=[120, 84 if case!="wrong_field" else 404, 88, 26])
            self.ev["call"] = dict(name="type_text", arguments={"text": "content"})
            result = await self.s._label_result(self.ev)
            if case == "matching":
                self.assertIsNone(result)
            else:
                self.assertEqual(result[0], "ax_not_editable")
            self.assertFalse(self.commands())

    async def test_editable_click_requires_fresh_video_and_live_focus(self):
        from omni.accessibility import Hit
        for case in ("fresh", "stale", "across_click", "other_source", "focus_moved", "corrected"):
            self.setup_session()
            s = self.s
            s.ax = MagicMock(protected=True)
            s.ax.locate.return_value = Hit("editor", "AXLayoutItem", (120, 84, 88, 26), binding="one")
            s._handle(self.ev, await s._label_result(self.ev))
            self.assertEqual(len(self.commands()), 1)
            self.assertEqual(s.delivery.binding, "one")
            s.delivery.done = 102.
            s.latest.n, s.latest.t, s.latest.acted = 1, 103., 1
            s._check_delivery()
            s.units[1] = Source.capture(s.latest, s.intent)
            s.ax.read.return_value = dict(status="ok", window=True, protected=False, secure=False,
                focus="AXTextArea", display=[1280, 736], bundle="editor", focusBox=[210, 109, 88, 26],
                binding="one", sameEditor=True, sameWindow=True)
            await s._ax_feedback(s.units[1])
            self.assertEqual(s.ax.read.call_count, 1)
            s.ax.read.return_value["sameEditor"] = case != "focus_moved"
            s.calls["b"] = s.units[0 if case in ("stale", "across_click", "other_source", "focus_moved") else 1]
            if case == "other_source":
                from copy import copy
                s.calls["b"] = copy(s.units[0])
            event = dict(self.ev, tool_call_id="b", unit_index=0 if case == "stale" else 1,
                         call=dict(name="type_text", arguments={"text": "sample"}))
            result = await s._label_result(event)
            if case == "corrected":
                s._say(now(), 12., "different task")
            s._handle(event, result)
            granted = case in ("fresh", "across_click")
            self.assertEqual(len(self.commands()), 2 if granted else 1, case)
            if granted:
                self.assertEqual(s.delivery.binding, "one")
            elif case in ("stale", "other_source"):
                self.assertEqual(s.events[-1]["content"]["status"], "ax_stale_frame")
            elif case == "focus_moved":
                self.assertEqual(s.events[-1]["content"]["reason"], "wrong_editor")
            self.assertEqual(s.icon_attempts, 0)

    async def test_recheck_transient_focus_on_new_frame_and_no_retype_hint(self):
        from omni.accessibility import Hit
        self.setup_session()
        s = self.s
        s.ax = MagicMock(protected=True)
        s.ax.locate.return_value = Hit("editor", "AXTextField", (120, 84, 88, 26), binding="editor1")
        s._handle(self.ev, await s._label_result(self.ev))
        s.delivery.done = 102.
        s.latest.n, s.latest.t, s.latest.acted = 1, 103., 1
        s._check_delivery()
        s.ax.read.return_value = dict(status="ok", window=True, protected=False, secure=False,
            focus="AXScrollArea", display=[1280, 736], bundle="editor", focusBox=[120, 84, 88, 26],
            binding="editor1", sameEditor=False, sameWindow=True)
        self.assertTrue(await s._ax_feedback(Source.capture(s.latest, s.intent)))
        self.assertNotEqual(s.ax_checked, 1)
        s.wake.clear()
        s.latest.n, s.latest.t = 2, 203.
        s._frame(s.latest, s.latest.raw)
        self.assertTrue(s.wake.is_set())
        s.units[1] = Source.capture(s.latest, s.intent)
        s.ax.read.return_value.update(focus="AXTextField", sameEditor=True)
        self.assertFalse(await s._ax_feedback(s.units[1]))
        s.ax.read.assert_called_with("state", "editor1")
        self.assertEqual(s.ax_checked, 1)
        self.assertIn("type_text", str(s.events[-1]))
        for role in ("AXTextField", "AXComboBox", "AXTextArea"):
            s.ax.read.return_value["focus"] = role
            s.calls[role] = s.units[1]
            event = dict(self.ev, tool_call_id=role, unit_index=1,
                         call=dict(name="type_text", arguments={"text": "a\nb"}))
            s._handle(event, await s._label_result(event))
            if role != "AXTextArea":
                self.assertEqual(s.events[-1]["content"]["reason"], "single_line")
                self.assertEqual(len(self.commands()), 1)
        self.assertEqual(len(self.commands()), 2)
        s.delivery.done = 220.
        s.latest.n, s.latest.t, s.latest.acted = 3, 240., 2
        s._check_delivery()
        await s._ax_feedback(Source.capture(s.latest, s.intent))
        self.assertNotIn("type_text", str(s.events[-1]))

    async def test_failed_retarget_revokes_previous_editor_and_unwritten_completion(self):
        from omni.accessibility import Hit
        self.setup_session()
        s = self.s
        s.ax = MagicMock(protected=True)
        s.ax.locate.return_value = Hit("editor", "AXTextArea", (120, 84, 88, 26), binding="one")
        s._handle(self.ev, await s._label_result(self.ev))
        s.delivery.done = 102.
        s.latest.n, s.latest.t, s.latest.acted = 1, 103., 1
        s._check_delivery()
        s.units[1] = Source.capture(s.latest, s.intent)
        s.calls["select"] = s.units[1]
        s._handle(dict(self.ev, tool_call_id="select", unit_index=1), ("label_missing", None))
        self.assertIsNone(s.proof.field)
        s.calls["input"] = s.units[1]
        event = dict(self.ev, tool_call_id="input", unit_index=1,
                     call=dict(name="type_text", arguments={"text": "sample"}))
        s._handle(event, await s._label_result(event))
        self.assertEqual(s.events[-1]["content"]["reason"], "no_field_click")
        self.assertEqual(len(self.commands()), 1)
        for status in ("done", "answer"):
            s.calls[status] = s.units[1]
            s._handle(dict(event, tool_call_id=status,
                           call=dict(name="finish", arguments={"status":status, "summary":"OK"})))
            self.assertFalse(s.terminal)
            self.assertEqual(s.events[-1]["content"]["status"], "text_not_delivered")
        s._say(now(), 14., "different task")
        self.assertFalse(s.unwritten)

    async def test_standard_read_only_ax_proposal_has_no_marker_id(self):
        from omni.accessibility import Hit
        self.setup_session()
        self.s.pointer = None
        self.s.zoom = False
        self.s.o["execute"] = False
        self.s.ax = MagicMock()
        self.s.ax.locate.return_value = Hit("test.editor", "AXButton", (123, 140, 40, 20))
        self.s._handle(self.ev, await self.s._label_result(self.ev))
        self.assertEqual(self.s.events[-1]["content"]["status"], "observation_only")
        self.assertFalse(self.commands())

    async def test_default_pixel_estimate_is_subordinate_to_verified_element(self):
        from omni.accessibility import Hit
        for mode in ("ax", "absent", "obscured"):
            self.setup_session()
            self.s.pointer = None
            self.s.zoom = False
            self.s.ax = MagicMock(protected=False)
            self.s.ax.locate.return_value = Hit("example", "AXButton", (98, 105, 18, 20)) if mode=="ax" else None
            if mode=="obscured":
                self.s.ax.locate.side_effect = ValueError("ax_obscured")
            self.ev["call"] = dict(name="click", arguments={"x":345, "y":102, "target":"Test"})
            self.s._handle(self.ev, await self.s._label_result(self.ev))
            self.s.ax.locate.assert_called_once_with("control", "Test", (1280,736))
            if mode=="obscured":
                self.assertFalse(self.commands())
            else:
                self.assertIn(b"click!98,105" if mode=="ax" else b"click!345,102", self.commands()[0])

    async def test_no_blind_typing_or_raw_click_in_protected_standard_mode(self):
        self.setup_session()
        self.s.pointer = None
        self.s.zoom = False
        self.s.ax = MagicMock(protected=True)
        self.ev["call"] = dict(name="type_text", arguments={"text": "body"})
        self.s._handle(self.ev, await self.s._label_result(self.ev))
        self.assertEqual(self.s.events[-1]["content"]["status"], "ax_not_editable")
        self.s.calls["b"] = self.s.units[0]
        self.s._handle(dict(self.ev, tool_call_id="b", call=dict(name="click", arguments={"x": 123, "y": 120})))
        self.assertEqual(self.s.events[-1]["content"]["status"], "named_control_required")
        self.assertFalse(self.commands())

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
