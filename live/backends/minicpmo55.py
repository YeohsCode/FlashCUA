"""FlashCUA adapter for a persistent MiniCPM-o 5.5 full-duplex session."""
import asyncio
import json
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path

import numpy as np

from backends.rgb import RGBFrames
from omni import gui, protocol
from omni.engine import engine
from omni.session import Duplex

retry_warmup = False


@asynccontextmanager
async def client(argv):
    if len(argv) != 1:
        raise ValueError("Use live/omni.sh with explicit local settings.")
    config = json.loads(argv[0])
    use_pointer = bool(config.get("pointer_head"))
    use_zoom = bool(config.get("pointer_zoom"))
    crops = nullcontext()
    if use_zoom and not use_pointer:
        raise ValueError("missing pointer")
    if use_pointer:
        from omni.pointer import Pointer
        if ((config["execute"] and not use_zoom) or config["slices"] != 1 or any(config.get(k)
                for k in ("marks", "gallery", "only_marks", "screen_text", "point_tools"))):
            raise ValueError("incompatible pointer options")
        head = Pointer(config["pointer_head"])
    async with engine(pointer=use_pointer, **{k: config[k] for k in ("mode", "high", "low", "slices")}) as runtime:
        runtime.config = config
        # Live O5 is a local full-desktop client. Explicit benchmark modes
        # keep their original input contract, including the read-only head.
        runtime.desktop_ax = None
        if use_zoom or not any(config.get(k) for k in
                                ("pointer_head", "marks", "gallery", "screen_text", "point_tools")):
            from omni.accessibility import local_desktop
            runtime.desktop_ax = local_desktop()
        if use_zoom:
            from omni.crops import Crops
            from omni.screen_text import load
            load()
            if config.get("zoom_text"):
                load(True)
            crops = Crops(Path(__file__).resolve().parents[1] / ".run/o5-pointer/vpm")
        with crops as worker:
            if use_pointer:
                runtime.pointer_head = head
                runtime.crop_encoder = worker
            print(f"Local O5 started in {runtime.startup_s:.2f} s", flush=True)
            yield runtime


def bind(runtime, options, previous=None):
    # The launcher fixes capabilities at startup. A reconnect cannot elevate them.
    if options != runtime.config or options.get("dump") is not False:
        raise ValueError("O5 session configuration changed")
    return Session, RGBFrames(runtime)


def payload(config, size, *, ax=False):
    system, tools = gui.prompt(config["execute"], config["voice"], size=size,
                               pointer=bool(config.get("pointer_head")), zoom=config.get("pointer_zoom", False),
                               point_tools=config.get("point_tools", False),
                               marks=config.get("marks", False), only_marks=config.get("only_marks", False),
                               gallery=config.get("gallery", False), screen_text=config.get("screen_text", False))
    if ax:
        system, tools = gui.with_accessibility(system, tools, config["execute"])
    return protocol.init(system, tools, audio=config["voice"], slices=config["slices"], budget=config.get("budget"))


class Session(Duplex):
    @classmethod
    async def warm(cls, engine, frames, sizes, options, quiet):
        # Verify one real audio/video decode and FC handshake before publishing
        # a client endpoint. Nothing from this disposable KV survives the socket.
        rgb = np.zeros((448, 448, 3), np.uint8)
        if options.get("marks"):
            from omni.marks import gallery, label
            render = gallery if options.get("gallery") else label
            rgb, _ = render(rgb)
        if options.get("screen_text"):
            from omni.screen_text import find
            try:
                await asyncio.to_thread(find, rgb, "warm")
            except ValueError as error:
                if str(error) != "label_missing":
                    raise
        image = protocol.jpeg(rgb)
        if options.get("pointer_zoom"):
            await asyncio.to_thread(engine.crop_encoder, image, timeout=30)
        async with asyncio.timeout(75), engine.connect(payload(options, (448, 448), ax=getattr(engine, "desktop_ax", None) is not None)) as ws:
            await ws.send_json(protocol.append("warm", protocol.SILENCE, image))
            started = False
            while True:
                event = await ws.receive_json()
                if event["type"] == "response.unit.started":
                    started = event["input_id"] == "warm" and event["unit_index"] == 0
                if options.get("pointer_head") and event["type"] == "response.unit.started":
                    from omni.pointer import overview
                    overview(event)
                if event["type"] == "response.unit.committed" and started:
                    break
                if event["type"] == "session.closed":
                    raise RuntimeError("O5 warm-up failed")
        print("O5 full duplex, local media and tool protocol ready", flush=True)

    async def stream(self):
        async with self.engine.connect(payload(self.o, self.frame_size, ax=self.ax is not None)) as ws:
            await self.exchange(ws)
