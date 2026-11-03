"""Pure Cost Code display formatting shared by every presentation path."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from costflow.services.cost_code_utils import looks_like_cost_code, source_cost_code_token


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

    raw_code_tokens = [
        token.strip() for token in str(code_value or "").split("|") if token.strip()
    ]
    if not raw_code_tokens:
        return CostCodeDisplay("", True)

    if descriptions_by_code is None:
        description_tokens = [
            token.strip() for token in str(description_value or "").split("|")
        ]
        descriptions_align = len(description_tokens) == len(raw_code_tokens)
    else:
        description_tokens = []
        descriptions_align = True
    visible_tokens: list[str] = []
    token_matches: list[bool] = []
    for index, raw_code in enumerate(raw_code_tokens):
        if descriptions_by_code is None:
            raw_description = (
                description_tokens[index] if index < len(description_tokens) else ""
            )
            normalized = source_cost_code_token(raw_code)
            code = (
                normalized
                if raw_description and looks_like_cost_code(normalized)
                else raw_code
            )
            description = _mapped_description(code, raw_description)
        else:
            code, description = _authoritative_mapped_identity(
                raw_code,
                descriptions_by_code,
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


def _authoritative_mapped_identity(
    raw_code: str,
    descriptions_by_code: Mapping[str, Any],
) -> tuple[str, str]:
    """Resolve legacy/combined source text to one authoritative dictionary identity."""

    normalized = source_cost_code_token(raw_code) or raw_code
    matched_key = ""
    mapped_value: Any = None
    for candidate in dict.fromkeys((raw_code, normalized)):
        if candidate in descriptions_by_code:
            matched_key = candidate
            mapped_value = descriptions_by_code[candidate]
            break
    if not matched_key:
        # Some imported dictionaries still carry a compact key.  Compare the
        # normalized numeric identity, never a translated description suffix.
        for candidate, value in descriptions_by_code.items():
            candidate_code = str(getattr(value, "code", "") or candidate).strip()
            if (source_cost_code_token(candidate_code) or candidate_code) == normalized:
                matched_key = str(candidate)
                mapped_value = value
                break
    if not matched_key:
        # Unknown source values remain verbatim and will be marked unmatched.
        return raw_code, ""

    mapped_code = str(getattr(mapped_value, "code", "") or matched_key).strip()
    authoritative_code = source_cost_code_token(mapped_code) or mapped_code
    return (
        authoritative_code,
        _mapped_description(authoritative_code, mapped_value),
    )


def _mapped_description(code: str, mapped_value: Any) -> str:
    description = getattr(mapped_value, "description", mapped_value)
    candidate = str(description or "").strip()
    if candidate == code:
        return ""
    prefix = f"{code} "
    return candidate[len(prefix) :].strip() if candidate.startswith(prefix) else candidate


__all__ = ["CostCodeDisplay", "format_cost_code_display"]
