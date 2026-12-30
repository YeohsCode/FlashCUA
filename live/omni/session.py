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
from .accessibility import EDITORS, focus_status
from .pacing import TypedPacer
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
    bundle: str = ""
    menu: str = ""
    field: tuple | None = None
    binding: str = ""
    retry_frame: int | None = None
    focus_confirmed: bool = False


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
        self.ax = getattr(engine, "desktop_ax", None)
        self.pointer = None
        self.zoom = bool(options.get("pointer_zoom"))
        self.icon_request = self.hover = None
        self.icon_attempts = 0
        self.last_preview = None
        self.hovered = set()
        if self.zoom and (not options.get("pointer_head") or not getattr(engine, "crop_encoder", None)):
            raise ValueError("zoom requires both the head and crop encoder")
        if options.get("pointer_head"):
            if options["execute"] and not self.zoom:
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
        self.ax_pending = None
        self.unwritten = False
        self.ax_checked = self.ax_launch = -1
        self.icon_attempts = 0
        self.hovered.clear()
        self.icon_request = self.hover = self.last_preview = None
        self.view_notice = None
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
        if self.latest is None or (self.proof and self.proof.retry_frame is not None):
            self.wake.set()
        self.latest = frame
        if self.delivery:
            self._check_delivery()

    def _cancel(self):
        self.ax_pending = None
        self.unwritten = False
        self.ax_checked = self.ax_launch = -1
        self.icon_request = self.hover = None
        self.icon_attempts = 0
        self.hovered.clear()
        self.last_preview = self.view_notice = None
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
            self.ax_pending = None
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
            if pending.action.kind == "type":
                self.unwritten = False
            status = "inspect_tooltip" if self.hover and pending.action.kind == "move" else "delivered"
            if not pending.menu:
                self._answer(pending.call, status, screen_changed=changed, needs_visual_check=True)
            self.log.append(dict(executed=pending.number, frame=frame.n, changed=int(changed),
                                 confirm_ms=frame.t-pending.done, age_ms=pending.done-pending.source.captured))
        self.delivery = None
        self.wake.set()

    def _answer(self, call_id, status, **fields):
        self.events.append(protocol.result(call_id, dict(status=status, **fields)))

    def _reject(self, call_id, reason):
        self.log.append(dict(rejected=1, at=now()))
        print(f"o5 rejected={reason} unit={self.next_unit-1}", flush=True)
        if self.zoom and self.icon_request and reason in (
                "wait_for_icon_sheet", "select_editable_field_first", "stale_icon"):
            # A tool can start decoding before the first enlarged frame
            # arrives. Never apply its index to a later gallery.
            self.view_notice = None
            return self._answer(call_id, reason, app=self.icon_request, next_tool="hover_icon")
        self._answer(call_id, reason)

    def _request_icons(self, call_id):
        if self.icon_attempts >= 8:
            raise StopRun("target_not_found")
        self.icon_attempts += 1
        print(f"o5 icon_sheet attempt={self.icon_attempts}", flush=True)
        return self._answer(call_id, "icon_sheet", app=self.icon_request, next_tool="hover_icon",
                            instruction="等待放大图，看到图标下方的编号后才能选择。找不到则报告受阻。")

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
        call = ev.get("call")
        # A failed attempt to move to a different control must not leave
        # permission to type into the previous editor (including visual hits).
        if self.ax and self.proof and (ev.get("error") or type(call) is not dict or
                call.get("name") not in ("type_text", "finish", "voice_intent")):
            self.proof.field = None
            self.proof.binding = ""
        if ev.get("error"):
            return self._reject(call_id, gui.parse_failure(ev["error"]))
        selected = None
        other = (self.zoom and self.o["execute"] and type(call) is dict and
                 call.get("name") in ("finish", "voice_intent", "type_text"))
        if self.ax and type(call) is dict and call.get("name") == "type_text":
            self.unwritten = True
            if label_result and label_result[0] == "verified_post_click":
                if label_result[1] is not self.proof or self.delivery:
                    return self._reject(call_id, "focus_changed")
                # The text arguments finished on a fresh, confirmed view.
                # No pointer coordinate from the earlier unit is reused.
                original = source
                print("o5 type_after_click=1", flush=True)
        if (self.hover and not other and (self.delivery or not self.proof or original.marks or
                original.acted != self.n or source.acted != self.n)):
            return self._reject(call_id, "wait_for_post_hover_frame")
        ax_hit = None
        if self.ax and type(call) is dict and call.get("name") in ("click", "propose"):
            if not label_result:
                return self._reject(call_id, "named_control_required")
            if label_result[0] == "visual_point":
                call = {"name": call["name"], "arguments": label_result[1]}
        if self.proof and getattr(self.proof, "menu", ""):
            if (type(call) is dict and call.get("name") == "finish" and
                    type(call.get("arguments")) is dict and call["arguments"].get("status") == "stopped"):
                self._cancel()
                return self._answer(call_id, "stopped")
            return self._reject(call_id, "wait_for_menu")
        if self.ax and self.ax_pending and (type(call) is not dict or call.get("name") not in ("finish", "voice_intent")):
            return self._reject(call_id, "wait_for_application")
        if self.ax and label_result and label_result[0].startswith("ax_"):
            if label_result[0] != "ax_hit":
                if label_result[0] == "ax_stale_frame":
                    print(f"o5 rejected=ax_stale_frame unit={self.next_unit-1}", flush=True)
                    self.log.append(dict(rejected=1, at=now()))
                    return self._answer(call_id, "ax_stale_frame",
                                        instruction="输入开始于点击之前，未写入。请看新画面，焦点正确时重新输入。")
                if label_result[0] == "ax_not_editable":
                    reason = label_result[1]
                    self.log.append(dict(rejected=1, at=now()))
                    print(f"o5 rejected=ax_not_editable reason={reason} unit={self.next_unit-1}", flush=True)
                    if reason == "single_line":
                        return self._answer(call_id, "ax_not_editable", reason=reason,
                                            instruction="单行编辑框不接受换行。整段未输入。")
                    return self._answer(call_id, "ax_not_editable", reason=reason,
                                        instruction="正文未输入。先在新画面中选择正确的编辑区，确认进入编辑后再输入。")
                if label_result[0] not in ("ax_not_ready", "ax_stale_frame"):
                    self.icon_attempts += 1
                    if self.icon_attempts >= 8:
                        raise StopRun("target_not_found")
                if label_result[0] in ("ax_already_front", "ax_protected", "ax_unverified") and label_result[1]:
                    self.log.append(dict(rejected=1, at=now()))
                    print(f"o5 rejected={label_result[0]} choices={len(label_result[1])}", flush=True)
                    return self._answer(call_id, label_result[0], visible=label_result[1], next_tool="propose_target",
                                        instruction="target 请逐字复制一个允许的控件名称，不能译写。系统可展开所属菜单。")
                return self._reject(call_id, label_result[0])
            if (self.lost or self.delivery or original.acted != self.n or source.acted != self.n or
                    now()-original.received > 6000 or now()-self.latest.at > 1200 or
                    original.change(source) > .03 or source.change(Source.capture(self.latest, self.intent)) > .03):
                return self._reject(call_id, "screen_changed_recheck")
            from .screen_text import fixed_point
            ax_hit = label_result[1]
            try:
                xy = fixed_point(ax_hit.box, self.images.get(original.frame), self.images.get(source.frame),
                                 pixels(self.latest))
            except ValueError:
                return self._reject(call_id, "stale_ax_target")
            selected = {"name": "click" if self.o["execute"] else "propose", "arguments": xy}
        elif self.zoom and self.o["execute"] and type(call) is dict and call.get("name") == "find_app":
            if not self.enabled or self.await_voice or self.delivery:
                return self._reject(call_id, "not_authorized")
            args = call.get("arguments")
            if (set(call) != {"name", "arguments"} or type(args) is not dict or set(args) != {"name"}
                    or type(args["name"]) is not str or not args["name"].strip() or
                    not args["name"].isprintable() or len(args["name"]) > 96):
                return self._reject(call_id, "invalid_app_name")
            app = args["name"].strip()
            if self.icon_request and self.icon_request != app:
                return self._reject(call_id, "icon_request_pending")
            self.hover = None
            if not self.icon_request:
                self._send(omni_at=self.intent, spoken=f" 〔查找应用 {app}〕")
            self.icon_request = app
            return self._request_icons(call_id)
        hover = (self.zoom and self.o["execute"] and type(call) is dict and call.get("name") == "hover_icon")
        if (self.zoom and self.icon_request and original.marks and type(call) is dict and
                call.get("name") == "propose_target"):
            from .pointer import target_query
            try:
                target_query(ev)
            except ValueError:
                return self._reject(call_id, "invalid_target")
            key = call["arguments"]["target"].strip()
            if key.isascii() and key.isdecimal() and len(key) <= 3:
                hover = True
                call = {"name": "hover_icon", "arguments": {"id": int(key)}}
        if hover:
            if not self.icon_request:
                return self._reject(call_id, "request_icon_by_name_first")
            if not original.marks or not source.marks:
                return self._reject(call_id, "wait_for_icon_sheet")
            if (original.icon_target != self.icon_request or source.icon_target != self.icon_request
                    or now()-original.received > 6000):
                return self._reject(call_id, "stale_icon")
            try:
                from .marks import resolve
                proposed = resolve(dict(call, name="click_mark"), original, source,
                                   Source.capture(self.latest, self.intent), execute=True)
                selected = dict(proposed, name="move")
                at = selected["arguments"]
                if any(abs(at["x"]-x)+abs(at["y"]-y) < 5 for x,y in self.hovered):
                    self.icon_attempts += 1
                    if self.icon_attempts > 8:
                        raise StopRun("target_not_found")
                    return self._reject(call_id, "already_inspected_choose_another_icon")
            except ValueError:
                return self._reject(call_id, "stale_icon")
        elif not ax_hit and self.pointer is not None and not other:
            # Bind to the unit where the tool began. New video or a correction
            # must never move the query onto an unrelated feature grid.
            latest = Source.capture(self.latest, self.intent)
            if (self.lost or original.change(source) > .03 or source.change(latest) > .03 or
                    now()-original.received > 6000 or now()-self.latest.at > 1200):
                return self._reject(call_id, "screen_changed_recheck")
            try:
                from .pointer import target_query
                query = target_query(ev)
                if self.zoom:
                    from .screen_text import fixed_point
                    if not label_result or label_result[0]:
                        raise ValueError("no_verified_point")
                    x, y, box = label_result[1]
                    fixed_point(box, self.images.get(original.frame), self.images.get(source.frame),
                                pixels(self.latest))
                else:
                    x, y = self.pointer.propose(original.overview, query, original.size,
                                                target=call["arguments"]["target"])
            except ValueError:
                if not self.o["execute"]:
                    self._send(omni_at=self.intent, outcome="blocked", summary="未能可靠定位目标")
                problem = label_result[0] if self.zoom and label_result else ""
                if self.zoom and self.o["execute"] and self.enabled and not self.await_voice and not self.delivery:
                    if problem == "hover_unverified" and self.hover:
                        self.icon_request, self.hover = self.hover[0], None
                    if problem in ("icon_sheet", "hover_unverified") and self.icon_request:
                        return self._request_icons(call_id)
                    if problem == "label_missing":
                        self.icon_attempts += 1
                        if self.icon_attempts >= 8:
                            raise StopRun("target_not_found")
                        return self._answer(call_id, "label_missing",
                                            instruction="画面中没有该文字。若需切换应用，调用 find_app 指定应用名。")
                return self._reject(call_id, problem or "pointer_unavailable")
            if original.changed_near(source, x, y) or original.changed_near(latest, x, y):
                return self._reject(call_id, "screen_changed_recheck")
            selected = {"name": "click" if self.o["execute"] else "propose", "arguments": {"x": x, "y": y}}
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
            if ax_hit:
                message = f"{ax_hit.role} → {action.message}"
            elif is_label:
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
            if self.unwritten and action.status in ("done", "answer"):
                return self._reject(call_id, "text_not_delivered")
            if action.status == "done":
                last = self.proof
                if (not self.enabled or not last or self.lost or last.number != self.n or self.ax_launch == self.n or
                        ((self.zoom or self.ax) and (last.action.kind == "move" or self.icon_request)) or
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
        if (self.ax and self.ax.protected is True and not selected and action.kind not in ("type", "finish", "voice_intent")):
            return self._reject(call_id, "named_control_required")
        if action.kind == "type" and self.ax_launch == self.n:
            return self._reject(call_id, "select_editable_field_first")
        if self.zoom and action.kind == "type" and (self.icon_request or not self.proof or self.proof.source.intent != self.intent
                                                    or self.proof.action.kind == "move"):
            return self._reject(call_id, "select_editable_field_first")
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
        tooltip_click = self.zoom and not hover and self.hover is not None
        if self.zoom:
            if not hover:
                self.icon_attempts = 0
                self.hovered.clear()
                self.hover = None
            else:
                point = (selected["arguments"]["x"], selected["arguments"]["y"])
                self.hovered.add(point)
                self._send(omni_at=self.intent, spoken=f" 〔悬停 #{call['arguments']['id']}〕")
                self.last_preview = None
                self.hover = (self.icon_request, point)
            self.icon_request = None
        name = call["arguments"].get("target", call["arguments"].get("name", "")) if ax_hit else ""
        if ax_hit:
            role = "展开菜单" if ax_hit.parent else ax_hit.role
            self._send(omni_at=self.intent, spoken=f" 〔{role} · {name[:36]}〕")
        if action.kind == "type":
            # Diagnostics only. Never emit the model's text or the field name.
            body = call["arguments"]["text"]
            repeated = any(len(line) > 1 and line == line[:len(line)//2]*2 for line in body.splitlines())
            print(f"o5 text_length={len(body)} lines={body.count(chr(10))+1} repeated_line={int(repeated)}", flush=True)
        self._dispatch(call_id, source, action, ax_hit, name if ax_hit and ax_hit.parent else "",
                       bool(selected), is_label, hover, tooltip_click)
        if self.ax and not ax_hit and not tooltip_click and action.kind in ("click", "double"):
            at = (selected or call)["arguments"]
            self.delivery.field = (at["x"], at["y"], 1, 1)

    def _dispatch(self, call_id, source, action, ax_hit=None, menu="", selected=True,
                  is_label=False, hover=False, tooltip_click=False):
        self.n += 1
        print(f"o5 command={self.n} unit={self.next_unit-1} frame={source.frame} "
              f"type={action.kind} age_ms={now()-source.received:.0f}", flush=True)
        prior = self.proof
        self.proof = None
        self.delivery = Delivery(call_id, self.n, source, action, now(), bundle=ax_hit.bundle if ax_hit else "", menu=menu)
        if self.ax and prior and action.kind == "type":
            self.delivery.bundle, self.delivery.field = prior.bundle, prior.field
            self.delivery.binding = prior.binding
        if ax_hit:
            self.icon_attempts = 0
            if ax_hit.role == "AXLayoutItem" or ax_hit.role in EDITORS:
                self.delivery.field = ax_hit.box
                self.delivery.binding = ax_hit.binding
            if ax_hit.role == "AXDockItem":
                self.ax_pending = ax_hit.bundle
                self.ax_launch = self.n
        self.log.append(dict(n=self.n, frame=source.frame, t_cap=source.captured,
                             first=now(), intention=self.intent,
                             ax=int(bool(ax_hit)), marked=int(bool(selected) and not ax_hit and not is_label and not self.zoom),
                             refined=int(bool(selected) and self.zoom and not ax_hit and not hover and not tooltip_click),
                             tip_click=int(tooltip_click), labelled=int(is_label),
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
            self.wake.set()
            self.log.append(dict(unit=unit, frame=source.frame, end=now()))
        elif typ == "response.unit.metrics":
            self.log.append(dict(unit=unit, kv=ev.get("kv_cache_length"),
                                 slices=ev.get("vision_slices"), ms=ev.get("wall_clock_ms"),
                                 cells=ev.get("live_kv_cells"), queue_ms=ev.get("queue_wait_ms"),
                                 prefill_ms=ev.get("prefill_submit_ms"), generate_ms=ev.get("generate_ms"),
                                 non_spoken_steps=ev.get("non_spoken_steps")))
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

    async def _ax_result(self, ev):
        call = ev["call"]
        name = call.get("name")
        visual = name == ("click" if self.o["execute"] else "propose") and not self.zoom
        if (not visual and name not in ("find_app", "propose_target", "type_text") or self.hover or self.icon_request
                or (not visual and name != "propose_target" and not self.o["execute"])):
            return None
        key = ev.get("tool_call_id")
        original = self.calls.get(key)
        if (not original or self.terminal or self.lost or self.delivery or
                (self.proof and self.proof.menu) or original.intent != self.intent or
                original.marks or key in self.finished or self.ax_pending or
                (self.o["execute"] and (not self.enabled or self.await_voice))):
            return "ax_not_ready", None
        if name == "type_text":
            if not self.proof or not self.proof.field:
                return "ax_not_editable", "no_field_click"
            proof = self.proof
            # FC can begin the next tool within the click's decode unit.
            # Only literal text can continue across that *one* boundary.
            # Require the completed call to observe the click on a later unit,
            # with positive focus feedback and another live destination check.
            early = original.acted != self.n or original.captured < getattr(proof, "done", 0)
            if early:
                current = self.units.get(ev.get("unit_index"))
                if (current is None or original is not getattr(proof, "source", None)
                        or proof.action.kind != "click" or self.ax_checked != proof.number
                        or proof.number != self.n or original.acted != self.n-1
                        or current.intent != self.intent or current.acted != proof.number
                        or current.captured < proof.done or current.frame <= original.frame
                        or not proof.focus_confirmed or now()-proof.sent > 6000):
                    return "ax_stale_frame", None
            # Acknowledged delivery does not establish text focus. Check again
            # immediately before input, even after a positive view update.
            started = now()
            state = await asyncio.to_thread(self.ax.read, "state", getattr(proof, "binding", ""))
            if self.proof is not proof or original.intent != self.intent or self.lost:
                return "ax_not_ready", None
            status = self._focus(proof, state, original.size, started)
            if status != "ready":
                return "ax_not_editable", status
            args = call.get("arguments")
            text = args.get("text") if isinstance(args, dict) else None
            # Live implements line breaks with Return. In a single-line
            # control this can submit the form or move focus mid-delivery.
            if state["focus"] in ("AXTextField", "AXComboBox") and isinstance(text, str) and "\n" in text:
                return "ax_not_editable", "single_line"
            return ("verified_post_click", proof) if early else None
        field = "name" if name == "find_app" else "target"
        args = call.get("arguments")
        fields = {field, "x", "y"} if visual else {field}
        if (set(call) != {"name", "arguments"} or type(args) is not dict or set(args) != fields or
                type(args[field]) is not str or not args[field].strip() or
                not args[field].isprintable() or len(args[field]) > 96):
            return "ax_invalid_query", None
        op = "dock" if name == "find_app" else "control"
        start = now()
        try:
            hit = await asyncio.to_thread(self.ax.locate, op, args[field].strip(), original.size)
        except ValueError as error:
            status = str(error)
            reason = status if status in ("ax_unverified", "ax_ambiguous", "ax_already_front",
                    "ax_outside_scope", "ax_protected", "ax_obscured", "ax_outside_display") else "ax_error"
            if reason in ("ax_protected", "ax_unverified", "ax_already_front"):
                info = await asyncio.to_thread(self.ax.read, "names")
                if original.intent == self.intent and info["status"] == "ok":
                    if self.last_preview != args[field]:
                        self.last_preview = args[field]
                        self._send(omni_at=self.intent, spoken=f" 〔未执行 · {args[field][:28]}〕")
                    return reason, info.get("permitted") or info["names"]
            return reason, None
        print(f"o5 ax={op} matched={int(hit is not None)} ms={now()-start:.0f}", flush=True)
        if hit is None:
            # Use the existing visual pipeline only for an absent AX match.
            if visual and not self.ax.protected:
                return "visual_point", dict(x=args["x"], y=args["y"])
            return None if self.zoom else ("ax_missing", None)
        if hit.parent and not self.o["execute"]:
            return "ax_not_visible", None
        return "ax_hit", hit

    async def _opened_menu(self, proof, origin):
        """Complete the *same* named call only on a verified, newly opened menu."""
        from .screen_text import fixed_point
        if (not self.enabled or self.await_voice or self.lost or self.closed or self.terminal or
                self.intent != proof.source.intent or origin.captured < proof.done):
            return
        try:
            hit = await asyncio.to_thread(self.ax.locate, "control", proof.menu, origin.size)
        except ValueError:
            hit = None
        if (self.proof is not proof or self.intent != proof.source.intent or self.n != proof.number
                or self.await_voice or self.delivery or self.terminal or not self.enabled or self.closed or self.lost):
            return
        if now()-proof.sent > 4000:
            raise StopRun("menu_not_confirmed")
        latest = self.latest
        if (not hit or hit.role != "AXMenuItem" or hit.parent or hit.bundle != proof.bundle
                or not proof.source.changed_near(origin, *hit.box[:2]) or latest is None
                or latest.acted != proof.number or now()-latest.at > 1200 or now()-origin.received > 1500):
            return
        start = origin.thumbnail
        current = Source.capture(latest, self.intent)
        if (origin.change(current) > .03 or origin.changed_near(current, *hit.box[:2])):
            return
        x, y, w, h = hit.box
        try:
            fixed_point((x//4, y//4, max(1, w//4), max(1, h//4)), start, start, current.thumbnail)
        except ValueError:
            return
        click = gui.parse(dict(name="click", arguments=dict(x=x, y=y)), size=origin.size, legacy_wire=self.legacy_wire)
        if self.repeat.blocked(click.program) or now()-proof.sent > 4000:
            raise StopRun("menu_not_confirmed")
        self._send(omni_at=self.intent, spoken=f" 〔AXMenuItem · {proof.menu[:36]}〕")
        self._dispatch(proof.call, origin, click, hit)

    def _focus(self, proof, state, size, started):
        status = focus_status(state, size, proof.field, proof.bundle, getattr(proof, "binding", ""))
        elapsed = now() - started
        self.log.append(dict(focus_ms=elapsed, focus_ok=int(status == "ready")))
        role = state.get("focus", "")
        if role not in EDITORS and role not in ("AXScrollArea", "AXLayoutItem", "AXWindow", "AXButton"):
            role = "other"
        print(f"o5 focus={status} role={role} ms={elapsed:.0f}", flush=True)
        return status

    async def _ax_feedback(self, origin):
        proof = self.proof
        observe = not self.o["execute"]
        if (self.ax and not proof and (self.enabled or observe) and not self.delivery and self.ax_checked < 0
                and self.intent and not self.terminal and self.n == 0):
            state = await asyncio.to_thread(self.ax.read, "names")
            if origin.intent != self.intent or not (self.enabled or observe) or self.closed or self.terminal or self.delivery:
                return
            self.ax_checked = 0
            if state["status"] == "ok":
                note = "界面反馈，当前可见控件名称：" + json.dumps(state["names"], ensure_ascii=False)
                if state["protected"]:
                    note += "。原有文档受保护。当前可通过 propose_target 选择的应用命令（会自动展开菜单）：" + json.dumps(
                        state.get("permitted", []), ensure_ascii=False)
                self.events.append(protocol.standalone(f"live-ax-{self.intent:.6f}-start", note))
            return
        if (not self.ax or not proof or proof.number != origin.acted or proof.number != self.n or
                proof.source.intent != self.intent or self.delivery or proof.action.kind == "move" or
                self.ax_checked == proof.number or self.terminal or not self.enabled):
            return
        if proof.menu:
            return await self._opened_menu(proof, origin)
        pending = self.ax_pending
        # A target's controls were already presented before the click. Query
        # its keyboard destination without traversing the entire window again.
        if proof.field:
            started = now()
            state = await asyncio.to_thread(self.ax.read, "state", getattr(proof, "binding", ""))
            if (self.proof is not proof or origin.intent != self.intent or self.lost or
                    self.terminal or self.closed or not self.enabled):
                return
            status = self._focus(proof, state, origin.size, started)
            if (proof.action.kind != "type" and status in ("not_editing", "wrong_editor")
                    and proof.retry_frame is None):
                # Selection can precede insertion focus. Recheck once on the
                # next Live frame, without sleeping or replaying an action.
                proof.retry_frame = origin.frame
                return True
            proof.retry_frame = None
            proof.focus_confirmed = status == "ready"
            self.ax_checked = proof.number
            if proof.action.kind == "type":
                note = "已投递输入，请在新画面核对实际内容和位置，不要重复输入。"
            elif status == "ready":
                note = "所选编辑区已取得输入焦点。需要填写时调用 type_text。"
            else:
                note = "所选区域尚未确认可编辑，请核对焦点和新画面。"
            self.events.append(protocol.standalone(f"live-ax-{self.intent:.6f}-{proof.number}", note))
            return
        state = await asyncio.to_thread(self.ax.read, "names", "",
                                        pending or proof.bundle)
        if (self.proof is not proof or self.n != proof.number or origin.intent != self.intent or
                self.lost or self.terminal or self.closed or not self.enabled):
            return
        changed = proof.source.change(origin) > .0002
        if pending and (state["status"] != "ok" or not changed):
            if now()-proof.sent > 5000:
                raise StopRun("application_not_confirmed")
            return
        self.ax_checked = proof.number
        if state["status"] != "ok":
            return
        protected = state["protected"]
        print(f"o5 ax_effect={proof.number} activated={int(bool(pending))} "
              f"changed={int(changed)} window={int(state['window'])} protected={int(protected)}", flush=True)
        if pending:
            self.ax_pending = None
            self._send(omni_at=self.intent, spoken=" 〔已核实应用前台〕")
        if protected:
            self._send(omni_at=self.intent, spoken=" 〔原有窗口已保护〕")
            # Only a verified app menu outside the existing window can be used.
        info = dict(foreground_confirmed=bool(pending), protected=protected, window=state["window"], focus=state["focus"],
                    screen_changed=changed, controls=state.get("names", []))
        names = state.get("names", [])
        print(f"o5 ax_visible={len(names)}", flush=True)
        note = "界面反馈，请结合新画面核对结果。"
        if protected:
            note += "原有窗口受保护。可用 propose_target 请求应用命令：" + json.dumps(
                state.get("permitted", []), ensure_ascii=False)
        self.events.append(protocol.standalone(f"live-ax-{self.intent:.6f}-{proof.number}",
                            note + json.dumps(info, ensure_ascii=False)))

    async def _label_result(self, ev):
        """Inspect only the source pixels of a complete, authorized label call."""
        call = ev.get("call")
        if (ev.get("type") != "response.tool_call.done" or ev.get("error") or type(call) is not dict):
            return None
        if self.ax:
            result = await self._ax_result(ev)
            if result is not None:
                return result
        if self.zoom:
            if call.get("name") != "propose_target":
                return None
        elif not self.o.get("screen_text") or call.get("name") not in ("click_label", "propose_label"):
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
            if self.zoom:
                from .pointer import target_query
                from .zoom import locate
                query = target_query(ev)
                name = call["arguments"]["target"]
                if self.o["execute"] and not self.icon_request and name != self.last_preview:
                    # This text is local panel feedback only. Keep trace/log entries content-free.
                    self.last_preview = name
                    self._send(omni_at=self.intent, spoken=f" 〔目标 {name[:48]}〕")
                if self.hover and (source.marks or source.acted != self.n):
                    return "stale_label", None
                if self.icon_request or source.marks:
                    return "icon_sheet", None
                if self.hover:
                    from .zoom import tooltip
                    if not self.proof or self.proof.action.kind != "move" or source.acted != self.proof.number:
                        return "stale_label", None
                    try:
                        box = await asyncio.to_thread(tooltip, self.images[source.frame], self.proof.source,
                                                      self.hover[1], self.hover[0], name)
                    except ValueError as error:
                        status = str(error)
                        if status in ("label_missing", "label_ambiguous", "hover_name_changed",
                                      "no_new_tip", "hover_too_far"):
                            print(f"o5 tip={status}", flush=True)
                        return "hover_unverified", None
                else:
                    box = await asyncio.to_thread(locate, self.pointer, self.engine.crop_encoder,
                                                  self.images[source.frame], source.overview, query, name,
                                                  verify_text=self.o.get("zoom_text", False))
            else:
                label = requested(call, self.o["execute"])
                box = await asyncio.to_thread(find, self.images[source.frame], label)
        except ValueError as error:
            known = ("label_ambiguous", "label_missing", "pointer_disagrees")
            problem = str(error) if str(error) in known else "invalid_label"
        elapsed = now()-started
        if self.zoom:
            print(f"o5 zoom_ms={elapsed:.0f} matched={int(bool(box))}", flush=True)
            self.log.append(dict(zoom_ms=elapsed, matched=int(bool(box)), frame=source.frame))
        else:
            self.log.append(dict(ocr_ms=elapsed, matched=int(bool(box)), frame=source.frame))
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
        if self.zoom and self.icon_request and origin.intent == self.intent:
            from .icon_strip import sheet
            origin.icon_target = self.icon_request
            rgb, origin.marks = sheet(rgb)
            # When finding a tiny icon, dedicate one visual unit to the enlarged
            # choices. Source geometry remains the unmodified Live frame.
            if origin.marks:
                rgb = rgb[frame.h:]
        elif self.o.get("marks"):
            from .marks import gallery, label
            render = gallery if self.o.get("gallery") else label
            rgb, origin.marks = render(rgb)
        return protocol.jpeg(rgb)

    async def _view_feedback(self, origin, frame):
        """Describe a view transition in the same FC context, without a user turn."""
        if not self.zoom:
            return
        if origin.marks is not None:
            if not origin.marks:
                raise StopRun("target_not_found")
            if not self.icon_request or origin.icon_target != self.icon_request:
                return
            mode = ("icons", self.n, self.icon_request, self.icon_attempts//3)
            app = json.dumps(self.icon_request, ensure_ascii=False)
            note = (f"界面反馈：现在只显示图标放大图。请在图中找应用 {app} 的图标。"
                    f"看图标下面的黄色编号（1 到 {len(origin.marks)}），"
                    "仅调用 hover_icon，参数 id 填看到的编号。还没打开应用，不能输入正文。")
        elif self.hover and self.proof and origin.acted == self.n:
            mode = ("tip", self.n)
            if self.view_notice == mode:
                return
            from .zoom import tooltip
            hover = self.hover
            try:
                await asyncio.to_thread(tooltip, pixels(frame), self.proof.source,
                                        hover[1], hover[0], hover[0])
                match = True
            except ValueError:
                match = False
            if (self.hover != hover or self.n != origin.acted or self.intent != origin.intent or
                    not self.enabled or self.terminal or self.closed or self.lost):
                return
            note = ("界面反馈：新出现的提示与所选应用名完全匹配。请用 propose_target 填入该应用名来单击图标。"
                    if match else "界面反馈：未识别出匹配提示。请核对悬停结果。若不匹配，重新调用 find_app。")
            print(f"o5 new_tip_match={int(match)}", flush=True)
            self._send(omni_at=self.intent, spoken=" 〔提示匹配〕" if match else " 〔提示未确认〕")
        else:
            return
        if self.view_notice != mode:
            self.view_notice = mode
            print(f"o5 view={mode[0]} candidates={len(origin.marks or {})}", flush=True)
            self.events.append(protocol.standalone(f"live-view-{self.intent:.6f}-{self.counter}", note))

    async def _write(self, ws):
        start = now()
        deadline = start + 1000
        # With no microphone, sample the continuous Live stream only as fast
        # as the decoder can consume it. Voice must keep its PCM clock.
        pace = None if self.o["voice"] else TypedPacer(start)
        while not self.closed and not self.restart:
            self.wake.clear()
            current = now()
            if self.delivery and current - self.delivery.sent > 4000:
                raise StopRun("no_receipt")
            pending = self.counter - self.committed
            try:
                remaining = (pace.wait_ms(current, pending, blocked=bool(self.delivery))
                             if pace else deadline - current)
            except TimeoutError:
                raise StopRun("overloaded") from None
            if remaining > 0:
                try:
                    await asyncio.wait_for(self.wake.wait(), remaining/1000)
                except asyncio.TimeoutError:
                    pass
                continue
            if not pace and (pending >= 3 or remaining < -1500):
                raise StopRun("overloaded")
            frame = self.latest
            if self.lost or frame is None or now() - frame.at > 1200:
                raise StopRun("no_video")
            # Client audio and frame timestamps share the same monotonic clock.
            pcm = protocol.SILENCE
            if not pace:
                pcm = self.audio.take(frame.t + deadline - frame.at)
                deadline += 1000
            sampled_action = self.n
            origin = Source.capture(frame, self.intent)
            image = await asyncio.to_thread(self._image, origin, frame)
            if self.restart or self.closed:
                return
            name = str(self.counter)
            if origin.intent == self.intent:
                retry_focus = await self._ax_feedback(origin)
                if retry_focus and pace:
                    if self.latest is frame and not self.closed and not self.restart:
                        try:
                            await asyncio.wait_for(self.wake.wait(), TypedPacer.MAX_FRAME_AGE_MS/1000)
                        except asyncio.TimeoutError:
                            raise StopRun("no_video") from None
                    continue
                await self._view_feedback(origin, frame)
                if self.restart or self.closed:
                    return
                while self.events and origin.intent == self.intent:
                    await ws.send_json(self.events.popleft())
                    if self.restart or self.closed or origin.intent != self.intent:
                        break
            if self.restart or self.closed:
                return
            if pace and (self.delivery or sampled_action != self.n or origin.intent != self.intent or
                         not pace.fresh(now(), frame.at) or self.lost):
                # AX feedback may itself have sent a verified menu click.
                # Don't consume an ID or replay this view after a slow lookup.
                continue
            if self.o.get("screen_text") or self.zoom or self.ax:
                # Four recent source units. Keep no pixels on disk.
                self.images[origin.frame] = pixels(frame)
                if len(self.images) > 4:
                    self.images.pop(next(iter(self.images)))
            self.inflight[name] = origin
            self.counter += 1
            if pace:
                pace.sent(now())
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
