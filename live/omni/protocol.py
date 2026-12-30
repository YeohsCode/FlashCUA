"""Boundaries of the pinned OpenBMB full-duplex WebSocket protocol."""
import base64
import binascii
import io

import numpy as np
from PIL import Image

INPUT_RATE, OUTPUT_RATE = 16_000, 24_000
SILENCE = bytes(INPUT_RATE * 2)


def init(system, tools, *, fc=True, audio=True, slices=1, video=True, budget=None):
    if type(slices) is not int or not 1 <= slices <= 9:
        raise ValueError("invalid vision slice budget")
    payload = dict(mode="full_duplex", use_tts=True, fc_duplex=fc, max_slice_nums=slices)
    if fc:
        payload.update(
            input_mode="omni" if video else "audio", generate_audio=audio,
            system={"segments": [{"kind": "text", "text": system}], "tools": tools},
            config={"decode_mode": "greedy", "decoding_policy": "constrained_decoding"})
        if budget is not None:
            if type(budget) is not int or not 1 <= budget <= 45:
                raise ValueError("invalid non-spoken budget")
            payload["config"]["unit_policy"] = {
                "non_spoken_budgets_while_listening": [budget],
                "non_spoken_budgets_while_speaking": [min(25, budget)]}
    else:
        payload.update(system_prompt=system)
    return payload


def jpeg(rgb):
    """One complete, reconstructed RGB frame. Model resizing is done by OpenBMB."""
    output = io.BytesIO()
    Image.fromarray(rgb).save(output, format="JPEG", quality=91, subsampling=0)
    return output.getvalue()


def encode(data):
    return base64.b64encode(data).decode("ascii")


def append(input_id: str, pcm: bytes, image: bytes | None):
    if len(pcm) != 2 * INPUT_RATE:
        raise ValueError("one unit needs 16000 mono PCM samples")
    samples = np.frombuffer(pcm, dtype="<i2").astype("<f4") / 32768.0
    body = {"input_id": input_id, "audio": encode(samples)}
    if image is not None:
        if not image:
            raise ValueError("empty image")
        body["video_frames"] = [encode(image)]
    return {"type": "input.append", "input": body}


def speech(event):
    """Return mono s16le. Reject malformed, non-finite or unexpectedly long chunks."""
    if event.get("sample_rate", OUTPUT_RATE) != OUTPUT_RATE:
        raise ValueError("unsupported speech rate")
    try:
        data = base64.b64decode(event["audio"], validate=True)
    except (KeyError, TypeError, binascii.Error) as e:
        raise ValueError("bad audio envelope") from e
    if not data or len(data) % 4 or len(data) > 4 * OUTPUT_RATE * 4:
        raise ValueError("bad speech size")
    samples = np.frombuffer(data, dtype="<f4")
    if not np.all(np.isfinite(samples)):
        raise ValueError("invalid speech samples")
    return np.rint(np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()


def standalone(event_id, text):
    return {"type": "input.standalone_event", "event_id": event_id, "content": text}


def result(call_id, content):
    return {"type": "input.tool_result", "tool_call_id": call_id, "content": content}


def spoken(event):
    if event.get("type") == "response.spoken.delta":
        return "".join(s["text"] for s in event.get("steps", []) if s.get("kind") == "text")
    if event.get("type") == "response.output.delta" and event.get("kind") == "text":
        return event["text"]
    return ""
