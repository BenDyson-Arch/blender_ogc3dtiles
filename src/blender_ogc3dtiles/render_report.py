"""Frames a render took before their tiles had loaded: the wait reached Max wait.

The three ways of rendering (the command line, F12 / Ctrl+F12, Render converged animation) note such a frame
here; the Render panel shows the list, the operator reports it when it ends, and a command-line render prints
it once more after its last frame. No bpy: the list is plain data, kept for the session until the next render
starts.
"""

_capped: list = []            # (frame, tiles still loading or None), in the order rendered


def reset() -> None:
    """A new render starts: forget the last one's frames."""
    _capped.clear()


def note(frame, pending) -> None:
    """`frame` was rendered with `pending` tiles still loading (None when the count is unknown)."""
    try:
        pending = int(pending)
    except (TypeError, ValueError):
        pending = None
    for i, (f, _p) in enumerate(_capped):
        if f == frame:                      # rendered again (a second view layer, a retry): the last count
            _capped[i] = (frame, pending)
            return
    _capped.append((frame, pending))


def frames() -> list:
    return list(_capped)


def lines(limit: int = 4) -> list:
    """Nothing when every frame had its tiles; else a headline and the frames, each short enough for the
    sidebar: `Max wait reached on 3 frames` / `12 (40 tiles), 13 (8), 20 (settling)`."""
    if not _capped:
        return []
    n = len(_capped)
    head = "Max wait reached on 1 frame" if n == 1 else f"Max wait reached on {n} frames"
    parts, units_said = [], False
    for i, (frame, pending) in enumerate(_capped[:limit]):
        if pending == 0:                    # every tile was in, but the view had not been quiet for Settle
            parts.append(f"{frame} (settling)")
            continue
        count = "?" if pending is None else f"{pending:,}"
        unit = "tile" if pending == 1 else "tiles"
        parts.append(f"{frame} ({count} {unit})" if not units_said else f"{frame} ({count})")
        units_said = True
    if n > limit:
        parts.append(f"and {n - limit} more")
    return [head, ", ".join(parts)]


def summary(limit: int = 4) -> str:
    """The same on one line, for a report or the console; "" when there is nothing to say."""
    return ": frame ".join(lines(limit)) if _capped else ""
