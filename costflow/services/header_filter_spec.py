"""Qt-free header filter specification shared by grid services and views."""

from __future__ import annotations

from dataclasses import dataclass

SORT_NONE = ""
SORT_ASC = "asc"
SORT_DESC = "desc"

TEXT_CONTAINS = "contains"
TEXT_NOT_CONTAINS = "not_contains"
TEXT_EQUALS = "equals"
TEXT_NOT_EQUALS = "not_equals"
TEXT_STARTS = "starts_with"
TEXT_ENDS = "ends_with"

TEXT_MODES = (
    TEXT_CONTAINS,
    TEXT_NOT_CONTAINS,
    TEXT_EQUALS,
    TEXT_NOT_EQUALS,
    TEXT_STARTS,
    TEXT_ENDS,
)

TEXT_JOIN_AND = "and"
TEXT_JOIN_OR = "or"

_TEXT_MODE_KEYS = {
    TEXT_CONTAINS: "column_filter.text.contains",
    TEXT_NOT_CONTAINS: "column_filter.text.not_contains",
    TEXT_EQUALS: "column_filter.text.equals",
    TEXT_NOT_EQUALS: "column_filter.text.not_equals",
    TEXT_STARTS: "column_filter.text.starts_with",
    TEXT_ENDS: "column_filter.text.ends_with",
}
_LEGACY_TEXT_MODES = {
    "包含": TEXT_CONTAINS,
    "不包含": TEXT_NOT_CONTAINS,
    "等于": TEXT_EQUALS,
    "不等于": TEXT_NOT_EQUALS,
    "开头是": TEXT_STARTS,
    "结尾是": TEXT_ENDS,
}
_LEGACY_TEXT_JOINS = {"与": TEXT_JOIN_AND, "或": TEXT_JOIN_OR}


def _canonical_text_mode(value: object) -> str:
    text = str(value or "")
    return text if text in _TEXT_MODE_KEYS else _LEGACY_TEXT_MODES.get(text, TEXT_CONTAINS)


def _canonical_text_join(value: object) -> str:
    text = str(value or "")
    return text if text in {TEXT_JOIN_AND, TEXT_JOIN_OR} else _LEGACY_TEXT_JOINS.get(
        text, TEXT_JOIN_AND
    )


def _text_cond_ok(mode: str, query: str, value: str) -> bool:
    """Return whether one case-insensitive text condition matches."""

    if not query:
        return True
    q = query.lower()
    v = (value or "").lower()
    mode = _canonical_text_mode(mode)
    if mode == TEXT_CONTAINS:
        return q in v
    if mode == TEXT_NOT_CONTAINS:
        return q not in v
    if mode == TEXT_EQUALS:
        return v == q
    if mode == TEXT_NOT_EQUALS:
        return v != q
    if mode == TEXT_STARTS:
        return v.startswith(q)
    if mode == TEXT_ENDS:
        return v.endswith(q)
    return True


def _norm_color(color: str) -> str:
    """Normalize a cell background; blank and white mean no fill."""

    normalized = str(color or "").strip().upper()
    if normalized in ("", "#FFFFFF", "#FFF", "WHITE"):
        return ""
    return normalized


@dataclass
class HeaderFilterSpec:
    """Serializable filter and sort specification for one grid column."""

    column_key: str = ""
    sort: str = SORT_NONE
    selected_values: set[str] | None = None
    selected_colors: set[str] | None = None
    text_mode: str = TEXT_CONTAINS
    text_query: str = ""
    text_mode2: str = TEXT_CONTAINS
    text_query2: str = ""
    text_join: str = TEXT_JOIN_AND
    num_min: float | None = None
    num_max: float | None = None
    cleared: bool = False

    def is_empty(self) -> bool:
        return (
            self.sort == SORT_NONE
            and self.selected_values is None
            and self.selected_colors is None
            and not self.text_query
            and not self.text_query2
            and self.num_min is None
            and self.num_max is None
        )

    def matches(self, value: str, color: str = "") -> bool:
        """Apply the specification to one cell value and background color."""

        if self.selected_colors is not None:
            if _norm_color(color) not in self.selected_colors:
                return False
        if self.selected_values is not None:
            if value not in self.selected_values:
                return False
        if self.text_query or self.text_query2:
            result1 = _text_cond_ok(self.text_mode, self.text_query, value)
            result2 = _text_cond_ok(self.text_mode2, self.text_query2, value)
            if self.text_query and self.text_query2:
                matches_text = (
                    (result1 or result2)
                    if _canonical_text_join(self.text_join) == TEXT_JOIN_OR
                    else (result1 and result2)
                )
            elif self.text_query:
                matches_text = result1
            else:
                matches_text = result2
            if not matches_text:
                return False
        if self.num_min is not None or self.num_max is not None:
            try:
                number = float(str(value).replace(",", "").replace("$", "").strip())
            except (ValueError, TypeError):
                return False
            if self.num_min is not None and number < self.num_min:
                return False
            if self.num_max is not None and number > self.num_max:
                return False
        return True

    def to_dict(self) -> dict:
        payload = {
            "column_key": self.column_key,
            "sort": self.sort,
            "text_mode": _canonical_text_mode(self.text_mode),
            "text_query": self.text_query,
            "text_mode2": _canonical_text_mode(self.text_mode2),
            "text_query2": self.text_query2,
            "text_join": _canonical_text_join(self.text_join),
            "cleared": self.cleared,
        }
        if self.selected_values is not None:
            payload["selected_values"] = sorted(self.selected_values)
        if self.selected_colors is not None:
            payload["selected_colors"] = sorted(self.selected_colors)
        if self.num_min is not None:
            payload["num_min"] = self.num_min
        if self.num_max is not None:
            payload["num_max"] = self.num_max
        return payload

    @classmethod
    def from_dict(cls, data: dict) -> HeaderFilterSpec:
        selected = data.get("selected_values")
        colors = data.get("selected_colors")
        return cls(
            column_key=str(data.get("column_key") or ""),
            sort=str(data.get("sort") or SORT_NONE),
            selected_values=set(selected) if selected is not None else None,
            selected_colors=set(colors) if colors is not None else None,
            text_mode=_canonical_text_mode(data.get("text_mode")),
            text_query=str(data.get("text_query") or ""),
            text_mode2=_canonical_text_mode(data.get("text_mode2")),
            text_query2=str(data.get("text_query2") or ""),
            text_join=_canonical_text_join(data.get("text_join")),
            num_min=data.get("num_min"),
            num_max=data.get("num_max"),
            cleared=bool(data.get("cleared")),
        )
