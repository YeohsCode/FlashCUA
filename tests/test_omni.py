"""Protocol and policy tests for local O5. No desktop, microphone, external API or model."""
import base64
import io
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "live"))
import backends
import local_server
import server
import wire
from omni import engine, gui, protocol
from omni.session import Duplex
from omni.timeline import ACTION, BLOCK, PLAY, PACKET, Source, AudioWindow
from session import now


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

    def test_non_spoken_budget(self):
        self.assertNotIn("unit_policy", protocol.init("x", [])["config"])
        policy = protocol.init("x", [], budget=16)["config"]["unit_policy"]
        self.assertEqual(list(policy.values()), [[16], [16]])
        for bad in (True, -1, 0, 46):
            with self.assertRaises(ValueError):
                protocol.init("x", [], budget=bad)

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


class ClientPolicy(unittest.TestCase):
    def test_launch_is_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / "session"
            run.mkdir()
            with local_server.endpoint(run, 9000, "secret", omni={"execute": False, "voice": True}) as open_:
                path = root / "endpoint.json"
                self.assertFalse(path.exists())
                open_()
                caps = json.loads(path.read_text())
                self.assertEqual(caps["asr"], "omni-v1")
                self.assertFalse(caps["execute"])
                self.assertTrue(caps["voice"])
                self.assertTrue(caps["pixel_coordinates"])
            self.assertFalse(path.exists())
            backend = backends.load("minicpmo55")
            settings = dict(dump=False, voice=True, execute=False)
            runtime = SimpleNamespace(config=settings)
            self.assertIs(backend.bind(runtime, settings)[0], backend.Session)
            for key in ("dump", "execute"):
                with self.assertRaises(ValueError):
                    backend.bind(runtime, settings | {key: True})

    def test_types_and_limits(self):
        def parse(name, **kw):
            return gui.parse(dict(name=name, arguments=kw), size=(1280, 1024)).program.decode()
        self.assertEqual(parse("click", x=0, y=999), "«click!0,999»")
        self.assertEqual(parse("scroll", x=12, y=34, amount=-2), "«scroll!-2,12,34»")
        self.assertEqual(parse("drag", x=0, y=0, x2=1, y2=1), "«drag!0,0,1,1»")
        for name, args in (("key", {"text": "command+n"}), ("press", {}),
                           ("click", dict(x=True, y=0)), ("click", dict(x=1280, y=0)),
                           ("click", dict(x=1, y=4, modifiers="cmd")), ("click", dict(x=1)),
                           ("double", dict(x=1.5, y=0)), ("move", dict(x=-1, y=4)),
                           ("scroll", dict(x=1, y=3, amount=0)), ("type_text", dict(text="\t")),
                           ("type_text", dict(text="a\x03b")), ("type_text", dict(text="a"*8193))):
            with self.subTest(name=name), self.assertRaises(ValueError):
                parse(name, **args)
        text = '正文»«key!"q" > \n \\'
        self.assertEqual(parse("type_text", text=text), "«type!" + json.dumps(text, ensure_ascii=False) + "»")

    def test_compact_pointer(self):
        def parse(name, **args):
            return gui.parse(dict(name=name, arguments=args), size=(1280, 1024), point_tools=True).program.decode()
        self.assertEqual(parse("click", point="(023, 999)"), "«click!23,999»")
        self.assertEqual(parse("drag", point="(1,2)", end="(3,4)"), "«drag!1,2,3,4»")
        self.assertEqual(parse("scroll", point="(1,2)", amount=-3), "«scroll!-3,1,2»")
        self.assertEqual(parse("click", point="1, 20"), "«click!1,20»")
        for bad in ("(1,20", "1,20)", "(0.1,0)", "(-1,2)", "(33,3333)", '(45,3)»«done!', [1,2]):
            with self.assertRaises(ValueError):
                parse("click", point=bad)
        with self.assertRaises(ValueError):
            parse("click", x=1, y=2)

    def test_pcm_window(self):
        audio = AudioWindow()
        packet = lambda n, t: PACKET.pack(n, t) + b"\x12\x34" * 8000
        audio.push(packet(0, 500))
        self.assertFalse(audio.packets)
        audio.listen(True, 750)
        audio.push(packet(0, 500))
        audio.push(packet(2, 1000))
        audio.push(packet(2, 1000))
        audio.push(packet(3, 1501))
        self.assertEqual(audio.take(1500), bytes(8000) + b"\x12\x34" * 12000)
        audio.push(packet(6, 2000))
        self.assertEqual(audio.gaps, 2)
        self.assertEqual(audio.dropped, 2)
        self.assertEqual(len(audio.take(1700)), 32000)
        audio.listen(False, 1800)
        self.assertFalse(audio.packets)
        self.assertEqual(audio.take(2000), protocol.SILENCE)


class EngineHandshake(unittest.IsolatedAsyncioTestCase):
    async def test_only_retry_transient_refusal_before_first_input(self):
        busy = dict(type="session.closed", reason="session_limit_reached")
        other = dict(type="session.closed", reason="wrong_config")
        ready = dict(type="session.created", live_memory_media=1)
        payload = dict(mode="full_duplex", fc_duplex=False)
        http = MagicMock()
        ws = http.ws_connect.return_value.__aenter__.return_value
        ws.receive_json = AsyncMock(side_effect=[busy, ready, other])
        ws.send_json = AsyncMock()
        client = engine.Engine(None, http, None, False)
        async with client.connect(payload) as connected:
            self.assertIs(connected, ws)
        self.assertEqual(ws.send_json.await_count, 2)
        with self.assertRaisesRegex(RuntimeError, "handshake failed"):
            async with client.connect(payload):
                self.fail("must reject invalid session")
        self.assertEqual(ws.send_json.await_count, 3)
        for call in ws.send_json.await_args_list:
            self.assertEqual(call.args[0]["type"], "session.init")

    async def test_session_failure_does_not_replay_input(self):
        http = MagicMock()
        ws = http.ws_connect.return_value.__aenter__.return_value
        ws.receive_json = AsyncMock(return_value=dict(type="session.created", live_memory_media=1))
        ws.send_json = AsyncMock()
        client = engine.Engine(None, http, None, False)
        with self.assertRaisesRegex(RuntimeError, "after input"):
            async with client.connect(dict(mode="full_duplex", fc_duplex=False)) as connected:
                await connected.send_json(dict(type="input.append"))
                raise RuntimeError("after input")
        self.assertEqual(http.ws_connect.call_count, 1)
        self.assertEqual(ws.send_json.await_count, 2)


class FakeLink:
    def __init__(self):
        self.rows = []

    def send(self, kind, data):
        self.rows.append((kind, data))


class DuplexSafety(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.connect()

    def connect(self, w=64, h=32, *, legacy=False):
        self.link = FakeLink()
        self.s = Duplex(None, self.link, None, {"voice": True, "execute": True})
        self.size = w, h
        if legacy:
            self.ctrl(omni=1, voice=True, execute=True)
        else:
            self.ctrl(omni=2, frame_size=[w, h], voice=True, execute=True)
        self.s._say(now(), 10., "任务")
        self.frame(0, 100.)
        self.s._reset_stream()
        self.s.next_unit = self.s.committed = 0
        self.s.accepted = 0.
        self.start(0, 10.)

    def frame(self, n, t, acted=0, value=0):
        w, h = self.size
        frame = SimpleNamespace(n=n, at=now(), t=t, acted=acted,
                                w=w, h=h, raw=bytes([value])*(w*h*3))
        self.s._frame(frame, frame.raw)

    def start(self, unit, intent):
        self.s.inflight[str(unit)] = Source.capture(self.s.latest, intent)
        self.s._handle(dict(type="response.unit.started", unit_index=unit, input_id=str(unit),
                            standalone_events=[{"event_id": f"live-cut-{intent:.6f}"}]))

    def tool(self, part, unit=0, ident="a", name="click", args=None):
        self.s._handle(dict(type="response.tool_call." + part, tool_call_id=ident, unit_index=unit,
                            call=dict(name=name, arguments=args or {"x": 10, "y": 5})))

    def ctrl(self, **fields):
        self.s._ctrl(now(), wire.ctrl(**fields))

    async def test_native_pixel_command_and_old_client_transport(self):
        for legacy in (False, True):
            self.connect(2560, 1472, legacy=legacy)
            self.s.o.update(point_tools=True)
            self.assertTrue(self.s.ready)
            if legacy:
                kind, msg = self.link.rows.pop()
                self.assertEqual((kind, json.loads(msg)), (wire.LOG, {"units": [999, 999]}))
            for part in ("begin", "done"):
                self.tool(part, args={"point": "2559,1471"})
            expected = "«click!999,999»" if legacy else "«click!2559,1471»"
            self.assertEqual(self.link.rows, [(wire.COMMAND, ACTION.pack(10.) +
                             wire.tokens([(1, 0, True, expected.encode())]))])

    async def test_old_client_still_checks_the_source_frame_before_conversion(self):
        self.connect(1280, 736, legacy=True)
        self.link.rows.clear()
        for part in ("begin", "done"):
            self.tool(part, args={"x": 900, "y": 900})
        self.assertFalse(self.link.rows)
        self.assertEqual(self.s.events[-1]["content"]["status"], "invalid_arguments")

    async def test_handshake_and_image_must_agree_in_either_order(self):
        for frame_first in (False, True):
            for size in ([1280, 720], None, [0, 736], [1280, True], [1280.0, 736], [65536, 736]):
                self.link = FakeLink()
                self.s = Duplex(None, self.link, None, {"voice": False, "execute": True})
                self.size = (1280, 736)
                if frame_first:
                    self.frame(0, 0.)
                self.ctrl(omni=2, frame_size=size, voice=False, execute=True)
                if not frame_first:
                    self.frame(0, 0.)
                self.assertTrue(self.s.closed)
                self.assertEqual(json.loads(self.link.rows[-1][1])["omni_stop"], "frame_size_mismatch")

    async def test_size_change_during_tool_call_never_issues_input(self):
        self.tool("begin")
        self.size = 32, 64
        self.frame(1, 110.)
        self.tool("done")
        self.assertTrue(self.s.closed)
        self.assertFalse(any(kind == wire.COMMAND for kind, _ in self.link.rows))
        self.assertFalse(self.s.enabled)

    async def test_result_needs_matching_receipt_and_new_frame(self):
        self.tool("begin")
        self.tool("delta")
        self.assertEqual(self.link.rows, [])
        self.tool("done")
        self.tool("done")
        self.assertEqual(len(self.link.rows), 1)
        kind, data = self.link.rows[0]
        self.assertEqual(kind, wire.COMMAND)
        self.assertEqual(ACTION.unpack_from(data)[0], 10.)
        self.assertEqual(data[ACTION.size:], wire.tokens([(1, 0, True, "«click!10,5»".encode())]))
        self.ctrl(did=2, done=123)
        self.assertIsNone(self.s.delivery.done)
        self.ctrl(did=1, done=123)
        self.frame(1, 122, acted=1)
        self.s._check_delivery()
        self.assertIsNotNone(self.s.delivery)
        self.frame(2, 124, acted=1, value=255)
        self.s._check_delivery()
        self.assertIsNone(self.s.delivery)
        self.assertEqual(self.s.events[-1], protocol.result("a", dict(status="delivered",
                          screen_changed=True, needs_visual_check=True)))
        self.assertNotIn("任务", json.dumps(server.timings(self.s.log), ensure_ascii=False))

    async def test_correction_suppresses_overlap_and_late_vocoder_pcm(self):
        self.s._say(now(), 60., "correction")
        self.assertEqual(self.s.events[-1]["event_id"], "live-cut-60.000000")
        self.start(1, 60.)
        self.s._handle(dict(type="response.spoken.end", reason="live_interrupted", unit_index=1))
        self.start(2, 60.)
        pcm = protocol.encode(np.ones(480, dtype="<f4"))
        for stale in (0,1):
            self.s._handle(dict(type="response.spoken.delta", unit_index=stale, audio=pcm))
            for phase in ("begin", "done"):
                self.tool(phase, stale, f"stale-{stale}")
        self.assertFalse(self.link.rows)
        self.s._handle(dict(type="response.spoken.delta", unit_index=2, audio=pcm))
        self.assertEqual(self.link.rows[0][0], wire.SPEECH)
        self.assertEqual(PLAY.unpack_from(self.link.rows[0][1]), (60., 0))
        for phase in ("begin","done"):
            self.tool(phase, 2, "after")
        self.assertEqual(self.link.rows[1][0], wire.COMMAND)

    async def test_late_arguments_after_text_correction(self):
        self.tool("begin")
        self.s._say(now(), 50, "修改")
        self.start(1, 50)
        self.tool("done", unit=1)
        self.assertFalse(self.link.rows)
        self.assertEqual(self.s.events[-1]["content"]["status"], "cancelled")
        self.tool("begin", unit=1, ident="b")
        self.tool("done", unit=1, ident="b")
        self.assertEqual(len(self.link.rows), 1)
        self.ctrl(did=1, done=100, error="refused")
        self.assertIsNone(self.s.delivery)
        self.assertEqual(self.s.events[-1]["content"]["status"], "rejected")

    async def test_stop_and_late_output(self):
        self.tool("begin")
        self.ctrl(stop=True, stop_at=150.)
        self.tool("done")
        self.s._say(now(), 149., "late")
        self.assertTrue(self.s.terminal)
        self.s._handle(dict(type="response.spoken.delta", unit_index=0, audio="malformed"))
        self.assertFalse(self.link.rows)

    def finish(self, index, ident):
        for part in ("begin", "done"):
            self.tool(part, index, ident, "finish", dict(status="done", summary="ok"))

    async def test_finish_needs_post_action_video(self):
        self.finish(0, "premature")
        self.assertEqual(self.s.events[-1]["content"]["status"], "cannot_confirm_effect")
        self.tool("begin")
        self.tool("done")
        self.ctrl(did=1, done=110)
        self.frame(1, 120, acted=1)
        self.s._check_delivery()
        self.start(1, 10.)
        self.finish(1, "unchanged")
        self.assertFalse(self.s.terminal)
        self.frame(2, 130, acted=1, value=100)
        self.start(2, 10.)
        self.finish(0, "old")
        self.assertFalse(self.s.terminal)
        self.finish(2, "fresh")
        self.assertTrue(self.s.terminal)

    async def test_label_selection_bound_to_source_and_correction(self):
        from omni import screen_text
        s = self.s
        s.o.update(screen_text=True, only_marks=True)
        s.images[0] = np.zeros((32,64,3), dtype=np.uint8)
        self.tool("begin")
        ev = dict(type="response.tool_call.done", unit_index=0, tool_call_id="a",
                  call=dict(name="click_label", arguments=dict(label="Visible")))
        with patch.object(screen_text, "find", return_value=(30, 14, 12, 6)):
            match = await s._label_result(ev)
        self.assertEqual(match, ("", (30, 14, 12, 6)))
        self.s._say(now(), 20., "correct")
        s._handle(ev, match)
        self.assertFalse(self.link.rows)
        self.assertEqual(s.events[-1]["content"]["status"], "cancelled")
        self.start(1, 20.)
        self.tool("begin", 1, "b")
        ev.update(unit_index=1, tool_call_id="b")
        current = np.zeros((32,64,3), np.uint8)
        current[13:16,28:31] = 255
        self.s.latest.raw = current.tobytes()
        s._handle(ev, match)
        self.assertFalse(self.link.rows)
        self.assertEqual(s.events[-1]["content"]["status"], "stale_label")
        self.tool("begin", 1, "c")
        ev.update(tool_call_id="c")
        self.s.latest.raw = bytes(current.size)
        s._handle(ev, match)
        self.assertEqual(self.link.rows[0][0], wire.COMMAND)
        self.assertEqual(s.delivery.action.program, "«click!30,14»".encode())
        self.assertNotIn("Visible", json.dumps(server.timings(s.log)))
        self.assertNotIn("Visible", str(self.link.rows))
        for label in ["", "data\x00text", "a"*97, "a\nb", 111, None]:
            with self.assertRaises(ValueError):
                screen_text.requested(dict(name="click_label", arguments=dict(label=label)), True)

    @unittest.skipUnless(sys.platform == "darwin" and (ROOT/"live/mac/.build/libLiveScreenText.dylib").exists(),
                         "optional local Vision library")
    async def test_vision_match_is_unique_and_literal(self):
        from omni import screen_text
        from PIL import ImageFont, ImageDraw
        image = Image.new("RGB", (1280,736), "#eeeeee")
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 18)
        for i, label in enumerate(["Alpha", "Demo", "Example", "Example", "Printed text"]):
            draw.text((30+i*120,20+42*i), label, font=font, fill="black")
        rgb = np.asarray(image)
        x,y,w,h = screen_text.find(rgb, "Alpha")
        self.assertTrue(30 <= x < 76 and 20 <= y < 44)
        with self.assertRaisesRegex(ValueError, "label_ambiguous"):
            screen_text.find(rgb, "Example")
        with self.assertRaisesRegex(ValueError, "label_missing"):
            screen_text.find(rgb, "Printed")

    async def test_reply_end_requires_a_current_observation_and_complete_turn(self):
        self.s.o.update(execute=False, voice=False)
        def end(reason="turn_eos"):
            self.s._handle(dict(type="response.spoken.end", unit_index=0, reason=reason))
        end()
        self.assertFalse(self.link.rows)
        self.s._handle(dict(type="response.spoken.delta", unit_index=0,
                            steps=[{"kind":"text", "text":"example"}]))
        end("listen")
        self.assertEqual(len(self.link.rows), 1)
        self.tool("begin")
        end()
        self.assertEqual(len(self.link.rows), 1)
        self.tool("done", name="propose", args=dict(x=30,y=10))
        end()
        self.assertEqual(len(self.link.rows), 3)
        self.assertTrue(json.loads(self.link.rows[-1][1])["reply_end"])
        self.s._say(now(), 30., "change")
        end()
        self.assertEqual(len(self.link.rows), 3)

    async def test_bad_tool_xml_cannot_issue_input(self):
        self.tool("begin")
        self.s._handle(dict(type="response.tool_call.done", tool_call_id="a", unit_index=0,
                            error="invalid integer 'private'", call=dict(name="click", arguments=dict(x=1,y=2))))
        self.assertFalse(self.link.rows)
        self.assertEqual(self.s.events[-1]["content"], {"status": "tool_integer"})
        self.assertNotIn("private", str(self.s.log))

    @unittest.skipUnless(importlib.util.find_spec("cv2"), "optional pixel labels")
    async def test_mark_needs_stable_pixel_evidence(self):
        from omni import marks
        self.connect(512, 288)
        self.s.o.update(marks=True)
        a = np.full((288, 512, 3), 255, dtype=np.uint8)
        a[102:135, 155:186] = 0
        self.s.latest.raw = a.tobytes()
        self.start(1, 10.)
        src = self.s.units[1]
        self.s._image(src, self.s.latest)
        self.assertTrue(src.marks)
        self.assertEqual(self.s.latest.raw, a.tobytes())
        key = next(iter(src.marks))
        self.tool("begin", 1, "a", "click_mark", dict(id=key))
        a[104:120, 160:175] = 255
        self.s.latest.raw = a.tobytes()
        self.tool("done", 1, "a", "click_mark", dict(id=key))
        self.assertFalse(self.link.rows)
        self.assertEqual(self.s.events[-1]["content"]["status"], "stale_or_invalid_mark")
        a[104:120, 160:175] = 0
        self.s.latest.raw = a.tobytes()
        for part in ("begin", "done"):
            self.tool(part, 1, "b", "click_mark", dict(id=key))
        self.assertEqual(self.link.rows[0][0], wire.COMMAND)
        self.assertEqual(len(self.link.rows), 1)
        box = src.marks[key]
        self.assertEqual(self.s.delivery.action.program, f"«click!{box.x},{box.y}»".encode())

    @unittest.skipUnless(importlib.util.find_spec("cv2"), "optional pixel labels")
    async def test_gallery_retains_adjacent_candidates_and_original_screen_space(self):
        from omni import marks
        for vertical in (False, True):
            rgb = np.full((736, 1280, 3), 212, dtype=np.uint8)
            for k in range(18):
                x = 100 + (0 if vertical else 34*k)
                y = 80 + (34*k if vertical else 0)
                rgb[y:y+27, x:x+27] = [20, 30, 100]
            visible, choices = marks.gallery(rgb)
            self.assertTrue(np.array_equal(rgb, visible[:736]))
            self.assertGreater(visible.shape[0], 736)
            self.assertEqual(list(choices.values()), marks.candidates(rgb))
            self.assertEqual(len(choices), 18)
            for k, box in choices.items():
                self.assertTrue(np.all(rgb[box.y,box.x] == [20,30,100]))
                self.assertTrue(0 <= box.x < 1280 and 0 <= box.y < 736)
        _, observe = gui.prompt(False, False, size=(1280, 736), gallery=True)
        self.assertEqual([t["function"]["name"] for t in observe], ["propose_mark"])
        control, _ = gui.prompt(True, False, size=(1280, 736), gallery=True)
        self.assertIn("click_mark", control)

    async def test_restrict_single_clicks_to_labelled_positions(self):
        _, tools = gui.prompt(True, False, size=(1280, 736), only_marks=True)
        names = {item["function"]["name"] for item in tools}
        self.assertIn("click_mark", names)
        self.assertNotIn("click", names)
        self.s.o.update(marks=True, only_marks=True)
        self.tool("begin")
        self.tool("done")
        self.assertFalse(self.link.rows)
        self.assertEqual(self.s.events[-1]["content"]["status"], "mark_required")

    async def test_stale_after_scene_change(self):
        self.tool("begin")
        self.frame(1, 101., value=100)
        self.tool("done")
        self.assertFalse(self.link.rows)
        self.assertEqual(self.s.events[-1]["content"]["status"], "screen_changed_recheck")

    async def test_voice_activity_blocks_inputs(self):
        self.tool("begin")
        self.ctrl(mic=True, mic_at=100.)
        self.ctrl(voice_begin=101.)
        self.tool("done")
        self.start(1, 101.)
        self.tool("begin", unit=1, ident="b")
        self.tool("done", unit=1, ident="b")
        self.assertFalse(self.link.rows)
        self.assertEqual(self.s.events[-1]["content"]["status"], "voice_intent_required")
        for part in ("begin", "done"):
            self.tool(part, 1, "c", "voice_intent", dict(intent="question"))
        self.assertFalse(self.s.enabled)
        self.assertFalse(self.s.await_voice)
        self.assertNotIn(wire.COMMAND, [k for k, d in self.link.rows])

    async def test_playback_order_and_size(self):
        samples = np.zeros(1200, dtype="<f4")
        self.s._handle(dict(type="response.spoken.delta", unit_index=0, audio=protocol.encode(samples)))
        self.assertEqual(len(self.link.rows), 3)
        for n, (kind, packet) in enumerate(self.link.rows):
            self.assertEqual(kind, wire.SPEECH)
            self.assertEqual(PLAY.unpack_from(packet), (10., n))
            self.assertLessEqual(len(packet), PLAY.size + BLOCK)
        self.s._say(now(), 200, "other")
        self.s._handle(dict(type="response.spoken.delta", unit_index=0, audio=protocol.encode(samples)))
        self.assertEqual(len(self.link.rows), 3)
