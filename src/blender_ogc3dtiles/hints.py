"""hints.py — the sidebar's quiet lines: a hint is dimmed text without an icon. Icons and colour
are kept for warnings and errors."""
from __future__ import annotations


def hint(layout, text: str) -> None:
    row = layout.row()
    row.active = False
    row.label(text=text)
