"""Manage one pinned, private OpenBMB O5 Metal engine for Live."""
import asyncio
import hashlib
import json
import os
import secrets
import socket
import tempfile
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import aiohttp

HERE = Path(__file__).resolve().parent
LOCK = json.loads((HERE / "manifest.json").read_text())
MODEL = "MiniCPM-o-5_5-Q4_K_M.gguf"


def verify(root: Path, *, digest=True):
    """Check the complete bundle, never guess between quantizations or submodels."""
    for name, record in LOCK["files"].items():
        path = root / name
        if not path.is_file() or path.stat().st_size != record["size"]:
            raise ValueError(f"missing or incomplete model component {name}")
        if digest:
            with path.open("rb") as source:
                if hashlib.file_digest(source, "sha256").hexdigest() != record["sha256"]:
                    raise ValueError(f"unexpected SHA-256 for {name}")
    for directory in ("vision", "audio", "tts", "token2wav-gguf"):
        for other in (root / directory).glob("*.gguf"):
            if other.relative_to(root).as_posix() not in LOCK["files"]:
                raise ValueError(f"ambiguous model component in {directory}")


def local_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def settings(mode="capacity", high=0, low=0):
    if mode not in ("capacity", "kv_surgery") or (high or low) and (
            mode != "kv_surgery" or not 0 < low < high):
        raise ValueError("invalid O5 window configuration")
    # Inherit no API keys, proxy, extra logging, saved sessions or media dump flags.
    return {k: os.environ[k] for k in ("HOME", "PATH", "LANG") if k in os.environ} | {
        "OMNI_TTS_RETRY_FIRST": "1", "LLAMA_MOE_KEEP_DECODE": "1",
        "LLAMA_MOE_LOOKAHEAD_PREFETCH": "1", "LLAMA_MOE_LOOKAHEAD_PREFETCH_DEPTH": "8",
        "LLAMA_MOE_IO_THREADS": "8", "LLAMA_MOE_F_NOCACHE": "0",
        "OMNI_O5_WINDOW_MODE": mode, "OMNI_O5_CONTEXT_MAX_TOKENS": str(high),
        "OMNI_O5_CONTEXT_LOW_TOKENS": str(low), "OMNI_O5_EAGER_PCM": "1",
        "OMNI_O5_AUDIO_GRACE_MS": "120", "OMNI_O5_REQUIRE_PROMPT_CACHE": "1",
    }


class Engine:
    def __init__(self, process, http, run, fc, *, pointer=False):
        self.pointer = pointer
        self.process, self.http, self.run, self.fc = process, http, run, fc

    async def ready(self):
        async with asyncio.timeout(90):
            while self.process.returncode is None:
                try:
                    async with self.http.get("/health", allow_redirects=False) as res:
                        res.raise_for_status()
                        state = await res.json()
                        if state.get("engine") != "comni" or state.get("live_memory_media") != 1:
                            raise RuntimeError("unrecognized O5 engine")
                    break
                except aiohttp.ClientConnectorError:
                    await asyncio.sleep(.1)
            else:
                raise RuntimeError(f"O5 engine exited {self.process.returncode}")
        body = dict(media_type=2, duplex_mode=True, use_tts=True, fc_mode=self.fc,
                    vision_backend="metal", vision_coreml_model_path="",
                    output_dir=str(self.run / "output"))
        async with self.http.post("/v1/stream/omni_init", json=body, allow_redirects=False) as res:
            res.raise_for_status()
            if (await res.json()).get("success") is not True:
                raise RuntimeError("omni_init failed")

    @asynccontextmanager
    async def connect(self, payload):
        if payload.get("mode") != "full_duplex":
            raise ValueError("Live requires duplex mode")
        if bool(payload.get("fc_duplex")) != self.fc:
            raise ValueError("incompatible O5 engine mode")
        # A closed socket can leave O5 draining its last inference unit. Only
        # retry a refused allocation, before any session or input was accepted.
        for delay in (0, .05, .1, .2, .4, .8):
            if delay:
                await asyncio.sleep(delay)
            async with self.http.ws_connect("/backend", max_msg_size=8 << 20) as ws:
                await ws.send_json({"type": "session.init", "payload": payload})
                event = await ws.receive_json(timeout=60)
                if event.get("type") == "session.closed" and event.get("reason") == "session_limit_reached":
                    continue
                if event.get("type") != "session.created" or event.get("live_memory_media") != 1:
                    raise RuntimeError("session handshake failed")
                if self.pointer and (event.get("live_pointer") != 1 or event.get("live_query") != 1):
                    raise RuntimeError("O5 pointer support missing")
                if self.fc:
                    config = event["session_config"]
                    if (event.get("model_family") != "o5" or event.get("live_interrupt") != 1 or
                            config["input_mode"] != payload["input_mode"] or
                            config["unit_policy"]["unit_sec"] != 1 or
                            config["generate_audio"] != payload["generate_audio"] or
                            config["decoding_policy"] != "constrained_decoding"):
                        raise RuntimeError("O5 capabilities missing")
                    policy = payload.get("config", {}).get("unit_policy", {})
                    if any(config["unit_policy"].get(k) != v for k, v in policy.items()):
                        raise RuntimeError("O5 token budget not applied")
                yield ws
                return
        raise RuntimeError("O5 session limit reached")


@asynccontextmanager
async def engine(*, fc=True, mode="capacity", high=0, low=0,
                 context=16384, slices=1, validated=False, synthetic_log=None, pointer=False):
    if pointer and (not fc or slices != 1 or synthetic_log is not None):
        raise ValueError("pointer requires single-slice FC without logging")
    if type(slices) is not int or not 1 <= slices <= 9:
        raise ValueError("invalid vision slice budget")
    root = Path(os.environ["OMNI_MODEL"]).expanduser().resolve()
    binary = Path(os.environ["OMNI_SERVER"]).expanduser().resolve(strict=True)
    if not validated:
        await asyncio.to_thread(verify, root)
    else:
        verify(root, digest=False)
    port, key = local_port(), secrets.token_urlsafe(40)
    # Stock Q4_K_M has no les.moe.layout. Keep it resident on Metal.
    args = [str(binary), "-m", str(root / MODEL), "-ngl", "99",
            "-c", str(context), "-b", "2048", "-ub", "512", "-t", "4",
            "--seed", "123", "--host", "127.0.0.1", "--port", str(port)]
    ref = binary.parents[2] / "tools/omni/assets/default_ref_audio/default_ref_audio.wav"
    if not ref.is_file():
        raise FileNotFoundError("Build in the pinned OpenBMB source tree with the default voice")
    with tempfile.TemporaryDirectory(prefix="live-o55-") as tmp:
        env = settings(mode, high, low) | {"LIVE_OMNI_KEY": key, "TMPDIR": tmp,
                                           "OMNI_O5_DEFAULT_REF_AUDIO": str(ref),
                                           "OMNI_SLICE_CAP": str(slices)}
        if pointer:
            env["LIVE_OMNI_POINTER"] = "1"
        started = time.monotonic()
        # Only the offline synthetic benchmark may capture the engine's raw diagnostics.
        process = await asyncio.create_subprocess_exec(
            *args, cwd=tmp, env=env, stdout=(asyncio.subprocess.DEVNULL if synthetic_log is None
                                          else synthetic_log), stderr=asyncio.subprocess.STDOUT,
            stdin=asyncio.subprocess.DEVNULL, start_new_session=True)
        try:
            async with aiohttp.ClientSession(
                    base_url=f"http://127.0.0.1:{port}", trust_env=False,
                    headers={"Authorization": f"Bearer {key}"},
                    timeout=aiohttp.ClientTimeout(total=300, connect=5)) as http:
                instance = Engine(process, http, Path(tmp), fc, pointer=pointer)
                await instance.ready()
                instance.startup_s = time.monotonic() - started
                yield instance
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 20)
                except asyncio.TimeoutError:
                    with suppress(ProcessLookupError):
                        process.kill()
                    await process.wait()
