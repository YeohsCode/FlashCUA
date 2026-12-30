"""Offline O5 tool protocol probe. Generated geometry only. Has no Live input link."""
import argparse
import asyncio
import copy
import re
import time

import numpy as np
from PIL import Image, ImageDraw

from bench_omni import engine, report, wire
from omni import gui

REQUEST = "只点击画面里的红色圆形，确认它变绿后结束任务。"
DISTRACTORS = [(160, 200), (450, 400), (950, 140), (1200, 610)]


def synthetic(x, y, confirmed=False):
    image = Image.new("RGB", (1280, 736), "#fafafa")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 1280, 54), fill="#232323")
    for cx, cy in DISTRACTORS:
        draw.rounded_rectangle((cx-45, cy-30, cx+45, cy+30), radius=10, fill="#4777be")
    draw.ellipse((x-32, y-32, x+32, y+32), fill="green" if confirmed else "red")
    return np.asarray(image)


MODES = ("grid", "pixels", "qwen")
# Fixed OpenBMB O5 single-slice overview for this benchmark's 1280x736 input.
# image_size=448, rounded to multiples of 4 * patch_size (14).
OVERVIEW = (616, 336)


def instructions(cfg, mode):
    """Change only the coordinate instructions, keeping O5's point tool schema."""
    system, tools = gui.prompt(True, cfg.voice, point_tools=cfg.point_tools, marks=cfg.marks, only_marks=cfg.only_marks,
                               gallery=cfg.gallery)
    if mode == "grid":
        return system, tools
    # FlashCUA's Qwen hint says 720, but execution always uses all 736 rows.
    width, height = {"pixels": (1280, 736), "qwen": (1280, 720), "overview": OVERVIEW}[mode]
    grid = "左上角为(0,0)，右下角为(999,999)"
    if system.count(grid) != 1:
        raise ValueError("unexpected O5 coordinate prompt")
    system = system.replace(grid, f"画面为{width}x{height}，使用像素坐标，左上角为(0,0)，右下角为({width-1},{height-1})")
    tools = copy.deepcopy(tools)
    for tool in tools:
        props = tool["function"]["parameters"]["properties"]
        if "point" in props:
            props["point"] = {"type": "string", "description":
                              f"中心像素坐标 x,y，整数x从0到{width-1}，整数y从0到{height-1}"}
    return system, tools


def click_position(call, mode, point_tools):
    """Return the first action's source-frame coordinates without emitting input."""
    if mode != "grid" and isinstance(call, dict) and call.get("name") == "click":
        args = call.get("arguments")
        if (set(call) != {"name", "arguments"} or type(args) is not dict or
                set(args) != {"point"} or type(args["point"]) is not str):
            raise ValueError("invalid_fields")
        value = args["point"]
        if value.startswith("(") and value.endswith(")"):
            value = value[1:-1]
        match = re.fullmatch(r" *([0-9]{1,4}) *, *([0-9]{1,3}) *", value)
        if not match:
            raise ValueError("invalid_point")
        a, b = map(int, match.groups())
        width, height = OVERVIEW if mode == "overview" else (1280, 736)
        if a >= width or b >= height:
            raise ValueError("out_of_range")
        return "click", (a*1279/(width-1), b*735/(height-1))
    action = gui.parse(call, point_tools=point_tools)
    if action.kind != "click":
        return action.kind, None
    args = call["arguments"]
    a, b = gui.coordinates(args["point"]) if point_tools else (args["x"], args["y"])
    return action.kind, (a*1279/999, b*735/999)


async def probe(instance, cfg, x, y, mode):
    system, tools = instructions(cfg, mode)
    raw = [synthetic(x, y, value) for value in (False, True)]
    if cfg.marks or cfg.only_marks or cfg.gallery:
        from omni.marks import gallery, label
        render = gallery if cfg.gallery else label
        labelled = [render(image) for image in raw]
        raw = [image for image, boxes in labelled]
        report(labels=[(key, mark.x, mark.y) for key, mark in labelled[0][1].items()])
    payload = wire.init(system, tools, audio=cfg.voice, slices=cfg.slices, budget=cfg.budget or None)
    images = [wire.jpeg(image) for image in raw]
    confirmed = False
    replies = []
    async with instance.connect(payload) as ws:
        t = time.monotonic()
        elapsed = lambda: round(time.monotonic() - t, 3)
        calls = set()
        w, h = {"grid": (1000, 1000), "overview": OVERVIEW}.get(mode, (1280, 736))
        target = (round(x*(w-1)/1279), round(y*(h-1)/735))
        report(target=target, center=[x, y], coordinates=mode, slices=cfg.slices)

        async def write():
            for i in range(cfg.seconds):
                await asyncio.sleep(max(0, i+1-elapsed()))
                while replies:
                    await ws.send_json(replies.pop(0))
                if i == 0:
                    await ws.send_json(wire.standalone("live-1", "用户输入\n"+REQUEST))
                await ws.send_json(wire.append(str(i), wire.SILENCE, images[confirmed]))

        async def read():
            nonlocal confirmed
            async for msg in ws:
                event = msg.json()
                typ, i = event["type"], event.get("unit_index")
                if typ == "session.closed":
                    raise RuntimeError(event.get("reason"))
                if typ == "response.tool_call.begin":
                    report(begin=event.get("tool_call_id"), unit=i, t=elapsed())
                if typ == "response.tool_call.done":
                    call, uid = event.get("call"), event["tool_call_id"]
                    if uid in calls:
                        raise RuntimeError("duplicate tool ID")
                    calls.add(uid)
                    point = error = None
                    try:
                        if (cfg.marks or cfg.only_marks or cfg.gallery) and call and call.get("name") == "click_mark":
                            key = call.get("arguments", {}).get("id")
                            box = labelled[int(confirmed)][1].get(key) if type(key) is int else None
                            if not box or set(call["arguments"]) != {"id"}:
                                raise ValueError("unknown_mark")
                            report(mark=key, unit=i)
                            a, b = box.point(1280,736)
                            call = {"name": "click", "arguments": {"x": a, "y": b}}
                        kind, point = click_position(call, mode, cfg.point_tools)
                        if point is not None:
                            error = float(np.hypot(point[0]-x, point[1]-y))
                        hit = error is not None and error <= 32
                        result = dict(status="delivered", screen_changed=hit and not confirmed,
                                      needs_visual_check=True)
                        if kind == "finish":
                            result = dict(status="noted")
                        confirmed |= hit
                    except ValueError as exc:
                        result = dict(status="invalid_arguments", code=str(exc))
                    if len(calls) == 1:
                        report(first=mode, center=[x, y], prediction=point, error=error,
                               hit=error is not None and error <= 32, t=elapsed())
                    if not call:
                        report(error=event.get("error"), synthetic_response=event.get("full_text"))
                    report(done=uid, call=call, unit=i, result=result, t=elapsed())
                    replies.append(wire.result(uid, result))
                if typ == "response.unit.metrics":
                    report(unit=i, ms=round(event["wall_clock_ms"]), cells=event["live_kv_cells"],
                           steps=event["non_spoken_steps"], t=elapsed())
                if typ == "response.unit.committed" and i == cfg.seconds-1:
                    return
                if text := wire.spoken(event):
                    report(reply=text, unit=i)
        async with asyncio.timeout(cfg.seconds*5+30):
            await asyncio.gather(write(), read())
        if not calls:
            report(first=mode, center=[x, y], prediction=None, error=None, hit=False, t=None)
        report(hit=confirmed, calls=len(calls), elapsed=elapsed())


def targets(cfg):
    if cfg.seed is None:
        return [(944, 546), (284, 342), (698, 173)][:cfg.cases]
    rng = np.random.default_rng(cfg.seed)
    spots = []
    while len(spots) < cfg.cases:
        x, y = int(rng.integers(64, 1216)), int(rng.integers(114, 676))
        if all((x-a)**2+(y-b)**2 > 110**2 for a,b in DISTRACTORS):
            spots.append((x,y))
    return spots


async def mlx_first_click(spots):
    """Same RGB task and first-point score. Quiet discards every output packet."""
    import backends
    import session
    from server import Quiet

    backend = backends.load("mlx")
    async with backend.client([]) as instance:
        for x, y in spots:
            cls, frames = backend.bind(instance, {})
            s = cls(instance, Quiet(), frames, {"sampling": {"temperature": 0.0}, "small": [], "desktop": True})
            try:
                frame = session.Frame(1, 100, 1280, 736, 0, "01", (), session.now(),
                                      view=1, raw=synthetic(x, y).tobytes())
                s.latest = frame
                await s.prime(frame)
                s._say(session.now(), frame.t, REQUEST)
                await s.turn(frame)
                click = re.fullmatch(r"«click!([0-9]+),([0-9]+)»", s.log[-1]["text"])
                if click:
                    a, b = map(int, click.groups())
                    error = float(np.hypot(x-a, y-b))
                    report(center=[x,y], prediction=[a,b], error=round(error,2), hit=error <= 32)
                else:
                    report(center=[x,y], prediction=None, hit=False)
            finally:
                s.closed = True
                s.prefixes.clear()


async def main(cfg):
    spots = targets(cfg)
    if cfg.mlx:
        return await mlx_first_click(spots)
    async with engine(mode="kv_surgery", high=cfg.high, low=cfg.low,
                      slices=cfg.slices, validated=cfg.verified) as instance:
        for index, (x, y) in enumerate(spots):
            # Rotate run order across targets. Each probe has an independent session.
            start = index % len(MODES)
            modes = MODES[start:] + MODES[:start] if cfg.coordinates == "compare" else (cfg.coordinates,)
            for mode in modes:
                await probe(instance, cfg, x, y, mode)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verified", action="store_true")
    parser.add_argument("--voice", action="store_true")
    parser.add_argument("--slices", type=int, default=1)
    parser.add_argument("--seconds", type=int, default=8)
    parser.add_argument("--cases", type=int, default=1)
    parser.add_argument("--coordinates", choices=(*MODES, "compare", "overview"), default="grid",
                        help="O5 point-tool coordinate convention (offline only)")
    parser.add_argument("--seed", type=int, help="draw fresh positions for a held-out check")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--mlx", action="store_true", help="first proposal only, same positions via local Qwen4")
    mode.add_argument("--point-tools", action="store_true")
    mode.add_argument("--marks", action="store_true")
    mode.add_argument("--gallery", action="store_true")
    mode.add_argument("--only-marks", action="store_true", help="ablate unlabelled single clicks")
    parser.add_argument("--budget", type=int, default=0)
    parser.add_argument("--high", type=int, default=10500)
    parser.add_argument("--low", type=int, default=6100)
    cfg = parser.parse_args()
    if cfg.coordinates != "grid" and not cfg.point_tools:
        parser.error("--coordinates other than grid requires --point-tools")
    if cfg.coordinates == "overview" and cfg.slices != 1:
        parser.error("--coordinates overview requires --slices 1")
    if cfg.cases < 1:
        parser.error("--cases must be positive")
    if cfg.cases > 3 and cfg.seed is None:
        parser.error("more than three cases requires --seed")
    asyncio.run(main(cfg))
