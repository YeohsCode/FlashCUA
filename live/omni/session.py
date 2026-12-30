"""One visible Live connection. User corrections keep the engine's committed context."""
import asyncio
import json
import math
import threading
from collections import deque
from dataclasses import dataclass

import wire
from session import FrameReceiver, now
from . import gui, protocol
from .timeline import ACTION, BLOCK, PLAY, AudioWindow, Repetition, Source, pixels


@dataclass
class Delivery:
    call: str
    number: int
    source: Source
    action: gui.Action
    sent: float
    done: float | None = None
    error: bool = False


class StopRun(RuntimeError):
    """Only accepts internal, non-content diagnostics."""


class Duplex(FrameReceiver):
    timestamp_logs = False
    optional_audio = False

    def __init__(self, engine, link, frames, options):
        self.engine, self.link, self.frames = engine, link, frames
        self.loop = asyncio.get_running_loop()
        self.o = {**options, "audio": self._pcm}
        self.name = f"o5-{id(self)}"
        self.wake = asyncio.Event()
        self.closed = self.lost = self.ready = False
        self.dumping, self.log, self.early = [], [], []
        self.pix = self.latest = self.film = None
        self.have, self.resyncs, self.view = wire.NONE, 0, 0
        self.frame_size = None
        self.legacy_wire = False
        self.pointer = None
        if options.get("pointer_head"):
            if options["execute"]:
                raise ValueError("pointer cannot issue input")
            self.pointer = engine.pointer_head
        self.audio = AudioWindow()
        self.intent = 0.
        self.enabled = self.await_voice = self.restart = self.terminal = False
        self.counter = self.sequence = self.n = self.next_unit = 0
        self.delivery = None
        self.events = deque()
        self.calls, self.finished = {}, set()
        self.repeat = Repetition()
        self._reset_stream()

    def _reset_stream(self):
        self.counter = 0
        self.proof = None
        self.response_intent = 0.
        self.inflight, self.units, self.images = {}, {}, {}
        self.calls.clear()
        self.finished.clear()
        self.repeat = Repetition()
        self.restart = False

    def _send(self, **message):
        self.link.send(wire.LOG, wire.ctrl(**message))

    def _pcm(self, received, packet):
        self.loop.call_soon_threadsafe(self._audio, packet)

    def _audio(self, packet):
        if self.o["voice"]:
            try:
                self.audio.push(packet)
            except ValueError:
                self.audio.listen(False, 0)
                self._send(voice_error=True)

    def _pin_size(self, size):
        # The prompt and KV session describe one immutable source rectangle.
        try:
            size = gui.frame_size(size)
        except ValueError:
            return False
        if self.frame_size is None:
            self.frame_size = size
        return self.frame_size == size

    def _stop_geometry(self):
        self._cancel()
        self.closed = True
        self.wake.set()
        self._send(stuck=True, omni_stop="frame_size_mismatch")

    def _frame(self, frame, raw):
        if self.closed:
            return
        if not self._pin_size((frame.w, frame.h)):
            self._stop_geometry()
            return
        if self.latest is None:
            self.wake.set()
        self.latest = frame
        if self.delivery:
            self._check_delivery()

    def _cancel(self):
        if self.delivery:
            self._answer(self.delivery.call, "cancelled")
            self.delivery = None
        self.repeat = Repetition()
        self.proof = None
        self.enabled = self.await_voice = False
        self.sequence = 0

    def _change(self, received, at, text=None, voice=False):
        if not math.isfinite(at) or at <= self.intent:
            return
        if self.terminal:
            self.restart = True
            self.terminal = False
            self.events.clear()
        self._cancel()
        self.intent = at
        self.enabled = bool(text) and self.o["execute"]
        self.await_voice = voice and self.o["execute"]
        self.log.append(dict(submitted=at, got=received, intention=at, voice=int(voice)))
        if text or voice:
            content = "语音插话" if voice else "用户输入\n" + text
            self.events.append(protocol.standalone(f"live-cut-{at:.6f}", content))
        self.wake.set()

    def _say(self, received, at, text):
        if text.strip() and len(text.encode()) <= 16384:
            self._change(received, at, text=text)

    def _ctrl(self, received, body):
        msg = json.loads(body)
        if "ping" in msg:
            self._send(pong=msg["ping"], at=now())
        if "omni" in msg:
            version = msg["omni"]
            if (type(version) is not int or version not in (1, 2) or self.ready or
                    msg.get("voice") is not self.o["voice"] or
                    msg.get("execute") is not self.o["execute"] or
                    (version == 1 and "frame_size" in msg)):
                self.closed = True
                self.wake.set()
                return
            self.legacy_wire = version == 1
            if self.legacy_wire:
                self._send(units=[999, 999])
            elif not self._pin_size(msg.get("frame_size")):
                self._stop_geometry()
                return
            # Pixel clients already know their own bounds. Never rely on a LOG
            # packet arriving before a COMMAND on a different transport stream.
            self.ready = True
            self.wake.set()
        if "mic" in msg:
            self.audio.listen(msg["mic"] is True and self.o["voice"], msg["mic_at"])
        if "voice_begin" in msg and self.audio.since is not None:
            at = msg["voice_begin"]
            if at >= self.audio.since:
                self._change(received, at, voice=True)
        if "stop" in msg:
            at = msg.get("stop_at", self.intent)
            if at >= self.intent:
                self.intent = at
                self._cancel()
                self.events.clear()
                self.terminal = True
                self.restart = True
                self.log.append(dict(stopped=at, at=received))
                self.wake.set()
        if "did" in msg and self.delivery and msg["did"] == self.delivery.number:
            pending = self.delivery
            pending.error = "error" in msg
            pending.done = float(msg["done"])
            print(f"o5 receipt={pending.number} rejected={int(pending.error)} "
                  f"elapsed_ms={pending.done-self.intent:.0f}", flush=True)
            self.log.append(dict(did=pending.number, done=pending.done, got=received,
                                 rejected=int(pending.error), delivery_ms=received-pending.sent))
            self._check_delivery()

    def _check_delivery(self):
        pending, frame = self.delivery, self.latest
        if not pending or pending.done is None:
            return
        if pending.error:
            self.proof = None
            self._answer(pending.call, "rejected")
        elif (self.lost or frame is None or frame.acted < pending.number or
              frame.t < pending.done or frame.n <= pending.source.frame):
            return
        else:
            current = Source.capture(frame, self.intent)
            changed = pending.source.change(current) > .0002
            self.repeat.observe(pending.action.program, changed)
            self.proof = pending
            self._answer(pending.call, "delivered", screen_changed=changed, needs_visual_check=True)
            self.log.append(dict(executed=pending.number, frame=frame.n, changed=int(changed),
                                 confirm_ms=frame.t-pending.done, age_ms=pending.done-pending.source.captured))
        self.delivery = None

    def _answer(self, call_id, status, **fields):
        self.events.append(protocol.result(call_id, dict(status=status, **fields)))

    def _reject(self, call_id, reason):
        self.log.append(dict(rejected=1, at=now()))
        print(f"o5 rejected={reason} unit={self.next_unit-1}", flush=True)
        self._answer(call_id, reason)

    def _call(self, ev, source, label_result=None):
        call_id = ev.get("tool_call_id")
        if not isinstance(call_id, str) or not call_id:
            raise ValueError("missing tool ID")
        if call_id in self.finished:
            self.log.append(dict(duplicate=1, at=now()))
            return
        self.finished.add(call_id)
        original = self.calls.pop(call_id, None)
        if (not original or not source or self.terminal or original.intent != self.intent or
                source.intent != self.intent or self.intent == 0):
            return self._reject(call_id, "cancelled")
        if (self.closed or original.size != self.frame_size or source.size != self.frame_size or
                self.latest is None or (self.latest.w, self.latest.h) != self.frame_size):
            return self._reject(call_id, "frame_size_mismatch")
        if ev.get("error"):
            return self._reject(call_id, gui.parse_failure(ev["error"]))
        call = ev.get("call")
        selected = None
        if self.pointer is not None:
            # Bind to the unit where the tool began. New video or a correction
            # must never move the query onto an unrelated feature grid.
            latest = Source.capture(self.latest, self.intent)
            if (self.lost or original.change(source) > .03 or source.change(latest) > .03 or
                    now()-original.received > 6000 or now()-self.latest.at > 1200):
                return self._reject(call_id, "screen_changed_recheck")
            try:
                from .pointer import target_query
                query = target_query(ev)
                x, y = self.pointer.propose(original.overview, query, original.size,
                                            target=call["arguments"]["target"])
            except ValueError:
                self._send(omni_at=self.intent, outcome="blocked", summary="未能可靠定位目标")
                return self._reject(call_id, "pointer_unavailable")
            if original.changed_near(source, x, y) or original.changed_near(latest, x, y):
                return self._reject(call_id, "screen_changed_recheck")
            selected = {"name": "propose", "arguments": {"x": x, "y": y}}
        is_label = type(call) is dict and call.get("name") in ("click_label","propose_label")
        if is_label:
            if not self.o.get("screen_text") or not label_result:
                return self._reject(call_id, "label_unavailable")
            problem, box = label_result
            if problem:
                return self._reject(call_id, problem)
            from .screen_text import fixed_point
            try:
                xy = fixed_point(box, self.images.get(original.frame), self.images.get(source.frame),
                                 pixels(self.latest) if self.latest else None)
            except ValueError:
                return self._reject(call_id, "stale_label")
            selected = {"name": "click" if self.o["execute"] else "propose", "arguments": xy}
        if self.o.get("only_marks") and type(call) is dict and call.get("name") in ("click", "propose"):
            return self._reject(call_id, "mark_required")
        if self.o.get("marks") and type(call) is dict and call.get("name") in ("click_mark", "propose_mark"):
            from .marks import resolve
            latest = Source.capture(self.latest, self.intent) if self.latest else None
            try:
                selected = resolve(call, original, source, latest, execute=self.o["execute"])
            except ValueError:
                return self._reject(call_id, "stale_or_invalid_mark")
        try:
            action = gui.parse(selected or call, size=source.size, legacy_wire=self.legacy_wire,
                               point_tools=not selected and self.o.get("point_tools", False))
        except ValueError:
            return self._reject(call_id, "invalid_arguments")
        if action.kind == "propose" and not self.o["execute"]:
            self.log.append(dict(proposal=1, at=now(), frame=source.frame))
            message = action.message
            if is_label:
                message = "label → " + action.message
            elif selected and self.pointer is None:
                message = f"#{call['arguments']['id']} → {action.message}"
            self._send(omni_at=self.intent, proposal=message)
            return self._answer(call_id, "observation_only")
        if not self.o["execute"]:
            return self._reject(call_id, "observation_only")
        if action.kind == "voice_intent":
            if not self.await_voice:
                return self._reject(call_id, "not_listening")
            self.await_voice = False
            self.enabled = action.status == "task"
            self._answer(call_id, "accepted")
            if not self.enabled:
                self._send(omni_at=self.intent, halted=True)
            return
        if self.await_voice:
            return self._reject(call_id, "voice_intent_required")
        if self.delivery:
            return self._reject(call_id, "pending_delivery")
        if action.kind == "finish":
            if action.status == "done":
                last = self.proof
                if (not self.enabled or not last or self.lost or last.number != self.n or
                        last.source.intent != self.intent or original.acted != self.n or
                        original.captured < last.done or source.acted != self.n or
                        source.captured < last.done or source.change(last.source) <= .0002):
                    return self._reject(call_id, "cannot_confirm_effect")
            self.log.append(dict(final=1, at=now(), claimed=int(action.status == "done")))
            self.enabled = False
            self.terminal = True
            self._send(omni_at=self.intent, outcome=action.status, summary=action.message)
            self._answer(call_id, "noted")
            return
        if not self.enabled or not action.program:
            return self._reject(call_id, "not_authorized")
        latest = self.latest
        if (self.lost or latest is None or now() - latest.at > 1200 or
                now() - source.received > 3000 or source.acted != self.n or
                original.acted != self.n or original.change(source) > .03 or
                source.change(Source.capture(latest, self.intent)) > .03):
            return self._reject(call_id, "screen_changed_recheck")
        if self.repeat.blocked(action.program):
            return self._reject(call_id, "no_visible_effect_change_approach")
        self.n += 1
        print(f"o5 command={self.n} unit={self.next_unit-1} frame={source.frame} "
              f"type={action.kind} age_ms={now()-source.received:.0f}", flush=True)
        self.proof = None
        self.delivery = Delivery(call_id, self.n, source, action, now())
        self.log.append(dict(n=self.n, frame=source.frame, t_cap=source.captured,
                             first=now(), intention=self.intent,
                             marked=int(bool(selected) and not is_label), labelled=int(is_label),
                             text_action=int(action.kind == "type"),
                             pointer_action=int(action.kind != "type")))
        packet = wire.tokens([(self.n, source.frame, True, action.program)])
        self.link.send(wire.COMMAND, ACTION.pack(self.intent) + packet)

    def _handle(self, ev, label_result=None):
        typ, unit = ev.get("type"), ev.get("unit_index")
        if typ == "session.closed":
            raise ConnectionError("O5 session ended")
        if typ == "response.unit.started":
            name = ev["input_id"]
            if name not in self.inflight or type(unit) is not int or unit != self.next_unit:
                raise ValueError("unmatched O5 input")
            self.next_unit += 1
            source = self.inflight.pop(name)
            if any(e.get("event_id") == f"live-cut-{self.intent:.6f}"
                   for e in ev.get("standalone_events", ())):
                self.accepted = self.intent
            if self.accepted != source.intent:
                source.intent = 0.
            if self.pointer is not None:
                from .pointer import overview
                source.overview = overview(ev)
            self.units[unit] = source
            self.units.pop(unit-32, None)
            self.log.append(dict(unit=unit, frame=source.frame, t_cap=source.captured,
                                 intention=source.intent, lag_ms=now()-source.received))
            return
        source = self.units.get(unit)
        if typ == "response.unit.committed":
            if not source or unit != self.committed:
                raise ValueError("unmatched O5 commit")
            self.committed += 1
            self.log.append(dict(unit=unit, frame=source.frame, end=now()))
        elif typ == "response.unit.metrics":
            self.log.append(dict(unit=unit, kv=ev.get("kv_cache_length"),
                                 slices=ev.get("vision_slices"), ms=ev.get("wall_clock_ms"),
                                 cells=ev.get("live_kv_cells")))
        elif typ == "response.tool_call.begin":
            self.calls.setdefault(ev["tool_call_id"], source)
        elif typ == "response.tool_call.done":
            self._call(ev, source, label_result)
        elif typ == "response.spoken.end":
            if ev.get("reason") == "live_interrupted":
                if not source:
                    raise ValueError("unmatched interruption")
                # Keep the accepted correction and KV for subsequent units.
                # This unit only closes a previous speech turn. T2W may emit
                # its final audio after the following unit has already begun.
                source.intent = 0.
                self.response_intent = 0.
                self.log.append(dict(unit=unit, at=now(), interrupted=1))
                return
            # An observation can start with speech before the actual proposal.
            # A partial transcript or a "listen" transition is not a reply.
            if (ev.get("reason") == "turn_eos" and not self.o["execute"] and source and
                    self.intent and source.intent == self.intent == self.response_intent and
                    not self.calls and not self.restart):
                self.log.append(dict(unit=unit, at=now(), reply_end=1))
                self._send(omni_at=self.intent, reply_end=True)
                self.response_intent = 0.
        elif typ in ("response.spoken.delta", "response.spoken.delta.audio"):
            if not source or not self.intent or source.intent != self.intent or self.restart:
                return
            if text := protocol.spoken(ev):
                self.response_intent = self.intent
                self.log.append(dict(unit=unit, at=now(), spoken=1))
                self._send(omni_at=self.intent, spoken=text)
            if self.o["voice"] and ev.get("audio"):
                pcm = protocol.speech(ev)
                for off in range(0, len(pcm), BLOCK):
                    packet = PLAY.pack(self.intent, self.sequence) + pcm[off:off + BLOCK]
                    self.link.send(wire.SPEECH, packet)
                    self.sequence += 1
                self.log.append(dict(unit=unit, at=now(), sequence=self.sequence,
                                     audio_ms=len(pcm)*500/protocol.OUTPUT_RATE))

    async def _label_result(self, ev):
        """Inspect only the source pixels of a complete, authorized label call."""
        call = ev.get("call")
        if (not self.o.get("screen_text") or ev.get("type") != "response.tool_call.done" or
                ev.get("error") or type(call) is not dict or call.get("name") not in
                ("click_label", "propose_label")):
            return None
        from .screen_text import requested, find
        key = ev.get("tool_call_id")
        source = self.calls.get(key)
        if (not source or key in self.finished or self.terminal or source.intent != self.intent or
                source.frame not in self.images or self.lost or (self.o["execute"] and
                (not self.enabled or self.await_voice or self.delivery))):
            return "stale_label", None
        started = now()
        problem, box = "", None
        try:
            label = requested(call, self.o["execute"])
            box = await asyncio.to_thread(find, self.images[source.frame], label)
        except ValueError as error:
            problem = str(error) if str(error) in ("label_ambiguous", "label_missing") else "invalid_label"
        self.log.append(dict(ocr_ms=now()-started, matched=int(bool(box)), frame=source.frame))
        return problem, box

    async def _read(self, ws):
        async for message in ws:
            if self.closed or self.restart:
                return
            ev = message.json()
            label_result = await self._label_result(ev)
            if not self.closed and not self.restart:
                self._handle(ev, label_result)
        if not self.closed and not self.restart:
            raise ConnectionError("O5 connection lost")

    def _image(self, origin, frame):
        rgb = pixels(frame)
        if self.o.get("marks"):
            from .marks import gallery, label
            render = gallery if self.o.get("gallery") else label
            rgb, origin.marks = render(rgb)
        return protocol.jpeg(rgb)

    async def _write(self, ws):
        deadline = now() + 1000
        while not self.closed and not self.restart:
            self.wake.clear()
            remaining = deadline - now()
            if remaining > 0:
                try:
                    await asyncio.wait_for(self.wake.wait(), remaining/1000)
                except asyncio.TimeoutError:
                    pass
                continue
            if self.counter - self.committed >= 3 or remaining < -1500:
                raise StopRun("overloaded")
            frame = self.latest
            if self.lost or frame is None or now() - frame.at > 1200:
                raise StopRun("no_video")
            if self.delivery and now() - self.delivery.sent > 4000:
                raise StopRun("no_receipt")
            # Client audio and frame timestamps share the same monotonic clock.
            pcm = self.audio.take(frame.t + deadline - frame.at)
            origin = Source.capture(frame, self.intent)
            deadline += 1000
            image = await asyncio.to_thread(self._image, origin, frame)
            if self.restart or self.closed:
                return
            name = str(self.counter)
            if origin.intent == self.intent:
                while self.events:
                    await ws.send_json(self.events.popleft())
                    if self.restart or self.closed or origin.intent != self.intent:
                        break
            if self.restart or self.closed:
                return
            if self.o.get("screen_text"):
                # Four recent source units. Keep no pixels on disk.
                self.images[origin.frame] = pixels(frame)
                if len(self.images) > 4:
                    self.images.pop(next(iter(self.images)))
            self.inflight[name] = origin
            self.counter += 1
            await ws.send_json(protocol.append(name, pcm, image))
            if self.counter % 10 == 0:
                print(f"o5 units={self.counter} committed={self.committed} frames={frame.n+1} "
                      f"actions={self.n} gaps={self.audio.gaps} labels={len(origin.marks or {})}", flush=True)

    async def exchange(self, ws):
        self.next_unit = self.committed = 0
        self.accepted = 0.
        tasks = [asyncio.create_task(self._read(ws)), asyncio.create_task(self._write(ws))]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def run(self):
        receiver = threading.Thread(target=self._receive, daemon=True)
        receiver.start()
        try:
            async with asyncio.timeout(10):
                # A v1 client doesn't advertise its size. Also check the first
                # actual frame against v2 before allocating the model session.
                while not self.closed and (not self.ready or self.latest is None):
                    self.wake.clear()
                    await self.wake.wait()
            while not self.closed:
                if self.terminal:
                    self.wake.clear()
                    await self.wake.wait()
                    continue
                self._reset_stream()
                await self.stream()
        except (ConnectionError, asyncio.CancelledError):
            raise
        except TimeoutError:
            self._send(stuck=True, omni_stop="no_video" if self.ready and self.latest is None else "protocol")
        except Exception as exc:
            # Third-party exceptions and raw WS bodies may contain user content.
            reason = str(exc) if isinstance(exc, StopRun) else type(exc).__name__
            print(f"O5 session stopped ({reason})", flush=True)
            self._send(stuck=True, omni_stop=reason if isinstance(exc, StopRun) else 'protocol')
        finally:
            self.closed = True
            self.audio.listen(False, 0)
            self.events.clear()
            self.units.clear()
            self.inflight.clear()
            self.images.clear()
            await asyncio.to_thread(receiver.join, .5)
