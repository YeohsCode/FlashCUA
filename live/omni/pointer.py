"""Read-only, single-slice O5 grounding. No access to the desktop or input link."""
import base64
import binascii
import zlib

import numpy as np

DIM = 2048
WIDTH = 128
NULL_SCORE = 6.
LOGIT_SCALE = 24.
SHAPES = {
    "mean": (DIM,), "scale": (DIM,),
    "visual.weight": (WIDTH, DIM), "visual.bias": (WIDTH,),
    "local.weight": (WIDTH, WIDTH, 3, 3), "local.bias": (WIDTH,),
    "key.weight": (WIDTH, 2*WIDTH), "key.bias": (WIDTH,),
    "query.weight": (WIDTH, DIM), "query.bias": (WIDTH,),
    "offset.0.weight": (192, 3*WIDTH), "offset.0.bias": (192,),
    "offset.2.weight": (16, 192), "offset.2.bias": (16,),
}


def unpack(data, shape):
    size = int(np.prod(shape)) * 4
    if type(data) is not str or len(data) != ((size+2)//3)*4:
        raise ValueError("pointer_size")
    try:
        raw = base64.b64decode(data, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("pointer_data") from None
    if len(raw) != size:
        raise ValueError("pointer_size")
    result = np.frombuffer(raw, dtype="<f4").reshape(shape)
    if not np.isfinite(result).all() or np.max(np.abs(result)) > 1e5:
        raise ValueError("pointer_values")
    return result


def target_query(event):
    call = event.get("call")
    if (type(call) is not dict or set(call) != {"name", "arguments"} or
            call["name"] != "propose_target" or type(call["arguments"]) is not dict or
            set(call["arguments"]) != {"target"}):
        raise ValueError("invalid_pointer_call")
    text = call["arguments"]["target"]
    if type(text) is not str or not text.strip() or len(text.encode()) > 512 or not text.isprintable():
        raise ValueError("invalid_pointer_target")
    return event.get("pointer_query")


def overview(event):
    value = event.get("pointer")
    if not isinstance(value, dict):
        raise ValueError("missing_overview")
    h, w, dim = (value.get(k) for k in ("rows", "cols", "dim"))
    if (any(type(v) is not int or v < 1 for v in (w, h, dim)) or
            w*h > 256 or dim != DIM):
        raise ValueError("pointer_grid")
    return unpack(value.get("data"), (h, w, dim))


def unit(x):
    return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1e-12)


def describe(words, vectors, version):
    """Mix native embeddings with fixed spelling features, without a lookup vocabulary."""
    if version == 1:
        return vectors
    if version != 2 or vectors.shape != (len(words), DIM):
        raise ValueError("pointer_description")
    spelling = np.zeros_like(vectors)
    for row, word in zip(spelling, words):
        word = word.casefold()
        for i, char in enumerate(word):
            # Character identity and positions from both ends transfer to new words.
            for tag, weight in (("*", 1.), (f"L{i}", 1.), (f"R{len(word)-1-i}", .8)):
                row[zlib.crc32((tag+"|"+char).encode()) % DIM] += weight
    return unit(spelling) + .2*unit(vectors)


def layer(x):
    return (x-x.mean(-1, keepdims=True))/np.sqrt(x.var(-1, keepdims=True)+1e-5)


def silu(x):
    return x/(1+np.exp(-np.clip(x, -80, 80)))


class Pointer:
    def __init__(self, path):
        with np.load(path, allow_pickle=False) as state:
            self.version = state["version"].item()
            if self.version not in (1, 2):
                raise ValueError("pointer_version")
            self.p = {}
            for key, shape in SHAPES.items():
                value = state[key]
                if value.shape != shape or value.dtype != np.float32 or not np.isfinite(value).all():
                    raise ValueError("pointer_weights")
                self.p[key] = value
        if (self.p["scale"] <= 0).any():
            raise ValueError("pointer_scale")

    def linear(self, x, name):
        weight = self.p[name+".weight"]
        return x @ weight.reshape(weight.shape[0], -1).T + self.p[name+".bias"]

    def predict(self, grid, queries, size):
        """One image, one or more pooled O5 token embeddings. No candidate boxes."""
        h, w, d = grid.shape
        if d != DIM or queries.ndim != 2 or queries.shape[1] != DIM:
            raise ValueError("pointer_input")
        x = np.clip((grid.astype(np.float32)-self.p["mean"])/self.p["scale"], -6, 6)
        z = silu(layer(self.linear(x, "visual")))
        pad = np.pad(z, ((1, 1), (1, 1), (0, 0)))
        windows = np.lib.stride_tricks.sliding_window_view(pad, (3, 3), (0, 1))
        near = silu(layer(self.linear(windows.reshape(h, w, -1), "local")))
        tokens = np.concatenate([z, near], axis=-1).reshape(h*w, -1)
        q = unit(self.linear(unit(queries)*DIM**.5, "query"))
        scores = LOGIT_SCALE * (q @ unit(self.linear(tokens, "key")).T)
        chosen = scores.argmax(-1)
        confidence = 1 / (np.exp(scores-scores.max(-1, keepdims=True)).sum(-1) +
                          np.exp(NULL_SCORE-scores.max(-1)))
        joint = np.concatenate([tokens[chosen], q*WIDTH**.5], axis=-1)
        logits = self.linear(silu(self.linear(joint, "offset.0")), "offset.2")
        offsets = logits.reshape(-1, 2, 8).argmax(-1)
        patch = np.stack([chosen % w, chosen // w], axis=-1)
        scale = np.asarray(size) / [w, h]
        point = (patch+(offsets+.5)/8)*scale-.5
        center = (patch+.5)*scale-.5
        return np.rint(point).astype(int), np.rint(center).astype(int), confidence

    def propose(self, grid, query, size, *, target=None):
        if grid is None:
            raise ValueError("missing_overview")
        word = unpack(query, (DIM,))
        if not np.any(word):
            raise ValueError("empty_query")
        if self.version == 2 and (not isinstance(target, str) or not target.strip()):
            raise ValueError("missing_pointer_target")
        point, _, confidence = self.predict(grid, describe([target], word[None], self.version), size)
        if not np.isfinite(confidence[0]) or confidence[0] < .5:
            raise ValueError("uncertain_pointer")
        x, y = map(int, point[0])
        if not (0 <= x < size[0] and 0 <= y < size[1]):
            raise ValueError("pointer_bounds")
        return x, y
