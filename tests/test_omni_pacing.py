"""Deterministic typed-video pacing tests. No desktop, model or wall clock."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "live"))
from omni.pacing import TypedPacer
from omni import gui, protocol
from omni.session import Delivery, Duplex, StopRun
from omni.timeline import Source


class TypedPacing(unittest.TestCase):
    def test_fast_decoder_does_not_speed_up_silence(self):
        pace = TypedPacer(120.5)
        self.assertEqual(pace.wait_ms(120.5, 0), 1000)
        self.assertEqual(pace.wait_ms(1120.5, 0), 0)
        pace.sent(1190.5)
        self.assertEqual(pace.wait_ms(1230.5, 0), 960)
        self.assertEqual(pace.wait_ms(2190.5, 0), 0)

    def test_slow_decode_skips_all_missed_slots(self):
        pace = TypedPacer(0)
        pace.sent(1000)
        # Started but not committed: no slot to encode or enqueue another unit.
        for tick in range(2000, 9000, 1000):
            self.assertGreater(pace.wait_ms(tick, 1), 0)
        self.assertEqual(pace.wait_ms(8410, 0), 0)
        pace.sent(8430)
        self.assertEqual(pace.wait_ms(8430, 0), 1000)
        self.assertEqual(pace.wait_ms(9000, 0), 430)

    def test_late_wakeup_is_not_a_decoder_timeout(self):
        pace = TypedPacer(0)
        self.assertEqual(pace.wait_ms(90_000, 0), 0)
        pace.sent(90_025)
        self.assertEqual(pace.wait_ms(90_025, 0), 1000)

    def test_receipt_blocks_sampling_without_creating_debt(self):
        pace = TypedPacer(0)
        self.assertGreater(pace.wait_ms(3000, 0, blocked=True), 0)
        self.assertEqual(pace.wait_ms(3010, 0, blocked=False), 0)

    def test_stale_frame_discard_does_not_cost_an_extra_second(self):
        pace = TypedPacer(0)
        self.assertEqual(pace.wait_ms(1000, 0), 0)
        self.assertTrue(pace.fresh(1000, 950))
        self.assertFalse(pace.fresh(2450, 950))
        self.assertEqual(pace.wait_ms(2450, 0), 0)
        self.assertTrue(pace.fresh(2450, 2410))

    def test_only_stalled_commit_trips_watchdog(self):
        pace = TypedPacer(0)
        pace.sent(1100)
        limit = 1100 + pace.COMMIT_TIMEOUT_MS
        self.assertEqual(pace.wait_ms(limit - 1, 1), 1)
        with self.assertRaises(TimeoutError):
            pace.wait_ms(limit, 1)
        self.assertEqual(pace.wait_ms(limit, 0), 0)


class TypedWriter(unittest.IsolatedAsyncioTestCase):
    """Exercise the actual sender, receipt check and decoder event ordering."""

    async def asyncSetUp(self):
        self.clock = 0
        self.transmitted = []
        self.encoded = []
        self.events = []

        self.session = Duplex(None, None, None, {"voice": False, "execute": True})
        self.session.committed = self.session.accepted = 0
        self.session.wake.wait = self.tick
        self.session._image = self.encode
        self.enterContext(patch("omni.session.now", lambda: self.clock))

    def advance(self, ms, acted=0):
        self.clock += ms
        self.assertLess(self.clock, 12_000, "writer made no progress")
        frame = SimpleNamespace(n=self.clock // 100, at=self.clock, t=self.clock + 400,
                                acted=acted, w=64, h=32, raw=bytes(64 * 32 * 3))
        self.session._frame(frame, frame.raw)

    async def tick(self):
        self.advance(1000)

    def encode(self, origin, frame):
        self.encoded.append(frame.n)
        self.assertLess(len(self.encoded), 10, "busy loop during frame acquisition")
        return b"frame"

    async def send_json(self, event):
        self.events.append(event["type"])
        if event["type"] != "input.append":
            return
        name = event["input"]["input_id"]
        self.assertEqual(name, str(len(self.transmitted)))
        self.transmitted.append(self.session.inflight[name].frame)
        self.session.closed = True

    async def test_decoder_slow_then_fast(self):
        session = self.session

        async def delayed_commit():
            await self.tick()
            if self.clock == 5000:
                session._handle(dict(type="response.unit.committed", unit_index=0))
                self.assertTrue(session.wake.is_set())

        async def receive(event):
            await self.send_json(event)
            index = len(self.transmitted) - 1
            session._handle(dict(type="response.unit.started", unit_index=index, input_id=str(index)))
            if index == 1:
                self.assertEqual(session.committed, 1, "second input arrived before first commit")
                session._handle(dict(type="response.unit.committed", unit_index=index))
            session.closed = index == 2

        session.wake.wait = delayed_commit
        await session._write(SimpleNamespace(send_json=receive))
        self.assertEqual(self.transmitted, [10, 50, 60])
        self.assertEqual(self.encoded, self.transmitted)

    async def test_wait_for_receipt_and_matching_video_before_encoding(self):
        session = self.session
        self.advance(0)
        session.n = 1
        session.delivery = Delivery("id", 1, Source.capture(session.latest, 0),
                                    gui.Action("click"), 0)

        async def delivery():
            if self.clock == 1000:
                # The receipt precedes the first frame marked with this action.
                session.delivery.done = self.clock + 400
            self.advance(1000, acted=int(self.clock >= 2000))

        session.wake.wait = delivery
        await session._write(self)
        self.assertEqual(self.events, ["input.tool_result", "input.append"])
        self.assertEqual(self.encoded, [30])
        self.assertEqual(self.transmitted, [30])

    async def test_missing_receipt_still_stops(self):
        self.advance(0)
        self.session.delivery = Delivery("id", 1, Source.capture(self.session.latest, 0),
                                         gui.Action("click"), 0)
        with self.assertRaisesRegex(StopRun, "no_receipt"):
            await self.session._write(self)
        self.assertEqual(self.encoded, [])

    async def test_slow_feedback_discards_encoded_frame_without_consuming_id(self):
        async def feedback(origin):
            if origin.frame == 10:
                self.advance(2000)

        self.session._ax_feedback = feedback
        await self.session._write(self)
        self.assertEqual(self.encoded, [10, 30])
        self.assertEqual(self.transmitted, [30])
        self.assertEqual(self.session.counter, 1)

    async def test_voice_keeps_media_clock(self):
        self.session.o["voice"] = True
        self.session.audio.take = Mock(return_value=protocol.SILENCE)
        await self.session._write(self)
        self.session.audio.take.assert_called_once_with(1400)

    async def test_correction_during_feedback_invalidates_even_a_recent_frame(self):
        async def feedback(origin):
            if origin.intent == 0:
                self.advance(100)
                self.session._say(self.clock, self.clock + 400, "change target")

        self.session._ax_feedback = feedback
        await self.session._write(self)
        self.assertEqual(self.events, ["input.standalone_event", "input.append"])
        self.assertEqual(self.transmitted, [11])

    async def test_action_completed_during_feedback_invalidates_pre_action_video(self):
        session = self.session

        async def feedback(origin):
            if origin.acted == 0:
                session.n = 1
                session.delivery = Delivery("id", 1, origin, gui.Action("click"),
                                            self.clock, done=self.clock + 400)
                self.advance(100, acted=1)
                self.assertIsNone(session.delivery)

        session._ax_feedback = feedback
        await session._write(self)
        self.assertEqual(self.events, ["input.tool_result", "input.append"])
        self.assertEqual(self.transmitted, [11])
