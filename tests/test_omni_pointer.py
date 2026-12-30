"""No desktop, microphone or checkpoint is required for pointer protocol tests."""
import base64
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "live"))
import wire
from omni import engine, gui, pointer
from omni.session import Duplex
from omni.timeline import Source
from session import now


def encoded(values):
    return base64.b64encode(np.asarray(values, dtype="<f4").tobytes()).decode("ascii")


def feature(value=1):
    return dict(rows=1, cols=1, dim=pointer.DIM, data=encoded(np.full(pointer.DIM, value)))


CALL = dict(name="propose_target", arguments={"target": "Save"})


class Projection(unittest.TestCase):
    def test_strict_wire(self):
        grid = feature()
        self.assertEqual(pointer.overview(dict(pointer=grid)).shape, (1, 1, 2048))
        for change in ({"rows": True}, {"cols": 257}, {"dim": 8}, {"data": "!"*len(grid["data"])},
                       {"data": ""}, feature(float("nan")), feature(float("inf"))):
            with self.subTest(keys=change.keys()), self.assertRaises(ValueError):
                pointer.overview(dict(pointer=grid | change))
        with self.assertRaises(ValueError):
            pointer.overview({})
        for args in ({"x": 10, "y": 5}, {"target": "Save", "x": 1}, {"target": "  "},
                     {"target": "a\nb"}, {"target": 42}, {"target": "中"*171}):
            with self.assertRaises(ValueError):
                pointer.target_query(dict(call=dict(name="propose_target", arguments=args)))

    def test_patch_and_subcell_to_source_pixels(self):
        # A two-patch grid with only the right patch aligned to the query.
        weights = {k: np.zeros(shape, np.float32) for k, shape in pointer.SHAPES.items()}
        weights["scale"][:] = 1
        weights["visual.weight"][0, 0] = 1
        weights["key.weight"][0, 0] = 1
        weights["query.weight"][0, 0] = 1
        weights["offset.2.bias"][[2, 8+5]] = 1
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "head.npz"
            np.savez(path, **weights, version=1)
            model = pointer.Pointer(path)
            weights["scale"][0] = 0
            np.savez(path, **weights, version=1)
            with self.assertRaisesRegex(ValueError, "pointer_scale"):
                pointer.Pointer(path)
        grid = np.zeros((1, 2, pointer.DIM), np.float32)
        grid[0, 1, 0] = 1
        query = np.ones(pointer.DIM, np.float32)
        self.assertEqual(model.propose(grid, encoded(query), (208, 56)), (136, 38))
        self.assertEqual(model.propose(grid[:, ::-1], encoded(query), (208, 56)), (32, 38))
        for bad in (encoded(query*0), encoded(query[:2]), None):
            with self.assertRaises(ValueError):
                model.propose(grid, bad, (208, 56))
        with self.assertRaisesRegex(ValueError, "uncertain_pointer"):
            model.propose(grid*0, encoded(query), (208, 56))

    def test_spelling_features_are_query_local(self):
        v = np.ones((3, pointer.DIM), np.float32)
        labels = ["Alpha", "Alpah", "Beta"]
        a = pointer.describe(labels, v, 2)
        b = pointer.describe(labels[::-1], v, 2)
        np.testing.assert_array_equal(a, b[::-1])
        np.testing.assert_array_equal(a[:1], pointer.describe(labels[:1], v[:1], 2))
        self.assertFalse(np.array_equal(a[0], a[1]))
        self.assertIs(pointer.describe(labels, v, 1), v)

    def test_exclusive_tool(self):
        opts = dict(pointer=True, size=(1280, 736), voice=False, execute=False)
        _, tools = gui.prompt(**opts)
        self.assertEqual(len(tools), 1)
        self.assertIn("propose_target", str(tools))
        for key in ("execute", "screen_text", "marks", "only_marks", "gallery", "point_tools"):
            with self.assertRaises(ValueError):
                gui.prompt(**(opts | {key: True}))


class ReadOnly(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.link, self.head = MagicMock(), MagicMock()
        self.head.propose.return_value = (23, 14)
        self.opts = dict(execute=False, voice=False, pointer_head="test")
        self.s = Duplex(SimpleNamespace(pointer_head=self.head), self.link, None, self.opts)
        self.s._ctrl(now(), wire.ctrl(omni=2, frame_size=[64, 32], execute=False, voice=False))
        self.s._say(now(), 10., "Save")
        self.frame(0)
        self.s._reset_stream()
        self.s.committed = self.s.next_unit = 0
        self.s.accepted = 0.
        self.start(0)
        self.s._handle(dict(type="response.tool_call.begin", tool_call_id="a", unit_index=0))

    async def asyncTearDown(self):
        self.assertNotIn(wire.COMMAND, [c.args[0] for c in self.link.send.call_args_list])

    def frame(self, n, value=0):
        f = SimpleNamespace(n=n, w=64, h=32, at=now(), t=100.+n, acted=0,
                            raw=bytes([value])*(64*32*3))
        self.s._frame(f, f.raw)

    def start(self, n):
        self.s.inflight[str(n)] = Source.capture(self.s.latest, 10.)
        self.s._handle(dict(type="response.unit.started", unit_index=n, input_id=str(n),
                            standalone_events=[{"event_id": "live-cut-10.000000"}], pointer=feature(n+1)))

    def finish(self, n=0, call=CALL):
        self.s._handle(dict(type="response.tool_call.done", tool_call_id="a", unit_index=n,
                            call=call, pointer_query=feature()["data"]))
        return [json.loads(c.args[1]) for c in self.link.send.call_args_list if c.args[0] == wire.LOG]

    async def test_uses_begin_unit_and_cannot_execute(self):
        self.frame(1)
        self.start(1)
        self.assertIn(dict(omni_at=10., proposal="23,14"), self.finish(1))
        self.assertIs(self.head.propose.call_args.args[0], self.s.units[0].overview)
        with self.assertRaises(ValueError):
            Duplex(None, self.link, None, self.opts | {"execute": True})

    async def test_user_correction_invalidates_point(self):
        self.s._say(now(), 20., "Cancel")
        self.assertFalse(any("proposal" in e for e in self.finish()))
        self.head.propose.assert_not_called()

    async def test_new_screen_invalidates_point(self):
        self.frame(1, 255)
        self.assertFalse(any("proposal" in e for e in self.finish()))
        self.head.propose.assert_not_called()

    async def test_local_change_smaller_than_global_limit(self):
        self.frame(1)
        raw = np.zeros((32, 64, 3), np.uint8)
        raw[12:16, 20:24] = 255
        self.s.latest.raw = raw.tobytes()
        self.assertFalse(any("proposal" in e for e in self.finish()))
        self.head.propose.assert_called_once()

    async def test_stale_feature(self):
        self.s.units[0].received -= 7000
        self.assertFalse(any("proposal" in e for e in self.finish()))
        self.head.propose.assert_not_called()

    async def test_low_score_has_no_coordinate_fallback(self):
        self.head.propose.side_effect = ValueError("uncertain_pointer")
        events = self.finish()
        self.assertTrue(any(e.get("outcome") == "blocked" for e in events))
        self.assertFalse(any("proposal" in e for e in events))

    async def test_wrong_tool_blocked(self):
        events = self.finish(call=dict(name="click", arguments=dict(x=10, y=4)))
        self.head.propose.assert_not_called()
        self.assertTrue(any(e.get("outcome") == "blocked" for e in events))

    async def test_no_silent_fallback_to_old_engine(self):
        http = MagicMock()
        ws = http.ws_connect.return_value.__aenter__.return_value
        ws.receive_json = AsyncMock(return_value=dict(type="session.created", live_memory_media=1, live_pointer=1))
        ws.send_json = AsyncMock()
        client = engine.Engine(None, http, None, True, pointer=True)
        with self.assertRaisesRegex(RuntimeError, "pointer support missing"):
            async with client.connect(dict(mode="full_duplex", fc_duplex=True)):
                self.fail("missing live_query")
        for opts in (dict(slices=2), dict(fc=False), dict(synthetic_log="capture")):
            with self.assertRaisesRegex(ValueError, "single-slice"):
                async with engine.engine(pointer=True, **opts):
                    self.fail("unsupported pointer settings")
