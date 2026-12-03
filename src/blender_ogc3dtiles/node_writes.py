"""Write a node value only when it changes.

In Blender 5.3 a write to a node or to a socket of a node tree goes through every node tree of the file, whether
or not the value changes: 0.5 ms with 3,000 materials, and the material (or every material that uses the group)
is tagged, so its users are evaluated again. Reading the value first costs a microsecond. No ``bpy`` here: the
comparison is plain Python, and is tested without Blender.
"""


def differs(old, new, rel: float = 1e-7, abs_tol: float = 1e-9) -> bool:
    """True when ``new`` is not ``old``, numbers compared within a tolerance: a socket keeps single precision,
    so a value read back differs from the double that was written by up to 6e-8 of it, and ``rel`` is just
    above that. Sequences are compared element by element; anything else with ``!=``."""
    if isinstance(new, bool) or isinstance(old, bool):
        return bool(old) != bool(new)
    if isinstance(new, (int, float)):
        try:
            return abs(float(old) - float(new)) > max(abs_tol, rel * abs(float(new)))
        except (TypeError, ValueError):
            return True
    if isinstance(new, str) or new is None or old is None:
        return old != new
    try:
        new_items = list(new)
    except TypeError:
        return old != new                            # a datablock, an enum
    try:
        old_items = list(old)
    except TypeError:
        return True
    if len(old_items) != len(new_items):
        return True
    return any(differs(a, b, rel, abs_tol) for a, b in zip(old_items, new_items))


def put(owner, attr: str, value, rel: float = 1e-7, abs_tol: float = 1e-9) -> bool:
    """``owner.attr = value`` when it differs from what is there. True when it wrote."""
    if not differs(getattr(owner, attr), value, rel, abs_tol):
        return False
    setattr(owner, attr, value)
    return True


def signature(values) -> str:
    """A list of numbers as a short text, the same for the same values: what an image was last filled with is
    kept on it, so that it is filled again only with something else (materials.write_palette)."""
    import hashlib
    return hashlib.sha1(",".join(f"{float(v):.6g}" for v in values).encode("ascii")).hexdigest()[:16]
