"""Shared loopback launcher for local Live inference engines."""

import argparse
import asyncio
import json
import os
import secrets
import signal
import tempfile
from contextlib import contextmanager, suppress
from pathlib import Path

import server


LIVE = Path(__file__).resolve().parent


@contextmanager
def endpoint(run, port, key, *, omni=None):
    """Publish complete credentials only after warmup. Never replace another run."""
    path = run.parent / "endpoint.json"
    if path.exists():
        raise SystemExit(f"{path} exists. Stop its server or choose a different LIVE_RUN.")
    private = run / ".endpoint"

    def publish():
        data = {"relay": f"127.0.0.1:{port}", "key": key, "asr": "0"}
        if omni is not None:
            # A pre-duplex preview (accepts asr=0/1) must reject this endpoint.
            data.update(asr="omni-v1", pixel_coordinates=True, voice=omni["voice"], execute=omni["execute"])
            if omni.get("marks"):
                data.update(marks=True)
            if omni.get("gallery"):
                data.update(gallery=True)
        with os.fdopen(os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(data, f)
        os.link(private, path)
        print(f"Local endpoint {path}")

    try:
        yield publish
    finally:
        with suppress(FileNotFoundError):
            if private.samefile(path):
                path.unlink()
        private.unlink(missing_ok=True)


async def serve_local(parser, name, *, omni=None):
    library = LIVE / "net/target/release/liblivenet.dylib"
    if not library.is_file():
        parser.error("Build live/net in release mode into live/net/target first.")
    try:
        port = int(os.environ.get("LIVE_PORT", "9000"))
        options = json.loads(os.environ.get("LIVE_OPTIONS") or "{}")
    except ValueError as e:
        parser.error(str(e))
    if not 1 <= port <= 65535 or not isinstance(options, dict):
        parser.error("Expected LIVE_PORT in 1..65535 and LIVE_OPTIONS as a JSON object.")
    root = Path(os.environ.get("LIVE_RUN") or LIVE / ".run").expanduser().resolve()
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix=name + "-", dir=root))
    os.environ.update(LIVE_ENGINE=name, LIVENET=str(library),
                      LIVE_PORT=str(port), LIVE_KEY=secrets.token_hex(32))
    os.environ.pop("ASR_DIR", None)
    if omni is not None and options:
        parser.error("Use the O5 launcher flags for this engine.")
    with endpoint(run, port, os.environ["LIVE_KEY"], omni=omni) as publish:
        (run / "options.json").write_text(json.dumps(omni if omni is not None else server.mlx_options(options)))
        print(f"Local Live run {run}")
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
        try:
            argv = [json.dumps(omni)] if omni is not None else []
            await server.main(run, argv, wait_for_go=False, on_ready=publish)
        finally:
            loop.remove_signal_handler(signal.SIGTERM)
