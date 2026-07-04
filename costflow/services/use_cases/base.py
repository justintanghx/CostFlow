"""Shared use-case result types."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class UseCaseResult:
    ok: bool
    message: str
    changed: bool
    refresh_hint: str
    diagnostics: dict[str, Any] = field(default_factory=dict)
