"""Pure Cost Code display formatting shared by every presentation path."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class CostCodeDisplay:
    """Visible Cost Code text plus its master-data match state."""

    text: str
    matched: bool

    @property
    def unmatched(self) -> bool:
        """Whether a non-empty code must use the unmatched warning style."""

        return bool(self.text) and not self.matched


def format_cost_code_display(
    code_value: Any,
    description_value: Any = "",
    *,
    descriptions_by_code: Mapping[str, Any] | None = None,
) -> CostCodeDisplay:
    """Return the sole visible ``code + English description`` representation."""

    code_tokens = [
        token.strip() for token in str(code_value or "").split("|") if token.strip()
    ]
    if not code_tokens:
        return CostCodeDisplay("", True)

    if descriptions_by_code is None:
        description_tokens = [
            token.strip() for token in str(description_value or "").split("|")
        ]
        descriptions_align = len(description_tokens) == len(code_tokens)
    else:
        description_tokens = [
            _mapped_description(code, descriptions_by_code.get(code))
            for code in code_tokens
        ]
        descriptions_align = True
    visible_tokens: list[str] = []
    token_matches: list[bool] = []
    for index, code in enumerate(code_tokens):
        description = (
            description_tokens[index] if index < len(description_tokens) else ""
        )
        matched = bool(
            description
            and any(
                character.isascii() and character.isalpha()
                for character in description
            )
        )
        token_matches.append(matched)
        visible_tokens.append(
            code
            if not matched or code.endswith(f" {description}")
            else f"{code} {description}"
        )
    return CostCodeDisplay(
        " | ".join(visible_tokens),
        descriptions_align and all(token_matches),
    )


def _mapped_description(code: str, mapped_value: Any) -> str:
    description = getattr(mapped_value, "description", mapped_value)
    candidate = str(description or "").strip()
    if candidate == code:
        return ""
    prefix = f"{code} "
    return candidate[len(prefix) :].strip() if candidate.startswith(prefix) else candidate


__all__ = ["CostCodeDisplay", "format_cost_code_display"]
