"""Live's pointer navigation profile. The only keyboard input is literal text."""

from pathlib import Path


def grammar(source):
    """Keep the shared RIL string, coordinate and event definitions."""
    rules = dict(line.split(" ::= ", 1) for line in source.splitlines())
    rules["event"] = " | ".join(
        name for name in rules["event"].split(" | ") if name not in {"press", "keyup", "button"}
    )
    rules["click"] = '("click!" | "right!") xy'
    for name in ("place", "area", "scroll"):
        rules[name] = rules[name].replace(" held?", "")
    for name in ("press", "keyup", "button", "keys", "key", "held"):
        del rules[name]
    return "\n".join(f"{name} ::= {rule}" for name, rule in rules.items())


def system(*, desktop=False):
    # Preserve Live's framing and coordinate conventions. Omit documentation
    # of unavailable tools and waiting examples that recommend shortcuts.
    prompt = (Path(__file__).parents[1] / "prompt.txt").read_text().strip()
    head, _, tail = prompt.partition("click! and right! without coordinates")
    drag = next(line for line in tail.splitlines() if line.startswith("drag!"))
    text = tail[tail.index('type!"text"'):].split("{TIME}", 1)[0]
    head = head.replace(
        "Use a mouse and keyboard to interact with a computer, and take screenshots.",
        "Navigate only by clicking visible GUI controls, dragging and scrolling in the current "
        "application window. Keyboard shortcuts and key commands are unavailable. "
        "Use type! only for literal text in a visible editing field. "
        "Click the visible controls to confirm, cancel and change tools. "
        "Do not run code or commands. Do not open unrelated private files.",
    )
    if desktop:
        head = head.replace(
            "in the current application window.",
            "on the visible desktop. You can open apps by clicking their visible icons. "
            "Use a new document for new work. Preserve all existing documents and drafts. "
            "Never grant permissions or change system settings. Do not send, buy or delete anything.",
        )
    return head + drag + "\n" + text + "{TIME}"
