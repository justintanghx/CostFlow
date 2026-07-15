"""Span-aware clipboard serialization for the dynamic grid."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from html import escape


@dataclass(frozen=True)
class ClipboardPayload:
    text: str
    html: str


def build_clipboard_payload(
    *,
    selected: Mapping[tuple[int, int], str],
    rows: Sequence[int],
    columns: Sequence[int],
    span_origins: Mapping[tuple[int, int], tuple[int, int]],
) -> ClipboardPayload:
    """Serialize selected cells while emitting each visual merge value once.

    Covered cells are blank even when their model value repeats the merge origin.
    The same rectangular text matrix backs both the plain-text and HTML flavors.
    """

    matrix: list[list[str]] = []
    selected_keys = set(selected)
    for row in rows:
        line: list[str] = []
        for column in columns:
            key = (row, column)
            if key not in selected_keys or key in span_origins:
                line.append("")
            else:
                line.append(str(selected.get(key) or ""))
        matrix.append(line)
    text = "\n".join("\t".join(line) for line in matrix)
    html_rows = [
        "<tr>" + "".join(f"<td>{escape(value)}</td>" for value in line) + "</tr>"
        for line in matrix
    ]
    html = "<html><body><table>" + "".join(html_rows) + "</table></body></html>"
    return ClipboardPayload(text=text, html=html)
