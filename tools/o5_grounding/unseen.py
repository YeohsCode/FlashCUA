"""Evaluation-only commands. Keep this vocabulary outside the training splits."""
import numpy as np

if __package__:
    from .scenes import _render
else:
    from scenes import _render


UNSEEN = tuple("Find Move Rename New Cut Clear Reset Add Remove Reply "
               "Back Next Done Finish Apply Retry Stop Start Run Hide".split())


def scene(i: int) -> tuple[np.ndarray, list[tuple[str, int, int, int, int]]]:
    """Return an ordinary button scene with a separate seed and previously unseen words."""
    if i < 0:
        raise ValueError("Expected a nonnegative index")
    return _render(f"unseen:82463:{i}", icons=False, ood=False, words=UNSEEN)
