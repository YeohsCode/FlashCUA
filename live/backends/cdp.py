"""Lightweight background Chrome DevTools Protocol (CDP) client.

Mirrors the layered architecture used by Codex / Gemini / OpenCode on macOS:
- Browser navigation, text input, Enter, and page-text reading go straight
  through CDP (100% background, zero focus stealing, zero mouse hijacking).
- Native desktop apps continue to use WindowBinding + video stream.

Security constraints:
- Loopback endpoints only (127.0.0.1 / localhost).
- Only http:// and https:// URLs are allowed for Page.navigate.
- Never attempts to solve, click through, or bypass CAPTCHA/human checks.
"""

import asyncio
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_CDP_URL = "http://127.0.0.1:9222"
_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}
_CAPTCHA_RE = re.compile(
    r"recaptcha|unusual traffic|i'?m not a robot|verify you are human|"
    r"cloudflare|checking your browser|just a moment|__cf_chl|ray id:|"
    r"人机验证|异常流量|安全验证",
    re.IGNORECASE,
)


def is_safe_loopback_cdp(url):
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and (parsed.hostname or "").lower() in _ALLOWED_HOSTS


def is_safe_nav_url(url):
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def detect_captcha(text):
    return bool(_CAPTCHA_RE.search(text or ""))


def normalize_url_candidate(text):
    """Return a clean http(s) URL if literal text looks like a direct URL, else None."""
    raw = (text or "").strip()
    if not raw or any(ch.isspace() for ch in raw):
        return None
    if raw.startswith(("http://", "https://")) and is_safe_nav_url(raw):
        return raw
    if re.match(r"^(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/[^\s]*)?$", raw, re.IGNORECASE):
        candidate = "https://" + raw
        if is_safe_nav_url(candidate):
            return candidate
    return None


def _http_json(url, *, method="GET", timeout=0.6):
    req = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class CDPClient:
    """Stateless-per-call async CDP helper backed by the repo's websockets dep."""

    def __init__(self, base_url=DEFAULT_CDP_URL, timeout=5.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)
        self._seq = 0
        self._safe = is_safe_loopback_cdp(self.base_url)

    def available(self):
        if not self._safe:
            return False
        try:
            data = _http_json(f"{self.base_url}/json/version", timeout=0.5)
            return isinstance(data, dict) and "webSocketDebuggerUrl" in data
        except (OSError, ValueError, urllib.error.URLError):
            return False

    def list_pages(self):
        if not self._safe:
            return []
        try:
            items = _http_json(f"{self.base_url}/json/list", timeout=0.6)
        except (OSError, ValueError, urllib.error.URLError):
            return []
        return [
            item for item in items
            if isinstance(item, dict) and item.get("type") == "page" and item.get("webSocketDebuggerUrl")
        ]

    def active_page(self):
        pages = self.list_pages()
        for page in pages:
            url = str(page.get("url", ""))
            if not url.startswith(("chrome://", "devtools://", "chrome-extension://")):
                return page
        return pages[0] if pages else None

    def _ensure_page(self):
        page = self.active_page()
        if page is not None:
            return page
        if not self._safe:
            return None
        try:
            created = _http_json(f"{self.base_url}/json/new?about:blank", method="PUT", timeout=1.5)
            if isinstance(created, dict) and created.get("webSocketDebuggerUrl"):
                return created
        except (OSError, ValueError, urllib.error.URLError):
            return None
        return None

    async def call(self, method, params=None, *, ws_url=None, timeout=None):
        import websockets

        if not self._safe:
            raise ValueError(f"Refusing non-loopback CDP endpoint: {self.base_url}")
        if not ws_url:
            page = await asyncio.get_running_loop().run_in_executor(None, self._ensure_page)
            if not page:
                raise RuntimeError("No Chrome CDP page available")
            ws_url = page["webSocketDebuggerUrl"]
        self._seq += 1
        req_id = self._seq
        payload = {"id": req_id, "method": method, "params": params or {}}
        wait = self.timeout if timeout is None else float(timeout)
        async with websockets.connect(ws_url, open_timeout=2.0, close_timeout=1.0, max_size=4 * 1024 * 1024) as ws:
            await ws.send(json.dumps(payload))
            deadline = time.monotonic() + wait
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"CDP {method} timed out")
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                msg = json.loads(raw)
                if msg.get("id") == req_id:
                    if "error" in msg:
                        raise RuntimeError(f"CDP {method} error: {msg['error']}")
                    return msg.get("result", {})

    async def navigate(self, url, wait_s=0.6):
        if not is_safe_nav_url(url):
            raise ValueError(f"Refusing unsafe URL scheme: {url!r}")
        res = await self.call("Page.navigate", {"url": url.strip()})
        if wait_s > 0:
            await asyncio.sleep(wait_s)
        return res

    async def insert_text(self, text):
        await self.call("Input.insertText", {"text": str(text)})
        return True

    async def press_enter(self):
        for event_type in ("keyDown", "keyUp"):
            await self.call("Input.dispatchKeyEvent", {
                "type": event_type,
                "key": "Enter",
                "code": "Enter",
                "windowsVirtualKeyCode": 13,
                "nativeVirtualKeyCode": 36,
                "text": "\r" if event_type == "keyDown" else "",
            })
        return True

    async def _viewport_point(self, x, y, units):
        metrics = await self.call("Page.getLayoutMetrics")
        vp = metrics.get("cssLayoutViewport") or metrics.get("layoutViewport") or {}
        vw = float(vp.get("clientWidth") or 1280)
        vh = float(vp.get("clientHeight") or 720)
        lx, ly = float(units[0]), float(units[1])
        return max(0.0, min(vw - 1, x / lx * vw)), max(0.0, min(vh - 1, y / ly * vh))

    async def click_xy(self, x, y, units=(1279, 735)):
        px, py = await self._viewport_point(float(x), float(y), units)
        for etype, count in (("mouseMoved", 0), ("mousePressed", 1), ("mouseReleased", 1)):
            params = {"type": etype, "x": px, "y": py}
            if count:
                params["button"] = "left"
                params["clickCount"] = count
            await self.call("Input.dispatchMouseEvent", params)
        return True

    async def scroll_xy(self, delta_lines, x=640, y=360, units=(1279, 735)):
        px, py = await self._viewport_point(float(x), float(y), units)
        await self.call("Input.dispatchMouseEvent", {
            "type": "mouseWheel",
            "x": px,
            "y": py,
            "deltaX": 0,
            "deltaY": -float(delta_lines) * 80.0,
        })
        return True

    async def read_page_text(self, max_chars=1500):
        expr = (
            "(() => ({url: location.href, title: document.title || '', "
            f"text: ((document.body && document.body.innerText) || '').slice(0, {int(max_chars)})}}))()"
        )
        res = await self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True})
        val = (res.get("result") or {}).get("value") or {}
        url = str(val.get("url", ""))
        title = str(val.get("title", ""))
        text = str(val.get("text", ""))
        return {
            "url": url,
            "title": title,
            "text": text,
            "captcha": detect_captcha(url + "\n" + title + "\n" + text),
        }


def launch_isolated_chrome(port=9222, profile_dir=None, start_url="about:blank", wait_s=6.0):
    """Launch a separate background Chrome instance with loopback-only CDP enabled.

    Uses macOS `open -g -n` so it never steals focus or touches the user's daily profile.
    """
    client = CDPClient(f"http://127.0.0.1:{int(port)}")
    if client.available():
        return client
    if profile_dir is None:
        profile_dir = Path(__file__).resolve().parents[1] / ".run" / f"cdp-profile-{int(port)}"
    profile_dir = Path(profile_dir)
    profile_dir.mkdir(parents=True, exist_ok=True)
    safe_start = start_url if is_safe_nav_url(start_url) else "about:blank"
    cmd = [
        "open", "-g", "-n", "-a", "Google Chrome", "--args",
        f"--remote-debugging-port={int(port)}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--new-window",
        safe_start,
    ]
    subprocess.run(cmd, check=False, capture_output=True)
    deadline = time.monotonic() + float(wait_s)
    while time.monotonic() < deadline:
        if client.available():
            return client
        time.sleep(0.25)
    return None


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Background Chrome CDP helper")
    parser.add_argument("action", choices=("status", "launch", "navigate", "text"))
    parser.add_argument("--port", type=int, default=9222)
    parser.add_argument("--url", default="")
    parser.add_argument("--max", type=int, default=800)
    args = parser.parse_args()
    base = os.environ.get("LIVE_CDP_URL", f"http://127.0.0.1:{args.port}")
    if args.action == "launch":
        c = launch_isolated_chrome(port=args.port, start_url=args.url or "about:blank")
        print(json.dumps({"ok": bool(c), "url": base}))
        raise SystemExit(0 if c else 1)
    c = CDPClient(base)
    if args.action == "status":
        ok = c.available()
        print(json.dumps({"available": ok, "url": base, "pages": len(c.list_pages()) if ok else 0}))
        raise SystemExit(0 if ok else 1)
    if args.action == "navigate":
        res = asyncio.run(c.navigate(args.url))
        print(json.dumps(res, ensure_ascii=False))
        return
    if args.action == "text":
        res = asyncio.run(c.read_page_text(max_chars=args.max))
        print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
