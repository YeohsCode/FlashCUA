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
        original = json.dumps(gui.prompt(True, False, point_tools=True))
        for mode, width, height in (("pixels", 1280, 736), ("qwen", 1280, 720), ("overview", 616, 336)):
            system, tools = instructions(cfg, mode)
            self.assertIn(f"{width}x{height}", system)
            self.assertIn(f"({width-1},{height-1})", system)
            self.assertNotIn("999", system + json.dumps(tools))
            self.assertEqual([t["function"]["name"] for t in tools],
                             [t["function"]["name"] for t in json.loads(original)[1]])
        # Repeating the baseline after all pixel modes must use unmodified shared tools.
        self.assertEqual(json.dumps(instructions(cfg, "grid")), original)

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
