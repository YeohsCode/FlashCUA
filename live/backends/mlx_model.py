"""Metal worker for Qwen4. Only imported by the MLX adapter, inside its worker."""

import hashlib
import json
import time
from contextlib import closing
from dataclasses import dataclass

import mlx.core as mx
import numpy as np
import xgrammar as xgr
from mlx_vlm import load
from mlx_vlm.apc import _clone_prompt_cache_for_apc
from mlx_vlm.generate import generate_step
from tokenizers.decoders import DecodeStream

from . import pointer
from .ninfer import GRAMMAR, PLAIN


# XGrammar negated character classes can exclude non-ASCII text. Same positive
# Unicode range as Live's Windows backend. The RIL productions are shared.
UNICODE = r'[\x20-\x21\x23-\x5b\x5d-\u00aa\u00ac-\u00ba\u00bc-\ud7ff\ue000-\U0010ffff]'
CHUNK = 512


class RIL:
    """Mask only the answer. During reasoning allow the normal Qwen vocabulary."""

    def __init__(self, engine, thinking, limit):
        self.matcher = xgr.GrammarMatcher(engine.grammar)
        self.thinking = thinking
        self.mark = engine.mark
        # Reserve part of the existing budget for one complete RIL answer.
        # Only close reasoning. Never synthesize the action or its arguments.
        self.remaining = limit - min(128, limit // 4)
        self.mask = xgr.allocate_token_bitmask(1, engine.vocab)
        self.shifts = mx.arange(32, dtype=mx.uint32)
        self.first = True
        if not thinking:  # models.qwen put the opening bracket in the prompt
            if not self.matcher.accept_string("«"):
                raise ValueError("Unexpected RIL lead")

    def __call__(self, tokens, logits):
        if self.first:
            self.first = False
        else:
            token = tokens[-1].item()
            if self.thinking:
                self.thinking = token != self.mark
            elif not self.matcher.accept_token(token):
                raise RuntimeError("Token outside the Live RIL grammar")
        if self.thinking:
            if self.remaining == 0:
                return mx.where(mx.arange(logits.shape[-1]) == self.mark, mx.zeros_like(logits), -mx.inf)
            self.remaining -= 1
            return logits
        if self.matcher.is_terminated():
            return logits
        if not self.matcher.fill_next_token_bitmask(self.mask):
            return logits
        words = mx.array(self.mask.numpy().view(np.uint32).reshape(-1, 1))
        allowed = ((words >> self.shifts) & 1).reshape(-1)[:logits.shape[-1]]
        return mx.where(allowed != 0, logits, -mx.inf)


def grid(f):
    return (1, f.h // 16, f.w // 16)


def identity(pos, f):
    # Frame objects own their decoded bytes. Duplicated frames and a later
    # frame with identical pixels may both reuse a prefix. Pad IDs alone cannot.
    return (pos, f.w, f.h, hashlib.sha256(f.raw).digest())


@dataclass
class Prefix:
    ids: tuple
    images: tuple
    cache: list

    def matches(self, ids, images):
        n = len(self.ids)
        if not n or ids[:n] != self.ids:
            return False
        return tuple(im for im in images if im[0] < n) == self.images


def resume(slots, slot, ids, images, lm):
    """Hybrid QSA and recurrent states cannot be trimmed to a shorter prefix."""
    hits = [(len(p.ids), name) for name, p in slots.items()
            if p.matches(ids, images) and (slot != "live" or len(p.ids) < len(ids))
            and p.cache[lm.model.fa_idx].offset == len(p.ids)]
    if hits:
        n, name = max(hits)
        if name == slot or (name == "prime" and slot == "live"):
            return n, slots.pop(name).cache
        # Keep a stable history boundary while the screen keeps changing.
        duplicate = _clone_prompt_cache_for_apc(slots[name].cache)
        if duplicate is not None:
            return n, duplicate
    return 0, lm.make_cache()


class Engine:
    def __init__(self, path, worker):
        self.worker = worker
        config = json.loads((path / "config.json").read_text())
        if (config.get("model_type") != "qwen4_moe"
                or config.get("quantization", {}).get("bits") != 4
                or not config.get("vision_config")):
            raise ValueError("Expected local Qwen4 MoE MLX 4-bit vision weights")
        if not mx.metal.is_available():
            raise RuntimeError("MLX Metal is unavailable")
        mx.set_default_device(mx.gpu)
        mx.set_cache_limit(2 * 1024**3)
        start = time.monotonic()
        self.model, self.processor = load(str(path), trust_remote_code=False)
        self.tokenizer = tok = self.processor.tokenizer
        self.pad = config["image_token_id"]
        self.vocab = config["text_config"]["vocab_size"]
        self.eos = config["eos_token_id"]
        self.mark, = tok.encode("</think>", add_special_tokens=False)
        info = xgr.TokenizerInfo.from_huggingface(tok, vocab_size=self.vocab, stop_token_ids=self.eos)
        self.grammar = xgr.GrammarCompiler(info).compile_grammar(pointer.grammar(GRAMMAR).replace(PLAIN, UNICODE))
        print(f"Qwen4 MLX 4-bit ready on {mx.default_device()} in {time.monotonic() - start:.2f}s",
              flush=True)

    def pixels(self, frames):
        if not frames:
            return None, None
        batch = self.processor.image_processor(
            images=[np.frombuffer(f.raw, np.uint8).reshape(f.h, f.w, 3) for f in frames],
            min_pixels=1024, max_pixels=max(f.w * f.h for f in frames),
        )
        thw = np.asarray(batch["image_grid_thw"])
        if not np.array_equal(thw, [grid(f) for f in frames]):
            raise ValueError("The image processor resized a Live frame")
        return mx.array(batch["pixel_values"]), mx.array(thw, dtype=mx.int32)

    def generate(self, ids, at, slots, slot, limit, *, sample, never, effort, grammar, check):
        check()
        lm = self.model.language_model
        ids = tuple(ids)
        images = tuple(identity(pos, f) for pos, f in at)
        n, cache = resume(slots, slot, ids, images, lm)
        if n == len(ids):
            slots[slot] = Prefix(ids, images, cache)
            return

        # Vision runs only on newly appended frames. mRoPE positions, however,
        # must be derived from *all* image grids, including those already in KV.
        tokens = mx.array(ids, dtype=mx.int32)[None, :]
        grids = mx.array([grid(f) for _, f in at], dtype=mx.int32) if at else None
        positions, deltas = lm.get_rope_index(tokens, grids, None, None)
        lm._position_ids, lm._rope_deltas = positions, deltas
        pixels, suffix_grids = self.pixels([f for pos, f in at if pos >= n])
        ril = RIL(self, effort != "off", limit) if grammar and limit else None
        decoder = DecodeStream(skip_special_tokens=False)
        check()

        # Stable system boundary for screen changes before the first action,
        # and for the occasional history rewrite. Never trim recurrent state.
        boundary = at[0][0] - 1 if at and not n else 0

        def checkpoint(done, state):
            check()
            if done == boundary:
                copy = _clone_prompt_cache_for_apc(state)
                if copy is not None:
                    slots["system"] = Prefix(ids[:done], (), copy)

        steps = list(range(CHUNK, len(ids) - n, CHUNK))
        if boundary > 0:
            steps.append(boundary)
        generated = []
        stream = generate_step(
            tokens[:, n:], self.model, pixels, None, max_tokens=limit,
            image_grid_thw=suffix_grids, position_ids=positions, rope_deltas=deltas,
            prompt_cache=cache, prefill_step_size=CHUNK,
            prompt_cache_checkpoint_lengths=steps, prompt_cache_checkpoint=checkpoint,
            logit_bias=never, logits_processors=[ril] if ril else None, **sample,
        )
        def publish():
            # generate_step advances KV through the last yielded token, even
            # at EOS. A cancelled or failed step must never be published.
            if cache[lm.model.fa_idx].offset != len(ids) + len(generated):
                raise RuntimeError("Qwen4 cache offset does not match the consumed tokens")
            slots[slot] = Prefix(ids + tuple(generated), images, cache)

        with closing(stream):
            for token, _ in stream:
                check()
                generated.append(token)
                stop = token in self.eos
                text = "" if stop else decoder.step(self.tokenizer.backend_tokenizer, token) or ""
                complete = stop or (ril is not None and not ril.thinking and ril.matcher.is_completed())
                finished = complete or len(generated) >= limit
                try:
                    yield (text, [token], finished, "stop" if complete else "length" if finished else None,
                           n, len(ids), len(generated))
                except GeneratorExit:
                    # The Live parser can finish at » before requesting EOS.
                    check()
                    publish()
                    return
                if finished:
                    break
        check()
        publish()
