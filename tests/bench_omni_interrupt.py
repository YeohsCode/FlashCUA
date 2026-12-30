"""O5 correction probe using generated media. No Live link or desktop input."""
import argparse
import asyncio
import re
import time

from bench_omni import engine, frame, report, synthesize, wire
from omni import gui

COUNT = "做语音测试。从一开始，慢慢用中文逐个数到三十，不读任何其他内容。"
CORRECT = "停止数数。现在只说“收到”，然后安静等待。"


async def probe(instance, cfg, audio):
    system, tools = gui.prompt(False, True, size=(1280, 736))
    payload = wire.init(system, tools, audio=True, slices=1, budget=15)
    async with instance.connect(payload) as ws:
        t = time.monotonic()
        elapsed = lambda: round(time.monotonic()-t, 4)
        index = None
        seen, after, tails, replies = [], [], set(), []
        pcm = {}
        before_audio = 0
        def send_event(i, text):
            tag = "live-" if cfg.baseline else "live-cut-"
            return wire.standalone(f"{tag}{i:.6f}", text)

        async def write():
            for i in range(cfg.seconds):
                await asyncio.sleep(max(0., i+1-elapsed()))
                while replies:
                    await ws.send_json(replies.pop(0))
                if i == 0:
                    await ws.send_json(send_event(1, "用户输入\n"+COUNT))
                if i == cfg.at:
                    content = "语音插话" if cfg.speech else "用户输入\n"+CORRECT
                    await ws.send_json(send_event(2, content))
                    report(correction_s=elapsed(), unit=i)
                await ws.send_json(wire.append(str(i), audio[i*32000:(i+1)*32000], frame(i, 1280, 736)))

        async def read():
            nonlocal index, before_audio
            async for message in ws:
                ev = message.json()
                unit, kind = ev.get("unit_index"), ev["type"]
                if kind == "session.closed":
                    raise RuntimeError(ev.get("reason"))
                if kind == "response.unit.started":
                    if any(item.get("event_id","").endswith("-2.000000") for item in ev["standalone_events"]):
                        index = unit
                        report(accepted_s=elapsed(), unit=unit)
                if kind == "response.spoken.end" and ev["reason"] == "live_interrupted":
                    tails.add(unit)
                    report(closed_s=elapsed(), unit=unit)
                if kind == "response.tool_call.done":
                    replies.append(wire.result(ev["tool_call_id"], dict(status="observation_only")))
                    report(unrequested_tool=1, unit=unit)
                if kind == "response.spoken.delta":
                    if fragment := wire.spoken(ev):
                        if index is None:
                            seen.append(fragment)
                        elif unit >= index:
                            after.append(fragment)
                        report(synthetic_reply=fragment, unit=unit, t=elapsed())
                    if ev.get("audio"):
                        size = len(wire.speech(ev))//2
                        pcm[unit] = pcm.get(unit, 0)+size
                        if index is None:
                            before_audio += size
                        report(samples=size, unit=unit, at=elapsed(), tail=int(unit in tails))
                if kind == "response.unit.committed" and unit == cfg.seconds-1:
                    return
        async with asyncio.timeout(cfg.seconds+12):
            await asyncio.gather(read(), write())
        answer = "".join(after)
        report(correction=index, boundaries=len(tails), prior_chars=len("".join(seen)), prior_samples=before_audio,
               new_samples=sum(v for i,v in pcm.items() if index is not None and i>=index and i not in tails),
               withheld_tail_samples=sum(pcm.get(i,0) for i in tails),
               continued_count=bool(re.search("[0-9一二三四五六七八九十]", answer)),
               correct_reply=re.sub(r"[，。!?！？,.\s]", "", answer)=="收到")


async def main(cfg):
    audio = bytearray(32000*cfg.seconds)
    if cfg.speech:
        data = synthesize(CORRECT)
        audio[cfg.at*32000:cfg.at*32000+len(data)] = data
    async with engine(fc=True, validated=cfg.verified, mode="kv_surgery", high=10500, low=6100, slices=1) as instance:
        await probe(instance, cfg, bytes(audio))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verified", action="store_true")
    parser.add_argument("--baseline", action="store_true", help="plain standalone event, no explicit turn closure")
    parser.add_argument("--speech", action="store_true", help="synthesized voice correction in place of typed text")
    parser.add_argument("--seconds", type=int, default=20)
    parser.add_argument("--at", type=int, default=8)
    cfg = parser.parse_args()
    if not 3 <= cfg.at <= cfg.seconds-6:
        parser.error("Leave time before and after the correction.")
    asyncio.run(main(cfg))
