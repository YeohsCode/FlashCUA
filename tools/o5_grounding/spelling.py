"""Disjoint spelling practice and held-out button words for offline grounding."""
from functools import lru_cache
from random import Random
from string import ascii_lowercase, ascii_uppercase

if __package__:
    from .scenes import VOCAB, _font, _render
    from .unseen import UNSEEN
else:
    from scenes import VOCAB, _font, _render
    from unseen import UNSEEN


BLIND = tuple("Play Zoom Sort Link Home View Load Exit Join Skip Show Pin Unpin "
              "Expand Fit Crop Merge Pause Filter Lock".split())
_COUNTS = {"spell": 1024, "spelldev": 96, "blind": 96}
_BLOCK = 32


@lru_cache(maxsize=1)
def _tables():
    # Allocate in a fixed order so even a worker starting mid-split gets the
    # same vocabulary. No block borrows a label from another block.
    used = {word.casefold() for word in VOCAB + UNSEEN + BLIND}
    fonts = [_font(name, 44) for name in ("Arial Bold", "Verdana", "Trebuchet MS Bold")]
    tables = {}
    for split in ("spell", "spelldev"):
        for first in range(0, _COUNTS[split], _BLOCK):
            rng = Random(f"spell-v1:{split}:{first}")
            # Every length occurs eight times and all 26 initials are present.
            lengths = list(range(2, 7)) * 8
            initials = list(ascii_uppercase) + rng.sample(ascii_uppercase, 14)
            rng.shuffle(lengths)
            rng.shuffle(initials)
            while True:
                block = []
                for initial, length in zip(initials, lengths):
                    while True:
                        word = initial + "".join(rng.choices(ascii_lowercase, k=length-1))
                        if word.casefold() in used or word in block:
                            continue
                        # Standard rows may have four slots and 72 px of padding.
                        if all(right-left <= 184 for font in fonts
                               for left, _, right, _ in [font.getbbox(word)]):
                            block.append(word)
                            break
                if set(ascii_lowercase).issubset("".join(block)):
                    break
            used.update(word.casefold() for word in block)
            tables[split, first] = tuple(block)
    return tables


def vocabulary(split: str, first: int) -> tuple[str, ...]:
    """Return this 32-frame block's 40 pseudowords or the 20 blind commands."""
    if split not in _COUNTS or not 0 <= first < _COUNTS[split] or first % _BLOCK:
        raise ValueError("Expected a valid split and a block start divisible by 32")
    return BLIND if split == "blind" else _tables()[split, first]


def scene(split: str, i: int):
    """Match scenes.scene's RGB and inclusive-box format with fresh layouts."""
    words = vocabulary(split, i - i % _BLOCK)
    return _render(f"spelling-ui-v1:{split}:{i}", icons=False, ood=False, words=words)
