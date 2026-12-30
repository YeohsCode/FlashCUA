"""Start Live on this Mac with local MLX weights, typed input, and an explicit window or desktop client."""

import argparse
import asyncio
import os
from contextlib import suppress
from pathlib import Path

from local_server import endpoint, serve_local


async def serve():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Set MLX_MODEL to the local model folder. Optional: LIVE_PORT (9000), "
               "LIVE_RUN (live/.run), LIVE_OPTIONS (JSON object).")
    parser.add_argument("command", nargs="?", default="serve", choices=["serve"])
    parser.add_argument("--desktop", action="store_true", help="describe the visible desktop to the model")
    if parser.parse_args().desktop:
        import json
        options = json.loads(os.environ.get("LIVE_OPTIONS") or "{}")
        if not isinstance(options, dict):
            parser.error("LIVE_OPTIONS must be an object")
        os.environ["LIVE_OPTIONS"] = json.dumps(dict(options, desktop=True))
    model = Path(os.environ.get("MLX_MODEL", "")).expanduser().resolve()
    if not os.environ.get("MLX_MODEL") or not (model / "config.json").is_file():
        parser.error("MLX_MODEL must be a local directory containing config.json")
    os.environ["MLX_MODEL"] = str(model)
    await serve_local(parser, "mlx")


if __name__ == "__main__":
    os.umask(0o077)
    with suppress(KeyboardInterrupt, asyncio.CancelledError):
        asyncio.run(serve())
