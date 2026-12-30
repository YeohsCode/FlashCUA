"""Start Live on this Mac with local MLX weights, typed input, and no desktop access."""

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
def endpoint(run, port, key):
    """Publish complete credentials only after warmup. Never replace another run."""
    path = run.parent / "endpoint.json"
    if path.exists():
        raise SystemExit(f"{path} exists. Stop its server or choose a different LIVE_RUN.")
    private = run / ".endpoint"

    def publish():
        data = {"relay": f"127.0.0.1:{port}", "key": key, "asr": "0"}
        with os.fdopen(os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(data, f)
        os.link(private, path)
        print(f"Local endpoint {path} (typed input only)")

    try:
        yield publish
    finally:
        with suppress(FileNotFoundError):
            if private.samefile(path):
                path.unlink()
        private.unlink(missing_ok=True)


async def serve():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Set MLX_MODEL to the local model folder. Optional: LIVE_PORT (9000), "
               "LIVE_RUN (live/.run), LIVE_OPTIONS (JSON object).")
    parser.add_argument("command", nargs="?", default="serve", choices=["serve"])
    parser.parse_args()
    model = Path(os.environ.get("MLX_MODEL", "")).expanduser().resolve()
    if not os.environ.get("MLX_MODEL") or not (model / "config.json").is_file():
        parser.error("MLX_MODEL must be a local directory containing config.json")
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
    run = Path(tempfile.mkdtemp(prefix="mlx-", dir=root))
    os.environ.update(LIVE_ENGINE="mlx", MLX_MODEL=str(model), LIVENET=str(library),
                      LIVE_PORT=str(port), LIVE_KEY=secrets.token_hex(32))
    os.environ.pop("ASR_DIR", None)
    with endpoint(run, port, os.environ["LIVE_KEY"]) as publish:
        (run / "options.json").write_text(json.dumps(server.mlx_options(options)))
        print(f"Local Live run {run}")
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
        try:
            await server.main(run, [], wait_for_go=False, on_ready=publish)
        finally:
            loop.remove_signal_handler(signal.SIGTERM)


if __name__ == "__main__":
    os.umask(0o077)
    with suppress(KeyboardInterrupt, asyncio.CancelledError):
        asyncio.run(serve())
