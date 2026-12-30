"""Run local O5 on Metal. Desktop execution and speaker output are separately opt-in."""
import argparse
import asyncio
import os
from contextlib import suppress

from local_server import serve_local


async def serve():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["serve"], default="serve", nargs="?")
    parser.add_argument("--allow-input", action="store_true", help="enable pointer and literal text tools")
    parser.add_argument("--voice", action="store_true", help="generate speech and allow the mic button")
    parser.add_argument("--slices", type=int, choices=range(1, 10), default=1)
    parser.add_argument("--budget", type=int, choices=range(1, 46), help="non-spoken tokens per second")
    parser.add_argument("--screen-text", action="store_true", help="exact pixel label matching via local Apple Vision")
    parser.add_argument("--gallery", action="store_true", help="require single clicks from an enlarged visual gallery")
    parser.add_argument("--only-marks", action="store_true", help="use visual labels for all single clicks")
    parser.add_argument("--marks", action="store_true", help="experimental visual region labels on model input")
    parser.add_argument("--pointer-head", help="O5 patch pointer weights (.npz), read-only by default")
    parser.add_argument("--pointer-zoom", action="store_true",
                        help="refine a target on its source frame and require unique pixel text")
    parser.add_argument("--zoom-text", action="store_true",
                        help="also accept independent agreement of full and cropped local text readings")
    parser.add_argument("--point-tools", action="store_true", help="use one strict (x,y) field per location")
    parser.add_argument("--window-mode", choices=["capacity", "kv_surgery"], default="kv_surgery")
    parser.add_argument("--high", type=int, default=0)
    parser.add_argument("--low", type=int, default=0)
    args = parser.parse_args()
    if args.zoom_text and not args.pointer_zoom:
        parser.error("--zoom-text needs --pointer-zoom")
    if args.pointer_zoom and not args.pointer_head:
        parser.error("--pointer-zoom requires --pointer-head")
    if args.pointer_head and ((args.allow_input and not args.pointer_zoom) or
                              args.slices != 1 or args.marks or args.only_marks or
                              args.gallery or args.screen_text or args.point_tools):
        parser.error("--pointer-head requires a single slice, no other target tools, and --pointer-zoom for input")
    if args.window_mode == "kv_surgery" and (args.high, args.low) == (0, 0):
        args.high, args.low = 10500, 6100
    if args.window_mode == "kv_surgery" and not 0 < args.low < args.high <= 14336:
        parser.error("KV thresholds must leave space for the next media unit.")
    for key in ("OMNI_MODEL", "OMNI_SERVER"):
        if not os.environ.get(key):
            parser.error(f"Set {key} to the local path first.")
    await serve_local(parser, "minicpmo55", omni=dict(
        execute=args.allow_input, voice=args.voice, slices=args.slices, dump=False,
        mode=args.window_mode, high=args.high, low=args.low, budget=args.budget,
        pointer_head=args.pointer_head, pointer_zoom=args.pointer_zoom, zoom_text=args.zoom_text, point_tools=args.point_tools,
        marks=args.marks or args.only_marks or args.gallery,
        only_marks=args.only_marks or args.gallery, gallery=args.gallery, screen_text=args.screen_text))


if __name__ == "__main__":
    os.umask(0o077)
    with suppress(KeyboardInterrupt, asyncio.CancelledError):
        asyncio.run(serve())
