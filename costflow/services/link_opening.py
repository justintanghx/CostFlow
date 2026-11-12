"""Fast opening of links already persisted in authoritative cloud projections."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import SplitResult, urlsplit, urlunsplit


@dataclass(frozen=True)
class LinkDispatchResult:
    ok: bool
    opened: tuple[str, ...] = ()
    error_code: str = ""
    message: str = ""


@dataclass(frozen=True)
class ContractLinkCandidate:
    contract_id: str
    name: str
    url: str
    requires_resolution: bool = False


def link_dispatch_message_key(error_code: str) -> str:
    """Return a stable translation key for an operating-system link result."""

    return {
        "invalid_or_missing_link": "link.invalid_or_missing_link",
        "os_open_rejected": "link.os_open_rejected",
        "os_open_failed": "link.os_open_failed",
    }.get(str(error_code or ""), "link.os_open_failed")


def normalize_authoritative_url(value: Any) -> str:
    """Return a normalized HTTP(S) URL, or an empty string when invalid."""

    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
            return ""
        host = parts.hostname.lower()
        port = parts.port
    except (TypeError, ValueError):
        return ""
    default_port = (parts.scheme.lower() == "https" and port == 443) or (
        parts.scheme.lower() == "http" and port == 80
    )
    netloc = host if port is None or default_port else f"{host}:{port}"
    if parts.username or parts.password:
        return ""
    normalized = SplitResult(
        parts.scheme.lower(),
        netloc,
        parts.path or "/",
        parts.query,
        parts.fragment,
    )
    return urlunsplit(normalized)


def unique_authoritative_links(values: Iterable[Any]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        url = normalize_authoritative_url(value)
        if not url or url in seen:
            continue
        seen.add(url)
        result.append(url)
    return result


def _qt_open(url: str) -> bool:
    from PyQt6.QtCore import QUrl
    from PyQt6.QtGui import QDesktopServices

    return bool(QDesktopServices.openUrl(QUrl(url)))


def dispatch_authoritative_links(
    values: Iterable[Any],
    *,
    opener: Callable[[str], bool] | None = None,
) -> LinkDispatchResult:
    """Dispatch validated persisted links without parsing files or touching the network."""

    urls = unique_authoritative_links(values)
    if not urls:
        return LinkDispatchResult(
            ok=False,
            error_code="invalid_or_missing_link",
            message="No valid authoritative link is available for this row.",
        )
    open_one = opener or _qt_open
    opened: list[str] = []
    for url in urls:
        try:
            if not open_one(url):
                return LinkDispatchResult(
                    ok=False,
                    opened=tuple(opened),
                    error_code="os_open_rejected",
                    message=f"The operating system could not open the link: {url}",
                )
        except Exception as exc:  # noqa: BLE001
            return LinkDispatchResult(
                ok=False,
                opened=tuple(opened),
                error_code="os_open_failed",
                message=f"Unable to open link: {exc}",
            )
        opened.append(url)
    return LinkDispatchResult(ok=True, opened=tuple(opened))


def _row_value(row: Any, key: str) -> Any:
    if isinstance(row, Mapping):
        return row.get(key)
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return getattr(row, key, "")


def _cell_selects_contract(cell_text: str, name: str) -> bool:
    clean_name = str(name or "").strip()
    if not clean_name:
        return False
    text = str(cell_text or "").strip()
    if text == clean_name:
        return True
    for line in text.splitlines():
        clean_line = line.strip()
        if clean_line == clean_name:
            return True
        if clean_line.startswith(clean_name) and clean_line[len(clean_name) :].startswith(
            ("　", " | ", "\t")
        ):
            return True
    return False


def contract_link_candidates(
    cell_text: str,
    contracts: Sequence[Any],
    url_field: str,
) -> list[ContractLinkCandidate]:
    """Return exact contract candidates, deduped by contract id and normalized URL."""

    candidates: list[ContractLinkCandidate] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    for row in contracts:
        name = str(_row_value(row, "contract_name") or "").strip()
        if not _cell_selects_contract(cell_text, name):
            continue
        contract_id = str(_row_value(row, "id") or _row_value(row, "contract_id") or "").strip()
        url = normalize_authoritative_url(_row_value(row, url_field))
        if url_field in {"source_record_url", "preview_url"}:
            from costflow.services.contract_source_links import (
                contract_source_record_url,
                is_source_record_page,
                validated_source_record_url,
            )
            raw = _row_value(row, "raw_json")
            source_url = (contract_source_record_url(raw, contract_id) if raw else
                          validated_source_record_url(_row_value(row, "source_record_url"), contract_id))
            if url_field == "source_record_url":
                url = source_url
            elif not url or is_source_record_page(url):
                url = source_url
        # Default navigation never attempts media resolution. Source pages are
        # explicit browser navigation and are not temporary attachment links.
        resolve = False
        if (not url and not resolve) or (contract_id and contract_id in seen_ids) or (url and url in seen_urls):
            continue
        if contract_id:
            seen_ids.add(contract_id)
        seen_urls.add(url)
        candidates.append(ContractLinkCandidate(contract_id=contract_id, name=name, url=url,
                                                requires_resolution=resolve))
    return candidates
