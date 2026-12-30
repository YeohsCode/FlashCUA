"""Exercise real O5 FC on in-memory synthetic Live frames. No UI or input sink."""
import argparse
import asyncio
import json
import queue
from random import Random
import sys

from encoder import WORK, ROOT
from scenes import scene, W, H
import unseen
import spelling
sys.path.insert(0, str(ROOT / "live"))
import wire
from backends.minicpmo55 import bind, engine, Session
from omni.pointer import Pointer
from session import now


class DiagnosticPointer(Pointer):
    """Only for synthetic inputs. Observe the actual live score before rejection."""
    def predict(self, *args):
        result = super().predict(*args)
        self.score = float(result[2][0])
        return result


class Sink:
    def __init__(self):
        self.frames = queue.Queue()
        self.result = self.at = None

    def recv(self, timeout):
        try:
            return self.frames.get(timeout=timeout/1000)
        except queue.Empty:
            return None

    def send(self, kind, data):
        if kind == wire.COMMAND:
            raise AssertionError("read-only probe attempted input")
        if kind == wire.LOG:
            event = json.loads(data)
            if event.get("stuck"):
                raise RuntimeError(event.get("omni_stop", "unexpected stop"))
            if self.result is None and any(k in event for k in ("proposal", "outcome")):
                self.result = event
                self.at = now()


def options(pointer):
    return dict(execute=False, voice=False, dump=False, slices=1, budget=18,
                point_tools=not pointer, pointer_head="enabled" if pointer else None)


async def trial(runtime, pointer, rgb, label):
    name, left, top, right, bottom = label
    sink = Sink()
    runtime.config = cfg = options(pointer)
    cls, frames = bind(runtime, cfg)
    observed = {}
    runtime.pointer_head.score = None

    class TrialSession(cls):
        def _call(self, ev, source, label_result=None):
            if sink.result is not None:
                return
            if pointer:
                call = ev.get("call")
                args = call.get("arguments") if isinstance(call, dict) else None
                observed["generated"] = args.get("target") if isinstance(args, dict) else None
            super()._call(ev, source, label_result)
            if sink.result is None:
                # Stop after the first complete call even for malformed coordinates.
                sink.result = {"outcome": "rejected"}
                sink.at = now()

    session = TrialSession(runtime, sink, frames, cfg)
    image = wire.whole(rgb.tobytes())
    sink.frames.put((wire.CTRL, wire.ctrl(omni=2, frame_size=[W, H], execute=False, voice=False)))
    start = now()
    sink.frames.put((wire.SAY, wire.say(start, f"请指出画面里「{name}」的中心位置。只提议一次。")))
    task = asyncio.create_task(session.run())
    try:
        for n in range(100):
            sink.frames.put((wire.FRAME, wire.frame(n, now(), wire.NONE if n == 0 else n-1,
                                                    W, H, 0, image if n == 0 else b"")))
            await asyncio.sleep(.1)
            if task.done() or sink.result is not None:
                break
        point = None
        if sink.result and "proposal" in sink.result:
            point = tuple(map(int, sink.result["proposal"].split(",")))
        hit = point is not None and left <= point[0] <= right and top <= point[1] <= bottom
        if pointer:
            observed["score"] = runtime.pointer_head.score
        return dict(mode="pointer" if pointer else "direct", target=name, box=label[1:],
                    point=point, hit=hit, outcome=(sink.result or {"outcome": "timeout"}).get("outcome", "proposal"),
                    ms=round((sink.at or now())-start), **observed)
    finally:
        session.closed = True
        session.wake.set()
        await task


async def run(args):
    async with engine(mode="kv_surgery", high=10500, low=6100, slices=1,
                      pointer=True, validated=args.verified) as runtime:
        runtime.pointer_head = DiagnosticPointer(args.head)
        await Session.warm(runtime, None, None, options(True), None)
        for split, count, start in (("ood", args.cases, 8), ("unseen", args.novel, 4),
                                    ("blind", args.blind, 0)):
            # Exclude exploratory scenes while balancing order in each class.
            for i in range(start, start+count):
                if split == "blind":
                    rgb, targets = spelling.scene(split, i)
                elif split == "unseen":
                    rgb, targets = unseen.scene(i)
                else:
                    rgb, targets = scene(split, i)
                label = Random(f"pair:87351:{split}:{i}").choice(targets)
                # Counterbalance within each class, including the even/odd icon/text split.
                order = (i//2 if split == "ood" else i) % 2
                for use_head in ((False, True) if order else (True, False)):
                    sample = await trial(runtime, use_head, rgb, label)
                    print(json.dumps(dict(split=split, scene=i, **sample), ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--head", default=WORK / "pointer.npz")
    parser.add_argument("--verified", action="store_true", help="bundle previously verified on this host")
    parser.add_argument("--cases", type=int, default=8)
    parser.add_argument("--novel", type=int, default=4)
    parser.add_argument("--blind", type=int, default=0)
    asyncio.run(run(parser.parse_args()))
