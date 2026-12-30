"""Destination checks independent of application, language and screen size."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"live"))
from omni.accessibility import focus_status, project


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.state = dict(status="ok", bundle="editor", window=True, protected=False,
                          secure=False, focus="AXTextArea", focusBox=[310, 115, 150, 30],
                          display=[1920, 1080], binding="one", sameWindow=True, sameEditor=True)

    def check(self, expected, *, token="one", **changes):
        state = {**self.state, **changes}
        self.assertEqual(focus_status(state, (1280, 736), (207, 78, 100, 20), "editor", token), expected)

    def test_named_editor_follows_identity_through_relayout(self):
        record = dict(self.state, box=self.state["focusBox"], role="AXLayoutItem")
        self.assertEqual(project(record, (1280, 736)).binding, "one")
        self.check("ready", focusBox=[500, 334, 300, 90])
        self.check("wrong_editor", sameEditor=False)  # even if bounds are identical
        self.check("wrong_window", sameWindow=False)
        self.check("target_changed", binding="two")
        self.check("wrong_app", bundle="second")
        self.check("wrong_app", status="outside_scope")

    def test_role_and_protection_cannot_be_bypassed_by_identity(self):
        self.check("not_editing", focus="AXScrollArea")
        self.check("protected_window", protected=True)
        self.check("protected_window", window=False)
        self.check("secure", secure=True)
        self.check("invalid_bounds", focusBox=[-3, 10, 200, 30])
        self.check("invalid_bounds", focusBox=None)
        for role in ("AXComboBox", "AXTextView", "AXTextArea", "AXTextField"):
            self.check("ready", focus=role)

    def test_visual_click_has_no_identity_and_requires_correct_projected_box(self):
        self.check("ready", token="")
        self.check("wrong_editor", token="", focusBox=[310, 615, 150, 30])
        self.check("secure", token="", secure=True)
