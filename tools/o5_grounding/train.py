"""Fit only a shared patch pointer and two 8-way subcell classifiers on frozen O5."""
import argparse
import os
import time

import numpy as np
import torch
from torch import nn
import torch.nn.functional as F

from encoder import WORK, descriptions
from extract import CHUNK, COUNTS, EXTRA, PLAIN, labels_for
from omni.pointer import describe
from scenes import W, H, VOCAB


def load_split(split, count):
    features, records, hashes = [], [], []
    for first in range(0, count, CHUNK):
        with np.load(WORK / f"{split}-{first:04}.npz", allow_pickle=False) as data:
            if tuple(data["vocab"]) != labels_for(split, first):
                raise ValueError("annotation vocabulary changed")
            features.append(data["grid"])
            rows = data["rows"]
            rows[:, 0] += first
            records.append(rows)
            hashes.extend(data["digest"])
    if len(set(hashes)) != count:
        raise ValueError("duplicate training image")
    return np.concatenate(features), np.concatenate(records), set(hashes)


def table(vocab=VOCAB, name="query"):
    cache = WORK / (name+".npz")
    if not cache.exists():
        np.savez(cache, vocab=vocab, query=descriptions(vocab))
    with np.load(cache, allow_pickle=False) as data:
        if tuple(data["vocab"]) != vocab:
            raise ValueError("query vocabulary changed")
        return data["query"]


def query_groups(version):
    groups = {VOCAB: 0}
    native = [table()]
    if version == 2:
        extra = [labels_for(split, i) for split in ("spell", "spelldev")
                 for i in range(0, EXTRA[split], CHUNK)]
        tokens = tuple(word for vocab in extra for word in vocab)
        native.extend(table(tokens, "spell-queries").reshape(len(extra), len(VOCAB), -1))
        for vocab in extra:
            groups[vocab] = len(groups)
    return groups, np.stack([describe(v, native[i], version) for v, i in groups.items()])


class Pointer(nn.Module):
    def __init__(self, words):
        super().__init__()
        self.register_buffer("words", F.normalize(torch.from_numpy(words), dim=-1)*2048**.5)
        self.visual = nn.Linear(2048, 128)
        self.local = nn.Conv2d(128, 128, 3, padding=1)
        self.key = nn.Linear(256, 128)
        self.query = nn.Linear(2048, 128)
        self.offset = nn.Sequential(nn.Linear(384, 192), nn.SiLU(), nn.Linear(192, 16))

    def forward(self, grid, group, target=None):
        batch, h, w, _ = grid.shape
        z = F.silu(F.layer_norm(self.visual(grid), (128,)))
        neighbors = self.local(z.permute(0, 3, 1, 2)).permute(0, 2, 3, 1)
        z = torch.cat([z, F.silu(F.layer_norm(neighbors, (128,)))], -1).reshape(batch, h*w, 256)
        words = self.words.index_select(0, group)
        query = F.normalize(self.query(words), dim=-1)
        key = F.normalize(self.key(z), dim=-1)
        scores = (query @ key.transpose(1, 2)) * 24
        if target is None:
            target = scores.argmax(-1)
        chosen = torch.gather(z, 1, target.unsqueeze(-1).expand(-1, -1, 256))
        cond = torch.cat((chosen, query*128**.5), -1)
        offsets = self.offset(cond).reshape(batch, len(VOCAB), 2, 8)
        return scores, offsets


def examples(split, count, device, groups):
    grid, rows, hashes = load_split(split, count)
    boxes = np.full((count, len(VOCAB), 4), -1, np.float32)
    boxes[rows[:, 0], rows[:, 1]] = rows[:, 2:]
    xy = (boxes[..., :2] + boxes[..., 2:] + 1)*.5
    uv = xy / [W, H] * [grid.shape[2], grid.shape[1]]
    ix = uv.astype(np.int64)
    patch = ix[..., 1]*grid.shape[2] + ix[..., 0]
    sub = ((uv-ix)*8).astype(np.int64)
    group = np.repeat([groups[labels_for(split, i)] for i in range(0, count, CHUNK)], CHUNK)
    return tuple(torch.from_numpy(x).to(device) for x in (grid, boxes, patch, sub, group)), hashes


def augment(dataset, split, args, groups):
    data, hashes = dataset
    if not args.spelling:
        return dataset
    extra, other = examples(split, (EXTRA | PLAIN)[split], args.device, groups)
    if not hashes.isdisjoint(other):
        raise ValueError("duplicate augmentation sample")
    return tuple(torch.cat(pair) for pair in zip(data, extra)), hashes | other


def objective(model, z, boxes, patch, sub, group):
    scores, offsets = model(z, group, patch)
    mask = (boxes[..., 0] >= 0).float()
    # Each query competes across locations (including a null location).
    # Negative descriptions use the same frames, with no extra VPM calls.
    null = torch.full_like(scores[..., :1], 6.)
    choices = torch.cat((scores, null), -1)
    labels = torch.where(mask.bool(), patch, scores.shape[-1])
    loc = F.cross_entropy(choices.transpose(1, 2), labels, reduction="none")
    cell = F.cross_entropy(offsets.permute(0, 3, 1, 2), sub, reduction="none").mean(-1)
    return (loc*(.07 + .93*mask) + cell*mask).sum()/mask.sum()


@torch.no_grad()
def evaluate(model, z, boxes, group):
    scores, offsets = model(z, group)
    cell = scores.argmax(-1)
    xy = torch.stack((cell % z.shape[2], cell // z.shape[2]), -1).float()
    xy += (offsets.argmax(-1).float()+.5)/8
    xy[..., 0] = xy[..., 0]*W/z.shape[2]-.5
    xy[..., 1] = xy[..., 1]*H/z.shape[1]-.5
    xy = xy.round()
    inside = ((xy >= boxes[..., :2]) & (xy <= boxes[..., 2:])).all(-1)
    present = boxes[..., 0] >= 0
    error = torch.linalg.vector_norm(xy-(boxes[..., :2]+boxes[..., 2:])*.5, dim=-1)
    return (inside & present).sum().item()/present.sum().item(), -(error*present).sum().item()/present.sum().item()


def train(args):
    torch.manual_seed(121)
    torch.set_num_threads(4)
    if args.plain:
        args.spelling = True
        if args.out is None:
            args.out = WORK / "plain.npz"
    version = 2 if args.spelling else 1
    groups, words = query_groups(version)
    data, a = augment(examples("train", args.count, args.device, groups), "spell", args, groups)
    dev, b = augment(examples("dev", COUNTS["dev"], args.device, groups), "spelldev", args, groups)
    if args.plain:
        data, a = augment((data, a), "plain", args, groups)
        dev, b = augment((dev, b), "plaindev", args, groups)
    if not a.isdisjoint(b):
        raise ValueError("development example used in training")
    if args.out is None:
        args.out = WORK / ("spelling.npz" if args.spelling else "pointer.npz")
    # Mean and scale learned from the training partition alone.
    features = data[0][:min(256, args.count)].float()
    scale, mean = torch.std_mean(features, dim=(0, 1, 2))
    scale = scale.clamp_min(1e-5)
    def norm(x):
        return ((x.float()-mean)/scale).clamp(-6, 6)
    test = norm(dev[0])
    model = Pointer(words).to(args.device)
    print("parameters", sum(p.numel() for p in model.parameters()), flush=True)
    opt = torch.optim.AdamW(model.parameters(), lr=.0015, weight_decay=.03)
    decay = torch.optim.lr_scheduler.CosineAnnealingLR(opt, args.epochs, eta_min=.0001)
    best, start = (-1, 0), time.monotonic()
    for epoch in range(args.epochs):
        model.train()
        losses = []
        for idx in torch.randperm(len(a)).split(32):
            idx = idx.to(args.device)
            grid, boxes, patch, sub, group = [x.index_select(0, idx) for x in data]
            opt.zero_grad(set_to_none=True)
            loss = objective(model, norm(grid), boxes, patch, sub, group)
            loss.backward()
            opt.step()
            losses.append(loss.detach())
        decay.step()
        model.eval()
        acc = evaluate(model, test, dev[1], dev[-1])
        print(epoch+1, "loss", round(torch.stack(losses).mean().item(), 4), "dev", round(acc[0], 4), "error", round(-acc[1], 2),
              "seconds", round(time.monotonic()-start, 1), flush=True)
        if acc > best:
            best = acc
            weights = {k: v.detach().cpu().numpy() for k, v in model.named_parameters()}
            with args.out.with_suffix(".tmp").open("wb") as f:
                np.savez(f, **weights, mean=mean.cpu().numpy(), scale=scale.cpu().numpy(),
                         epoch=epoch+1, count=len(a), dev=best[0], version=version)
            args.out.with_suffix(".tmp").replace(args.out)


if __name__ == "__main__":
    from pathlib import Path
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--count", type=int, choices=range(CHUNK, COUNTS["train"]+1, CHUNK), default=COUNTS["train"])
    p.add_argument("--epochs", type=int, default=32)
    p.add_argument("--device", choices=["mps", "cpu"], default="mps")
    p.add_argument("--plain", action="store_true", help="spelling plus plain text views")
    p.add_argument("--spelling", action="store_true", help="include unseen-string practice")
    p.add_argument("--out", type=Path)
    train(p.parse_args())
