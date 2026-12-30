"""Real-time O5 Metal benchmark. Only generated test signals, never a desktop or mic."""
import argparse
import asyncio
import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "live"))
from omni import protocol as wire
from omni.engine import engine

# say(1) requires a seekable output. Write the same system voice directly to
# memory so the test never creates an audio file or touches the output device.
SYNTH = r"""
import AVFoundation
let args = CommandLine.arguments
let phrase = AVSpeechUtterance(string: args[2])
guard let voice = AVSpeechSynthesisVoice.speechVoices().first(where: { $0.name == args[1] })
    else { exit(1) }
phrase.voice = voice
let synth = AVSpeechSynthesizer()
var sentRate = false
synth.write(phrase) { buffer in
    guard let pcm = buffer as? AVAudioPCMBuffer else { exit(2) }
    if pcm.frameLength == 0 { exit(0) }
    guard let channel = pcm.floatChannelData?[0] else { exit(3) }
    if !sentRate {
        FileHandle.standardOutput.write(Data("\(Int(pcm.format.sampleRate))\n".utf8))
        sentRate = true
    }
    FileHandle.standardOutput.write(Data(bytes: channel, count: Int(pcm.frameLength) * 4))
}
RunLoop.main.run(until: Date().addingTimeInterval(30))
exit(4)
"""


def synthesize(text, voice="Tingting"):
    """Create 16 kHz mono s16le PCM entirely via pipes."""
    raw = subprocess.check_output(["/usr/bin/swift", "-e", SYNTH, voice, text], timeout=40)
    rate, samples = raw.split(b"\n", 1)
    return subprocess.check_output(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "f32le", "-ar", str(int(rate)),
         "-ac", "1", "-i", "pipe:0", "-ar", "16000", "-f", "s16le", "pipe:1"],
        input=samples, timeout=10)


SYSTEM = "你是中文语音助手。听清用户的请求后简短回答。用户需要查口令时，调用查询工具后照实读出结果。"
LOOKUP = {"type": "function", "function": {
    "name": "lookup", "description": "用画面中显示的大号数字查询两字中文口令。",
    "parameters": {"type": "object", "properties": {"number": {"type": "integer"}},
                   "required": ["number"]}}}
PASSCODES = ("松鼠", "芒果", "樱花", "海豚", "榴莲", "面包", "灯塔", "熊猫", "老虎")
QUESTIONS = [
    (1, "你好，屏幕上的大号数字是多少？请直接回答。"),
    (12, "请用画面中的数字调用查询工具，把查到的口令念给我听。"),
    (30, "记住我的代号是月亮。请复述一遍。"),
    (46, "我的代号改成了雪山。请确认。"),
    (62, "我现在的代号是什么？"),
    (88, "请用画面中的数字再查一次口令，然后告诉我结果。"),
    (124, "屏幕上的大号数字是多少？我的最新代号是什么？"),
    (149, "请查一下现在画面上的数字对应的口令，告诉我结果。"),
    (188, "请说出我的最新代号和屏幕上的数字。"),
    (211, "请把当前屏幕上的数字拿去查口令，念出结果。"),
    (248, "我现在的代号是什么？再告诉我屏幕上的大号数字。"),
    (275, "请查一下屏幕上的数字对应的口令，并念出来。"),
    (291, "我的最新代号是什么？")]


def number(i):
    return (i // 45 * 2 + 7) % 9 + 1


def frame(i, w, h):
    # High contrast moving test chart. No screen access, no recorded fixtures.
    image = Image.new("RGB", (w, h), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", h * 3 // 5)
    draw.text((w//2, h//2), str(number(i)), font=font, anchor="mm", fill="black")
    x = (i * 7) % w
    draw.rectangle([x, h-14, x+20, h-2], fill="#5086aa")
    return wire.jpeg(np.asarray(image))


def fixture(seconds, text):
    pcm = bytearray(seconds * 32000)
    for offset, question in QUESTIONS:
        if offset >= seconds:
            break
        if text:
            continue
        samples = synthesize(question)
        start = offset * 32000
        pcm[start:start + len(samples)] = samples
    return pcm


def swap():
    value = subprocess.check_output(["sysctl", "-n", "vm.swapusage"], text=True)
    return float(re.search(r"used *= *([0-9.]+)M", value)[1])


def rss(pid):
    value = subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)], text=True)
    return round(int(value) / 1024, 1)


def report(**fields):
    print(json.dumps(fields, ensure_ascii=False, separators=(",", ":")), flush=True)


async def replay(instance, ws, pcm, cfg):
    seconds = cfg.seconds
    start = time.monotonic()
    replies, pending, costs, latencies = {}, {}, [], []
    audio, calls, acks, ids, figures = [], [], [], {}, {}
    peak, total, backlog = 0, 0, 0
    first = {}
    metrics_seen = set()
    end = asyncio.Event()
    written = set()
    clock = lambda: round(time.monotonic() - start, 4)

    async def sender():
        nonlocal total, peak, backlog
        for i in range(seconds):
            # Deadlines are independent of every previous decode and tool response.
            await asyncio.sleep(max(0, i + 1 - clock()))
            img = None if cfg.no_video else await asyncio.to_thread(frame, i, cfg.width, cfg.height)
            if cfg.text and i in dict(QUESTIONS):
                await ws.send_json(wire.standalone(str(i), "用户：" + dict(QUESTIONS)[i]))
            buf = bytes(pcm[i * 32000:(i + 1) * 32000])
            ids[str(i)] = clock()
            await ws.send_json(wire.append(str(i), buf, img))
            total = i + 1
            backlog = max(backlog, total - len(replies))
            if i % 3 == 0 or i == seconds - 1:
                peak = max(peak, await asyncio.to_thread(rss, instance.process.pid))
                files = {p.suffix for p in instance.run.rglob("*") if p.is_file()}
                written.update(files)
                if files - {".csv"}:
                    raise RuntimeError("unexpected files " + str([p.name for p in instance.run.rglob("*") if p.is_file()][:14]))
            if i % 10 == 0:
                report(sent=i+1, done=len(replies), time_s=clock(), peak_mib=peak,
                       queue=total-len(replies), pcm_blocks=len(audio), calls=len(calls),
                       mean_ms=round(statistics.mean(costs), 1) if costs else None)

    async def reader():
        async for msg in ws:
            ev = msg.json()
            t, typ, u = clock(), ev["type"], ev.get("unit_index")
            if typ == "session.closed":
                raise RuntimeError("engine closed " + str(ev["reason"]))
            if typ == "response.unit.started":
                if ev["input_id"] != str(u):
                    raise RuntimeError("wrong input_id")
                for ack in ev.get("tool_events", ()):
                    acks.append(ack["tool_call_id"])
                if ev.get("standalone_events"):
                    report(accepted=u, events=[a.get("event_id") for a in ev["standalone_events"]])
            if typ == "response.tool_call.done":
                call = ev.get("call", {})
                call_id = ev["tool_call_id"]
                if call_id in pending:
                    raise RuntimeError("duplicate tool call")
                arg = call.get("arguments", {})
                n = arg.get("number") if isinstance(arg, dict) else None
                valid = call.get("name") == "lookup" and type(n) is int and 1 <= n <= 9
                content = {"口令": PASSCODES[n-1]} if valid else {"error":"invalid"}
                calls.append((t, u, n, valid and n == number(u)))
                pending[call_id] = content
                report(tool=call.get("name"), t=t, unit=u, n=n, expected=number(u), ok=valid)
                await ws.send_json(wire.result(call_id, content))
                first.setdefault("tool_s", t)
            if typ == "response.warning":
                report(warning=ev.get("code"))
            text = wire.spoken(ev)
            if text:
                figures[u] = figures.get(u, "") + text
                first.setdefault("text_s", t)
            if ev.get("audio"):
                chunk = wire.speech(ev)
                samples = np.frombuffer(chunk, "<i2")
                sound = int(np.abs(samples.astype(np.int32)).max())
                audio.append((u, t, len(samples) / wire.OUTPUT_RATE, sound))
                if sound > 60:
                    first.setdefault("voice_s", t)
                report(audio_unit=u, at=t, samples=len(samples), peak=sound)
            plain = not instance.fc and (typ == "response.done" or ev.get("kind") == "listen")
            if typ == "response.unit.committed" or plain:
                if u is None or str(u) not in ids or u in replies:
                    raise RuntimeError(f"bad unit reference {u}")
                elapsed = round(t - ids[str(u)], 4)
                replies[u] = t
                latencies.append(elapsed)
                if len(replies) == seconds:
                    end.set()
            if typ == "response.unit.metrics" or plain:
                metrics = ev.get("metrics", ev)
                elapsed = round(t - ids[str(u)], 4)
                if u in metrics_seen:
                    raise RuntimeError("duplicate metrics")
                metrics_seen.add(u)
                costs.append(metrics["wall_clock_ms"])
                values = {k: metrics[k] for k in ("kv_cache_length", "live_kv_cells", "live_window_events",
                          "live_window_units", "vision_tokens", "vision_slices",
                          "non_spoken_steps", "generate_ms", "cost_llm_ms", "cost_tts_ms",
                          "cost_tts_prep_ms", "cost_token2wav_ms") if k in metrics}
                report(unit=u, t=t, age=elapsed, cost=costs[-1], **values)
            if typ == "response.unit.timing":
                report(timings=u, **{k: v for k, v in ev.items() if k.startswith("cost_")})
        if not end.is_set():
            raise RuntimeError("premature close")

    async with asyncio.TaskGroup() as tg:
        receive = tg.create_task(reader())
        await sender()
        await asyncio.wait_for(end.wait(), timeout=seconds + 60)
        await asyncio.sleep(1.5)  # allow the last asynchronously synthesized samples
        receive.cancel()
    # Only the artificial spoken output is examined. Private Live prompts never enter this test.
    if cfg.inspect:
        for u in sorted(figures):
            report(synthetic_unit=u, reply=figures[u])
    stable = costs[10:] or costs
    gaps = [b[1]-a[1]-a[2] for a, b in zip(audio, audio[1:]) if b[0] in (a[0], a[0]+1)]
    report(summary=True, seconds=seconds, processed=len(replies), end_s=replies[seconds-1], measured=len(costs),
           top_queue=backlog, settled_ms=round(statistics.mean(stable), 2),
           all_ms=round(statistics.mean(costs), 2), peak_mib=peak,
           p95_s=round(float(np.percentile(latencies, 95)), 3), max_s=max(latencies),
           median_s=round(statistics.median(latencies), 3), tail_s=latencies[-1],
           voice_chunks=len(audio), voice_seconds=round(sum(a[2] for a in audio), 2),
           max_chunk_gap_s=round(max([0, *gaps]), 3), calls=len(calls),
           matched=sum(c[3] for c in calls), ack=sum(k in acks for k in pending),
           code_repeated=sum(ok and PASSCODES[n-1] in "".join(figures.get(j, "")
                             for j in range(u+1, u+14)) for _, u, n, ok in calls),
           files=sorted(written), **first)


async def main(cfg):
    pcm = fixture(cfg.seconds, cfg.text)
    start_swap = swap()
    report(config=vars(cfg), initial_swap_mib=start_swap)
    # This program never consumes user input, a microphone or a desktop frame.
    async with engine(fc=cfg.fc, mode=cfg.window, high=cfg.high, low=cfg.low,
                      context=cfg.context, slices=cfg.slices, validated=cfg.verified,
                      synthetic_log=sys.stderr if cfg.inspect else None) as instance:
        report(startup=instance.startup_s, pid=instance.process.pid)
        payload = wire.init(SYSTEM, [LOOKUP], fc=cfg.fc, audio=not cfg.mute,
                            slices=cfg.slices, video=not cfg.no_video)
        t = time.monotonic()
        async with instance.connect(payload) as ws:
            report(connected=time.monotonic()-t)
            await replay(instance, ws, pcm, cfg)
        report(swap_delta_mib=round(swap() - start_swap, 2))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for opt in ("fc", "text", "no-video", "mute", "inspect", "verified"):
        parser.add_argument("--" + opt, action="store_true")
    for opt, val in (("seconds", 300), ("width", 1280), ("height", 800), ("slices", 1),
                     ("high", 0), ("low", 0), ("context", 16384)):
        parser.add_argument("--" + opt, type=int, default=val)
    parser.add_argument("--window", default="capacity", choices=["capacity", "kv_surgery"])
    cfg = parser.parse_args()
    if not cfg.fc and (cfg.text or cfg.mute):
        parser.error("--text and --mute require --fc")
    asyncio.run(main(cfg))
