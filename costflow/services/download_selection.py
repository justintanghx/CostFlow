"""Local visible-row selection and one-fetch/multiple-supplier download plans."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from costflow.constants import (
    SAVE_MODE_DIRECT,
    SAVE_MODE_SUPPLIER,
    SOURCE_LABELS,
    SOURCE_PAYMENT_LARK,
    SOURCE_RAMP,
    SOURCE_SPEED_LARK,
)
from costflow.services.link_opening import normalize_authoritative_url
from costflow.text_utils import build_task_dir, clean_text, parse_int, safe_folder_name

DOWNLOAD_CHECK_KEY = "__download_checked"


@dataclass
class DownloadSelection:
    """Checkboxes belong to the visible scope, independently of cell selection."""

    enabled: bool = False
    checked: set[str] = field(default_factory=set)
    explicit_checked: set[str] = field(default_factory=set)
    visible: frozenset[str] = frozenset()
    binding: object = None
    authority_binding: object = None
    query_binding: object = None
    needs_reselection: bool = False

    def rebind(self, row_ids, binding, *, authority_binding=None, query_binding=None,
               complete: bool = True) -> bool:
        visible = frozenset(str(row_id) for row_id in row_ids)
        authority = binding if authority_binding is None else authority_binding
        if (visible == self.visible and binding == self.binding
                and authority == self.authority_binding and query_binding == self.query_binding):
            return False
        bound = self.binding is not None
        authority_changed = bound and authority != self.authority_binding
        query_changed = bound and query_binding != self.query_binding
        rows_changed = visible != self.visible
        page_changed = bound and binding != self.binding and rows_changed and not query_changed
        extending = bound and not authority_changed and not query_changed and self.visible < visible
        if authority_changed or (page_changed and not (extending and self.explicit_checked)):
            self.needs_reselection = True
        elif query_changed:
            self.needs_reselection = False
        if not self.enabled or self.needs_reselection:
            self.checked.clear()
            self.explicit_checked.clear()
        elif extending and self.explicit_checked:
            self.checked = set(self.explicit_checked)
        elif not bound or rows_changed or query_changed:
            self.checked = set(visible) if complete else set()
            self.explicit_checked.clear()
        # A new sort over the same rows keeps the user's stable row choices.
        self.visible = visible
        self.binding = binding
        self.authority_binding = authority
        self.query_binding = query_binding
        return True

    def toggle(self, row_id: str, checked: bool) -> bool:
        if not self.enabled or row_id not in self.visible:
            return False
        if checked:
            self.checked.add(row_id)
            self.explicit_checked.add(row_id)
        else:
            self.checked.discard(row_id)
            self.explicit_checked.discard(row_id)
        self.needs_reselection = False
        return True

    def invert(self) -> None:
        self.checked = set(self.visible).difference(self.checked)
        self.explicit_checked.clear()
        self.needs_reselection = False

    def select_all(self, checked: bool) -> None:
        self.checked = set(self.visible) if checked else set()
        self.explicit_checked.clear()
        self.needs_reselection = False


def download_session_identity(window) -> tuple:
    """Opaque in-process binding; never includes credentials or requests HTTP."""
    return (id(window), id(window.__dict__.get("_v2_cloud_runtime")),
            window.__dict__.get("_v2_cloud_account_id"),
            window.__dict__.get("_v2_cloud_org_id"),
            window.__dict__.get("_v2_cloud_transport_epoch", 0),
            window.__dict__.get("_v2_download_session_generation", 0))


def visible_download_rows(rows, is_hidden):
    """Exclude synthetic/group/parent rows and outline-hidden details, not offscreen rows."""
    parents = {str(row.parent_row_key) for row in rows if row.parent_row_key}
    for index, row in enumerate(rows):
        kind = str(row.raw_cells.get("row_kind") or "")
        if (
            not is_hidden(index)
            and not row.is_group
            and row.row_id not in parents
            and row.row_id != "__totals__"
            and kind in {"", "detail"}
            and (row.record_id >= 0 or row.record_key or row.source_key)
        ):
            yield row


def build_download_tasks(rows, save_mode: str, save_base_dir: str):
    """Collect every selected destination before deduplicating the network URL."""
    mode = save_mode or SAVE_MODE_DIRECT
    tasks: dict[str, dict] = {}
    rejected: list[str] = []
    supplier_names = {
        clean_text(
            dict(row.values).get("recognized_vendor_name")
            or dict(row.values).get("payee")
            or dict(row.values).get("vendor_name")
            or dict(row.values).get("merchant_name")
        )
        for row in rows
    }
    folders: dict[str, list[str]] = {}
    for name in supplier_names:
        folders.setdefault(safe_folder_name(name, "Unknown Supplier").casefold(), []).append(name)
    for row in rows:
        source = clean_text(row.source_key)
        url = normalize_authoritative_url(row.flow_url)
        if source not in {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK, SOURCE_RAMP} or not url:
            rejected.append(clean_text(row.request_no or row.record_key or row.row_id))
            continue
        values = dict(row.values)
        payee = clean_text(
            values.get("recognized_vendor_name")
            or values.get("payee")
            or values.get("vendor_name")
            or values.get("merchant_name")
        )
        folder = safe_folder_name(payee, "Unknown Supplier")
        if len(folders[folder.casefold()]) > 1:
            folder += "-" + hashlib.sha256(payee.encode("utf-8")).hexdigest()[:8]
        task = {
            "record_id": row.record_id,
            "record_key": row.record_key,
            "source_key": source,
            "request_no": row.request_no,
            "process_id": row.request_no or row.record_key,
            "source_type": "Ramp" if source == SOURCE_RAMP else "Lark",
            "display_type": SOURCE_LABELS[source],
            "link": url,
            "url": url,
            "attachment_count": parse_int(row.attachment_count),
            "payer": clean_text(values.get("payer")),
            "payee": payee,
            "supplier_folder": folder,
            "cost_code": clean_text(values.get("recognized_cost_code") or values.get("cost_code")),
            "save_mode": mode,
            "selected_row_ids": [row.row_id],
        }
        target = str(Path(build_task_dir(save_base_dir, task)).resolve())
        base = Path(save_base_dir).resolve()
        if not Path(target).is_relative_to(base):
            raise ValueError("download destination is outside the selected folder")
        if url in tasks:
            existing = tasks[url]
            existing["selected_row_ids"].append(row.row_id)
            existing["attachment_count"] = max(
                existing["attachment_count"], task["attachment_count"]
            )
            if mode == SAVE_MODE_SUPPLIER and target not in existing["target_dirs"]:
                existing["target_dirs"].append(target)
        else:
            task["row_idx"] = len(tasks)
            task["target_dirs"] = [target]
            tasks[url] = task
    return list(tasks.values()), rejected
