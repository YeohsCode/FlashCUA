"""Offline coordinate probe invariants. No model, desktop or audio device."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench_omni_tools import click_position, gui, instructions, targets


class CoordinateProbe(unittest.TestCase):
    def test_only_coordinate_instructions_change(self):
        cfg = SimpleNamespace(voice=False, point_tools=True, marks=False, only_marks=False, gallery=False)
        system, tools = instructions(cfg, "grid")
        self.assertIn("右下角为(999,999)", system)
        self.assertNotIn("使用像素坐标", system)
        original = json.dumps((system, tools))
        for mode, width, height in (("pixels", 1280, 736), ("qwen", 1280, 720), ("overview", 616, 336)):
            system, tools = instructions(cfg, mode)
            self.assertIn(f"{width}x{height}", system)
            self.assertIn(f"({width-1},{height-1})", system)
            self.assertNotIn("999", system + json.dumps(tools))
            self.assertEqual([t["function"]["name"] for t in tools],
                             [t["function"]["name"] for t in json.loads(original)[1]])
        # Repeating the baseline after all pixel modes must use unmodified shared tools.
        self.assertEqual(json.dumps(instructions(cfg, "grid")), original)

    def test_live_payload_matches_actual_frame_and_benchmark(self):
        from backends.minicpmo55 import payload
        for w, h in ((1280, 736), (2560, 1472), (736, 1280)):
            config = dict(execute=True, voice=False, slices=1)
            system = payload(config, (w, h))["system"]
            self.assertIn(f"({w-1},{h-1})", system["segments"][0]["text"])
            props = {tool["function"]["name"]: tool["function"]["parameters"]["properties"]
                     for tool in system["tools"]}
            for field, maximum in (("x", w-1), ("y", h-1), ("x2", w-1), ("y2", h-1)):
                self.assertEqual(props["drag"][field]["maximum"], maximum)
            self.assertEqual(props["scroll"]["amount"]["maximum"], 20)
            for execute in (False, True):
                point = payload(dict(config, execute=execute, point_tools=True), (w, h))["system"]
                self.assertIn(f"{w}x{h}", point["segments"][0]["text"])
                desc = point["tools"][0]["function"]["parameters"]["properties"]["point"]["description"]
                self.assertIn(f"x从0到{w-1}", desc)
                self.assertIn(f"y从0到{h-1}", desc)
        cfg = SimpleNamespace(voice=False, point_tools=True, marks=False, only_marks=False, gallery=False)
        probe = instructions(cfg, "pixels")
        actual = payload(dict(config, point_tools=True), (1280, 736))["system"]
        self.assertEqual((actual["segments"][0]["text"], actual["tools"]), probe)

    def test_axes_and_range_checks_for_all_pointer_forms(self):
        def parse(name, compact=False, legacy=False, **args):
            return gui.parse(dict(name=name, arguments=args), size=(2560, 1472),
                             point_tools=compact, legacy_wire=legacy)
        for name in ("click", "move", "right", "double"):
            direct = parse(name, x=2559, y=1471)
            self.assertEqual(parse(name, True, point="(2559,1471)"), direct)
            self.assertEqual(direct.program.decode(), f"«{name}!2559,1471»")
        self.assertEqual(parse("propose", True, point="1100,1400").message, "1100,1400")
        drag = parse("drag", True, point="1000,1100", end="2559,1471")
        self.assertEqual(drag.program.decode(), "«drag!1000,1100,2559,1471»")
        self.assertEqual(parse("drag", x=1000, y=1100, x2=2559, y2=1471), drag)
        scroll = parse("scroll", True, point="2000,1234", amount=-20)
        self.assertEqual(scroll.program.decode(), "«scroll!-20,2000,1234»")
        self.assertEqual(parse("scroll", True, True, point="2559,1471", amount=-20).program.decode(),
                         "«scroll!-20,999,999»")
        for name, args in (("click", dict(x=2560, y=0)), ("move", dict(x=1, y=1472)),
                           ("drag", dict(x=100, y=100, x2=100, y2=1472)),
                           ("drag", dict(point="1,1", end="2560,1")),
                           ("scroll", dict(point="1100,1100", amount=21)),
                           ("scroll", dict(point="0,1472", amount=1)),
                           ("propose", dict(point="0,1472"))):
            with self.subTest(name=name, args=args), self.assertRaises(ValueError):
                parse(name, "point" in args, **args)

    def test_frame_edges(self):
        def click(point, mode):
            return click_position({"name": "click", "arguments": {"point": point}}, mode, True)

        self.assertEqual(click("999,999", "grid"), ("click", (1279, 735)))
        with self.assertRaises(ValueError):
            click("1000,0", "grid")
        self.assertEqual(click("615,335", "overview"), ("click", (1279, 735)))
        for invalid in ("616,0", "0,336"):
            with self.assertRaises(ValueError):
                click(invalid, "overview")
        for mode in ("pixels", "qwen"):
            self.assertEqual(click("(1279,735)", mode), ("click", (1279, 735)))
            self.assertEqual(click("1000,719", mode), ("click", (1000, 719)))
            for invalid in ("1280,0", "0,736", "-1,0", "0,5.5", "0,0)"):
                with self.assertRaises(ValueError):
                    click(invalid, mode)

    def test_extended_run_keeps_original_targets(self):
        cfg = SimpleNamespace(seed=42165, cases=9)
        spots = targets(cfg)
        self.assertEqual(spots[:3], [(634, 447), (871, 642), (476, 264)])
        self.assertEqual(len(set(spots)), 9)
        self.assertTrue(any(x >= 1000 for x, y in spots))
