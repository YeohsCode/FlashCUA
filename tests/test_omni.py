"""Protocol and policy tests for local O5. No desktop, microphone, external API or model."""
import base64
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "live"))
from omni import engine, protocol


class Protocol(unittest.TestCase):
    def test_one_second(self):
        data = np.array([-32768, 32767, 0, 500] * 4000, dtype="<i2")
        screen = np.full((736, 1280, 3), 35, np.uint8)
        event = protocol.append("now", data.tobytes(), protocol.jpeg(screen))
        self.assertEqual(event["type"], "input.append")
        body = event["input"]
        self.assertEqual(body["input_id"], "now")
        encoded = np.frombuffer(base64.b64decode(body["audio"]), "<f4")
        np.testing.assert_array_equal(encoded, data / 32768)
        self.assertEqual(len(body["video_frames"]), 1)
        with Image.open(io.BytesIO(base64.b64decode(body["video_frames"][0]))) as frame:
            self.assertEqual(frame.size, (1280, 736))
            self.assertEqual(frame.format, "JPEG")
        for size in (0, 31999, 32001, 64000):
            with self.assertRaises(ValueError):
                protocol.append("bad", bytes(size), b"x")

    def test_audio_decode(self):
        pcm = np.array([-1.4, -1, 0, .25, 1, 1.1], "<f4")
        got = protocol.speech(dict(audio=protocol.encode(pcm), sample_rate=24000))
        np.testing.assert_array_equal(np.frombuffer(got, "<i2"),
                                      [-32767, -32767, 0, 8192, 32767, 32767])
        for ev in (dict(audio="!"), dict(audio=""), {},
                   dict(audio=protocol.encode(np.array([np.nan], "<f4"))),
                   dict(audio=protocol.encode(b"\x00")), dict(audio="AAAA", sample_rate=16000)):
            with self.assertRaises(ValueError):
                protocol.speech(ev)

    def test_only_spoken_text(self):
        for typ in ("response.think.delta", "response.tool_call.delta", "response.tool_call.done"):
            self.assertFalse(protocol.spoken({"type": typ, "steps": [{"kind": "text", "text": "x"}]}))
        self.assertEqual(protocol.spoken({"type": "response.spoken.delta", "steps": [
            {"kind": "text", "text": "回答"}]}), "回答")

    def test_user_event_is_not_a_tool_result(self):
        self.assertEqual(protocol.standalone("event", "改口"), {
            "type": "input.standalone_event", "content": "改口", "event_id": "event"})
        self.assertEqual(protocol.result("a", {"ok": False}), {
            "type": "input.tool_result", "tool_call_id": "a", "content": {"ok": False}})
        init = protocol.init("system", [], audio=False)
        self.assertNotIn("tools", init)
        self.assertNotIn("system_prompt", init)
        self.assertEqual(init["input_mode"], "omni")
        self.assertFalse(init["generate_audio"])
        self.assertTrue(init["fc_duplex"])

    def test_settings(self):
        with patch.dict(os.environ, {"OMNI_DUPLEX_TRACE_DIR": "x", "OMNI_O5_ALLOW_SESSION_SAVE": "1",
                                     "HTTP_PROXY": "x", "LIVE_KEY": "key"}):
            env = engine.settings()
            self.assertTrue(set(env).isdisjoint({"OMNI_DUPLEX_TRACE_DIR", "OMNI_O5_ALLOW_SESSION_SAVE",
                                                  "HTTP_PROXY", "LIVE_KEY"}))
        self.assertEqual(engine.settings("kv_surgery", 8000, 5000)["OMNI_O5_CONTEXT_LOW_TOKENS"], "5000")
        for bad in (("unknown", 0, 0), ("capacity", 5, 4), ("kv_surgery", 4, 5)):
            with self.assertRaises(ValueError):
                engine.settings(*bad)
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
            engine.verify(Path(tmp))
