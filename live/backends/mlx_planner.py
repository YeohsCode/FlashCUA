"""Minimal Planner -> Executor hierarchy for local Qwen4 MLX sessions.

Uses the single loaded MLX engine for both roles:
- Planner (effort="low", grammar=False, isolated KV cache): decomposes the user
  goal into short verifiable GUI steps, inspects the latest screenshot after
  each step (or step budget), and decides continue / retry / replan / done.
- Executor (effort="off", full RIL grammar): runs each short atomic step on a
  fresh, compact context (~3 s/turn) with a generic no-change repeat warning.

Enabled only when options["planner"] is truthy; default mlx.Session is unchanged.
"""

import asyncio
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import session
import wire
from . import Delta, mlx
from .cdp import CDPClient, DEFAULT_CDP_URL, is_safe_nav_url, normalize_url_candidate

MAX_STEPS = 8
MAX_STEP_TURNS = 16
MAX_STEP_RETRIES = 2
MAX_REPLANS = 6
MAX_PLANNER_TOKENS = 1024
MAX_ACTION_DIGEST = 8
REPEAT_DISTANCE = 8
EARLY_VERIFY_REPEATS = 4
EARLY_VERIFY_SAME_ACTION = 5
EARLY_VERIFY_OOB = 3
# Default protected bundles: prevent Executor from typing or pressing Enter
# into AI assistants, IDEs, terminals, or sensitive system surfaces.
DEFAULT_BLOCKED_PREFIXES = (
    "com.openai.",
    "com.google.antigravity",
    "ai.opencode.",
    "com.todesktop.230313mzl4w4u92",  # Cursor
    "com.microsoft.vscode",
    "dev.zed.zed",
    "com.apple.dt.xcode",
    "com.jetbrains.",
    "com.apple.terminal",
    "com.googlecode.iterm2",
    "dev.warp.warp",
    "com.mitchellh.ghostty",
    "com.apple.scripteditor2",
    "com.apple.systempreferences",
    "com.apple.keychainaccess",
)


def _frontmost_bundle():
    """Return the active macOS bundle identifier using read-only lsappinfo."""
    try:
        front = subprocess.run(
            ["/usr/bin/lsappinfo", "front"],
            capture_output=True, text=True, timeout=0.5, check=False,
        ).stdout.strip()
        if not front:
            return None
        info = subprocess.run(
            ["/usr/bin/lsappinfo", "info", "-only", "bundleid", "-app", front],
            capture_output=True, text=True, timeout=0.5, check=False,
        ).stdout
        m = re.search(r'"CFBundleIdentifier"="([^"]+)"', info)
        return m.group(1).lower() if m else None
    except (OSError, subprocess.SubprocessError):
        return None


def _is_blocked_action(program, bundle, blocked_prefixes):
    """Block text/non-navigation keys directed at protected foreground apps."""
    if not bundle or not any(bundle.startswith(p) for p in blocked_prefixes):
        return False
    body = program.partition("«")[2].rpartition("»")[0].strip()
    op, sep, args = body.partition("!")
    if not sep:
        return False
    if op == "type":
        return True
    if op in ("key", "keydown"):
        norm = re.sub(r"\s+", "", args.lower())
        if norm in ("cmd,space", "command,space", "cmd,tab", "command,tab"):
            return False
        return True
    return False


def _close_json_stack(raw):
    """Append missing closing brackets/braces outside JSON strings (at most 2)."""
    stack = []
    in_str = False
    esc = False
    for ch in raw:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack and stack[-1] == ch:
            stack.pop()
    if in_str or not (1 <= len(stack) <= 2):
        return None
    return raw.rstrip().rstrip(",") + "".join(reversed(stack))


def _extract_json(text):
    """Return the first JSON object emitted after </think>, repairing up to 2 missing closing delimiters."""
    body = text.rpartition("</think>")[2].strip() if "</think>" in text else text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?)(?:```|$)", body, re.DOTALL)
    candidates = [fenced.group(1).strip()] if fenced else []
    start = body.find("{")
    if start != -1:
        end = body.rfind("}")
        if end > start:
            candidates.append(body[start:end + 1])
        candidates.append(body[start:].strip())
    for raw in candidates:
        attempts = [raw]
        if raw.startswith("{"):
            repaired = _close_json_stack(raw)
            if repaired:
                attempts.append(repaired)
        for item in attempts:
            try:
                data = json.loads(item)
            except ValueError:
                continue
            if isinstance(data, dict):
                return data
    return None


def _action_signature(program):
    """Normalize one RIL program into a coarse key for repeat detection."""
    body = program.partition("«")[2].rpartition("»")[0].strip()
    op, sep, args = body.partition("!")
    if not sep or op in ("noop", "done", "fail", "answer", "pause"):
        return None
    if op in ("click", "right", "middle", "double", "triple", "move"):
        nums = re.findall(r"-?\d+", args)
        if len(nums) >= 2:
            return (op, int(nums[0]), int(nums[1]))
    return (op, args.strip())


def _same_action(prev, curr):
    if prev is None or curr is None or prev[0] != curr[0]:
        return False
    if len(prev) == 3 and len(curr) == 3:
        return abs(prev[1] - curr[1]) <= REPEAT_DISTANCE and abs(prev[2] - curr[2]) <= REPEAT_DISTANCE
    return prev == curr


def _summarize_action(program):
    body = program.partition("«")[2].rpartition("»")[0].strip()
    return body[:100]


def _out_of_bounds_point(program, units):
    """Return the first (x, y) pair outside 0..units, or None."""
    if not units or len(units) != 2:
        return None
    body = program.partition("«")[2].rpartition("»")[0].strip()
    op, sep, args = body.partition("!")
    if not sep or op not in ("click", "right", "middle", "double", "triple", "move", "drag"):
        return None
    nums = [int(n) for n in re.findall(r"-?\d+", args)]
    limit_x, limit_y = int(units[0]), int(units[1])
    for i in range(0, len(nums) - 1, 2):
        x, y = nums[i], nums[i + 1]
        if not (0 <= x <= limit_x and 0 <= y <= limit_y):
            return (x, y)
    return None


def _parse_plan_steps(raw_steps):
    """Accept plain step strings or {"step": "...", "app": "bundle.id", "url": "https://..."} dicts."""
    steps = []
    apps = []
    urls = []
    for item in (raw_steps or []):
        if isinstance(item, str) and item.strip():
            steps.append(item.strip())
            apps.append("")
            urls.append("")
        elif isinstance(item, dict):
            text = str(item.get("step", "")).strip()
            app = str(item.get("app", "")).strip().lower()
            url = str(item.get("url", "")).strip()
            if url and not is_safe_nav_url(url):
                url = ""
            if text:
                steps.append(text)
                apps.append(app)
                urls.append(url)
        if len(steps) >= MAX_STEPS:
            break
    return steps, apps, urls


def _planner_prompt_plan(goal):
    return (
        "You are a desktop GUI planner. Look at the current screenshot and break the "
        "user's goal into 3 to 6 short, concrete, visually verifiable GUI steps.\n"
        "Rules:\n"
        "- Preserve the user's language for any content to be created on screen.\n"
        "- Use normal desktop GUI apps appropriate for the user's goal (and respect "
        "any specific app named by the user).\n"
        "- Optionally include each step's macOS bundle ID so the client can bind that "
        "app's window in the background without stealing focus: "
        "{\"steps\": [{\"step\": \"...\", \"app\": \"com.example.app\"}]}. "
        "Leave \"app\" empty if unsure. When a Chrome step navigates directly to a webpage, "
        "you may also include \"url\": \"https://...\" so CDP opens it in the background.\n"
        "- NEVER delegate, type into, or send the task to any AI assistant, chat app, "
        "IDE, code editor, or coding agent.\n"
        "- Never open Terminal, shells, or run scripts.\n"
        "- If a step involves switching apps (e.g., gathering images or data in a browser before editing a document), split it into separate single-app steps.\n"
        "- Keep each step small enough to finish in roughly 5-15 GUI actions.\n"
        "- If the user asks for external data, web info, or images, include explicit "
        "steps to gather/save/insert them with normal desktop apps.\n"
        "- Never fabricate recent, external, or factual data from memory when the user "
        "asks to collect or look it up; always verify it from a real source first.\n"
        "- NEVER attempt to solve, drag, click through, or bypass any CAPTCHA, slider, "
        "or human-verification challenge; if encountered, switch to another site/source.\n"
        "- Keep your internal reasoning very brief (at most 3 short sentences).\n"
        "- Return ONLY valid JSON: {\"steps\": [\"step 1\", \"step 2\", ...]} "
        "or {\"steps\": [{\"step\": \"step 1\", \"app\": \"bundle.id\"}]}\n\n"
        f"User goal: {goal}"
    )


def _read_ax_hints(units, blocked_prefixes, limit=25, target_app=None):
    """Query read-only interactive AX controls via Live CLI for a non-protected window."""
    if not units or len(units) != 2:
        return []
    bundle = (target_app or "").strip().lower() if target_app else _frontmost_bundle()
    if not bundle or any(bundle.startswith(p) for p in blocked_prefixes):
        return []
    binary = Path(__file__).resolve().parents[1] / "mac" / ".build" / "release" / "Live"
    if not binary.is_file():
        return []
    cmd = [
        str(binary), "ax",
        "--units", f"{int(units[0])}x{int(units[1])}",
        "--blocked", ",".join(blocked_prefixes),
        "--max", str(int(limit)),
    ]
    if target_app:
        cmd.extend(["--app", bundle])
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=0.8, check=False).stdout.strip()
        data = json.loads(out) if out else []
        if not isinstance(data, list):
            return []
        return [
            item for item in data[:limit]
            if isinstance(item, dict) and "x" in item and "y" in item
        ]
    except (OSError, subprocess.SubprocessError, ValueError):
        return []


def _planner_prompt_verify(goal, steps, index, exit_reason, digest, ax_controls=None, page_info=None):
    done = steps[:index]
    current = steps[index] if index < len(steps) else "(none)"
    remaining = steps[index + 1:]
    history_text = "; ".join(digest) if digest else "(no actions yet)"
    controls_block = ""
    if ax_controls:
        compact = json.dumps(ax_controls, ensure_ascii=False)
        controls_block = (
            "\nVisible interactive controls in frontmost window (pixel coords): "
            f"{compact}\n"
            "If one of these controls matches the stuck target, mention its exact label and "
            "pixel coordinates in \"note\"."
        )
    page_block = ""
    if page_info:
        warn = "\nWARNING: Page appears to contain a CAPTCHA / human-verification check. Do NOT solve or bypass it; switch to another site/source." if page_info.get("captcha") else ""
        page_block = (
            f"\nActive browser page (read via CDP): url={page_info.get('url', '')} "
            f"title={page_info.get('title', '')}\n"
            f"Visible text excerpt:\n{str(page_info.get('text', ''))[:1200]}{warn}"
        )
    return (
        "You are verifying progress on a desktop GUI task from the latest screenshot.\n"
        "Rules:\n"
        "- Trust only what is actually visible in the screenshot, never assumptions.\n"
        "- Preserve the user's language for any created content.\n"
        "- NEVER delegate, type into, or send the task to any AI assistant, chat app, "
        "IDE, code editor, or coding agent.\n"
        "- Never open Terminal, shells, or run scripts.\n"
        "- NEVER attempt to solve, drag, click through, or bypass any CAPTCHA, slider, "
        "or human-verification challenge; if encountered, switch to another site/source.\n"
        "- If Executor stopped due to repeated_no_change or repeated_same_action, "
        "tell it to try a clearly different control or keyboard shortcut (e.g., Tab/Return/Escape/menu bar) "
        "instead of repeating the same click coordinates.\n"
        "- Keep your internal reasoning very brief (at most 3 short sentences).\n"
        "- Judge \"continue\" vs \"retry\" strictly against the CURRENT STEP ONLY (not the overall User goal):\n"
        "  * \"done\": EVERY requirement of the overall User goal is visibly complete.\n"
        "  * \"continue\": the CURRENT STEP is already visibly complete on screen — EVEN IF the overall User goal is NOT finished yet because Remaining steps are still pending. NEVER pick \"retry\" just because later steps remain.\n"
        "  * \"retry\": the CURRENT STEP itself is NOT visibly complete yet; include a concise tip in \"note\".\n"
        "  * \"replan\": the remaining plan needs updating; supply \"next_steps\" (1-5 short steps).\n"
        "  * \"abort\": impossible or unsafe to continue.\n"
        "- Return ONLY valid JSON:\n"
        "  {\"status\": \"continue\", \"note\": \"short reason\", \"next_steps\": []}\n\n"
        f"User goal: {goal}\n"
        f"Completed steps: {json.dumps(done, ensure_ascii=False)}\n"
        f"Current step ({index + 1}/{len(steps)}): {current}\n"
        f"Remaining steps: {json.dumps(remaining, ensure_ascii=False)}\n"
        f"Executor stopped because: {exit_reason}\n"
        f"Recent executor actions: {history_text}{controls_block}{page_block}"
    )


def _platform_shortcut_hint():
    if sys.platform == "darwin":
        return (
            "Platform is macOS: use cmd (not ctrl) for standard shortcuts "
            "(cmd+c copy, cmd+v paste, cmd+a select all, cmd+s save, cmd+z undo, cmd+l address bar)."
        )
    return ""


def _executor_instruction(goal, completed, steps, index, tip=""):
    total = max(1, len(steps))
    current = steps[index] if index < len(steps) else goal
    done_text = "; ".join(completed) if completed else "none"
    parts = [
        f"Overall goal: {goal}",
        f"Completed steps: {done_text}",
        f"Current step ({index + 1}/{total}): {current}",
        "Stay focused only on the current step using normal GUI controls. "
        "NEVER delegate or type into any AI assistant, IDE, code editor, or Terminal. "
        "Do not run scripts or switch to unrelated apps. "
        "Preserve the user's language for created content. "
        "Call «done!» as soon as the current step is visibly complete, "
        "or «fail!» if you are blocked.",
    ]
    platform_hint = _platform_shortcut_hint()
    if platform_hint:
        parts.append(platform_hint)
    if tip:
        parts.append(f"Planner hint: {tip}")
    return "\n".join(parts)


class _ProxyLink:
    """Suppress intermediate Executor done!/fail! and deduplicate guard checks per action ID."""

    def __init__(self, inner, owner):
        self._inner = inner
        self._owner = owner
        # Cache final-action decisions by action number n because Session._send()
        # retransmits self.acts[-3:] on every streaming update.
        self._decisions = {}

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def send(self, kind, data):
        if kind == wire.TOKENS and self._owner._suppress_terminal:
            rewritten = []
            for n, frame, fin, text in wire.parse_tokens(data):
                if fin:
                    if n not in self._decisions:
                        if re.search(r"«\s*(?:done|fail|answer)!", text):
                            self._decisions[n] = "suppress"
                        elif self._owner._should_block_program(text):
                            self._decisions[n] = "suppress"
                        else:
                            self._decisions[n] = "allow"
                        if len(self._decisions) > 128:
                            self._decisions.pop(next(iter(self._decisions)))
                    if self._decisions[n] == "suppress":
                        rewritten.append((n, frame, True, b"\xc2\xabnoop!\xc2\xbb"))
                        continue
                rewritten.append((n, frame, fin, text.encode()))
            if rewritten:
                return self._inner.send(kind, wire.tokens(rewritten))
        return self._inner.send(kind, data)


class PlannerSession(mlx.Session):
    """Two-tier local Qwen4 session: low-frequency Planner, fast Executor."""

    def __init__(self, engine, link, frames, o):
        self._real_link = link
        self._suppress_terminal = True
        proxy = _ProxyLink(link, self)
        self.planner_prefixes = {}
        self.goal = ""
        self.steps = []
        self.step_apps = []
        self.step_urls = []
        self._bound_app = ""
        self._bound_confirmed = False
        self._cdp_ready = False
        self._cdp_tasks = set()
        self.step_index = 0
        self.completed_steps = []
        self.step_tip = ""
        self.step_turns = 0
        self.step_retries = 0
        self.replans = 0
        self.needs_plan = False
        self.step_digest = []
        self._last_sig = None
        self._last_view = None
        self._repeat_no_change = 0
        self._same_action_streak = 0
        self._oob_streak = 0
        self._guard_notice = ""
        self._blocked_prefixes = tuple(
            p.lower() for p in o.get("blocked_apps", DEFAULT_BLOCKED_PREFIXES)
        )
        self._frontmost_fn = o.get("frontmost_fn", _frontmost_bundle)
        self._ax_hints_fn = o.get("ax_hints_fn", _read_ax_hints)
        if "cdp_client" in o:
            self._cdp = o["cdp_client"]
        elif o.get("cdp", True):
            self._cdp = CDPClient(o.get("cdp_url") or os.environ.get("LIVE_CDP_URL", DEFAULT_CDP_URL))
        else:
            self._cdp = None
        self.max_step_turns = int(o.get("max_step_turns", MAX_STEP_TURNS))
        self.max_step_retries = int(o.get("max_step_retries", MAX_STEP_RETRIES))
        self.max_replans = int(o.get("max_replans", MAX_REPLANS))
        self.early_verify_repeats = int(o.get("early_verify_repeats", EARLY_VERIFY_REPEATS))
        super().__init__(engine, proxy, frames, o)

    def _control(self, t, m):
        if "bound_window" in m:
            bid = str(m.get("bound_window") or "").strip().lower()
            ok = bool(m.get("bound_ok"))
            if ok and bid and not any(bid.startswith(p) for p in self._blocked_prefixes):
                self._bound_app = bid
                self._bound_confirmed = True
                print(f"[planner] BOUND confirmed -> {bid}", flush=True)
            else:
                if not self._bound_confirmed or bid == self._bound_app:
                    self._bound_confirmed = False
                print(f"[planner] BOUND failed -> {bid} ({m.get('reason', '')})", flush=True)
        super()._control(t, m)

    def _say(self, t, t_mac, text):
        cleaned = text.strip()
        if cleaned:
            self.goal = cleaned
            self.steps = []
            self.step_apps = []
            self.step_urls = []
            self.step_index = 0
            self.completed_steps = []
            self.step_tip = ""
            self.step_turns = 0
            self.step_retries = 0
            self.replans = 0
            self.needs_plan = True
            self._reset_repeat_tracker()
            self.step_digest.clear()
        super()._say(t, t_mac, text)

    def _reset_repeat_tracker(self):
        self._last_sig = None
        self._last_view = None
        self._repeat_no_change = 0
        self._same_action_streak = 0
        self._oob_streak = 0

    def _cdp_active_for_chrome(self):
        return bool(self._cdp and self._cdp_ready and self._bound_app == "com.google.chrome")

    def _refresh_cdp_status(self):
        if not self._cdp:
            self._cdp_ready = False
            return False
        try:
            self._cdp_ready = bool(self._cdp.available())
        except Exception:
            self._cdp_ready = False
        return self._cdp_ready

    def _schedule_cdp(self, coro, label):
        task = self.loop.create_task(coro)
        self._cdp_tasks.add(task)

        def _done(t):
            self._cdp_tasks.discard(t)
            try:
                t.result()
                self.log.append(dict(cdp_actions=1, at=session.now()))
                print(f"[cdp] {label}", flush=True)
            except Exception as exc:
                print(f"[cdp] {label} failed: {exc}", flush=True)

        task.add_done_callback(_done)

    def _maybe_intercept_via_cdp(self, program):
        """Route Chrome URL navigation, Enter, and Cmd+L through CDP when active."""
        if not self._cdp_active_for_chrome():
            return False
        body = program.partition("«")[2].rpartition("»")[0].strip()
        op, sep, args = body.partition("!")
        if not sep:
            return False
        if op == "type":
            raw = args.strip()
            if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
                try:
                    raw = json.loads(raw)
                except ValueError:
                    raw = raw[1:-1]
            url = normalize_url_candidate(raw)
            if url:
                self._schedule_cdp(self._cdp.navigate(url), f"navigate {url}")
                return True
            if raw:
                self._schedule_cdp(self._cdp.insert_text(raw), f"insert_text ({len(raw)} chars)")
                return True
        elif op == "key":
            norm = re.sub(r"\s+", "", args.lower())
            if norm in ("return", "enter"):
                self._schedule_cdp(self._cdp.press_enter(), "press_enter")
                return True
            if norm in ("cmd,l", "command,l"):
                # Direct CDP navigation replaces Cmd+L without pulling Chrome to front.
                return True
        return False

    def _should_block_program(self, program):
        if program.startswith("«type!") and ("</think>" in program or "<think>" in program):
            self._guard_notice = (
                "Blocked: malformed type! text contained reasoning tags. "
                "Output only a clean RIL action with literal text to type."
            )
            self.log.append(dict(guard_blocked=1, at=session.now()))
            print("[planner] GUARD blocked leaked reasoning inside type!", flush=True)
            return True
        if re.match(r"«\s*keydown!", program):
            body = program.partition("«")[2].rpartition("»")[0].strip()
            args = [a.strip().lower() for a in body.partition("!")[2].split(",") if a.strip()]
            mods = {"cmd", "command", "ctrl", "control", "alt", "option", "shift", "fn", "super", "meta", "win"}
            if any(a not in mods for a in args):
                self._guard_notice = (
                    "Blocked: standalone keydown! on a non-modifier key causes runaway repeat. "
                    "Use key!... for single key presses."
                )
                self.log.append(dict(guard_blocked=1, at=session.now()))
                print(f"[planner] GUARD blocked standalone {program[:40]!r}", flush=True)
                return True
        oob = _out_of_bounds_point(program, self.units)
        if oob is not None:
            self._oob_streak += 1
            self._guard_notice = (
                f"Blocked: coordinate {oob[0]},{oob[1]} is outside valid pixel bounds "
                f"0..{int(self.units[0])}, 0..{int(self.units[1])}. Use pixel coordinates "
                "inside this exact range."
            )
            self.log.append(dict(out_of_bounds=1, at=session.now()))
            print(f"[planner] OOB blocked {program[:60]!r} vs units={self.units}", flush=True)
            return True
        self._oob_streak = 0
        # 在已确认绑定后台非受保护窗口（postToPid 隔离模式）时，校验绑定目标本身，
        # 不应因为用户在前台正常使用 Antigravity/Codex 而误杀发往后台 Chrome/Excel 的动作。
        if self._bound_confirmed and self._bound_app:
            bundle = self._bound_app
        else:
            bundle = self._frontmost_fn()
        if _is_blocked_action(program, bundle, self._blocked_prefixes):
            self._guard_notice = (
                f"Blocked: frontmost app ({bundle}) is protected. "
                "Do not type or submit into it; switch to the target app window instead."
            )
            self.log.append(dict(guard_blocked=1, at=session.now()))
            print(f"[planner] GUARD blocked {program[:60]!r} in {bundle}", flush=True)
            return True
        if self._maybe_intercept_via_cdp(program):
            return True
        return False

    def _reset_executor_context(self):
        # Start each atomic step on a clean, short KV window while preserving
        # the system prompt cache across steps.
        self.ctx.turns.clear()
        self.ctx.cut = 0
        self.ctx.full_from = 0
        self.next = None
        self.ahead_done = None
        self.shrunk = None
        self._prepare_cut = None
        system_prefix = self.prefixes.get("system")
        self.prefixes.clear()
        if system_prefix is not None:
            self.prefixes["system"] = system_prefix
        self.step_turns = 0
        self.step_digest.clear()
        self._reset_repeat_tracker()

    def _action_status(self, f):
        base = super()._action_status(f)
        notes = []
        if self._guard_notice:
            notes.append(self._guard_notice)
            self._guard_notice = ""
        if self._repeat_no_change >= 2:
            notes.append(
                f"Warning: the screen did not change after repeating the same action "
                f"{self._repeat_no_change} times. Do not repeat it; wait briefly or "
                "try a different approach."
            )
        if not notes:
            return base
        return f"{base}\n" + "\n".join(notes) if base else "\n".join(notes)

    async def _ask_planner(self, frame, prompt_text):
        """Run one isolated reasoning pass on the current frame, with 1 fast JSON retry."""
        for attempt, effort in enumerate(("low", "off")):
            parsed = await self._run_planner_once(
                frame,
                prompt_text if attempt == 0 else prompt_text + "\nOutput ONLY the JSON object now.",
                effort=effort,
            )
            if parsed is not None or self.closed:
                return parsed
        return None

    async def _run_planner_once(self, frame, prompt_text, *, effort):
        """Execute a single unconstrained Planner generation on an isolated KV dict."""
        import models

        pctx = session.Context(self.frames)
        models.configure(pctx, "qwen4", {
            "sizes": self.o.get("sizes", [[1280, 736]]),
            "effort": effort,
            "words": True,
            "system": "You are a concise, visual-evidence-driven desktop GUI planner.",
        })
        ids, at, _ = pctx.prompt(0, 0, frame, prompt_text, "", tail=True)
        cancel = threading.Event()

        def check(*_):
            if cancel.is_set() or self.closed:
                raise mlx.Interrupted

        stream = self.engine.generate(
            ids, at, self.planner_prefixes, "planner", MAX_PLANNER_TOKENS,
            sample=dict(temperature=0.2 if effort != "off" else 0.0, top_p=0.95, top_k=20),
            never=None, effort=effort, grammar=False, check=check,
        )
        run = self.loop.run_in_executor
        chunks = []
        t0 = session.now()
        tokens = 0
        try:
            while True:
                out = await run(self.engine.worker, next, stream, None)
                check()
                if out is None:
                    break
                delta = Delta(*out)
                chunks.append(delta.text)
                tokens = delta.answer_tokens or tokens + 1
                if delta.finished:
                    break
        except mlx.Interrupted:
            return None
        finally:
            await run(self.engine.worker, stream.close)
            self.planner_prefixes.clear()
        text = "".join(chunks)
        ms = session.now() - t0
        self.log.append(dict(planner_ms=ms, planner_tokens=tokens, at=session.now()))
        parsed = _extract_json(text)
        extra = ""
        if parsed is None:
            snippet = text[-120:].replace("\n", "\\n")
            extra = f" tail={snippet!r}"
        print(f"[planner] ({effort}) {tokens} tok in {ms:.0f} ms (json={'ok' if parsed else 'missing'}){extra}", flush=True)
        return parsed

    def _emit_final(self, frame, kind, note):
        """Send the final user-visible done!/fail! program to the real client."""
        safe = json.dumps((note or kind).replace("«", "").replace("»", "")[:240], ensure_ascii=False)
        program = f"«{kind}!{safe}»"
        self.n += 1
        self._suppress_terminal = False
        try:
            self._real_link.send(wire.TOKENS, wire.tokens([(self.n, frame.n if frame else self.used, True, program.encode())]))
        finally:
            self._suppress_terminal = True
        self.resting = True
        self.said.clear()
        self.needs_plan = False
        print(f"[planner] FINAL {kind}: {note}", flush=True)

    def _maybe_bind_window(self, index=None):
        """Request background WindowBinding switch and optional CDP navigation for the active step."""
        idx = self.step_index if index is None else index
        if not (0 <= idx < len(self.step_apps)):
            return
        app = self.step_apps[idx]
        if app and app != self._bound_app and "." in app:
            if any(app.startswith(p) for p in self._blocked_prefixes):
                self.log.append(dict(guard_blocked=1, at=session.now()))
                print(f"[planner] GUARD blocked bind_window to protected app {app}", flush=True)
                return
            self._bound_app = app
            self._real_link.send(wire.LOG, wire.ctrl(bind_window=app))
            print(f"[planner] BIND_WINDOW -> {app} (step {idx + 1}/{len(self.steps)})", flush=True)
        url = self.step_urls[idx] if 0 <= idx < len(self.step_urls) else ""
        if url and (not app or app == "com.google.chrome" or self._bound_app == "com.google.chrome"):
            if self._refresh_cdp_status():
                self._schedule_cdp(self._cdp.navigate(url), f"step_navigate {url}")

    async def _replan_from_progress(self, frame, reason):
        """Replan remaining work from the current screenshot while keeping completed steps."""
        prompt = (
            _planner_prompt_plan(self.goal)
            + "\n\nProgress context (do NOT restart already completed work visible on screen):\n"
            + f"- Previously completed steps: {json.dumps(self.completed_steps, ensure_ascii=False)}\n"
            + f"- Stuck step: {self.steps[self.step_index] if self.step_index < len(self.steps) else '(none)'}\n"
            + f"- Why it got stuck: {reason or 'multiple retries failed'}\n"
            + "Return ONLY the remaining short single-app steps needed from the current screenshot."
        )
        data = await self._ask_planner(frame, prompt)
        raw_steps = data.get("steps") if isinstance(data, dict) else None
        cleaned, cleaned_apps, cleaned_urls = _parse_plan_steps(raw_steps)
        if not cleaned:
            await self._plan_initial(frame)
            return
        self.steps = self.completed_steps + cleaned
        pad = [""] * max(0, len(self.completed_steps) - len(self.step_apps))
        self.step_apps = (self.step_apps[:len(self.completed_steps)] + pad) + cleaned_apps
        upad = [""] * max(0, len(self.completed_steps) - len(self.step_urls))
        self.step_urls = (self.step_urls[:len(self.completed_steps)] + upad) + cleaned_urls
        self.step_index = len(self.completed_steps)
        self.step_tip = reason
        self._reset_executor_context()
        self._maybe_bind_window()
        print(f"[planner] REPLAN (kept {len(self.completed_steps)} done) -> {cleaned}", flush=True)

    async def _plan_initial(self, frame):
        data = await self._ask_planner(frame, _planner_prompt_plan(self.goal))
        raw_steps = data.get("steps") if isinstance(data, dict) else None
        steps, apps, urls = _parse_plan_steps(raw_steps)
        if not steps:
            steps, apps, urls = [self.goal], [""], [""]
        self.steps = steps
        self.step_apps = apps
        self.step_urls = urls
        self.step_index = 0
        self.completed_steps = []
        self.step_tip = ""
        self.needs_plan = False
        self._reset_executor_context()
        self._refresh_cdp_status()
        self._maybe_bind_window()
        print(f"[planner] PLAN ({len(steps)} steps): {steps}", flush=True)

    async def _verify_step(self, frame, exit_reason):
        ax_controls = []
        page_info = None
        if self._bound_app == "com.google.chrome" and self._refresh_cdp_status():
            try:
                page_info = await self._cdp.read_page_text(max_chars=1500)
                print(f"[cdp] page read: {page_info.get('url', '')} captcha={page_info.get('captcha')}", flush=True)
            except Exception as exc:
                print(f"[cdp] page read failed: {exc}", flush=True)
        if exit_reason in ("repeated_no_change", "repeated_same_action", "turn_budget"):
            target_app = self._bound_app if self._bound_confirmed and self._bound_app else None
            bundle = target_app or self._frontmost_fn()
            if bundle and not any(bundle.startswith(p) for p in self._blocked_prefixes):
                if target_app:
                    ax_controls = await self.loop.run_in_executor(
                        None, lambda: self._ax_hints_fn(self.units, self._blocked_prefixes, target_app=target_app)
                    )
                else:
                    ax_controls = await self.loop.run_in_executor(
                        None, self._ax_hints_fn, self.units, self._blocked_prefixes
                    )
                if ax_controls:
                    self.log.append(dict(ax_hints=len(ax_controls), at=session.now()))
                    print(f"[planner] AX hints attached: {len(ax_controls)} controls", flush=True)
        data = await self._ask_planner(
            frame,
            _planner_prompt_verify(
                self.goal, self.steps, self.step_index, exit_reason, self.step_digest,
                ax_controls=ax_controls, page_info=page_info,
            ),
        )
        status = str((data or {}).get("status", "retry")).strip().lower()
        note = str((data or {}).get("note", "")).strip()
        next_steps = (data or {}).get("next_steps") or []
        print(f"[planner] VERIFY step {self.step_index + 1}/{len(self.steps)} "
              f"({exit_reason}) -> {status}: {note}", flush=True)

        if status == "done":
            self._emit_final(frame, "done", note or "Task completed.")
            return
        if status == "abort":
            self._emit_final(frame, "fail", note or "Planner aborted task.")
            return
        if status == "continue":
            if self.step_index < len(self.steps):
                self.completed_steps.append(self.steps[self.step_index])
            self.step_index += 1
            self.step_retries = 0
            self.step_tip = note
            if self.step_index >= len(self.steps):
                if self.replans >= self.max_replans:
                    self._emit_final(frame, "fail", note or "Max replans reached before completion.")
                    return
                self.replans += 1
                await self._plan_initial(frame)
            else:
                self._reset_executor_context()
                self._maybe_bind_window()
        elif status == "replan":
            if self.replans >= self.max_replans:
                self._emit_final(frame, "fail", note or "Max replans reached.")
                return
            self.replans += 1
            cleaned, cleaned_apps, cleaned_urls = _parse_plan_steps(next_steps)
            if cleaned:
                if exit_reason == "done" and self.step_index < len(self.steps):
                    self.completed_steps.append(self.steps[self.step_index])
                kept_apps = self.step_apps[:len(self.completed_steps)] + [""] * max(0, len(self.completed_steps) - len(self.step_apps))
                kept_urls = self.step_urls[:len(self.completed_steps)] + [""] * max(0, len(self.completed_steps) - len(self.step_urls))
                self.steps = self.completed_steps + cleaned
                self.step_apps = kept_apps + cleaned_apps
                self.step_urls = kept_urls + cleaned_urls
                self.step_index = len(self.completed_steps)
            self.step_retries = 0
            self.step_tip = note
            self._reset_executor_context()
            self._maybe_bind_window()
            print(f"[planner] REPLAN -> {self.steps[self.step_index:]}", flush=True)
        else:  # retry (or malformed JSON fallback)
            self.step_retries += 1
            self.step_tip = note or "Previous attempt did not complete the step; try another approach."
            if self.step_retries > self.max_step_retries:
                if self.replans >= self.max_replans:
                    self._emit_final(frame, "fail", note or "Step repeatedly failed.")
                    return
                self.replans += 1
                self.step_retries = 0
                await self._replan_from_progress(frame, note)
            else:
                self._reset_executor_context()

        # Re-activate Executor immediately with the updated atomic instruction.
        if not self.resting and self.goal:
            instr = _executor_instruction(
                self.goal, self.completed_steps, self.steps, self.step_index, self.step_tip
            )
            self.said.clear()
            self.said.append(instr)
            self.hold = 0

    async def turn(self, f):
        if f is not None and self.needs_plan and self.goal:
            # Intercept initial user goal turn: produce a plan, then replace
            # the queued message with atomic step 1 for the Executor.
            self.said.clear()
            self.sentences.clear()
            await self._plan_initial(f)
            if self.resting or self.closed:
                return
            instr = _executor_instruction(
                self.goal, self.completed_steps, self.steps, self.step_index, self.step_tip
            )
            self.said.append(instr)

        await super().turn(f)
        if self.closed or self.stopped or not self.goal or not self.steps:
            return
        if not self.log or "tokens" not in self.log[-1]:
            return

        row = self.log[-1]
        text = row.get("text", "")
        sig = _action_signature(text)
        if sig is not None:
            if _same_action(self._last_sig, sig):
                self._same_action_streak += 1
                if f is not None and f.view == self._last_view:
                    self._repeat_no_change += 1
                else:
                    self._repeat_no_change = 1
            else:
                self._same_action_streak = 1
                self._repeat_no_change = 1
            self._last_sig = sig
            self._last_view = f.view if f is not None else self._last_view
        self.step_turns += 1
        self.step_digest.append(_summarize_action(text))
        self.step_digest = self.step_digest[-MAX_ACTION_DIGEST:]

        exit_reason = None
        if re.search(r"«\s*done!", text):
            exit_reason = "done"
        elif re.search(r"«\s*fail!", text):
            exit_reason = "fail"
        elif re.search(r"«\s*answer!", text):
            exit_reason = "answer"
        elif self._oob_streak >= EARLY_VERIFY_OOB:
            exit_reason = "repeated_oob"
            self.log.append(dict(early_verify=self._oob_streak, at=session.now()))
        elif self._repeat_no_change >= self.early_verify_repeats:
            exit_reason = "repeated_no_change"
            self.log.append(dict(early_verify=self._repeat_no_change, at=session.now()))
        elif self._same_action_streak >= EARLY_VERIFY_SAME_ACTION:
            exit_reason = "repeated_same_action"
            self.log.append(dict(early_verify=self._same_action_streak, at=session.now()))
        elif self.step_turns >= self.max_step_turns:
            exit_reason = "turn_budget"

        if exit_reason is not None and f is not None:
            # _ProxyLink rewrote the terminal token into noop!, so clear the
            # pending action wait instead of stalling 1.5 s on the next step.
            self.need_at = 0.0
            self.resting = False
            await self._verify_step(self.latest or f, exit_reason)
            if not self.resting:
                self.wake.set()
