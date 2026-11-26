"""Main-window orchestration for fail-closed cloud business authority."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
import uuid
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from functools import partial
from typing import Any

from PyQt6.QtCore import QTimer

from costflow import ui_colors
from costflow.field_catalog import maybe_field, standard_field_key_for_grid_key
from costflow.services.cloud_dropdown_candidates import parse_candidate_source
from costflow.services.cloud_financial_display import (
    CloudFinancialDisplayError,
    build_cloud_financial_display,
    cloud_financial_summary_text,
    validate_cloud_composite_financial_metrics,
)
from costflow.services.cloud_runtime import (
    CloudRuntimeError,
    SnapshotVerificationError,
    canonical_content_hash,
    canonical_flow_content_hash,
)
from costflow.services.cloud_view_authority import (
    CloudAuthorityState,
    SnapshotValidationError,
    canonical_snapshot_content_hash,
    snapshot_presentation_identity,
)
from costflow.services.contract_override_state import contract_restore_reason
from costflow.services.error_guard import (
    log_exception,
    record_error_diagnostic,
)
from costflow.services.flow_column_values import (
    FlowCellOverlay,
    FlowColumnValues,
    FlowDisplayCache,
    FlowDisplayCells,
    FlowFieldSet,
)
from costflow.services.flow_ready_grid import ReadyCanonicalRows, canonical_row_sequence
from costflow.services.i18n import current_language, t, t_for_language
from costflow.services.i18n import t as _ui_t
from costflow.services.link_opening import normalize_authoritative_url
from costflow.services.runtime_presentation import (
    contract_award_status_translation_key,
)
from costflow.services.ui_responsiveness import UiEventLoopGapProbe
from costflow.views.cloud_directory_columns import directory_columns
from costflow.views.grid import GridRow
from costflow.views.grid_columns import ViewMode, visible_columns
from costflow.workers.cloud_runtime_worker import (
    CloudChangeListenerWorker,
    CloudFlowPrefetchWorker,
    CloudJobWorker,
    CloudMutationWorker,
    CloudScopeBundleWorker,
    CloudSnapshotWorker,
)


class _SharedDropdownCandidatePayload(dict[str, Any]):
    """Keep immutable candidate options shared across copied presentation rows."""

    def __init__(self, **payload):
        super().__init__(payload)
        self._label_index = {}
        self._token_index = {}
        for position, option in enumerate(self.get("options") or ()):
            label = str(option.get("label") or "").strip()
            value = str(option.get("value") or "").strip()
            match = (position, value)
            self._label_index.setdefault(label, match)
            self._token_index.setdefault(label, match)
            self._token_index.setdefault(value, match)

    def semantic_value(self, display_value: str, raw_value: str) -> str | None:
        label_match = self._label_index.get(display_value)
        token_match = self._token_index.get(raw_value)
        if label_match is None:
            return token_match[1] if token_match is not None else None
        if token_match is None:
            return label_match[1]
        return min(label_match, token_match, key=lambda match: match[0])[1]

    def display_label(self, value: str) -> str:
        match = self._token_index.get(value)
        return str(self["options"][match[0]]["label"]) if match is not None else value

    def __deepcopy__(self, memo):
        del memo
        return self


def _shared_candidate_payload(candidate_sources, source_key):
    parsed = parse_candidate_source(candidate_sources, source_key)
    return _SharedDropdownCandidatePayload(state=parsed.state,
        options=[{"label": option.label, "value": option.value,
            **({"revision": option.revision} if option.revision is not None else {})} for option in parsed.options],
        message_key=parsed.message_key, revision=parsed.revision)


def _cloud_dropdown_descriptors(mutations):
    """Read fixed candidate sources without expanding compact edit routes."""
    from costflow.services.flow_row_store import FlowEditBindings

    return (((field, binding[0]["descriptor"]) for field, binding in dict.items(mutations))
            if isinstance(mutations, FlowEditBindings) else mutations.items())


def _rebind_flow_candidate_directories(snapshot, bases):
    """Replace display-only candidate references, preserving old generations."""
    sources = snapshot.payload.get("candidate_sources") or {}
    parsed, equal, replacements = {}, {}, {}
    result = {}
    for name, rows in bases.items():
        rebound = []
        for row in rows:
            if id(row) not in replacements:
                descriptors = snapshot.rows.row(row.row_id).get("field_mutations") or {}
                old = row.raw_cells.get("__cloud_dropdown_sources") or {}
                updated = {}
                differs = False
                for field, descriptor in _cloud_dropdown_descriptors(descriptors):
                    source_key = descriptor.get("options_source") if isinstance(descriptor, dict) else None
                    if not source_key:
                        continue
                    if source_key not in parsed:
                        parsed[source_key] = _shared_candidate_payload(sources, source_key)
                    previous, candidate = old.get(field), parsed[source_key]
                    comparison = (id(previous), source_key)
                    if comparison not in equal:
                        equal[comparison] = previous == candidate
                    updated[field] = previous if equal[comparison] else candidate
                    differs |= not equal[comparison]
                differs |= set(old) != set(updated)
                if differs:
                    from costflow.services.flow_ready_grid import ReadyGridRow

                    original = row.materialize() if isinstance(row, ReadyGridRow) else row
                    replacements[id(row)] = replace(original, raw_cells={**original.raw_cells,
                        "__cloud_dropdown_sources": updated})
                else:
                    replacements[id(row)] = row
            rebound.append(replacements[id(row)])
        result[name] = rebound
    return result


_PREPARED_FACT_GRID_MODES = frozenset({ViewMode.COST_CODE, ViewMode.SUPPLIER,
                                    ViewMode.FEE_CATEGORY, ViewMode.COST_SUMMARY_DETAIL})


@dataclass(frozen=True)
class _FlowDisplayProjection:
    rows: list
    flat_layout: bool
    metadata: dict
    derived_ids: set
    selection_index: object = None


def _prepare_flow_display(rows, mode, flat_layout, *, complete, metadata, derived_ids=(),
                          group_by_cost_code=False, hide_split_rows=False, language="zh",
                          retained_children=None, cancelled=None, group_layout=None, record_layout=None, indexed_groups=False):
    """Pure display preparation, safe on the snapshot worker before HTTP validation."""
    canonical_rows = canonical_row_sequence(rows or ())
    if mode != ViewMode.FLOW:
        return _FlowDisplayProjection(canonical_rows, bool(flat_layout), dict(metadata), set())

    # Derived row metadata belongs only to the current local repaint.  It
    # must never accumulate in the canonical snapshot metadata as the user
    # sorts or filters the same rows.
    if hasattr(metadata, "canonical_copy"):
        canonical_metadata = metadata.canonical_copy()
    else:
        canonical_metadata = metadata.copy()
        for row_id in derived_ids:
            canonical_metadata.pop(str(row_id), None)
    derived_row_ids = set()

    display_rows = canonical_rows
    if hide_split_rows and group_layout is None:
        display_rows = [
            # Grouping below creates the private display child once. Keep
            # references here instead of allocating a discarded first copy.
            row if group_by_cost_code else copy.deepcopy(row)
            for row in canonical_rows
            if not row.is_group
            and str(row.raw_cells.get("row_kind") or "") != "group"
        ]

    if not group_by_cost_code:
        return _FlowDisplayProjection(display_rows, True if hide_split_rows else bool(flat_layout), canonical_metadata, derived_row_ids)

    from costflow.constants import UNCATEGORIZED_COST_CODE_BUCKET_ID
    from costflow.schema import split_multi_token
    from costflow.services.flow_ready_grid import FlowGroupedRows, ReadyGridRow

    buckets: dict[str, list[GridRow]] = {}
    if group_layout is None:
        for row in display_rows:
            if cancelled is not None and cancelled.is_set():
                raise RuntimeError("FLOW display preparation cancelled")
            if isinstance(row, ReadyGridRow):
                saved_code = row.prepared_group_code(hide_split_rows)
                if saved_code is not None:
                    buckets.setdefault(saved_code, []).append(row)
                    continue
            row_kind = str(row.raw_cells.get("row_kind") or "").strip().casefold()
            if row.is_group or row_kind in {"group", "header"}:
                continue
            raw_code = str(
                row.raw_cells.get("recognized_cost_code_key")
                or row.raw_cells.get("_source_recognized_cost_code")
                or row.raw_cells.get("flow_cost_code")
                or row.raw_cells.get("_source_sw_cost_code")
                or row.raw_cells.get("cost_code")
                or row.raw_cells.get("sw_cost_code")
                or row.raw_cells.get("recognized_cost_code")
                or ""
            ).strip()
            codes = list(
                dict.fromkeys(
                    str(value).strip()
                    for value in split_multi_token(raw_code)
                    if str(value).strip()
                )
            )
            # One projected leaf carries one business amount.  A legacy or
            # unresolved ``A | B`` value does not carry an allocation vector,
            # so fanning that leaf into every display bucket duplicates money.
            # The production rollup/analysis contract assigns this anomalous
            # single amount to the first canonical token until the source row
            # is explicitly resolved into separate leaves.
            code = codes[0] if codes else UNCATEGORIZED_COST_CODE_BUCKET_ID
            buckets.setdefault(code, []).append(row)

    def amount(row: GridRow, key: str) -> Decimal:
        raw = row.raw_cells.get(key)
        if raw in {None, ""}:
            raw = row.cells.get(key, "")
        try:
            value = Decimal(str(raw or "0").replace(",", "").strip() or "0")
        except (InvalidOperation, ValueError):
            return Decimal(0)
        return value if value.is_finite() else Decimal(0)

    if group_layout is None:
        ordered_codes = sorted(buckets, key=lambda value: (value == UNCATEGORIZED_COST_CODE_BUCKET_ID, value.casefold()))
        groups = ((code, buckets[code], None) for code in ordered_codes)
    elif indexed_groups and canonical_rows:
        groups = iter(group_layout)
    else:
        groups = ((code, [canonical_rows[index] for index in positions], stats)
                  for code, positions, stats in group_layout)
    source_positions = {row.row_id: i for i, row in enumerate(canonical_rows)} if record_layout is not None else {}
    indexed = (FlowGroupedRows(canonical_rows[0].ready)
               if indexed_groups and group_layout is not None and canonical_rows else None)
    grouped_rows: list[GridRow] = []
    existing_children = retained_children or {}
    add_alias = getattr(canonical_metadata, "alias", None)
    header_readonly = frozenset(c.key for c in visible_columns(ViewMode.FLOW, set()))
    for code, bucket, stats in groups:
        group_id = "__local_flow_cost_code__:" + hashlib.sha256(
            code.encode("utf-8")
        ).hexdigest()[:20]
        if stats is None:
            flow_by_record: dict[object, Decimal] = {}
            for row in bucket:
                if cancelled is not None and cancelled.is_set():
                    raise RuntimeError("FLOW display preparation cancelled")
                identity: object = row.record_id
                if int(row.record_id) < 0:
                    identity = (
                        row.source_key,
                        row.record_key,
                        row.source_row_id,
                        row.row_id,
                    )
                flow_by_record.setdefault(identity, amount(row, "flow_amount"))
            flow_total = sum(flow_by_record.values(), Decimal(0))
            split_total = sum(
                (amount(row, "split_amount") for row in bucket),
                Decimal(0),
            )
            description = next(
                (
                    str(
                        row.raw_cells.get("recognized_cost_code_description")
                        or ""
                    ).strip()
                    for row in bucket
                    if str(
                        row.raw_cells.get("recognized_cost_code_description")
                        or ""
                    ).strip()
                ),
                "",
            )
            flow_count = len(flow_by_record)
            if record_layout is not None:
                record_layout.append((code, [source_positions[row.row_id] for row in bucket],
                                      (str(flow_total), str(split_total), flow_count, description)))
        else:
            flow_total, split_total = Decimal(stats[0]), Decimal(stats[1])
            flow_count, description = stats[2:]
        label = (
            t_for_language("bucket.cost_code.uncategorized", language)
            if code == UNCATEGORIZED_COST_CODE_BUCKET_ID
            else f"{code} {description}"
            if description
            else code
        )
        amount_cells = {
            "flow_amount": _display_value(flow_total, is_amount=True)
            if complete
            else "",
            "split_amount": _display_value(split_total, is_amount=True)
            if complete
            else "",
        }
        header = GridRow(
            row_id=group_id,
            record_id=-1,
            level=0,
            is_group=True,
            background="#ECEFF1",
            cost_code_level=1,
            cells={
                "recognized_cost_code": label,
                "flow_detail": description,
                **amount_cells,
            },
            raw_cells={
                "row_kind": "header",
                "recognized_cost_code": code,
                "recognized_cost_code_desc": description,
                "flow_amount": flow_total if complete else None,
                "split_amount": split_total if complete else None,
                "flow_count": flow_count,
            },
            readonly_override=set(header_readonly),
            cell_bold={
                "recognized_cost_code",
                "flow_amount",
                "split_amount",
            },
        )
        if code != UNCATEGORIZED_COST_CODE_BUCKET_ID and not description:
            header.cell_backgrounds["recognized_cost_code"] = (
                ui_colors.RECOGNITION_UNMATCHED
            )
        if indexed is None:
            grouped_rows.append(header)
        else:
            indexed.append_header(header)
            if cancelled is not None and cancelled.is_set():
                raise RuntimeError("FLOW display preparation cancelled")
            source_ids = [indexed.ready.ids[position] for position in bucket]
            leaf_ids = [identity + "::local-cost-code::leaf" for identity in source_ids]
            indexed.entries.extend(bucket)
            indexed.parents.extend([group_id] * len(bucket))
            indexed.row_ids.extend(leaf_ids)
            canonical_metadata.aliases.update(zip(leaf_ids, source_ids, strict=True))
            canonical_metadata.deleted.difference_update(leaf_ids)
            derived_row_ids.update(leaf_ids)
            continue
        derived_metadata: dict[str, dict[str, Any]] = {}
        bucket_derived_ids: set[str] = set()
        for row in bucket:
            if cancelled is not None and cancelled.is_set():
                raise RuntimeError("FLOW display preparation cancelled")
            canonical_row_id = str(row.row_id)
            # Each canonical leaf belongs to exactly one display bucket.
            # Code edits move that same leaf; its identity must not change
            # with its parent or Qt will discard persistent selections.
            child = existing_children.get(canonical_row_id)
            if child is None and retained_children is not None and isinstance(row, ReadyGridRow) and row._private is None:
                reference = getattr(row.ready, "grouped_display", None)
                directory = reference() if reference is not None else None
                if directory is not None:
                    child = directory.retained_leaf(row.position, group_id)
            if child is None or child.parent_row_key != group_id:
                if isinstance(row, ReadyGridRow) and row._private is None:
                    child = ReadyGridRow(row.ready, row.position, group_id)
                else:
                    child = copy.deepcopy(row)
                    child.cost_code_level = 2
                    child.row_id = f"{canonical_row_id}::local-cost-code::leaf"
                    child.parent_row_key = group_id
                    child.raw_cells["_canonical_row_id"] = canonical_row_id
            if add_alias is not None:
                add_alias(child.row_id, canonical_row_id)
                bucket_derived_ids.add(child.row_id)
            else:
                canonical_meta = canonical_metadata.get(canonical_row_id)
                if canonical_meta is not None:
                    derived_metadata[child.row_id] = canonical_meta
                    bucket_derived_ids.add(child.row_id)
            grouped_rows.append(child)
        canonical_metadata.update(derived_metadata)
        derived_row_ids.update(bucket_derived_ids)
    return _FlowDisplayProjection(indexed if indexed is not None else grouped_rows, False, canonical_metadata, derived_row_ids)


@dataclass(frozen=True)
class _CloudGridContext:
    mode: ViewMode
    hidden_keys: frozenset[str]
    columns: tuple
    language: str
    is_admin: bool
    candidate_sources: dict
    group_by_cost_code: bool = False
    hide_split_rows: bool = False

    @property
    def identity(self):
        return (self.mode, self.hidden_keys, self.language, self.is_admin, self.group_by_cost_code, self.hide_split_rows,
                tuple((column.key, column.is_amount, column.is_percent) for column in self.columns))


@dataclass(frozen=True)
class _PreparedCloudGrid:
    context: _CloudGridContext
    snapshot_identity: tuple
    rows: list
    flat_layout: bool
    metadata: dict
    display: _FlowDisplayProjection | None = None


def _capture_cloud_grid_context(window, mode, *, hidden_keys=None, candidate_fallback=True):
    hidden = frozenset(getattr(window, "_v2_hidden_keys", set()) if hidden_keys is None else hidden_keys)
    admin = getattr(window, "_v2_is_admin_user", None)
    current = getattr(window, "_v2_cloud_snapshot", None) if candidate_fallback else None
    fallback = (getattr(current, "payload", {}) or {}).get("candidate_sources") or {}
    return _CloudGridContext(mode, hidden, tuple(visible_columns(mode, set(hidden))), current_language(),
                             bool(admin()) if callable(admin) else False, copy.deepcopy(fallback),
                             mode == ViewMode.FLOW and bool(getattr(window, "_v2_flow_group_by_cost_code", False)),
                             mode == ViewMode.FLOW and bool(getattr(window, "_v2_hide_split_rows", False)))


def _prepare_cloud_grid(context, snapshot, *, cancelled=None, base_projection=None, search_store=None):
    if snapshot.source_manifest is None and context.mode != ViewMode.FLOW:
        return None  # Legacy views retain their existing presentation entry.
    if base_projection is not None:
        # These are complete canonical rows from this verified snapshot, not
        # the old working set. Reconstruct any identified private changes below.
        # Derived display metadata belongs only to the old result.
        rows = list(base_projection["base_rows"])
        retained_metadata = base_projection["metadata"]
        row_ids = [row.row_id for row in rows]
        canonical_ids = set(row_ids)
        dirty_ids = base_projection.get("dirty_row_ids") or frozenset()
        if (len(rows) != len(snapshot.rows) or len(rows) != snapshot.total_count
                or len(canonical_ids) != len(row_ids) or len(dirty_ids) > 256
                or not dirty_ids <= canonical_ids
                or any(row_id not in retained_metadata for row_id in row_ids)):
            base_projection = None
        else:
            if (hasattr(retained_metadata, "canonical_copy")
                    and retained_metadata.positions.keys() == canonical_ids):
                metadata = retained_metadata.canonical_copy()
            else:
                metadata = {row.row_id: retained_metadata[row.row_id] for row in rows}
            if dirty_ids:
                from costflow.services.flow_row_store import FlowRowStore

                if isinstance(snapshot.rows, FlowRowStore):
                    selected = [dict(snapshot.rows.row(row_id), row_key=row_id) for row_id in dirty_ids]
                else:
                    selected = [dict(item, row_key=row_id) for index, item in enumerate(snapshot.rows)
                                if (row_id := str(item.get("row_key") or item.get("entity_id") or f"row-{index}")) in dirty_ids]
                if len(selected) != len(dirty_ids):
                    base_projection = None
                else:
                    repaired, _flat, repaired_metadata = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(
                        None, replace(snapshot, rows=tuple(selected)), context.mode,
                        prepared_context=context, cancelled=cancelled)
                    replacements = {row.row_id: row for row in repaired}
                    rows = [replacements.get(row.row_id, row) for row in rows]
                    metadata.update(repaired_metadata)
            flat = not any(row.cost_code_level or row.parent_row_key or row.level for row in rows)
    query_index = None
    load_search = (base_projection is None and context.mode == ViewMode.FLOW and len(snapshot.rows) > 1000
                   and callable(getattr(search_store, "read_flow_search", None))
                   and CloudAuthorityMixin._v2_snapshot_is_locally_complete(snapshot))
    ordered_ids = getattr(snapshot.rows, "identity_order", None) if load_search else None
    layout = saved_layout = record_layout = None
    if (ordered_ids is not None and context.group_by_cost_code
            and callable(getattr(search_store, "read_flow_layout", None))):
        from costflow.services.flow_search_projection import (
            PreparedFlowLayout,
            layout_binding,
            valid_group_layout,
        )

        layout_key = layout_binding(snapshot, context)
        warm = getattr(snapshot.rows, "__dict__", {}).pop("_prepared_display_read", None)
        packaged_display = getattr(snapshot.rows, "packaged_display", None)
        packaged = None
        if warm is None and packaged_display is not None:
            packaged = packaged_display(context)
            if packaged is not None:
                warm = (layout_key, *packaged)
        if warm is not None and warm[0] != layout_key:
            warm = None
        saved_layout = warm[1] if warm is not None else search_store.read_flow_layout(snapshot.scope, layout_key)
        compiled = saved_layout if type(saved_layout) is PreparedFlowLayout and saved_layout.count == len(ordered_ids) else None
        if (compiled is not None or isinstance(saved_layout, list) and len(saved_layout) == 2
                and valid_group_layout(saved_layout[0], len(ordered_ids))):
            layout = saved_layout[0]
            columns = warm[2] if warm is not None else search_store.read_flow_display_columns(snapshot.scope, layout_key)
            if columns is not None:
                import zlib

                from costflow.services.business_api_read_cache import ReadCacheProtectionError
                from costflow.services.flow_ready_grid import (
                    FlowGroupedRows,
                    FlowReadyGrid,
                    FlowRowMetadata,
                )
                from costflow.services.flow_search_projection import PackedFlowSearch

                row_adapter = {}

                def materialize(position):
                    selected = replace(snapshot, rows=(snapshot.rows[position],))
                    originals, _, meta = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(
                        None, selected, context.mode, prepared_context=context, query_index=query_index, row_adapter=row_adapter)
                    if len(originals) != 1 or originals[0].row_id != ordered_ids[position]:
                        raise ValueError("FLOW display row identity mismatch")
                    return originals[0], meta[ordered_ids[position]]

                try:
                    read, names = columns
                    if "search" in names:
                        # These protected blobs belong to one pinned generation. The
                        # query stream and two structural columns decode independently.
                        from concurrent.futures import ThreadPoolExecutor

                        with ThreadPoolExecutor(max_workers=3 if packaged is not None else 2) as pool:
                            query = pool.submit(read, "search")
                            styles = pool.submit(read, "style")
                            from costflow.services.flow_selection_index import FlowSelectionIndex

                            # These release columns are needed for the first viewport,
                            # footer and selection. Read them on the preparation worker.
                            early = {
                                name: pool.submit(read, name)
                                for name in ("viewport", "raw/row_kind", "raw/id")
                                if packaged is not None and name in names
                            }

                            def display_column(name):
                                future = early.pop(name, None)
                                return future.result() if future is not None else read(name)

                            heads = read("head")
                            ready = FlowReadyGrid(display_column if early else read, names, ordered_ids, None, materialize,
                                                  structure=(heads, styles.result()))
                            for name in tuple(early):
                                ready._column(name)
                            if compiled is None:
                                ready.bind_group_codes(layout, context.hide_split_rows)
                            else:
                                ready.group_codes = compiled.codes
                                ready.hide_split_rows = context.hide_split_rows
                            rows = ReadyCanonicalRows(ready)
                            flat = ready.is_flat()
                            metadata = FlowRowMetadata(ready, snapshot.rows.row_id_to_position)
                            display = _prepare_flow_display(
                                rows, context.mode, flat, complete=True, metadata=metadata,
                                group_by_cost_code=True, hide_split_rows=context.hide_split_rows,
                                language=context.language, cancelled=cancelled, group_layout=layout, indexed_groups=True,
                            )
                            selection = FlowSelectionIndex.restore(display.rows, saved_layout[1],
                                                                  prepared=compiled.selection if compiled is not None else None)
                            if isinstance(display.rows, FlowGroupedRows):
                                from weakref import ref

                                display.rows.display_positions = selection.positions
                                ready.grouped_display = ref(display.rows)
                            query_index = (tuple(c.key for c in context.columns),
                                           PackedFlowSearch(query.result(), snapshot.rows.row_id_to_position))
                            ready.queries = query_index
                            return _PreparedCloudGrid(
                                context, snapshot_presentation_identity(snapshot), rows, flat, metadata,
                                replace(display, selection_index=selection),
                            )
                except (OSError, TypeError, KeyError, ValueError, ReadCacheProtectionError, zlib.error):
                    pass  # Rebuild the invalid derived surface from the verified facts.
        else:
            record_layout = []
    if ordered_ids is not None and query_index is None:
        from costflow.services.flow_search_projection import read_search_index

        query_index = read_search_index(search_store, snapshot, context, ordered_ids)
    if base_projection is None:
        rows, flat, metadata = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(
            None, snapshot, context.mode, prepared_context=context, cancelled=cancelled,
            **({"query_index": query_index} if query_index is not None else {}))
    if load_search and query_index is None:
        from costflow.services.flow_search_projection import prepare_search_rows

        prepare_search_rows(search_store, snapshot, context, rows, cancelled, checked_disk=ordered_ids is not None)
    children = base_projection.get("private_children") if base_projection is not None else None
    if children and base_projection.get("dirty_row_ids"):
        children = {key: child for key, child in children.items() if key not in base_projection["dirty_row_ids"]}
    display = (_prepare_flow_display(rows, context.mode, flat,
        complete=CloudAuthorityMixin._v2_snapshot_is_locally_complete(snapshot), metadata=metadata,
        group_by_cost_code=context.group_by_cost_code, hide_split_rows=context.hide_split_rows,
        language=context.language, cancelled=cancelled,
        retained_children=children, group_layout=layout, record_layout=record_layout,
        ) if context.mode == ViewMode.FLOW else None)
    if display is not None and (layout is not None or record_layout is not None):
        from itertools import islice

        from costflow.services.flow_ready_grid import columns_for_storage
        from costflow.services.flow_selection_index import FlowSelectionIndex

        groups = layout if layout is not None else record_layout
        first_positions = list(islice((i for _, members, _ in groups for i in members), 128))
        fields = columns_for_storage(rows, context.columns, cancelled, first_positions=first_positions)
        search_store.write_flow_display_columns(snapshot.scope, layout_key, fields,
                                                revision=snapshot.revision, content_hash=snapshot.content_hash)

        if layout is not None:
            try:
                selection_index = FlowSelectionIndex.restore(display.rows, saved_layout[1])
            except (TypeError, ValueError):
                selection_index = None
        else:
            selection_index = None
        if selection_index is None and not (cancelled is not None and cancelled.is_set()):
            overlaps = FlowSelectionIndex.overlaps(display.rows, _cloud_grid_row_identity_candidates)
            selection_index = FlowSelectionIndex.restore(display.rows, overlaps)
            search_store.write_flow_layout(snapshot.scope, layout_key,
                                          [record_layout if record_layout is not None else layout, overlaps],
                                          revision=snapshot.revision, content_hash=snapshot.content_hash)
        display = replace(display, selection_index=selection_index)
    return _PreparedCloudGrid(context, snapshot_presentation_identity(snapshot), rows, flat, metadata, display)


def _localized_missing_requirements(requirements) -> str:
    """Render internal presentation gaps as stable user-facing categories."""
    category_keys = {
        "source": "status.cloud.requirement_source",
        "scope": "status.cloud.requirement_scope",
        "rows": "status.cloud.requirement_rows",
        "widget": "status.cloud.requirement_widget",
        "financial": "status.cloud.requirement_financial",
        "presentation": "status.cloud.requirement_presentation",
    }
    translated: list[str] = []
    for requirement in requirements or ():
        category = str(requirement or "").partition(".")[0]
        message = t(category_keys.get(category, "status.cloud.requirement_contract"))
        if message not in translated:
            translated.append(message)
    return ", ".join(translated)


def _localized_snapshot_state_message(state: str, requirements=()) -> tuple[str, str, str]:
    """Render a language-neutral snapshot state in the active UI language."""

    clean_state = str(state or "incomplete")
    if clean_state == "loading":
        return t("status.cloud.loading_snapshot"), "loading", "#b06000"
    if clean_state == "building":
        message = t("status.cloud.data_building")
        tone = "loading"
        color = "#b06000"
    elif clean_state == "failed":
        message = t("status.cloud.data_build_failed")
        tone = "error"
        color = "#b3261e"
    else:
        message = t("status.cloud.data_incomplete")
        tone = "error"
        color = "#b3261e"
    # Missing-requirement identifiers are diagnostics, not normal UI copy.
    # Keep the state-specific user message (preparing, failed, or incomplete)
    # so a failed build is never softened into a generic "not ready" state.
    # The descriptor remains available to sanitized diagnostics below.
    return message, tone, color


def _budget_allocation_warning_message(display) -> str:
    """Render a source-total mismatch without hiding usable detail data."""
    if str(getattr(display, "view_key", "")) != "project_budget":
        return ""
    warnings = tuple(getattr(display, "budget_warnings", ()) or ())
    if not warnings:
        return ""
    if len(warnings) > 1:
        return t("status.cloud.budget_detail_mismatch_multiple").format(
            count=len(warnings)
        )
    warning = warnings[0]
    if abs(float(warning.get("difference") or 0.0)) <= 0.01 and warning.get("parent_difference_count"):
        return t("status.cloud.budget_parent_mismatch").format(
            count=warning["parent_difference_count"]
        )
    return t("status.cloud.budget_detail_mismatch").format(
        declared=float(warning.get("source_declared_total") or 0.0),
        calculated=float(warning.get("calculated_detail_total") or 0.0),
        difference=float(warning.get("difference") or 0.0),
    )


def _budget_allocation_warning_identity(display, scope) -> str:
    """Stable category-and-scope identity for one user-dismissible warning."""
    warnings = tuple(getattr(display, "budget_warnings", ()) or ())
    if not warnings:
        return ""
    payload = {
        "kind": "budget.declared_total_mismatch",
        "scope": {
            "account_id": str(getattr(scope, "account_id", "") or ""),
            "org_id": str(getattr(scope, "org_id", "") or ""),
            "project_id": str(getattr(scope, "project_id", "") or ""),
            "project_ids": sorted(
                str(value) for value in (getattr(scope, "project_ids", ()) or ())
            ),
        },
    }
    encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _localized_session_loss(reason_code: str, diagnostics_id: str) -> str:
    message_key = {
        "authentication_failed": "status.cloud.session_reason.authentication_failed",
        "invalid_token": "status.cloud.session_reason.authentication_failed",
        "session_not_active": "status.cloud.session_reason.inactive",
        "session_unknown": "status.cloud.session_reason.inactive",
        "session_registration_failed": "status.cloud.session_reason.unavailable",
        "session_backend_unavailable": "status.cloud.session_reason.unavailable",
        "session_identity_changed": "status.cloud.session_identity_changed",
        "session_no_active_view": "status.cloud.session_no_active_view",
    }.get(str(reason_code or ""), "status.cloud.session_reason.unknown")
    message = t(message_key)
    if diagnostics_id:
        return t("status.cloud.session_reason.with_diagnostics").format(
            message=message,
            diagnostics_id=diagnostics_id,
        )
    return message


def _localized_cloud_state(value: object) -> str:
    """Render a semantic transient cloud state in the current UI language."""

    if not isinstance(value, dict):
        return str(value or "")
    reason_code = str(value.get("reason_code") or "")
    diagnostics_id = str(value.get("diagnostics_id") or "")
    if reason_code:
        return _localized_session_loss(reason_code, diagnostics_id)
    message_key = str(value.get("message_key") or "status.cloud.live_unavailable")
    params = dict(value.get("params") or {})
    nested_reason = value.get("reason_state")
    if nested_reason is not None:
        params.setdefault("reason", _localized_cloud_state(nested_reason))
    diagnostics = ""
    if diagnostics_id:
        diagnostics = t("error.detail.diagnostics_reference").format(
            diagnostics_id=diagnostics_id
        )
        for name in ("error", "errors", "reason", "detail", "message"):
            params.setdefault(name, diagnostics)
    message = t(message_key).format(**params)
    if not diagnostics_id or diagnostics in message:
        return message
    return t("error.message.with_diagnostics").format(
        message=message,
        diagnostics=diagnostics,
    )


class _SemanticCloudMessage(str):
    """Rendered UI copy carrying its language-neutral redraw contract."""

    def __new__(cls, value: str, error_state: dict[str, object]):
        instance = super().__new__(cls, value)
        instance.error_state = dict(error_state)
        return instance


def _semantic_cloud_message(message_key: str, **params: object) -> str:
    state: dict[str, object] = {"message_key": str(message_key)}
    if params:
        state["params"] = dict(params)
    return _SemanticCloudMessage(_localized_cloud_state(state), state)


def _ui_error_message(
    message_key: str,
    error: object,
    *,
    context: str,
    correlation_id: str = "",
    **message_params: object,
) -> str:
    """Render a sanitized error while retaining its semantic redraw state."""

    state: dict[str, object] = {
        "message_key": str(message_key),
        "transport_unavailable": _is_cloud_transport_failure(error),
        "diagnostics_id": record_error_diagnostic(
            error,
            context=context,
            correlation_id=correlation_id,
        ),
    }
    if message_params:
        state["params"] = dict(message_params)
    return _SemanticCloudMessage(_localized_cloud_state(state), state)


def _authoritative_snapshot_hint(snapshot, mode: ViewMode, rows) -> str:
    """Describe one verified snapshot in the unit actually shown to the user."""

    presentation = getattr(snapshot, "presentation", {}) or {}
    widget_payload = presentation.get("widget_payload")
    widget_payload = widget_payload if isinstance(widget_payload, dict) else {}
    if mode == ViewMode.PAYMENT:
        return _authoritative_payment_hint(
            int(getattr(snapshot, "total_count", 0) or 0)
        )
    if mode == ViewMode.PROJECT_BUDGET:
        return t("status.cloud.authoritative_project_budget")
    if mode == ViewMode.COST_REPORT:
        snapshots = widget_payload.get("snapshots")
        count = len(snapshots) if isinstance(snapshots, list) else len(rows)
        return t("status.cloud.authoritative_cost_reports").format(count=count)
    if mode == ViewMode.METRICS:
        count = 0
        for key in ("building", "benchmark", "contract"):
            table = widget_payload.get(key)
            table_rows = table.get("rows") if isinstance(table, dict) else None
            if isinstance(table_rows, list):
                count += len(table_rows)
        return t("status.cloud.authoritative_metrics").format(count=count)
    total = int(getattr(snapshot, "total_count", len(rows)) or len(rows))
    return t("status.cloud.authoritative_rows").format(
        view=t(f"view.{mode.value}"),
        loaded=len(rows),
        total=total,
    )


def _authoritative_payment_hint(count: int) -> str:
    key = (
        "status.cloud.authoritative_payment_one"
        if int(count) == 1
        else "status.cloud.authoritative_payment"
    )
    return t(key).format(count=int(count))


def run_cloud_startup_gate(
    window,
    *,
    login_gate=None,
    error_reporter=None,
) -> bool:
    """Arm the complete cloud startup path before the main window is shown."""
    if login_gate is None:
        from costflow.views.cloud_login_dialog import run_login_gate

        login_gate = run_login_gate
    if error_reporter is None:
        from PyQt6.QtWidgets import QMessageBox

        error_reporter = QMessageBox.critical
    try:
        database = window.ensure_db_only(device_settings_only=True)
        if database is None:
            raise RuntimeError("CostFlow database is unavailable")
        if not bool(login_gate(window, login_parent=None)):
            return False
        authority_active = getattr(window, "_v2_cloud_authority_active", None)
        if not callable(authority_active) or not authority_active():
            raise RuntimeError("CloudRuntime was not attached by the active login gate")
        enable_write_guard = getattr(
            database,
            "enable_cloud_authority_write_guard",
            None,
        )
        if not callable(enable_write_guard):
            raise RuntimeError("SQLite cloud-authority write guard is unavailable")
        enable_write_guard()
        request_first_read = getattr(window, "_v2_request_authoritative_view", None)
        if not callable(request_first_read) or not request_first_read():
            raise RuntimeError("authoritative cloud first read could not start")
        return True
    except Exception as exc:
        print(f"login gate failed closed: {exc}")
        try:
            error_reporter(
                window,
                t("status.cloud.login_failed_title"),
                _ui_error_message(
                    "status.cloud.startup_failed",
                    exc,
                    context="cloud_authority.run_cloud_startup_gate",
                ),
            )
        except Exception:
            pass
        return False


def _project_owner_history_pending(window) -> bool:
    """An unresolved original write fences the current verified owner context."""
    history = window.__dict__.get("_v2_undo_stack")
    return bool(
        window.__dict__.get("_v2_cloud_project_owner_waiting_history")
        and history is window.__dict__.get("_v2_cloud_project_owner_history")
        and getattr(history, "pending", None) is not None
        and (getattr(history, "block_reason", None) or {}).get("code") == "pending_request"
        and getattr(history, "identity", None) == (
            str(window.__dict__.get("_v2_cloud_org_id") or ""),
            str(window.__dict__.get("_v2_cloud_account_id") or ""),
            int(window.__dict__.get("_v2_cloud_transport_epoch") or 0),
        )
        and window.__dict__.get("_v2_cloud_project_owner_context") == (
            window.__dict__.get("_v2_cloud_account_id"),
            window.__dict__.get("_v2_cloud_org_id"),
            window.__dict__.get("_v2_cloud_transport_epoch"),
        )
    )


class CloudAuthorityMixin:
    """Route business view loads and cell writes through ``CloudRuntime`` only."""

    def _v2_prepare_login_update(self) -> bool:
        """A re-login update must drain the owner's work before replacing code."""
        if not self._v2_close_independent_views():
            return False
        self._v2_stop_presence(wait_for_server=False)
        self._v2_close_cloud_runtime_transport()
        return self._v2_stop_running_qthreads_for_close(wait_ms=0)

    def _v2_configure_cloud_runtime(
        self,
        runtime,
        *,
        account_id: str,
        org_id: str,
        project_id: str,
        authorized_project_ids=(),
        scope_factory=None,
        mutation_factory=None,
        job_factory=None,
        conflict_resolver=None,
    ) -> None:
        self._v2_cancel_flow_prefetch()
        for child in tuple(self.__dict__.get("_v2_independent_views", ())):
            child._v2_on_cloud_session_lost("session_changed")
            child.close()
        clean_account_id = str(account_id or "").strip()
        clean_org_id = str(org_id or "").strip()
        clean_project_id = str(project_id or "").strip()
        if runtime is None or not clean_account_id or not clean_org_id or not clean_project_id:
            raise ValueError(
                "cloud runtime and authoritative account_id/org_id/project_id scope "
                "must be configured before any business view can load"
            )
        authorized = frozenset(
            str(value or "").strip() for value in authorized_project_ids if str(value or "").strip()
        )
        self._v2_cancel_cloud_change_listener()
        self._v2_cancel_navigation_project_catalog()
        reset_source_status = getattr(self, "_v2_reset_source_status", None)
        if callable(reset_source_status):
            reset_source_status()
        reset_ledger = getattr(self, "_v2_reset_financial_ledger", None)
        if callable(reset_ledger):
            reset_ledger()
        reset_supplier_recode = getattr(self, "_v2_reset_supplier_recode", None)
        if callable(reset_supplier_recode):
            reset_supplier_recode()
        personal_history = self.__dict__.get("_v2_undo_stack")
        if callable(getattr(personal_history, "reset", None)):
            personal_history.reset()
        self._v2_cloud_runtime = runtime
        self._v2_cloud_transport_epoch = (
            int(self.__dict__.get("_v2_cloud_transport_epoch") or 0) + 1
        )
        self._v2_session_loss_queued = False
        self._v2_cloud_session_loss_applied = False
        self._v2_cloud_fail_closed_reason = ""
        self._v2_cloud_account_id = clean_account_id
        self._v2_cloud_org_id = clean_org_id
        if callable(getattr(personal_history, "request_refresh", None)):
            personal_history.request_refresh()
        self._v2_cloud_project_id = clean_project_id
        self._v2_cloud_selected_project_ids = (
            () if clean_project_id == "__org__" else (clean_project_id,)
        )
        self._v2_metrics_scope_pids = None
        update_metrics_button = getattr(self, "_v2_update_metrics_scope_button", None)
        if callable(update_metrics_button):
            update_metrics_button()
        self._v2_cloud_project_catalog_ids = frozenset()
        self._v2_cloud_project_owner_aliases = {}
        self._v2_cloud_project_owner_binding = ""
        self._v2_cloud_project_owner_context = None
        self._v2_cloud_project_owner_waiting_history = False
        self._v2_cloud_project_owner_history = None
        self._nav_cloud_project_catalog = {}
        self._nav_cloud_project_catalog_revision = ""
        self._v2_cloud_authorized_project_ids = authorized
        self._v2_cloud_scope_factory = scope_factory
        self._v2_cloud_mutation_factory = mutation_factory
        self._v2_cloud_job_factory = job_factory
        self._v2_cloud_conflict_resolver = conflict_resolver
        self._v2_cloud_authority_state = CloudAuthorityState()
        self._v2_cloud_snapshot_worker = None
        self._v2_cloud_flow_prefetch_worker = None
        self._v2_cloud_loading_scope = None
        self._v2_cloud_showing_last_known = False
        self._v2_cloud_mutation_worker = None
        self._v2_cloud_job_worker = None
        self._v2_cloud_change_worker = None
        self._v2_cloud_change_scope = None
        self._v2_cloud_change_generation = int(
            self.__dict__.get("_v2_cloud_change_generation") or 0
        )
        self._v2_navigation_catalog_worker = None
        self._v2_navigation_catalog_request = None
        self._v2_cloud_job_workers_by_scope = {}
        self._v2_cloud_job_scope_by_generation = {}
        self._v2_cloud_workers = []
        self._v2_cloud_mutation_generation = 0
        self._v2_cloud_mutation_queue = []
        self._v2_cloud_active_mutation = None
        self._v2_cloud_leaf_edit_acks = {}
        self._v2_cloud_leaf_edit_binding = None
        self._v2_cloud_leaf_edit_pending_generation = None
        self._v2_cloud_leaf_edit_epoch = 0
        self._v2_cloud_project_repair_token = None
        self._v2_pending_cloud_preference_patches = {}
        self._v2_preserve_verified_surface_for_preference_view = ""
        self._v2_cloud_last_mutation_error = ""
        self._v2_cloud_last_mutation_diagnostics_raw = ""
        self._v2_cloud_publication_error = ""
        self._v2_cloud_snapshot_state_descriptor = {}
        self._v2_cloud_page_unavailable_reason = ""
        self._v2_cloud_sse_unavailable_reason = ""
        self._v2_presence_unavailable_reason = ""
        self._v2_cloud_row_metadata = {}
        self._v2_cloud_derived_row_ids = set()
        self._v2_cloud_snapshot = None
        self._v2_cloud_prepared_grid = None
        self._v2_cloud_grid_installation = None
        self._v2_flow_display_projection = None
        self._v2_flow_dirty_projection = None
        self._v2_cloud_financial_display = None
        self._v2_reset_flow_paging()
        grid = getattr(self, "_v2_dyn_grid", None)
        if grid is not None and not self.__dict__.get("_v2_flow_scroll_connected"):
            # Only an explicit user scroll action may request the next page.
            # ``valueChanged`` also fires when a local filter, outline toggle,
            # freeze or model reset clamps the scrollbar; treating that as a
            # user scroll caused presentation-only actions to download data.
            grid.verticalScrollBar().actionTriggered.connect(
                self._v2_queue_flow_page_request_from_user_scroll
            )
            self._v2_flow_scroll_connected = True
        boundary_setter = getattr(runtime, "set_session_boundary_callback", None)
        if callable(boundary_setter):
            boundary_setter(self._v2_queue_cloud_session_boundary)
        bind_business_callbacks = getattr(
            self,
            "_v2_bind_business_api_session_callbacks",
            None,
        )
        if callable(bind_business_callbacks):
            bind_business_callbacks()
        self._v2_install_ui_responsiveness_probe()
        prefetch_permissions = getattr(
            self,
            "_v2_prefetch_business_permissions",
            None,
        )
        if callable(prefetch_permissions):
            prefetch_permissions(force=True)
        request_source_status = getattr(self, "_v2_request_source_status", None)
        if callable(request_source_status):
            request_source_status()

    def _v2_set_cloud_project_scope(self, project_id: str) -> None:
        """Apply an explicit project selection and reload.

        ``__org__`` is the server's canonical organization-wide scope token.
        No empty value and no implicit first-project selection are accepted.
        The Business API validates organization membership; legacy JWT project
        ids are edit-scope metadata and never a read gate.
        """
        clean_project_id = str(project_id or "").strip()
        if not clean_project_id:
            raise ValueError("cloud project scope must be explicit")
        self._v2_cloud_project_id = clean_project_id
        self._v2_cloud_selected_project_ids = (
            () if clean_project_id == "__org__" else (clean_project_id,)
        )
        state = self.__dict__.get("_v2_cloud_authority_state")
        if state is not None:
            state.cancel()
        self._v2_request_authoritative_view()

    def _v2_install_ui_responsiveness_probe(self) -> None:
        """Start a cheap timer probe so staging can attest UI gap hard gates."""
        from PyQt6.QtCore import QTimer

        previous = self.__dict__.get("_v2_ui_gap_timer")
        if previous is not None:
            previous.stop()
        probe = UiEventLoopGapProbe()
        timer = QTimer(self)
        timer.setInterval(25)
        timer.timeout.connect(probe.record)
        timer.start()
        self._v2_ui_gap_probe = probe
        self._v2_ui_gap_timer = timer

    def _v2_ui_responsiveness_stats(self):
        probe = self.__dict__.get("_v2_ui_gap_probe")
        return probe.snapshot() if probe is not None else None

    def _v2_cloud_runtime_instance(self):
        # Runtime attachment is deliberately explicit.  Merely constructing an
        # HTTP adapter is not enough: account/org scope must come from the active
        # server session, never from a legacy ``local`` default.
        if str(self.__dict__.get("_v2_cloud_fail_closed_reason") or ""):
            return None
        return self.__dict__.get("_v2_cloud_runtime")

    def _v2_restore_failed_leaf_drafts(self, proof):
        """Restore display-only failures after this process's real verified read."""
        from PyQt6.QtCore import Qt

        from costflow.services.failed_leaf_recovery import unambiguous_failures
        from costflow.services.manual_remark_protocol import _stable_contract
        if self._v2_manual_remark_blocked():
            return
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        scope = _cloud_scope_identity(getattr(snapshot, "scope", None))
        identity = (str(self.__dict__.get("_v2_cloud_org_id") or ""), str(self.__dict__.get("_v2_cloud_account_id") or ""))
        state = self.__dict__.get("_v2_cloud_authority_state")
        if (not all(identity) or scope[:2] != identity[::-1] or state is None
                or proof != self.__dict__.get("_v2_manual_remark_verified_read")
                or proof[1] != state.current_generation(snapshot.scope)
                or proof[2:] != (scope,self.__dict__.get("_v2_cloud_transport_epoch"))
                or self.__dict__.get("_v2_manual_remark_verified_snapshot") != snapshot_presentation_identity(snapshot)
                or not self._v2_snapshot_is_locally_complete(snapshot)):
            return
        store = getattr(self.__dict__.get("_v2_undo_stack"), "store", None)
        grid = getattr(self, "_v2_dyn_grid", None)
        model = grid.grid_model() if grid is not None else None
        if model is None or store is None:
            return
        try:
            records = [record for record in store.drafts(identity) if record.get("status") == "failed"
                       and (record.get("context") or {}).get("failed_leaf_marker")]
            if not records:
                return
            pending = store.read_all(identity)
            excluded = {str(command.get("idempotency_key")) for request in pending
                        for command in request.get("commands", ())}
            excluded.update(str(request.get("idempotency_key")) for request in pending)
            columns = {column.key:index for index,column in enumerate(model.columns())}
            if "remark" not in columns:
                return
            for record, command, marker in unambiguous_failures(records, identity, scope, excluded):
                key = (scope,(command.entity_type,command.entity_id,command.field_key))
                if key in self.__dict__.get("_v2_isolated_failed_leaf_inputs", {}):
                    continue
                matches=[]
                for position,row in enumerate(model.rows()):
                    contract=self._v2_leaf_edit_contract(row,"remark")
                    descriptor=((self.__dict__.get("_v2_cloud_row_metadata") or {}).get(row.row_id,{}).get("field_mutations") or {}).get("remark") or {}
                    if (_stable_contract(command,contract) == marker["binding"]
                            and model.flags(model.index(position,columns["remark"])) & Qt.ItemFlag.ItemIsEditable
                            and all(descriptor.get(k)==getattr(command,k) for k in ("operation","entity_type","entity_id","field_key","revision_scope"))
                            and descriptor.get("payload")=={k:v for k,v in command.payload.items() if k!="new_value"}):
                        matches.append((row,contract))
                if len(matches)!=1:
                    continue
                row,contract=matches[0]
                context={**record["context"],"scope_identity":scope,"row_id":row.row_id,
                    "proposed_value":command.payload["new_value"],"leaf_edit_contract":contract,
                    "leaf_edit_binding":self._v2_leaf_edit_binding(),"retain_leaf_input":True,
                    "isolation_runtime":self.__dict__.get("_v2_cloud_runtime"),
                    "isolation_epoch":self.__dict__.get("_v2_cloud_transport_epoch"),
                    "isolation_read_boundary":proof[0]-1}
                self.__dict__.setdefault("_v2_isolated_failed_leaf_inputs", {})[key]=context
        except Exception as error:
            log_exception(error,context="cloud_authority.restore_failed_leaf")

    def _v2_isolated_failed_leaf_contexts(self):
        scope = _cloud_scope_identity(getattr(self.__dict__.get("_v2_cloud_snapshot"), "scope", None))
        runtime = self.__dict__.get("_v2_cloud_runtime")
        epoch = self.__dict__.get("_v2_cloud_transport_epoch")
        if scope[:2] != (str(self.__dict__.get("_v2_cloud_account_id") or ""),
                         str(self.__dict__.get("_v2_cloud_org_id") or "")):
            return ()
        return tuple(item for item in self.__dict__.get("_v2_isolated_failed_leaf_inputs", {}).values()
                     if item.get("scope_identity") == scope
                     and item.get("isolation_runtime") is runtime
                     and item.get("isolation_epoch") == epoch)

    def _v2_isolated_failed_leaf_cells(self, model):
        failures = self._v2_isolated_failed_leaf_contexts()
        if not failures or model is None or self._v2_manual_remark_blocked():
            return set()
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        scope = _cloud_scope_identity(getattr(snapshot, "scope", None))
        proof = self.__dict__.get("_v2_manual_remark_verified_read")
        state = self.__dict__.get("_v2_cloud_authority_state")
        if (proof is None or state is None
                or proof[0] <= max(item["isolation_read_boundary"] for item in failures)
                or proof[1] != state.current_generation(snapshot.scope)
                or proof[2:] != (scope, self.__dict__.get("_v2_cloud_transport_epoch"))
                or self.__dict__.get("_v2_manual_remark_verified_snapshot") != snapshot_presentation_identity(snapshot)
                or not self._v2_snapshot_is_locally_complete(snapshot)):
            return set()
        cells = set()
        for row in model.rows():
            contract = self._v2_leaf_edit_contract(row, "remark")
            if contract is None or contract["automatic"]:
                continue
            exact = [item for item in failures
                     if contract["identity"] == item["leaf_edit_contract"]["identity"]
                     and all(contract[key] == item["leaf_edit_contract"][key]
                             for key in ("source", "record_id", "automatic"))]
            if any(contract["identity"][:2] == item["leaf_edit_contract"]["identity"][:2]
                   or contract["source"] == item["leaf_edit_contract"]["source"]
                   or contract["record_id"] == item["leaf_edit_contract"]["record_id"]
                   for item in failures if item not in exact):
                continue
            cells.add((row.row_id, "remark"))
        return cells

    def _v2_isolated_failed_leaf_allows(self, command, context):
        if not self._v2_isolated_failed_leaf_contexts():
            return True
        if (isinstance(command, (tuple, list)) or getattr(command, "entity_type", None) != "split_row"
                or getattr(command, "field_key", None) != "remark"):
            return False
        grid = getattr(self, "_v2_dyn_grid", None)
        model = grid.grid_model() if grid is not None else None
        cells = self._v2_isolated_failed_leaf_cells(model)
        for row_id, field in cells:
            descriptor = ((self.__dict__.get("_v2_cloud_row_metadata") or {}).get(row_id, {}).get("field_mutations") or {}).get(field) or {}
            if (context.get("scope_identity") == _cloud_scope_identity(getattr(self.__dict__.get("_v2_cloud_snapshot"), "scope", None))
                    and all(descriptor.get(key) == getattr(command, key) for key in
                            ("operation", "entity_type", "entity_id", "field_key", "revision_scope"))
                    and descriptor.get("payload") == {key: value for key, value in command.payload.items() if key != "new_value"}):
                return True
        return False

    def _v2_update_cloud_grid_editability(self) -> None:
        grid = getattr(self, "_v2_dyn_grid", None)
        model = grid.grid_model() if grid is not None else None
        setter = getattr(model, "set_business_read_only", None)
        owner_history_pending = _project_owner_history_pending(self)
        context = self.__dict__.get("_v2_cloud_mutation_context") or {}
        retained = context.get("retain_leaf_input") and context.get("leaf_edit_binding") == self._v2_leaf_edit_binding()
        active = self.__dict__.get("_v2_cloud_active_mutation")
        queued = self.__dict__.get("_v2_cloud_mutation_queue") or ()
        entries = tuple(entry for entry in (active or {}, *queued) if entry)
        history = self.__dict__.get("_v2_undo_stack")
        history_gate = getattr(history, "blocks_new_edits", None)
        # Preserve the original plain-remark proposal queue before server proof.
        # Classification/amount commands and unconfirmed events keep the fence.
        plain_remark_queue = bool(active) and all(
            ((entry.get("context") or {}).get("leaf_edit_contract") or {}).get("field_key") == "remark"
            and (entry.get("context") or {}).get("leaf_edit_binding") == self._v2_leaf_edit_binding()
            and not (entry.get("context") or {}).get("unconfirmed_operation")
            and (entry.get("context") or {}).get("leaf_edit_observed_event") is None
            for entry in entries
        ) and not any(self.__dict__.get(key) for key in (
            "_v2_cloud_loading_scope", "_v2_cloud_showing_last_known",
            "_v2_cloud_publication_error", "_v2_cloud_fail_closed_reason",
            "_v2_cloud_session_loss_applied", "_v2_cloud_sse_unavailable_reason",
            "_v2_presence_unavailable_reason",
        )) and not getattr(history, "pending", None) and not (
            callable(history_gate) and history_gate()
        ) and not any(
            ack.get("unconfirmed_operation")
            for ack in (self.__dict__.get("_v2_cloud_leaf_edit_acks") or {}).values()
        )
        leaf_fenced = bool(entries)
        leaf_read_only = leaf_fenced and any(
            (entry.get("context") or {}).get("leaf_edit_contract") for entry in entries
        )
        if callable(setter):
            setter(self._v2_cloud_authority_active() and bool(
                self.__dict__.get("_v2_cloud_showing_last_known")
                or self.__dict__.get("_v2_cloud_loading_scope")
                or self.__dict__.get("_v2_cloud_publication_error")
                or self.__dict__.get("_v2_cloud_session_loss_applied")
                or self.__dict__.get("_v2_cloud_fail_closed_reason")
                or owner_history_pending
                or retained
                or leaf_read_only
                or bool(self._v2_isolated_failed_leaf_contexts())
            ))
        exceptions = getattr(model, "set_pending_editable_cells", None)
        if callable(exceptions):
            cells = self._v2_pending_leaf_edit_cells(model)
            if leaf_fenced or owner_history_pending:
                cells = set()
            if plain_remark_queue and not owner_history_pending and model is not None:
                # Keep the global fence; only verified leaf remark cells may queue.
                for row in model.rows():
                    if self._v2_leaf_edit_contract(row, "remark") is not None:
                        cells.add((row.row_id, "remark"))
            pending_context = (active or {}).get("context") or {}
            pending_contract = pending_context.get("leaf_edit_contract")
            if (model is not None and pending_contract and not owner_history_pending
                    and not pending_context.get("unconfirmed_operation")
                    and pending_context.get("leaf_edit_observed_event") is not None
                    and pending_context.get("leaf_edit_binding") == self._v2_leaf_edit_binding()
                    and not any(self.__dict__.get(key) for key in (
                        "_v2_cloud_loading_scope", "_v2_cloud_showing_last_known",
                        "_v2_cloud_publication_error", "_v2_cloud_fail_closed_reason",
                        "_v2_cloud_session_loss_applied", "_v2_cloud_sse_unavailable_reason",
                        "_v2_presence_unavailable_reason"))):
                # Only the exact leaf whose validated own SSE arrived may queue
                # another field behind its held ACK. Other leaves stay fenced.
                for row in model.rows():
                    for field in ("recognized_cost_code", "remark"):
                        contract = self._v2_leaf_edit_contract(row, field)
                        if (contract and contract["identity"][:2] == pending_contract["identity"][:2]
                                and (contract["source"], contract["record_id"])
                                == (pending_contract["source"], pending_contract["record_id"])):
                            cells.add((row.row_id, field))
            cells.update(CloudAuthorityMixin._v2_manual_remark_input_cells(self, model))
            if self._v2_isolated_failed_leaf_contexts():
                cells = self._v2_isolated_failed_leaf_cells(model)
            retry_cells = set(cells if retained else ())
            # This bypasses only the semantic no-op check for an explicit
            # discard/retry. It cannot grant edit permission to another cell.
            isolated_failures = self._v2_isolated_failed_leaf_contexts()
            if isolated_failures and model is not None:
                for row_id, field in cells:
                    if field != "remark":
                        continue
                    position = model.row_for_id(row_id)
                    contract = (self._v2_leaf_edit_contract(model.rows()[position], field)
                                if position is not None else None)
                    if contract is not None and any(
                            all(contract.get(key) == item["leaf_edit_contract"].get(key)
                                for key in ("identity", "source", "record_id", "automatic"))
                            for item in isolated_failures):
                        retry_cells.add((row_id, field))
            unsaved_retry = self.__dict__.get("_v2_cloud_unsaved_retry_cells")
            if (unsaved_retry and unsaved_retry[0] is model
                    and unsaved_retry[1] == (str(self.__dict__.get("_v2_cloud_org_id") or ""),
                                             str(self.__dict__.get("_v2_cloud_account_id") or ""))
                    and CloudAuthorityMixin._v2_current_unsaved_edits(self)):
                # This controls setData's no-op comparison only, not edit permission.
                retry_cells.update(unsaved_retry[2])
            exceptions(cells, leaf_busy=leaf_fenced, retry_cells=retry_cells,
                       blocked_cells=self._v2_busy_automatic_sibling_cells(model))

    def _v2_busy_automatic_sibling_cells(self, model):
        """Only an automatic sibling needs a new published materialization revision."""
        entries = [self.__dict__.get("_v2_cloud_active_mutation") or {},
                   *(self.__dict__.get("_v2_cloud_mutation_queue") or ())]
        contracts = [(entry.get("context") or {}).get("leaf_edit_contract") for entry in entries]
        if self.__dict__.get("_v2_cloud_leaf_edit_binding") == self._v2_leaf_edit_binding():
            contracts.extend((self.__dict__.get("_v2_cloud_leaf_edit_acks") or {}).values())
        contracts = [contract for contract in contracts if contract and contract["automatic"]]
        if not contracts:
            return set()
        blocked = set()
        for row in model.rows() if model is not None else ():
            for field in ("recognized_cost_code", "remark"):
                contract = self._v2_leaf_edit_contract(row, field)
                if contract and any((contract["source"], contract["record_id"]) == (busy["source"], busy["record_id"])
                        and contract["identity"][:2] != busy["identity"][:2] for busy in contracts):
                    blocked.add((row.row_id, field))
        return blocked

    def _v2_leaf_edit_binding(self):
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        return (id(self.__dict__.get("_v2_cloud_runtime")),
                self.__dict__.get("_v2_cloud_account_id"), self.__dict__.get("_v2_cloud_org_id"),
                self.__dict__.get("_v2_cloud_transport_epoch"),
                self.__dict__.get("_v2_cloud_leaf_edit_epoch"),
                self.__dict__.get("_v2_cloud_project_id"),
                tuple(self.__dict__.get("_v2_cloud_selected_project_ids") or ()),
                getattr(self, "_v2_view_mode", None),
                _cloud_scope_identity(getattr(snapshot, "scope", None)))

    def _v2_project_repair_binding(self, scope):
        """A terminal read permits one explicit job, never stale row authority."""
        state = self.__dict__.get("_v2_cloud_authority_state")
        return (id(self.__dict__.get("_v2_cloud_runtime")),
                id(state), state.current_generation(scope) if state is not None else None,
                self.__dict__.get("_v2_cloud_transport_epoch"),
                self.__dict__.get("_v2_cloud_leaf_edit_epoch"),
                _cloud_scope_identity(scope))

    def _v2_leaf_edit_contract(self, row, field_key):
        """Only the two existing leaf commands carry no other mutable field."""
        if field_key not in {"recognized_cost_code", "remark"} or row is None:
            return None
        if field_key not in row.editable_override or field_key in row.readonly_override:
            return None
        meta = (self.__dict__.get("_v2_cloud_row_metadata") or {}).get(row.row_id) or {}
        descriptor = (meta.get("field_mutations") or {}).get(field_key) or {}
        payload = descriptor.get("payload")
        source = (str(getattr(row, "source_key", "") or ""), str(getattr(row, "record_key", "") or ""))
        record_id = getattr(row, "record_id", None)
        if (not all(source) or not isinstance(record_id, int) or record_id <= 0
                or not isinstance(payload, dict) or descriptor.get("revision_scope", "row") != "row"
                or descriptor.get("field_key") != field_key or row.raw_cells.get("is_off_process")):
            return None
        identity = (descriptor.get("entity_type"), str(descriptor.get("entity_id") or ""), field_key)
        valid = (identity[0] == "split_row" and descriptor.get("operation") == "update"
                 and set(payload) == {"row_id", "project_id", "field_key"}
                 and payload.get("row_id") == identity[1] and payload.get("field_key") == field_key)
        try:
            revision = int((meta.get("field_revisions") or {}).get(field_key, meta["row_revision"]))
        except (KeyError, ValueError, TypeError):
            return None
        if not valid or revision < 1:
            return None
        return {"identity": identity, "source": source, "record_id": record_id, "revision": revision,
                "automatic": not bool(row.raw_cells.get("is_user_modified")), "field_key": field_key}

    def _v2_latest_leaf_edit_ack(self, contract):
        """Fields share the leaf's OCC, while their values and SSE proofs stay separate."""
        if self.__dict__.get("_v2_cloud_leaf_edit_binding") != self._v2_leaf_edit_binding():
            return None
        return max((ack for ack in (self.__dict__.get("_v2_cloud_leaf_edit_acks") or {}).values()
                    if ack["identity"][:2] == contract["identity"][:2]
                    and (ack["source"], ack["record_id"]) == (contract["source"], contract["record_id"])),
                   key=lambda ack: ack["revision"], default=None)

    def _v2_pending_leaf_edit_cells(self, model):
        acks = self.__dict__.get("_v2_cloud_leaf_edit_acks") or {}
        state = self.__dict__.get("_v2_cloud_authority_state")
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        history = self.__dict__.get("_v2_undo_stack")
        history_gate = getattr(history, "blocks_new_edits", None)
        context = self.__dict__.get("_v2_cloud_mutation_context") or {}
        if context.get("retain_leaf_input") and context.get("leaf_edit_binding") == self._v2_leaf_edit_binding():
            if (model is None or snapshot is None
                    or any(self.__dict__.get(key) for key in (
                        "_v2_cloud_loading_scope", "_v2_cloud_showing_last_known", "_v2_cloud_publication_error",
                        "_v2_cloud_active_mutation", "_v2_cloud_mutation_queue", "_v2_cloud_fail_closed_reason",
                        "_v2_cloud_session_loss_applied", "_v2_cloud_sse_unavailable_reason", "_v2_presence_unavailable_reason"))
                    or getattr(history, "pending", None) or callable(history_gate) and history_gate()):
                return set()
            failed = context["leaf_edit_contract"]
            cells = set()
            for row in model.rows():
                contract = self._v2_leaf_edit_contract(row, failed["field_key"])
                if (contract is not None and contract["identity"] == failed["identity"]
                        and (contract["source"], contract["record_id"]) == (failed["source"], failed["record_id"])):
                    cells.add((row.row_id, failed["field_key"]))
            return cells
        if (not acks or any(ack.get("unconfirmed_operation") for ack in acks.values())
                or model is None or state is None or snapshot is None
                or self.__dict__.get("_v2_cloud_leaf_edit_binding") != self._v2_leaf_edit_binding()
                or self.__dict__.get("_v2_cloud_leaf_edit_pending_generation") != state.current_generation(snapshot.scope)
                or not self.__dict__.get("_v2_cloud_showing_last_known")
                or any(self.__dict__.get(key) for key in (
                    "_v2_cloud_loading_scope",
                    "_v2_cloud_last_mutation_error", "_v2_cloud_fail_closed_reason", "_v2_cloud_session_loss_applied",
                    "_v2_cloud_sse_unavailable_reason", "_v2_presence_unavailable_reason"))
                or getattr(history, "pending", None) or callable(history_gate) and history_gate()):
            return set()
        cells = set()
        materialized_sources = {(ack["source"], ack["record_id"]) for ack in acks.values() if ack["automatic"]}
        for row in model.rows():
            for field_key in ("recognized_cost_code", "remark"):
                contract = self._v2_leaf_edit_contract(row, field_key)
                if contract is None:
                    continue
                ack = self._v2_latest_leaf_edit_ack(contract)
                # A first edit materializes its whole automatic tree. Its ACK
                # proves only this target's new revision, never its siblings'.
                if ack is None and (contract["source"], contract["record_id"]) in materialized_sources:
                    continue
                cells.add((row.row_id, field_key))
        return cells

    def _v2_leaf_edit_event_is_own(self, event):
        """Keep ACK proof through history, then attest its exact mutation signal."""
        # Runtime has already replaced this signal with a verified bucket-root
        # envelope. It is not a small canonical-JSON mutation signal; the FLOW
        # display path below verifies and applies its explicit delta instead.
        if getattr(event, "event_type", "") == "snapshot_reloaded":
            return False
        if (str(getattr(event, "actor_id", "")) != self.__dict__.get("_v2_cloud_account_id")
                or not str(getattr(event, "operation_id", ""))):
            return False
        from costflow.services.cloud_runtime import canonical_content_hash

        raw = getattr(event, "payload", None)
        if not isinstance(raw, dict):
            return False
        signal = {key: value for key, value in raw.items() if key != "_snapshot_manifest"}
        try:
            if canonical_content_hash(signal) != getattr(event, "content_hash", ""):
                return False
        except (TypeError, ValueError, OverflowError):
            return False
        operation = event.operation_id
        acks = self.__dict__.get("_v2_cloud_leaf_edit_acks") or {}
        active = self.__dict__.get("_v2_cloud_active_mutation") or {}
        context = active.get("context") or {}
        if getattr(event, "entity_type", "") == "edit_history":
            if (set(signal) != {"revision"} or type(signal["revision"]) is not int or signal["revision"] <= 0
                    or str(signal["revision"]) != str(event.revision)
                    or event.entity_id != event.actor_id or event.field_key
                    or getattr(event, "client_mutation_id", "")):
                return False
            if any(operation in ack.get("observed_operations", ()) for ack in acks.values()):
                return True
            if (not context.get("leaf_edit_contract")
                    and not any(event.sequence < ack["event_sequence"] for ack in acks.values())):
                return False
            proof = [*acks.values(), *([context] if context.get("leaf_edit_contract") else [])]
            if any(item.get("unconfirmed_operation") not in (None, operation) for item in proof):
                return False
            # The server emits owner history before its mutation. Retain ACK
            # evidence but fence input until the exact later signal pairs it.
            for item in proof:
                item["unconfirmed_operation"] = operation
            return True
        if any(item.get("unconfirmed_operation") not in (None, operation) for item in (*acks.values(), context)):
            return False
        if getattr(event, "entity_type", "") == "compute_job":
            return (not any(ack.get("unconfirmed_operation") for ack in acks.values())
                    and signal.get("event_kind") == "projection_job_completed"
                    and signal.get("status") == "succeeded" and signal.get("job_id") == event.entity_id
                    and signal.get("job_type") == event.field_key
                    and any(operation in ack.get("observed_operations", ()) for ack in acks.values()))
        invalidation = signal.get("invalidation")
        if (not isinstance(invalidation, dict) or type(invalidation.get("global")) is not bool
                or not isinstance(invalidation.get("project_ids"), list)
                or any(not isinstance(project, str) or not project for project in invalidation["project_ids"])
                or len(set(invalidation["project_ids"])) != len(invalidation["project_ids"])
                or type(signal.get("is_deleted")) not in (bool, int)
                or signal.get("is_deleted") not in (False, 0)
                or str(signal.get("revision")) != str(event.revision)):
            return False
        visible_scope = str(getattr(event, "scope_key", "") or getattr(event.scope, "project_id", ""))
        if visible_scope != "__org__" and invalidation["project_ids"] != [visible_scope]:
            return False
        if event.entity_type == "split_row":
            if signal.get("row_id") != event.entity_id:
                return False
        elif event.entity_type == "cell_state":
            if signal.get("column") != "remark" or event.entity_id != f"{signal.get('record_id')}:remark":
                return False
        else:
            return False
        for ack in acks.values():
            if (getattr(event, "client_mutation_id", "") == ack.get("client_mutation_id")
                    and bool(ack.get("client_mutation_id"))
                    and (event.entity_type, event.entity_id, event.field_key) == ack["identity"]
                    and str(event.revision) == str(ack["revision"])
                    and event.sequence == ack["event_sequence"]):
                operations = tuple(dict.fromkeys((*ack.get("observed_operations", ()), operation)))
                if len(operations) > 128:
                    return False
                ack["observed_operations"] = operations
                for item in acks.values():
                    item.pop("unconfirmed_operation", None)
                return True
        command = active.get("command")
        contract = context.get("leaf_edit_contract")
        if (contract is not None and getattr(event, "client_mutation_id", "")
                and event.client_mutation_id == getattr(command, "client_mutation_id", None)
                and (event.entity_type, event.entity_id, event.field_key) == contract["identity"]):
            # The eventual ACK must confirm this event's exact revision and
            # sequence before its outcome/revision is trusted. Its
            # full-row hash differs from this verified privacy-restricted signal.
            context["leaf_edit_observed_event"] = event
            context.pop("unconfirmed_operation", None)
            self._v2_update_cloud_grid_editability()
            return True
        return False

    def _v2_accept_leaf_edit_ack(self, entry, result):
        context = entry.get("context") or {}
        contract = context.get("leaf_edit_contract")
        if contract is None:
            return None
        if context.get("leaf_edit_binding") != self._v2_leaf_edit_binding():
            # A changed scope/session or stream gap retires local permission to
            # continue editing; it does not undo a successful server commit.
            return "retired"
        payload = getattr(result, "payload", None)
        from costflow.services.cloud_runtime import canonical_content_hash
        try:
            revision = int(getattr(result, "revision", ""))
            expected = int(context["kwargs"]["expected_revision"])
            sequence = int(getattr(result, "event_sequence", 0))
            valid = (isinstance(payload, dict) and canonical_content_hash(payload) == getattr(result, "content_hash", None)
                     and payload.get("org_id") == self.__dict__.get("_v2_cloud_org_id")
                     and int(payload.get("revision", -1)) == revision and revision > expected
                     and sequence > 0 and not payload.get("is_deleted")
                     and payload.get("record_id") == contract["record_id"])
        except (TypeError, ValueError, OverflowError):
            return False
        field = contract["field_key"]
        value_key = field
        valid = valid and value_key in payload and str(payload[value_key] or "") == str(context["proposed_value"] or "")
        valid = (valid and payload.get("row_id") == contract["identity"][1]
                 and payload.get("record_key") == contract["source"][1] and payload.get("is_user_modified") == 1)
        if not valid:
            return False
        observed = context.get("leaf_edit_observed_event")
        if observed is not None and (str(observed.revision) != str(revision) or observed.sequence != sequence):
            return False
        if self.__dict__.get("_v2_cloud_leaf_edit_binding") != self._v2_leaf_edit_binding():
            self._v2_cloud_leaf_edit_acks = {}
        self._v2_cloud_leaf_edit_binding = self._v2_leaf_edit_binding()
        previous = self._v2_cloud_leaf_edit_acks.get(contract["identity"], {})
        operations = tuple(dict.fromkeys((*previous.get("observed_operations", ()),
                                         *((observed.operation_id,) if observed is not None else ()))))
        if len(operations) > 128:
            return False
        if observed is not None:
            for ack in self._v2_cloud_leaf_edit_acks.values():
                ack.pop("unconfirmed_operation", None)
        self._v2_cloud_leaf_edit_acks[contract["identity"]] = {
            **contract, "revision": revision, "event_sequence": sequence, "value": payload[value_key],
            "client_mutation_id": getattr(entry.get("command"), "client_mutation_id", ""),
            "content_hash": result.content_hash, "observed_operations": operations,
            "unconfirmed_operation": context.get("unconfirmed_operation")}
        self._v2_cloud_leaf_edit_pending_generation = None
        self._v2_overlay_leaf_edit_values()
        return True

    def _v2_overlay_leaf_edit_values(self):
        """Paint private GridRows only; verified facts, OCC and caches stay intact."""
        from PyQt6.QtCore import Qt

        grid = getattr(self, "_v2_dyn_grid", None)
        model = grid.grid_model() if grid is not None else None
        if model is None:
            return
        acks = self.__dict__.get("_v2_cloud_leaf_edit_acks") or {}
        if self.__dict__.get("_v2_cloud_leaf_edit_binding") != self._v2_leaf_edit_binding():
            acks = {}
        active = (self.__dict__.get("_v2_cloud_active_mutation") or {}).get("context") or {}
        failed = self.__dict__.get("_v2_cloud_mutation_context") or {}
        context = active if active.get("leaf_edit_contract") else failed if failed.get("retain_leaf_input") else {}
        if context.get("leaf_edit_binding") != self._v2_leaf_edit_binding():
            context = {}
        isolated = [{**item, "leaf_edit_binding": self._v2_leaf_edit_binding()} for item in self._v2_isolated_failed_leaf_contexts()]
        contexts = [*isolated, context, *((entry.get("context") or {}) for entry in self.__dict__.get("_v2_cloud_mutation_queue") or ())]
        contexts = {item["leaf_edit_contract"]["identity"]: item for item in contexts
                    if item.get("leaf_edit_contract") and item.get("leaf_edit_binding") == self._v2_leaf_edit_binding()}
        if not acks and not contexts:
            self._v2_overlay_queued_edit_values()
            return
        column_positions = {column.key: index for index, column in enumerate(model.columns())}
        covered = set()
        for position, row in enumerate(model.rows()):
            for field in ("recognized_cost_code", "remark"):
                contract = self._v2_leaf_edit_contract(row, field)
                if contract is None:
                    continue
                context = contexts.get(contract["identity"], {})
                if context.get("isolation_runtime") is not None and any(
                        context["leaf_edit_contract"].get(key) != contract.get(key)
                        for key in ("source", "record_id", "automatic")):
                    context = {}
                ack = acks.get(contract["identity"])
                if ack is not None and (ack["source"], ack["record_id"]) != (contract["source"], contract["record_id"]):
                    ack = None
                value = None
                if ack is not None:
                    if contract["revision"] >= ack["revision"]:
                        covered.add(contract["identity"])
                        # The fresh row already binds its display label and
                        # normalized dropdown value; retire the overlay intact.
                    else:
                        value = ack["value"]
                if (context.get("leaf_edit_contract") or {}).get("identity") == contract["identity"]:
                    value = context.get("proposed_value")
                if value is not None:
                    if context.get("retain_leaf_input"):
                        context["verified_retry_value"] = row.semantic_edit_values.get(field, row.raw_cells.get(field, ""))
                        if context.get("isolation_runtime") is not None:
                            # Overlay contexts are private copies. Keep the
                            # authoritative discard value on their retained
                            # owner too, never the optimistic setData value.
                            context["verified_retry_value"] = row.raw_cells.get(field, "")
                            key = (context.get("scope_identity"), tuple(contract["identity"]))
                            owner = self.__dict__.get("_v2_isolated_failed_leaf_inputs", {}).get(key)
                            if owner is not None:
                                owner["verified_retry_value"] = context["verified_retry_value"]
                    display = value
                    if field == "recognized_cost_code":
                        sources = row.raw_cells.get("__cloud_dropdown_sources") or {}
                        source = sources.get(field)
                        if isinstance(source, _SharedDropdownCandidatePayload):
                            display = source.display_label(str(value))
                    previous = (row.cells.get(field), row.semantic_edit_values.get(field))
                    row.cells[field] = display
                    # A confirmed failure retains its proposed display, but the
                    # semantic value stays authoritative so re-entering the same
                    # input after a fresh read is an explicit new retry.
                    row.semantic_edit_values[field] = context["verified_retry_value"] if context.get("retain_leaf_input") else value
                    if previous != (display, row.semantic_edit_values[field]) and field in column_positions:
                        index = model.index(position, column_positions[field])
                        model.dataChanged.emit(index, index, [Qt.ItemDataRole.DisplayRole,
                            Qt.ItemDataRole.EditRole, model.SEMANTIC_EDIT_ROLE])
        for identity in covered:
            acks.pop(identity, None)
        self._v2_overlay_queued_edit_values()

    def _v2_current_unsaved_edits(self):
        """Memory-only proposals: never a queue, journal, or restart guarantee."""
        identity = (str(self.__dict__.get("_v2_cloud_org_id") or ""),
                    str(self.__dict__.get("_v2_cloud_account_id") or ""))
        if not all(identity):
            return ()
        return tuple(entry for key, entry in (self.__dict__.get("_v2_cloud_unsaved_edits") or {}).items()
                     if key[:2] == identity)

    def _v2_unsaved_edit_message(self, entries=None):
        entries = CloudAuthorityMixin._v2_current_unsaved_edits(self) if entries is None else entries
        message = t("status.cloud.draft_store_failed")
        if any(entry.get("context", {}).get("unsaved_conflict") for entry in entries):
            message += "\n" + t("status.cloud.unsaved_contract_conflict")
        return message

    def _v2_pending_edit_contexts(self, scope_identity=None):
        from costflow.services.queued_edits import command_identity

        pending = {}
        for entry in [self.__dict__.get("_v2_cloud_active_mutation") or {},
                      *(self.__dict__.get("_v2_cloud_mutation_queue") or ()),
                      *CloudAuthorityMixin._v2_current_unsaved_edits(self)]:
            command, context = entry.get("command"), entry.get("context") or {}
            if command is None or isinstance(command, (tuple, list)) or not context.get("field_key"):
                continue
            if scope_identity is not None and context.get("scope_identity") != scope_identity:
                continue
            pending[command_identity(command)] = context
        return pending

    @staticmethod
    def _v2_pending_edit_values(row, field, context, column):
        value = context.get("proposed_value")
        display = _display_value(value, field_key=field, source_values=row.raw_cells, is_amount=column.is_amount)
        source = (row.raw_cells.get("__cloud_dropdown_sources") or {}).get(field)
        if isinstance(source, _SharedDropdownCandidatePayload):
            display = source.display_label(str(value))
        if context.get("local_draft_save_failed"):
            display = context.get("unsaved_display_value", display)
        semantic = context.get("old_value") if context.get("local_draft_save_failed") else value
        return display, semantic

    def _v2_project_scoped_edit_rows(self, dialog, rows):
        """Project only pending cells before filtering; leave cloud base intact."""
        authority = getattr(dialog, "display_context", dialog.authority_context)(dialog.current_mode)
        scope_identity = _cloud_scope_identity(getattr(authority.get("snapshot"), "scope", None))
        if scope_identity[:2] != (str(self.__dict__.get("_v2_cloud_account_id") or ""),
                                  str(self.__dict__.get("_v2_cloud_org_id") or "")):
            return
        pending = CloudAuthorityMixin._v2_pending_edit_contexts(self, scope_identity)
        if not pending:
            return
        metadata = authority.get("row_metadata") or {}
        positions = dialog._authority_row_positions_by_mode.get(dialog.current_mode, {})
        columns = {column.key: column for column in (dialog._authority_columns_by_mode.get(dialog.current_mode)
                   or dialog.grid.grid_model().columns())}
        for row_id in {str(context.get("row_id") or "") for context in pending.values()}:
            position = positions.get(row_id)
            if position is None or position >= len(rows):
                continue
            row = rows[position]
            if row.row_id != row_id:
                continue
            projected = None
            for field, descriptor in (metadata.get(row_id, {}).get("field_mutations") or {}).items():
                key = (descriptor.get("entity_type"), descriptor.get("entity_id"), descriptor.get("field_key"))
                context = pending.get(key)
                if context is None or field not in columns:
                    continue
                if projected is None:
                    projected = replace(row, cells=dict(row.cells), semantic_edit_values=dict(row.semantic_edit_values))
                display, semantic = CloudAuthorityMixin._v2_pending_edit_values(row, field, context, columns[field])
                projected.cells[field], projected.semantic_edit_values[field] = display, semantic
            if projected is not None:
                rows[position] = projected

    def _v2_overlay_queued_edit_values(self, *, dialog=None):
        """A newer unsent value wins over receipts; match stable server identities."""
        from PyQt6 import sip
        from PyQt6.QtCore import QObject, Qt

        unsaved = CloudAuthorityMixin._v2_current_unsaved_edits(self)
        scope_identity = None
        if dialog is None:
            # Only weak references live in memory-only proposals. A closed or
            # deleted Qt dialog never redirects its input into the main grid.
            dialogs = {ref() for entry in unsaved
                       if (ref := entry.get("context", {}).get("unsaved_dialog")) is not None}
            for target in dialogs:
                if target is not None and not sip.isdeleted(target):
                    CloudAuthorityMixin._v2_overlay_queued_edit_values(self, dialog=target)
            grid = getattr(self, "_v2_dyn_grid", None)
            metadata = self.__dict__.get("_v2_cloud_row_metadata") or {}
        else:
            if sip.isdeleted(dialog):
                return
            authority = getattr(dialog, "display_context", dialog.authority_context)(dialog.current_mode)
            scope_identity = _cloud_scope_identity(getattr(authority.get("snapshot"), "scope", None))
            if scope_identity[:2] != (str(self.__dict__.get("_v2_cloud_account_id") or ""),
                                      str(self.__dict__.get("_v2_cloud_org_id") or "")):
                return
            grid = getattr(dialog, "grid", None)
            metadata = authority.get("row_metadata") or {}
        if isinstance(grid, QObject) and sip.isdeleted(grid):
            return
        model = grid.grid_model() if grid is not None else None
        if model is None:
            return
        unsaved_retry_cells = set()
        if dialog is None:
            self._v2_cloud_unsaved_retry_cells = (model,
                (str(self.__dict__.get("_v2_cloud_org_id") or ""), str(self.__dict__.get("_v2_cloud_account_id") or "")),
                unsaved_retry_cells)
        columns = {column.key: (position, column) for position, column in enumerate(model.columns())}
        pending = CloudAuthorityMixin._v2_pending_edit_contexts(self, scope_identity)
        if dialog is None:
            candidates = enumerate(model.rows() if pending else ())
        else:
            # Local search/switch repaints must not rescan the whole scoped
            # table for a few proposals. Row IDs select candidates only; the
            # stable mutation descriptor is still verified below.
            positions = {model.row_for_id(str(context.get("row_id") or "")) for context in pending.values()}
            candidates = ((position, model.rows()[position]) for position in positions if position is not None)
        for row_position, row in candidates:
            for field, descriptor in (metadata.get(row.row_id, {}).get("field_mutations") or {}).items():
                key = (descriptor.get("entity_type"), descriptor.get("entity_id"), descriptor.get("field_key"))
                context = pending.get(key)
                if context is None:
                    continue
                # The row id is presentation-local; the mutation target is stable.
                if field not in columns:
                    continue
                column_position, column = columns[field]
                display, semantic = CloudAuthorityMixin._v2_pending_edit_values(row, field, context, column)
                if context.get("local_draft_save_failed"):
                    unsaved_retry_cells.add((row.row_id, field))
                if (row.cells.get(field), row.semantic_edit_values.get(field)) != (display, semantic):
                    row.cells[field], row.semantic_edit_values[field] = display, semantic
                    index = model.index(row_position, column_position)
                    model.dataChanged.emit(index, index, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole,
                                                         model.SEMANTIC_EDIT_ROLE])
        if dialog is not None:
            # retry_cells affects only no-op comparison, never edit permission.
            previous_retry = getattr(model, "_unsaved_dialog_retry_cells", set())
            model.set_pending_editable_cells(model._pending_editable_cells,
                leaf_busy=model._pending_leaf_edit_busy,
                retry_cells=(model._pending_retry_cells - previous_retry) | unsaved_retry_cells,
                blocked_cells=getattr(model, "_pending_blocked_cells", ()))
            model._unsaved_dialog_retry_cells = unsaved_retry_cells
            if any(entry.get("context", {}).get("scope_identity") == scope_identity for entry in unsaved):
                # A search/filter may hide the edited row, not its save failure.
                dialog.status_label.setText(self._v2_unsaved_edit_message(
                    tuple(entry for entry in unsaved if entry.get("context", {}).get("scope_identity") == scope_identity)))
                dialog.status_label.setStyleSheet("color:#b3261e;font-weight:bold;")
        elif unsaved:
            self._v2_update_cloud_grid_editability()
            CloudAuthorityMixin._v2_update_cloud_mutation_pending_hint(self)

    def _v2_manual_remark_read_loaded(self, generation, scope, snapshot, token):
        self._v2_manual_remark_install_candidate = token
        try:
            self._v2_on_authoritative_view_loaded(generation, scope, snapshot)
        finally:
            self._v2_manual_remark_install_candidate = None

    def _v2_manual_remark_blocked(self):
        return _project_owner_history_pending(self) or any(self.__dict__.get(key) for key in (
            "_v2_cloud_session_loss_applied", "_v2_cloud_showing_last_known",
            "_v2_cloud_loading_scope", "_v2_cloud_publication_error", "_v2_cloud_fail_closed_reason",
            "_v2_cloud_sse_unavailable_reason", "_v2_presence_unavailable_reason")) or any(
                ack.get("unconfirmed_operation")
                for ack in (self.__dict__.get("_v2_cloud_leaf_edit_acks") or {}).values())

    def _v2_manual_remark_input_cells(self, model):
        """Only queued, stable manual remarks may accept another local value."""
        entries = [entry for entry in self.__dict__.get("_v2_cloud_mutation_queue") or ()
                   if (entry.get("context") or {}).get("manual_remark_binding")]
        if not entries or model is None or self._v2_manual_remark_blocked():
            return set()
        from costflow.services.manual_remark_protocol import _stable_contract
        cells = set()
        binding = self._v2_leaf_edit_binding()
        for entry in entries:
            context = entry["context"]
            if context.get("leaf_edit_binding") != binding or context.get("unconfirmed_operation"):
                continue
            position = model.row_for_id(context.get("row_id"))
            if position is None:
                continue
            row = model.rows()[position]
            contract = self._v2_leaf_edit_contract(row, "remark")
            if _stable_contract(entry["command"], contract) == context["manual_remark_binding"]:
                cells.add((row.row_id, "remark"))
        return cells

    def _v2_schedule_manual_remark_read_retry(self, entry):
        """Retry reads only, with bounded backoff and process-local ownership."""
        from PyQt6.QtCore import QTimer

        context = entry["context"]
        runtime = self._v2_cloud_runtime_instance()
        scope = context.get("scope_identity")
        epoch = self.__dict__.get("_v2_cloud_transport_epoch")
        prior = self.__dict__.get("_v2_manual_remark_retry_timer")
        owner = self.__dict__.get("_v2_manual_remark_retry_owner")
        if prior is not None:
            if (prior.isActive() and owner is not None and owner[0] is entry
                    and owner[1] is runtime and owner[2:] == (scope, epoch)):
                return
            prior.stop()
            prior.deleteLater()
        attempt = min(int(context.get("manual_remark_retry_attempt") or 0), 5)
        context["manual_remark_retry_attempt"] = attempt + 1
        timer = QTimer(self)
        timer.setSingleShot(True)

        def resume():
            if self.__dict__.get("_v2_manual_remark_retry_timer") is not timer:
                return
            self._v2_manual_remark_retry_timer = None
            timer.deleteLater()
            queue = self.__dict__.get("_v2_cloud_mutation_queue") or ()
            if (self.__dict__.get("_v2_close_requested")
                    or self.__dict__.get("_v2_cloud_session_loss_applied")
                    or self._v2_cloud_runtime_instance() is not runtime
                    or self.__dict__.get("_v2_cloud_transport_epoch") != epoch
                    or not queue or queue[0] is not entry
                    or getattr(self, "_v2_view_mode", None) is None
                    or _cloud_scope_identity(self._v2_cloud_scope_for_mode(self._v2_view_mode)) != scope):
                return
            # Re-enter all original receipt, local-save, permission and OCC
            # gates. The timer neither sends nor rebases any request itself.
            context.pop("manual_remark_read_requested_after", None)
            self._v2_start_next_authoritative_mutation()

        timer.timeout.connect(resume)
        self._v2_manual_remark_retry_timer = timer
        self._v2_manual_remark_retry_entry = entry
        self._v2_manual_remark_retry_owner = (entry, runtime, scope, epoch)
        timer.start(min(30_000, 1_000 * 2**attempt))

    def _v2_manual_remark_ready(self, entry):
        """A cleared old-request gate is not a fresh read of this leaf."""
        context = entry["context"]
        serial = int(self.__dict__.get("_v2_manual_remark_read_serial") or 0)
        if context.get("manual_remark_read_boundary") is None:
            # Set only AFTER start_next has checked the original receipt fence.
            # Reads installed before that transition cannot release this intent.
            context["manual_remark_read_boundary"] = serial
            if not self.__dict__.get("_v2_cloud_loading_scope"):
                self._v2_request_authoritative_view(preserve_verified_surface=True, restore_cached_surface=False)
            self._v2_schedule_manual_remark_read_retry(entry)
            return False
        proof = self.__dict__.get("_v2_manual_remark_verified_read")
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        snapshot_scope = getattr(snapshot, "scope", None)
        current_scope = _cloud_scope_identity(snapshot_scope)
        state = self.__dict__.get("_v2_cloud_authority_state")
        if (proof is None or proof[0] <= context["manual_remark_read_boundary"]
                or proof[2:] != (current_scope, self.__dict__.get("_v2_cloud_transport_epoch"))
                or state is None or proof[1] != state.current_generation(snapshot_scope)
                or self.__dict__.get("_v2_manual_remark_verified_snapshot") != snapshot_presentation_identity(snapshot)
                or not self._v2_snapshot_is_locally_complete(snapshot)):
            if (not self.__dict__.get("_v2_cloud_loading_scope")
                    and context.get("manual_remark_read_requested_after") != context["manual_remark_read_boundary"]):
                context["manual_remark_read_requested_after"] = context["manual_remark_read_boundary"]
                self._v2_request_authoritative_view(preserve_verified_surface=True, restore_cached_surface=False)
            self._v2_schedule_manual_remark_read_retry(entry)
            return False
        timer = self.__dict__.get("_v2_manual_remark_retry_timer")
        if timer is not None:
            timer.stop()
            timer.deleteLater()
            self._v2_manual_remark_retry_timer = None
        context.pop("manual_remark_retry_attempt", None)
        if self._v2_manual_remark_blocked():
            return False
        grid = getattr(self, "_v2_dyn_grid", None)
        model = grid.grid_model() if grid is not None else None
        position = model.row_for_id(context.get("row_id")) if model is not None else None
        if position is None:
            return False
        row = model.rows()[position]
        contract = self._v2_leaf_edit_contract(row, "remark")
        descriptor = ((self.__dict__.get("_v2_cloud_row_metadata") or {}).get(row.row_id, {})
                      .get("field_mutations") or {}).get("remark") or {}
        from costflow.services.manual_remark_protocol import can_send_after_manual_remark_read
        ready = can_send_after_manual_remark_read(entry["command"], context["manual_remark_binding"],
            contract, descriptor, saved_scope=context.get("scope_identity"),
            current_scope=_cloud_scope_identity(getattr(self.__dict__.get("_v2_cloud_snapshot"), "scope", None)),
            editable=contract is not None, prior_write_resolved=True, complete_verified_read=True,
            confirmation_generation=context["manual_remark_read_boundary"], installed_generation=proof[0])
        if not ready:
            return False
        # Reconstruct process-local identity only from this new verified row.
        context["leaf_edit_contract"] = contract
        context["leaf_edit_binding"] = self._v2_leaf_edit_binding()
        self._v2_update_cloud_grid_editability()
        from PyQt6.QtCore import Qt
        column = next((i for i, value in enumerate(model.columns()) if value.key == "remark"), None)
        return column is not None and bool(model.flags(model.index(position, column)) & Qt.ItemFlag.ItemIsEditable)

    def _v2_restore_waiting_edit_drafts(self):
        """Rehydrate proven-unsent scalar overrides after a verified install."""
        if any(self.__dict__.get(key) for key in (
                "_v2_cloud_session_loss_applied", "_v2_cloud_showing_last_known",
                "_v2_cloud_loading_scope", "_v2_cloud_publication_error", "_v2_cloud_fail_closed_reason")):
            return
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        scope = _cloud_scope_identity(getattr(snapshot, "scope", None))
        identity = (str(self.__dict__.get("_v2_cloud_org_id") or ""),
                    str(self.__dict__.get("_v2_cloud_account_id") or ""))
        if not all(identity) or scope[:2] != identity[::-1] or _project_owner_history_pending(self):
            return
        store = getattr(self.__dict__.get("_v2_undo_stack"), "store", None)
        try:
            from costflow.services.waiting_draft_recovery import recover_waiting_drafts
            records = [record for record in store.drafts(identity)
                       if record.get("status") == "queued"
                       and ((record.get("context") or {}).get("waiting_for_receipt") is True
                            or (record.get("context") or {}).get("recoverable_failed_retry") is True)
                       and (record.get("context") or {}).get("never_submitted") is True]
            if not records:
                return
            pending_requests = tuple(store.read_all(identity))
            excluded = {command["idempotency_key"] for request in pending_requests
                        for command in request.get("commands", ())}
            excluded.update(request.get("idempotency_key") for request in pending_requests)
            queue = self.__dict__.setdefault("_v2_cloud_mutation_queue", [])
            for entry in [self.__dict__.get("_v2_cloud_active_mutation") or {}, *queue]:
                command = entry.get("command")
                if command is not None:
                    commands = command if isinstance(command, (tuple, list)) else (command,)
                    excluded.update(item.idempotency_key for item in commands)
            grid = getattr(self, "_v2_dyn_grid", None)
            model = grid.grid_model() if grid is not None else None
            if model is None:
                return
            from PyQt6.QtCore import Qt
            columns = {column.key: index for index, column in enumerate(model.columns())}
            permitted = {}
            rows = None
            for row_id, meta in (self.__dict__.get("_v2_cloud_row_metadata") or {}).items():
                position = model.row_for_id(row_id)
                if position is None:
                    continue
                fields = [field for field in meta.get("editable_fields", (meta.get("field_mutations") or {}).keys())
                          if field in columns and model.flags(model.index(position, columns[field]))
                          & Qt.ItemFlag.ItemIsEditable]
                if "remark" in fields and rows is None:
                    rows = model.rows()
                permitted[row_id] = {**meta, "editable_fields": fields,
                    "manual_remark_contract": (self._v2_leaf_edit_contract(rows[position], "remark")
                        if "remark" in fields else None)}
            recovered = recover_waiting_drafts(records, scope, permitted, excluded)
            from costflow.services.queued_edits import MAX_WAITING_EDITS
            for entry in recovered:
                if entry["context"].get("manual_remark_binding"):
                    entry["context"]["leaf_edit_binding"] = self._v2_leaf_edit_binding()
            queue.extend(recovered[:max(0, MAX_WAITING_EDITS - len(queue))])
        except Exception as error:
            log_exception(error, context="cloud_authority.restore_waiting_drafts")
            return
        if recovered:
            self._v2_overlay_queued_edit_values()
            self._v2_start_next_authoritative_mutation()

    def _v2_save_edit_draft(self, entry, status, *, replaced=None, remove=False):
        from costflow.services.queued_edits import draft_record

        history = self.__dict__.get("_v2_undo_stack")
        store = getattr(history, "store", None)
        identity = (str(self.__dict__.get("_v2_cloud_org_id") or ""),
                    str(self.__dict__.get("_v2_cloud_account_id") or ""))
        try:
            if not callable(getattr(store, "save_draft", None)):
                raise RuntimeError("local edit persistence is unavailable")
            record = draft_record(entry, status)
            if remove:
                # A read-only reconciliation can confirm several original
                # requests together. Batch drafts use their first command ID.
                for command in record["commands"]:
                    store.remove_draft(identity, command["idempotency_key"])
            else:
                failed = next((item for item in self._v2_isolated_failed_leaf_contexts()
                    if item.get("failed_leaf_marker") and status == "queued"
                    and len(record["commands"]) == 1
                    and (record["commands"][0]["entity_type"], record["commands"][0]["entity_id"], record["commands"][0]["field_key"])
                        == item["leaf_edit_contract"]["identity"]), None)
                if failed is not None:
                    if replaced is not None:
                        raise ValueError("cannot retire two independent drafts")
                    marker = failed["failed_leaf_marker"]
                    from costflow.services.manual_remark_protocol import (
                        capture_manual_remark_binding,
                    )

                    binding = capture_manual_remark_binding(entry["command"],
                        (entry.get("context") or {}).get("leaf_edit_contract"))
                    if binding is None or binding != marker["binding"]:
                        raise ValueError("failed retry target is no longer verified")
                    entry["context"].update(never_submitted=True,
                        recoverable_failed_retry=True, manual_remark_binding=binding)
                    record = draft_record(entry, status)
                    saved = store.resolve_failed_leaf(identity, marker["request_id"], marker, replacement=record)
                else:
                    saved = store.save_draft(identity, record, replaced_id=draft_record(replaced, "queued")["id"] if replaced else None)
                expected = json.loads(json.dumps(record))
                if not isinstance(saved, dict) or any(saved.get(key) != value for key, value in expected.items()):
                    raise ValueError("the proposed input and state were not durably saved")
                history.drafts_available = True
            notify = getattr(history, "_notify", None)
            if callable(notify):
                notify()
            return True
        except Exception as error:
            log_exception(error, context="cloud_authority.local_edit_draft")
            self._v2_cloud_last_mutation_error = {"message_key": "status.cloud.draft_store_failed"}
            restore_hint = getattr(self, "_v2_restore_cloud_mutation_failure_hint", None)
            if callable(restore_hint):
                restore_hint()
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(t("status.cloud.draft_store_failed"))
                hint.setStyleSheet("color: #b3261e; font-weight: bold;")
            return False

    def _v2_cancel_queued_edit(self, draft_id):
        queue = self.__dict__.get("_v2_cloud_mutation_queue") or []
        from costflow.services.queued_edits import command_identity, draft_record

        entry = next((item for item in queue if draft_record(item, "queued")["id"] == draft_id), None)
        if entry is None or isinstance(entry["command"], (tuple, list)):
            return False
        if not self._v2_save_edit_draft(entry, "cancelled", remove=True):
            return False
        queue.remove(entry)
        context = entry.get("context") or {}
        identity = command_identity(entry["command"])
        grid = getattr(self, "_v2_dyn_grid", None)
        model = grid.grid_model() if grid is not None else None
        metadata = self.__dict__.get("_v2_cloud_row_metadata") or {}
        for row in model.rows() if model is not None else ():
            for field, descriptor in (metadata.get(row.row_id, {}).get("field_mutations") or {}).items():
                if identity == (descriptor.get("entity_type"), descriptor.get("entity_id"), descriptor.get("field_key")):
                    value = row.raw_cells.get(field, context.get("old_raw_value", context.get("old_value")))
                    self._v2_patch_cloud_grid_field(row.row_id, field, value, semantic_value=value)
        self._v2_overlay_leaf_edit_values()
        self._v2_update_cloud_grid_editability()
        self._v2_update_cloud_mutation_pending_hint()
        return True

    def _v2_update_transient_read_only_state(self) -> str:
        """Keep freshness confirmation distinct from a failed cloud connection."""

        reasons = tuple(
            _localized_cloud_state(self.__dict__.get(key)).strip()
            for key in (
                "_v2_cloud_page_unavailable_reason",
                "_v2_cloud_sse_unavailable_reason",
                "_v2_presence_unavailable_reason",
            )
            if self.__dict__.get(key)
        )
        message = " | ".join(dict.fromkeys(reasons))
        if not message and self.__dict__.get("_v2_cloud_showing_last_known"):
            message = t("status.cloud.last_known_readonly")
        self._v2_cloud_publication_error = message
        self._v2_update_cloud_grid_editability()
        hint = getattr(self, "lbl_table_hint", None)
        if hint is None:
            return message
        if message:
            page_reason = self.__dict__.get("_v2_cloud_page_unavailable_reason")
            connection_unavailable = bool(
                self.__dict__.get("_v2_cloud_sse_unavailable_reason")
                or self.__dict__.get("_v2_presence_unavailable_reason")
                or isinstance(page_reason, dict) and page_reason.get("transport_unavailable")
            )
            visible_message = (t("status.cloud.unavailable_readonly").format(reason=message)
                               if connection_unavailable else message)
            hint.setText(visible_message)
            hint.setStyleSheet("color: #b06000; font-weight: bold;")
            self._v2_set_data_state_banner(visible_message, tone="warning")
            return message
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        mode = getattr(self, "_v2_view_mode", None)
        if snapshot is not None and mode is not None:
            rows = getattr(snapshot, "rows", ()) or ()
            snapshot_state = str(getattr(snapshot, "state", "") or "")
            display = self.__dict__.get("_v2_cloud_financial_display")
            warning_message = _budget_allocation_warning_message(display)
            warning_identity = _budget_allocation_warning_identity(
                display,
                getattr(snapshot, "scope", None),
            )
            warning_dismissed = bool(
                warning_message
                and self._v2_data_state_warning_is_dismissed(warning_identity)
            )
            if snapshot_state == "verified_empty":
                empty_message = t("status.cloud.current_scope_empty")
                hint.setText(empty_message)
                hint.setStyleSheet("color: #107c41; font-weight: bold;")
                self._v2_set_data_state_banner(empty_message, tone="empty")
            elif warning_message and not warning_dismissed:
                hint.setText(warning_message)
                hint.setStyleSheet("color: #7a4b00; font-weight: bold;")
                self._v2_set_data_state_banner(
                    warning_message,
                    tone="warning",
                    dismissal_identity=warning_identity,
                )
            else:
                hint.setText(_authoritative_snapshot_hint(snapshot, mode, rows))
                hint.setStyleSheet("color: #107c41; font-weight: bold;")
                self._v2_set_data_state_banner("")
        return ""

    def _v2_cloud_authority_active(self) -> bool:
        # A lost session remains cloud-authoritative so deferred startup can
        # never fall through to legacy SQLite business loading.  Runtime calls
        # themselves are disabled by ``_v2_cloud_runtime_instance`` above.
        return self.__dict__.get("_v2_cloud_runtime") is not None

    def _v2_reject_local_business_authority(self, reason: object) -> bool:
        """Make a blocked legacy business path visible without touching SQLite."""
        mode = getattr(self, "_v2_view_mode", ViewMode.FLOW)
        if reason:
            log_exception(
                RuntimeError(str(reason)),
                context="cloud_authority.local_business_authority_rejected",
            )
        state = (
            dict(reason)
            if isinstance(reason, dict)
            else {"message_key": "status.cloud.local_authority_disabled"}
        )
        detail = _localized_cloud_state(state)
        self._v2_publish_cloud_empty_state(mode, detail)
        self._v2_cloud_snapshot_state_descriptor = {
            "state": "semantic_error",
            "error_state": state,
        }
        self._v2_cloud_publication_error = state
        return False

    def _v2_on_cloud_session_lost(self, reason: object) -> None:
        """Cancel every cloud generation and clear published business state."""
        fanout = getattr(self, "_v2_fanout_session_boundary", None)
        if callable(fanout):
            fanout("_v2_on_cloud_session_lost", reason)
        if bool(self.__dict__.get("_v2_cloud_session_loss_applied")):
            return
        self._v2_cloud_session_loss_applied = True
        reset_source_status = getattr(self, "_v2_reset_source_status", None)
        if callable(reset_source_status):
            reset_source_status()
        personal_history = self.__dict__.get("_v2_undo_stack")
        if callable(getattr(personal_history, "reset", None)):
            personal_history.reset()
        reset_ledger = getattr(self, "_v2_reset_financial_ledger", None)
        if callable(reset_ledger):
            reset_ledger()
        reset_supplier_recode = getattr(self, "_v2_reset_supplier_recode", None)
        if callable(reset_supplier_recode):
            reset_supplier_recode()
        self._v2_cancel_navigation_project_catalog()
        if isinstance(reason, dict):
            state_reason = dict(reason)
        elif isinstance(reason, BaseException):
            state_reason = {
                "reason_code": str(getattr(reason, "code", "") or "session_lost"),
                "diagnostics_id": record_error_diagnostic(
                    reason,
                    context="cloud_authority._v2_on_cloud_session_lost",
                ),
            }
        else:
            state_reason = {
                "reason_code": str(reason or "session_lost"),
                "diagnostics_id": "",
            }
        clean_reason = _localized_cloud_state(state_reason)
        self._v2_cloud_fail_closed_reason = state_reason
        self._v2_cloud_selected_project_ids = ()
        clear_permissions = getattr(self, "_v2_clear_permission_snapshot", None)
        if callable(clear_permissions):
            clear_permissions()
        clear_project_mapping = getattr(
            self,
            "_v2_clear_project_mapping_workers",
            None,
        )
        if callable(clear_project_mapping):
            clear_project_mapping(
                reason=clean_reason,
                notify=clean_reason.casefold() != "window closed",
            )
        clear_scoped_workbenches = getattr(
            self,
            "_v2_clear_scoped_workbench_authority",
            None,
        )
        if callable(clear_scoped_workbenches):
            clear_scoped_workbenches(
                clean_reason,
                clear_navigation_catalog=True,
            )
        self._v2_cloud_transport_epoch = (
            int(self.__dict__.get("_v2_cloud_transport_epoch") or 0) + 1
        )

        workers = list(self.__dict__.get("_v2_cloud_workers") or ())
        workers.extend(
            worker
            for worker in (
                self.__dict__.get("_v2_cloud_snapshot_worker"),
                self.__dict__.get("_v2_cloud_flow_prefetch_worker"),
                self.__dict__.get("_v2_cloud_mutation_worker"),
                self.__dict__.get("_v2_cloud_job_worker"),
                self.__dict__.get("_v2_cloud_change_worker"),
                *(self.__dict__.get("_v2_cloud_job_workers_by_scope") or {}).values(),
            )
            if worker is not None
        )
        seen_workers: set[int] = set()
        for worker in workers:
            identity = id(worker)
            if identity in seen_workers:
                continue
            seen_workers.add(identity)
            cancel = getattr(worker, "cancel", None)
            if callable(cancel):
                try:
                    cancel()
                except Exception:
                    pass

        state = self.__dict__.get("_v2_cloud_authority_state")
        if state is not None:
            state.cancel()
        self._v2_cloud_mutation_generation = (
            int(self.__dict__.get("_v2_cloud_mutation_generation") or 0) + 1
        )
        self._v2_cloud_job_generation = int(self.__dict__.get("_v2_cloud_job_generation") or 0) + 1
        self._v2_cancel_cloud_change_listener()

        self._v2_cloud_snapshot_worker = None
        self._v2_cloud_loading_scope = None
        self._v2_cloud_mutation_worker = None
        self._v2_cloud_job_worker = None
        active_edit = self.__dict__.get("_v2_cloud_active_mutation")
        if active_edit is not None:
            self._v2_notify_mutation_dialog(active_edit, "pending")
        for queued_edit in self.__dict__.get("_v2_cloud_mutation_queue") or ():
            self._v2_notify_mutation_dialog(queued_edit, "failed", t("status.cloud.session_closed"))
        self._v2_cloud_mutation_queue = []
        self._v2_cloud_active_mutation = None
        self._v2_cloud_job_workers_by_scope = {}
        self._v2_cloud_job_scope_by_generation = {}
        self._v2_cloud_snapshot = None
        self._v2_cloud_prepared_grid = None
        self._v2_cloud_grid_installation = None
        self._v2_cloud_row_metadata = {}
        self._v2_cloud_derived_row_ids = set()
        self._v2_cloud_financial_display = None
        self._v2_base_grid_rows = []

        for mode in ViewMode:
            self._v2_clear_cloud_publication_state(mode)
        current_mode = getattr(self, "_v2_view_mode", None)
        if isinstance(current_mode, ViewMode):
            error_state = {
                "message_key": "status.cloud.session_closed",
                "reason_state": state_reason,
            }
            self._v2_publish_cloud_empty_state(
                current_mode,
                _localized_cloud_state(error_state),
            )
            self._v2_cloud_snapshot_state_descriptor = {
                "state": "semantic_error",
                "error_state": error_state,
            }

    def _v2_queue_cloud_session_boundary(self, ready) -> None:
        """Queue an adapter session re-registration boundary onto the Qt thread."""
        signal = getattr(self, "_v2_session_boundary_signal", None)
        if signal is not None:
            try:
                signal.emit(ready)
            except RuntimeError:
                pass

    def _v2_bind_business_api_session_callbacks(self) -> None:
        """Route every short-lived Business API client through the Qt session boundary."""
        cloud = getattr(self, "_costflow_cloud", None)
        if cloud is None:
            return
        from costflow.services.business_api_client import (
            bind_business_api_session_callbacks,
        )

        bind_business_api_session_callbacks(
            cloud,
            session_boundary_callback=self._v2_queue_cloud_session_boundary,
            auth_failure_callback=self._v2_queue_business_api_session_lost,
        )

    def _v2_queue_business_api_session_lost(self, error) -> None:
        """Drop rejected credentials and queue the global fail-closed Qt transition."""
        cloud = getattr(self, "_costflow_cloud", None)
        if cloud is None:
            return
        self._v2_record_session_loss(cloud, error)

    def _v2_handle_cloud_auth_failure(self, error: object) -> None:
        """Route every rejected auth boundary through one structured session-loss path."""

        cloud = getattr(self, "_costflow_cloud", None)
        if cloud is not None:
            self._v2_record_session_loss(cloud, error)
            return
        self._v2_on_cloud_session_lost(error)

    def _v2_on_cloud_session_boundary(self, ready) -> None:
        """Keep verified rows read-only while revalidating a renewed session."""
        self.__dict__.pop("_v2_permission_reconnect_surface", None)
        self._v2_download_session_generation = self.__dict__.get("_v2_download_session_generation", 0) + 1
        fanout = getattr(self, "_v2_fanout_session_boundary", None)
        if callable(fanout):
            fanout("_v2_on_cloud_session_boundary", ready)
        # A queued "active" boundary from the old client must not replace the
        # terminal session-closed state.  Only a complete runtime
        # reconfiguration after a new login clears these flags.
        if bool(self.__dict__.get("_v2_cloud_session_loss_applied")) or str(
            self.__dict__.get("_v2_cloud_fail_closed_reason") or ""
        ):
            return
        if isinstance(ready, dict):
            ready_active = ready.get("active")
            ready_user_id = str(ready.get("user_id") or "").strip()
        else:
            ready_active = getattr(ready, "active", False)
            ready_user_id = str(getattr(ready, "user_id", "") or "").strip()
        account_id = str(self.__dict__.get("_v2_cloud_account_id") or "").strip()
        if not bool(ready_active) or ready_user_id != account_id:
            self._v2_on_cloud_session_lost(
                {"reason_code": "session_identity_changed", "diagnostics_id": ""}
            )
            return
        mode = getattr(self, "_v2_view_mode", None)
        if not isinstance(mode, ViewMode):
            self._v2_on_cloud_session_lost(
                {"reason_code": "session_no_active_view", "diagnostics_id": ""}
            )
            return
        scope = self._v2_cloud_scope_for_mode(mode)
        state = self.__dict__.get("_v2_cloud_authority_state")
        displayed = self.__dict__.get("_v2_cloud_snapshot")
        projection = self.__dict__.get("_v2_flow_display_projection")
        signature = self.__dict__.get("_v2_permission_presentation_signature")
        ready_session_id = (ready.get("session_id") if isinstance(ready, dict)
                            else getattr(ready, "session_id", None))
        epoch = int(self.__dict__.get("_v2_cloud_transport_epoch") or 0)
        retain_permission_surface = (
            ready_active is True and bool(ready_session_id)
            and mode == ViewMode.FLOW and state is not None and displayed is not None
            and state.current(scope) is displayed and projection is not None
            and projection.get("snapshot") is displayed
            and signature is not None and signature[0][0] == account_id
            and signature[0][2] == epoch
            and not any(self.__dict__.get(key) for key in (
                "_v2_cloud_loading_scope", "_v2_cloud_showing_last_known",
                "_v2_cloud_publication_error", "_v2_presence_unavailable_reason",
            ))
        )
        if state is not None:
            state.cancel()
        worker = self.__dict__.get("_v2_cloud_snapshot_worker")
        if worker is not None:
            cancel = getattr(worker, "cancel", None)
            if callable(cancel):
                cancel()
        self._v2_cloud_snapshot_worker = None
        self._v2_cloud_loading_scope = None
        self._v2_cancel_cloud_change_listener()
        if retain_permission_surface:
            self._v2_permission_reconnect_surface = (epoch + 1, ready_session_id, signature, displayed, projection["key"])
        self._v2_on_cloud_transport_disconnected(scope)
        prefetch_permissions = getattr(
            self,
            "_v2_prefetch_business_permissions",
            None,
        )
        if callable(prefetch_permissions):
            prefetch_permissions(force=True)
        self._v2_request_authoritative_view(mode)

    def _v2_retain_reconnect_permission_surface(self, signature) -> bool:
        """Skip a repaint only after the renewed session installed the same FLOW surface."""
        retained = self.__dict__.pop("_v2_permission_reconnect_surface", None)
        if retained is None or self.__dict__.get("_v2_view_mode") != ViewMode.FLOW:
            return False
        epoch, session_id, previous_signature, snapshot, projection_key = retained
        request, revision, decisions = signature
        previous_request, previous_revision, previous_decisions = previous_signature
        if (request[2:] != (epoch, session_id) or request[:2] != previous_request[:2]
                or revision != previous_revision or decisions != previous_decisions
                or self.__dict__.get("_v2_permission_presentation_signature") != previous_signature):
            return False
        scope = self._v2_cloud_scope_for_mode(ViewMode.FLOW)
        state = self.__dict__.get("_v2_cloud_authority_state")
        current_projection = self.__dict__.get("_v2_flow_display_projection")
        read_proof = self.__dict__.get("_v2_manual_remark_verified_read")
        generation = state.current_generation(scope) if state is not None else None
        return bool(
            generation is not None and state.current(scope) is snapshot
            and self.__dict__.get("_v2_cloud_snapshot") is snapshot
            and _cloud_scope_identity(scope) == _cloud_scope_identity(snapshot.scope)
            and read_proof is not None and read_proof[1:] == (
                generation, _cloud_scope_identity(scope), epoch)
            and self.__dict__.get("_v2_manual_remark_verified_snapshot") == snapshot_presentation_identity(snapshot)
            and current_projection is not None and current_projection.get("snapshot") is snapshot
            and current_projection["key"] == projection_key == self._v2_flow_projection_reuse_key(snapshot)
            and not any(self.__dict__.get(key) for key in (
                "_v2_cloud_loading_scope", "_v2_cloud_showing_last_known", "_v2_cloud_page_unavailable_reason",
                "_v2_cloud_publication_error", "_v2_cloud_session_loss_applied", "_v2_cloud_fail_closed_reason",
            ))
        )

    def _v2_start_presence(self) -> None:
        """Begin server heartbeats for the active online session, once."""
        import os

        from PyQt6.QtCore import QTimer

        if os.environ.get("PYTEST_CURRENT_TEST"):
            return
        cloud = getattr(self, "_costflow_cloud", None)
        sess = getattr(self, "session", None)
        if cloud is None or not cloud.is_configured or not cloud.is_logged_in:
            return
        if sess is not None and getattr(sess, "is_offline", False):
            return
        if getattr(self, "_v2_presence_timer", None) is not None:
            return
        self._v2_presence_warned = False
        self._v2_pending_warning = None
        self._v2_pending_presence_warning = None
        self._v2_pending_presence_recovered = False
        self._v2_heartbeat_tick()
        timer = QTimer(self)
        timer.setInterval(60_000)
        timer.timeout.connect(self._v2_heartbeat_tick)
        timer.start()
        self._v2_presence_timer = timer

    def _v2_flush_presence_warning(self) -> None:
        """Apply pending presence/session state on the Qt UI thread."""
        from PyQt6.QtWidgets import QMessageBox

        session_loss = getattr(self, "_v2_pending_session_loss", None)
        if session_loss:
            self._v2_pending_session_loss = None
            if isinstance(session_loss, dict):
                reason_code = str(session_loss.get("reason_code") or "session_lost")
                diagnostics_id = str(session_loss.get("diagnostics_id") or "")
            else:
                reason_code = "session_lost"
                diagnostics_id = ""
            self._costflow_session_readonly_reason = reason_code
            self._v2_stop_presence()
            handler = getattr(self, "_v2_on_cloud_session_lost", None)
            if callable(handler):
                try:
                    handler(
                        {
                            "reason_code": reason_code,
                            "diagnostics_id": diagnostics_id,
                        }
                    )
                except Exception as exc:
                    print(f"cloud session loss handler warning: {exc}")
            try:
                # Keep the owner visible while the blocking message is shown.
                # Hiding/disabling it first can leave the application alive with
                # no reachable top-level window when a heartbeat expires.
                self.show()
                self.raise_()
                self.activateWindow()
            except Exception:
                pass
            try:
                QMessageBox.critical(
                    self,
                    t("status.cloud.session_ended_title"),
                    t("status.cloud.session_invalid_closed").format(
                        reason=_localized_session_loss(reason_code, diagnostics_id)
                    ),
                )
            finally:
                # The session-ended notice already explains this mandatory close.
                # A second cancelable exit dialog can strand a cleared workspace.
                self._v2_close_confirmation_granted = True
                self.close()
            return
        presence_warning = self.__dict__.pop("_v2_pending_presence_warning", None)
        if presence_warning:
            if isinstance(presence_warning, dict):
                self._v2_presence_unavailable_reason = dict(presence_warning)
            else:
                self._v2_presence_unavailable_reason = {
                    "reason_code": "session_lost",
                    "diagnostics_id": "",
                }
            self._v2_update_transient_read_only_state()
        if self.__dict__.pop("_v2_pending_presence_recovered", False):
            self._v2_presence_unavailable_reason = ""
            self._v2_update_transient_read_only_state()
        pending = getattr(self, "_v2_pending_warning", None)
        if pending and not getattr(self, "_v2_presence_warned", False):
            self._v2_presence_warned = True
            self._v2_pending_warning = None
            if isinstance(pending, dict):
                devices = tuple(
                    str(value)
                    for value in (pending.get("devices") or ())
                    if str(value).strip()
                )
                locations = ", ".join(devices) or t("status.cloud.other_devices")
            else:
                locations = str(pending)
            try:
                self.statusBar().showMessage(
                    _ui_t(
                        "ui.controller.cloud_authority.v2_flush_presence_warning.status"
                    ).format(locations=locations),
                    12_000,
                )
            except Exception:
                pass

    def _v2_heartbeat_tick(self) -> None:
        """Refresh session presence without blocking the Qt UI thread."""
        import threading

        from PyQt6.QtCore import QTimer

        self._v2_flush_presence_warning()
        cloud = getattr(self, "_costflow_cloud", None)
        if cloud is None:
            return

        def _temporary_failure(exc):
            reason_code = str(getattr(exc, "code", "") or "") or "session_backend_unavailable"
            diagnostics_id = str(
                getattr(exc, "diagnostics_id", "") or uuid.uuid4().hex
            ).strip()
            log_exception(
                exc,
                context=(
                    "cloud_authority.heartbeat "
                    f"[diagnostics_id={diagnostics_id}]"
                ),
            )
            self._v2_cloud_publication_error = reason_code
            self._v2_pending_presence_warning = {
                "reason_code": reason_code,
                "diagnostics_id": diagnostics_id,
            }

        def _beat():
            try:
                response = cloud.session_heartbeat()
            except Exception as exc:
                code = str(getattr(exc, "code", "") or "")
                if code == "session_unknown":
                    try:
                        response = cloud.ensure_active_session(force=True)
                    except Exception as retry_exc:
                        if _is_terminal_cloud_session_error(retry_exc):
                            self._v2_record_session_loss(cloud, retry_exc)
                        else:
                            _temporary_failure(retry_exc)
                        return
                    queue_boundary = getattr(
                        self,
                        "_v2_queue_cloud_session_boundary",
                        None,
                    )
                    if callable(queue_boundary):
                        queue_boundary(response)
                elif _is_terminal_cloud_session_error(exc):
                    self._v2_record_session_loss(cloud, exc)
                    return
                else:
                    _temporary_failure(exc)
                    return
            if response.get("active") is not True:
                diagnostics_id = str(response.get("diagnostics_id") or "").strip()
                self._v2_cloud_publication_error = "session_not_active"
                self._v2_pending_presence_warning = {
                    "reason_code": "session_not_active",
                    "diagnostics_id": diagnostics_id,
                }
                return
            self._v2_pending_presence_recovered = True
            try:
                others = int(response.get("others_online", 0) or 0)
            except Exception:
                others = 0
            if others > 0 and not getattr(self, "_v2_presence_warned", False):
                devices = [d for d in (response.get("other_devices") or []) if d]
                self._v2_pending_warning = {"devices": tuple(devices)}

        threading.Thread(target=_beat, daemon=True).start()
        QTimer.singleShot(4_000, self._v2_flush_presence_warning)

    def _v2_record_session_loss(self, cloud, exc: Exception) -> None:
        """Drop live identity and queue the UI-thread fail-closed transition."""
        if bool(self.__dict__.get("_v2_session_loss_queued")):
            return
        self._v2_session_loss_queued = True
        try:
            cloud.clear_live_session(revoke_remote=False)
        except TypeError:
            # A legacy/test double without the local-only parameter must not be
            # allowed to fall back to a potentially global sign-out.
            pass
        except Exception:
            pass
        code = str(getattr(exc, "code", "") or "session_lost").strip()
        diagnostics_id = str(
            getattr(exc, "diagnostics_id", "") or uuid.uuid4().hex
        ).strip()
        log_exception(
            exc,
            context=f"cloud_authority.session_loss [diagnostics_id={diagnostics_id}]",
        )
        self._v2_pending_session_loss = {
            "reason_code": code,
            "diagnostics_id": diagnostics_id,
        }
        signal = getattr(self, "_v2_session_loss_signal", None)
        if signal is not None:
            try:
                signal.emit()
            except RuntimeError:
                pass

    def _v2_stop_presence(self, *, wait_for_server: bool = True) -> None:
        """Stop heartbeats and end the active session best-effort.

        A confirmed window close must never wait on the Admin endpoint from the
        Qt UI thread.  Explicit logout keeps the synchronous behavior so the
        session is revoked before local credentials are cleared.
        """
        timer = getattr(self, "_v2_presence_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except Exception:
                pass
            self._v2_presence_timer = None
        cloud = getattr(self, "_costflow_cloud", None)
        if cloud is not None and cloud.is_logged_in:
            def end_session() -> None:
                try:
                    cloud.session_end()
                except Exception as exc:  # noqa: BLE001 - best-effort presence cleanup
                    log_exception(
                        exc,
                        context="cloud_authority.stop_presence.session_end",
                    )

            if wait_for_server:
                end_session()
            else:
                import threading

                # One tracked attempt is enough. closeEvent may re-enter after
                # its workers drain; starting another request would delay exit
                # and could leave duplicate audit noise.
                if getattr(self, "_v2_presence_end_thread", None) is not None:
                    return
                thread = threading.Thread(target=end_session, daemon=True)
                self._v2_presence_end_thread = thread
                thread.start()

    def _v2_cloud_scope_for_mode(self, mode: ViewMode | str):
        factory = self.__dict__.get("_v2_cloud_scope_factory")
        if factory is None:
            from costflow.services.cloud_runtime import CloudScope

            factory = CloudScope
        view_key = str(getattr(mode, "value", mode) or "")
        kwargs = {
            "account_id": str(self.__dict__.get("_v2_cloud_account_id") or ""),
            "org_id": str(self.__dict__.get("_v2_cloud_org_id") or ""),
            "project_id": str(self.__dict__.get("_v2_cloud_project_id") or ""),
            "view_key": view_key,
        }
        selected_project_ids = tuple(self.__dict__.get("_v2_cloud_selected_project_ids") or ())
        metrics_ids = self.__dict__.get("_v2_metrics_scope_pids")
        if view_key == ViewMode.METRICS.value and metrics_ids is not None:
            # None is all authorized; an explicit empty set is handled before
            # any read, because the transport's empty tuple means all projects.
            kwargs["project_id"] = "__org__"
            selected_project_ids = tuple(sorted(metrics_ids))
        if (
            kwargs["project_id"] == "__org__"
            and selected_project_ids
        ):
            kwargs["project_ids"] = selected_project_ids
        return factory(
            **kwargs,
        )

    def _v2_follow_project_owner_scope(self, mode):
        """Follow verified catalog identities before requesting any new scope."""
        context = (
            self.__dict__.get("_v2_cloud_account_id"),
            self.__dict__.get("_v2_cloud_org_id"),
            self.__dict__.get("_v2_cloud_transport_epoch"),
        )
        if self.__dict__.get("_v2_cloud_project_owner_context") != context:
            return False
        if self.__dict__.pop("_v2_cloud_project_owner_target_pending", False):
            self._v2_discard_authoritative_candidate(mode)
        aliases = self.__dict__.get("_v2_cloud_project_owner_aliases") or {}
        current = str(self.__dict__.get("_v2_cloud_project_id") or "")
        selected = tuple(self.__dict__.get("_v2_cloud_selected_project_ids") or ())
        metrics = self.__dict__.get("_v2_metrics_scope_pids")
        def resolve(values):
            return tuple(sorted({aliases.get(value, value) for value in values}))

        target = aliases.get(current, current)
        selected_target = resolve(selected)
        metrics_target = None if metrics is None else set(resolve(metrics))
        changed = (target != current or set(selected_target) != set(selected)
                   or metrics_target != metrics)
        binding = self.__dict__.get("_v2_cloud_project_owner_binding") or ""
        binding_changed = self.__dict__.get("_v2_cloud_active_owner_binding", "") != binding
        history = self.__dict__.get("_v2_undo_stack")
        history_gate = getattr(history, "blocks_project_scope", None)
        projects = () if current in {"", "__org__"} and not selected else (
            set(selected) | set(selected_target) if current == "__org__" else {current, target}
        )
        if mode == ViewMode.METRICS:
            projects = () if metrics is None else set(metrics) | set(metrics_target or ())
        if projects:
            projects = set(projects) | {source for source, owner in aliases.items() if owner in projects}
        independent_projects = set(self.__dict__.get("_nav_cloud_project_catalog") or {})
        independent_projects.update(source for source, owner in aliases.items() if owner in independent_projects)
        # Catalog aliases change the next read scope, never the saved command.
        # Require its projects to be verified even when following a legacy ID;
        # otherwise an unknown old request permanently strands that navigation.
        history_blocked = (history_gate(projects, independent_project_ids=independent_projects)
                           if callable(history_gate) else
                           callable(getattr(history, "blocks_new_edits", None)) and history.blocks_new_edits())
        if not changed and not binding_changed and not history_blocked:
            self._v2_cloud_project_owner_waiting_history = False
            return False
        if self.__dict__.get("_v2_cloud_project_owner_follow_running"):
            return True
        self._v2_cloud_project_owner_follow_running = True
        try:
            # Commit with the ORIGINAL scope. Its normal mutation ACK re-enters
            # this method; never clear a pending command, failed draft or history.
            grid = getattr(self, "_v2_dyn_grid", None)
            commit = getattr(grid, "commit_active_editor", None)
            if callable(commit):
                commit()
            worker = self.__dict__.get("_v2_cloud_mutation_worker")
            if (self.__dict__.get("_v2_cloud_active_mutation")
                    or self.__dict__.get("_v2_cloud_mutation_queue")
                    or callable(getattr(worker, "isRunning", None)) and worker.isRunning()
                    or (self.__dict__.get("_v2_cloud_mutation_context") or {}).get("retain_leaf_input")):
                return True
            if history_blocked:
                self._v2_cloud_project_owner_waiting_history = True
                signal = getattr(history, "changed", None)
                if (self.__dict__.get("_v2_cloud_project_owner_history") is not history
                        and callable(getattr(signal, "connect", None))):
                    signal.connect(self._v2_resume_project_owner_scope)
                    self._v2_cloud_project_owner_history = history
                # These verified reads do not follow an alias or commit the new
                # owner binding. Keep the original write/history scope fenced;
                # an unrelated uncertain write must not suppress current reads
                # of the same project identities.
                return not (
                    not changed
                    and mode in {ViewMode.SUPPLIER, ViewMode.PROJECT_INFO,
                                 ViewMode.FLOW, ViewMode.COST_CODE, ViewMode.COST_SUMMARY}
                    and _project_owner_history_pending(self)
                )
            self._v2_cloud_project_owner_waiting_history = False
            self._v2_discard_authoritative_candidate(mode)
            self._v2_cloud_active_owner_binding = binding
            if changed:
                from costflow.services.scoped_views import Scope

                def resolved_scope(scope):
                    if getattr(scope, "scope_type", "") != "project_id":
                        return scope
                    keys = resolve(scope.keys())
                    return Scope("project_id", keys[0], scope_keys=keys) if keys else scope

                self._nav_scope = resolved_scope(self.__dict__.get("_nav_scope"))
                cascade = self.__dict__.get("_nav_active_cascade")
                if isinstance(cascade, dict) and "scope" in cascade:
                    self._nav_active_cascade = {**cascade, "scope": resolved_scope(cascade["scope"])}
                self._v2_metrics_scope_pids = metrics_target
                if target != current:
                    # The original setter cancels the old request and starts a
                    # request with the new, explicit identity. No wire mismatch
                    # or old-project financial head is relabelled.
                    self._v2_cloud_project_owner_target_pending = True
                    self._v2_cloud_project_owner_follow_running = False
                    self._v2_set_cloud_project_scope(target)
                    return True
                self._v2_cloud_selected_project_ids = selected_target
                state = self.__dict__.get("_v2_cloud_authority_state")
                if state is not None:
                    state.cancel()
            self._v2_discard_authoritative_candidate(mode)
            return False
        finally:
            self._v2_cloud_project_owner_follow_running = False

    def _v2_resume_project_owner_scope(self):
        history = self.__dict__.get("_v2_undo_stack")
        if (not self.__dict__.get("_v2_cloud_project_owner_waiting_history")
                or history is not self.__dict__.get("_v2_cloud_project_owner_history")
                or getattr(history, "pending", None) is not None
                or getattr(history, "worker", None) is not None
                or not callable(getattr(history, "_scope", None))
                or getattr(history, "identity", None) is None
                or history.identity != history._scope()):
            return
        self._v2_cloud_project_owner_waiting_history = False
        self._v2_request_authoritative_view(restore_cached_surface=False)

    def _v2_discard_authoritative_candidate(self, mode: ViewMode | str) -> bool:
        """Invalidate one rejected or explicitly refreshed scope at both cache layers."""

        self._v2_cloud_project_repair_token = None
        runtime = self._v2_cloud_runtime_instance()
        if runtime is None:
            return False
        scope = self._v2_cloud_scope_for_mode(mode)
        discard = getattr(runtime, "discard_candidate", None)
        if callable(discard):
            discard(scope)
        state = self.__dict__.get("_v2_cloud_authority_state")
        if state is not None:
            state.invalidate(scope)
        return True

    def _v2_accept_cloud_project_catalog(self, snapshot) -> None:
        """Publish the readable project directory from one verified org snapshot."""

        scope = getattr(snapshot, "scope", None)
        if (
            str(getattr(scope, "project_id", "") or "") != "__org__"
            or tuple(getattr(scope, "project_ids", ()) or ())
        ):
            return
        presentation = getattr(snapshot, "presentation", {}) or {}
        metadata = presentation.get("metadata") if isinstance(presentation, dict) else None
        raw_project_ids = metadata.get("project_ids") if isinstance(metadata, dict) else None
        if not isinstance(raw_project_ids, list):
            raise SnapshotVerificationError(
                "verified organization snapshot omitted its project catalog"
            )
        project_ids = tuple(str(value or "").strip() for value in raw_project_ids)
        if any(not project_id for project_id in project_ids) or len(project_ids) != len(
            set(project_ids)
        ):
            raise SnapshotVerificationError(
                "verified organization project catalog contains invalid identities"
            )
        self._v2_cloud_project_catalog_ids = frozenset(project_ids)

    def _v2_cancel_navigation_project_catalog(self) -> int:
        generation = int(
            self.__dict__.get("_v2_navigation_catalog_generation") or 0
        ) + 1
        self._v2_navigation_catalog_generation = generation
        worker = self.__dict__.get("_v2_navigation_catalog_worker")
        if worker is not None and worker.isRunning():
            worker.cancel()
        self._v2_navigation_catalog_worker = None
        self._v2_navigation_catalog_request = None
        self.__dict__.pop("_v2_pending_summary_filter_dialog", None)
        self.__dict__.pop("_nav_pending_project_navigation", None)
        self.__dict__.pop("_nav_pending_authoritative_cascade", None)
        self.__dict__.pop("_v2_pending_metrics_scope", None)
        return generation

    def _v2_profile_event_needs_catalog_read(self, scope) -> bool:
        # The full Project Info load installs this exact directory after normal
        # scope/hash/epoch validation. Do not race it with a second full read.
        # Keep the independent reader for other scopes and waiting consumers.
        return not (
            getattr(self, "_v2_view_mode", None) == ViewMode.PROJECT_INFO
            and str(getattr(scope, "view_key", "")) == ViewMode.PROJECT_INFO.value
            and str(getattr(scope, "project_id", "")) == "__org__"
            and not tuple(getattr(scope, "project_ids", ()) or ())
            and self.__dict__.get("_v2_navigation_catalog_request") is None
            and not any(self.__dict__.get(key) for key in (
                "_v2_pending_summary_filter_dialog", "_v2_pending_metrics_scope",
                "_nav_pending_project_navigation", "_nav_pending_authoritative_cascade"))
        )

    def _v2_request_navigation_project_catalog(self, *, force: bool = False) -> bool:
        """Load the project directory without replacing the visible project/view."""

        runtime = self._v2_cloud_runtime_instance()
        if runtime is None:
            return False
        account_id = str(self.__dict__.get("_v2_cloud_account_id") or "").strip()
        org_id = str(self.__dict__.get("_v2_cloud_org_id") or "").strip()
        if not account_id or not org_id:
            return False
        factory = self.__dict__.get("_v2_cloud_scope_factory")
        if factory is None:
            from costflow.services.cloud_runtime import CloudScope

            factory = CloudScope
        scope = factory(
            account_id=account_id,
            org_id=org_id,
            project_id="__org__",
            view_key=ViewMode.PROJECT_INFO.value,
            project_ids=(),
        )
        identity = (
            account_id,
            org_id,
            id(runtime),
            int(self.__dict__.get("_v2_cloud_transport_epoch") or 0),
        )
        current = self.__dict__.get("_v2_navigation_catalog_worker")
        request = self.__dict__.get("_v2_navigation_catalog_request")
        if (
            not force
            and current is not None
            and current.isRunning()
            and isinstance(request, tuple)
            and len(request) == 3
            and tuple(request[1]) == identity
        ):
            return True
        if current is not None and current.isRunning():
            current.cancel()
        generation = int(
            self.__dict__.get("_v2_navigation_catalog_generation") or 0
        ) + 1
        self._v2_navigation_catalog_generation = generation
        self._v2_navigation_catalog_request = (generation, identity, scope)
        worker = CloudScopeBundleWorker(
            runtime=runtime,
            scopes=(scope,),
            generation=generation,
            request_identity=identity,
            preview_directory=not bool(self.__dict__.get("_nav_cloud_project_catalog_revision")),
            parent=self,
        )
        worker.last_known.connect(partial(self._v2_on_navigation_project_catalog_loaded, preview=True))
        worker.loaded.connect(self._v2_on_navigation_project_catalog_loaded)
        worker.failed.connect(self._v2_on_navigation_project_catalog_failed)
        self._v2_navigation_catalog_worker = worker
        self._v2_retain_cloud_worker(worker)
        worker.start()
        return True

    def _v2_take_navigation_catalog_request(self, generation: int, identity, *, preview=False):
        request = self.__dict__.get("_v2_navigation_catalog_request")
        if (
            not isinstance(request, tuple)
            or len(request) != 3
            or int(request[0]) != int(generation)
            or tuple(request[1]) != tuple(identity)
        ):
            return None
        if not preview:
            self._v2_navigation_catalog_request = None
            self._v2_navigation_catalog_worker = None
        return request[2]

    def _v2_finish_navigation_catalog_failure(self, error) -> None:
        if _is_cloud_auth_failure(error):
            self._v2_handle_cloud_auth_failure(error)
            return
        self.__dict__.pop("_v2_pending_summary_filter_dialog", None)
        self.__dict__.pop("_v2_pending_metrics_scope", None)
        self.__dict__.pop("_nav_pending_project_navigation", None)
        complete_branch = getattr(self, "_nav_complete_pending_dynamic_branch", None)
        if callable(complete_branch):
            complete_branch()
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(t("status.cloud.empty_scope_catalog"))
            hint.setStyleSheet("color: #b3261e; font-weight: bold;")
        log_exception(error, context="cloud_authority.navigation_project_catalog")

    def _v2_on_navigation_project_catalog_loaded(
        self,
        generation: int,
        identity,
        result,
        *,
        preview=False,
    ) -> None:
        requested_scope = self._v2_take_navigation_catalog_request(
            generation,
            identity,
            preview=preview,
        )
        if requested_scope is None:
            return
        old_catalog_ids = frozenset(
            self.__dict__.get("_v2_cloud_project_catalog_ids") or ()
        )
        owner_keys = ("_v2_cloud_project_owner_aliases", "_v2_cloud_project_owner_binding",
                      "_v2_cloud_project_owner_context", "_nav_cloud_project_catalog",
                      "_nav_cloud_project_catalog_revision")
        old_owner_state = {key: self.__dict__.get(key) for key in owner_keys}
        try:
            snapshots = tuple(
                result.get("snapshots") or () if isinstance(result, dict) else ()
            )
            if len(snapshots) != 1:
                raise SnapshotVerificationError("project directory response is incomplete")
            snapshot = snapshots[0]
            if _cloud_scope_identity(
                getattr(snapshot, "scope", None)
            ) != _cloud_scope_identity(requested_scope):
                raise SnapshotVerificationError(
                    "project directory scope changed while loading"
                )
            self._v2_accept_cloud_project_catalog(snapshot)
            rows, _flat_layout, _metadata = self._v2_cloud_grid_rows_with_metadata(
                snapshot,
                ViewMode.PROJECT_INFO,
                hidden_keys=set(),
            )
            accept_catalog = getattr(self, "_nav_accept_cloud_catalog", None)
            if not callable(accept_catalog):
                raise SnapshotVerificationError(
                    "project directory consumer is unavailable"
                )
            accept_catalog(rows, snapshot)
        except Exception as exc:  # noqa: BLE001 - reject the whole candidate
            self._v2_cloud_project_catalog_ids = old_catalog_ids
            self.__dict__.update(old_owner_state)
            self._v2_finish_navigation_catalog_failure(exc)
            return
        aliases = self.__dict__.get("_v2_cloud_project_owner_aliases") or {}
        owner_binding = self.__dict__.get("_v2_cloud_project_owner_binding") or ""
        current_ids = {
            self.__dict__.get("_v2_cloud_project_id"),
            *(self.__dict__.get("_v2_cloud_selected_project_ids") or ()),
            *(self.__dict__.get("_v2_metrics_scope_pids") or ()),
        }
        if (owner_binding != (self.__dict__.get("_v2_cloud_active_owner_binding") or "")
                or any(aliases.get(pid, pid) != pid for pid in current_ids)):
            self._v2_request_authoritative_view(restore_cached_surface=False)
        complete_branch = getattr(self, "_nav_complete_pending_dynamic_branch", None)
        if callable(complete_branch):
            complete_branch()
        if self.__dict__.pop("_v2_pending_summary_filter_dialog", False):
            from PyQt6.QtCore import QTimer

            open_dialog = getattr(self, "_v2_open_summary_display_filter_dialog", None)
            if callable(open_dialog):
                QTimer.singleShot(0, open_dialog)
        resume_navigation = getattr(self, "_nav_resume_pending_project_navigation", None)
        if callable(resume_navigation):
            resume_navigation()
        metrics_ids = self.__dict__.get("_v2_metrics_scope_pids")
        catalog_ids = set(self.__dict__.get("_nav_cloud_project_catalog") or {})
        if metrics_ids is not None and not (set(metrics_ids) & set(aliases)):
            self._v2_metrics_scope_pids = set(metrics_ids) & catalog_ids
            self._v2_update_metrics_scope_button()
        pending_metrics = self.__dict__.pop("_v2_pending_metrics_scope", None)
        if (pending_metrics is not None
                and pending_metrics[2:] == (
                    self._v2_view_mode, self.__dict__.get("_v2_cloud_project_id"))):
            self._v2_pick_metrics_scope(*pending_metrics[:2])
        elif (getattr(self, "_v2_view_mode", None) == ViewMode.METRICS
              and (old_catalog_ids - catalog_ids
                   or metrics_ids is not None and set(metrics_ids) - catalog_ids)):
            self._v2_request_authoritative_view(ViewMode.METRICS, restore_cached_surface=False)
        refresh_scoped = getattr(
            self,
            "_v2_refresh_scoped_workbench_authority",
            None,
        )
        if callable(refresh_scoped):
            refresh_scoped()

    def _v2_on_navigation_project_catalog_failed(
        self,
        generation: int,
        identity,
        error,
    ) -> None:
        if self._v2_take_navigation_catalog_request(generation, identity) is None:
            return
        if (_is_transient_cloud_read_failure(error)
                and self.__dict__.get("_nav_cloud_project_catalog_revision")):
            self._v2_set_data_state_banner(t("status.cloud.last_known_readonly"), tone="warning")
            return
        self._v2_finish_navigation_catalog_failure(error)

    def _v2_reset_flow_paging(self) -> None:
        self._v2_cancel_flow_prefetch()
        self._v2_cloud_flow_scope = None
        self._v2_cloud_flow_generation = 0
        self._v2_cloud_flow_next_cursor = ""
        self._v2_cloud_flow_logical_hash = ""
        self._v2_cloud_flow_total_count = 0
        self._v2_cloud_flow_pending_cursor = ""
        self._v2_cloud_flow_load_all = False
        self._v2_cloud_flow_pending_action = None
        self._v2_cloud_flow_resume_load_all = False
        self._v2_cloud_flow_resume_action = None
        self._v2_cloud_flow_base_snapshot = None
        self._v2_cloud_flow_base_rows = []
        self._v2_cloud_flow_base_next_cursor = ""
        self._v2_cloud_flow_base_total_count = 0
        self._v2_cloud_flow_base_logical_hash = ""
        self._v2_cloud_flow_base_verified_complete = False
        self._v2_cloud_flow_query_hash = ""
        self._v2_cloud_flow_pending_query_cursor = ""
        self._v2_cloud_flow_pending_query_hash = ""
        self._v2_cloud_flow_search_dialog = None
        self._v2_cloud_flow_search_query = ""
        self._v2_cloud_flow_deferred_search_dialog = None
        self._v2_cloud_flow_deferred_search_query = ""
        self._v2_cloud_flow_complete_action = None

    def _v2_cancel_flow_prefetch(self) -> None:
        worker = self.__dict__.get("_v2_cloud_flow_prefetch_worker")
        if worker is not None:
            cancel = getattr(worker, "cancel", None)
            if callable(cancel):
                cancel()
        self._v2_clear_flow_prefetch_progress_banner(owner=worker)
        self._v2_cloud_flow_prefetch_worker = None

    def _v2_start_flow_prefetch(self, scope, generation: int, snapshot) -> bool:
        """Fill the verified FLOW cache off-thread and publish it only once."""

        if (
            getattr(self, "_v2_view_mode", None) != ViewMode.FLOW
            or str(getattr(snapshot, "query_hash", "") or "")
            or not str(getattr(snapshot, "next_cursor", "") or "")
        ):
            return False
        state = self.__dict__.get("_v2_cloud_authority_state")
        runtime = self._v2_cloud_runtime_instance()
        if (
            state is None
            or runtime is None
            or not state.is_current(scope, generation)
            or not callable(getattr(runtime, "load_authoritative_page", None))
            or not callable(getattr(runtime, "load_cached_complete_snapshot", None))
        ):
            return False
        current = state.current(scope)
        if current is not None and str(getattr(current, "query_hash", "") or ""):
            # A foreground query may own CloudAuthorityState while the
            # independent base-cache fill continues.  In that state the exact
            # current base snapshot, not the query page, is the launch
            # authority for a replacement prefetch.
            current = self.__dict__.get("_v2_cloud_flow_base_snapshot")
        request_identity = _flow_prefetch_snapshot_identity(snapshot)
        if _flow_prefetch_snapshot_identity(current) != request_identity:
            # The caller may have queued this start immediately before an SSE
            # preference update.  Starting from that obsolete page would let
            # the completed prefetch restore the old preferences revision.
            return False
        prior = self.__dict__.get("_v2_cloud_flow_prefetch_worker")
        if prior is not None and prior.isRunning():
            return True
        if prior is not None:
            self._v2_clear_flow_prefetch_progress_banner(owner=prior)
        transport_epoch = int(self.__dict__.get("_v2_cloud_transport_epoch") or 0)
        worker = CloudFlowPrefetchWorker(
            state=state,
            runtime=runtime,
            scope=scope,
            generation=generation,
            base_snapshot=snapshot,
            parent=self,
        )
        worker.progress.connect(
            lambda callback_generation, callback_scope, loaded, total,
            request_worker=worker,
            request_state=state,
            request_epoch=transport_epoch,
            identity=request_identity: self._v2_on_flow_prefetch_request_progress(
                request_worker,
                request_state,
                request_epoch,
                identity,
                callback_generation,
                callback_scope,
                loaded,
                total,
            )
        )
        worker.loaded.connect(
            lambda callback_generation, callback_scope, completed,
            request_worker=worker,
            request_state=state,
            request_epoch=transport_epoch,
            identity=request_identity: self._v2_on_flow_prefetch_request_loaded(
                request_worker,
                request_state,
                request_epoch,
                identity,
                callback_generation,
                callback_scope,
                completed,
            )
        )
        worker.failed.connect(
            lambda callback_generation, callback_scope, error,
            request_worker=worker,
            request_state=state,
            request_epoch=transport_epoch,
            identity=request_identity: self._v2_on_flow_prefetch_request_failed(
                request_worker,
                request_state,
                request_epoch,
                identity,
                callback_generation,
                callback_scope,
                error,
            )
        )
        self._v2_retain_cloud_worker(worker)
        self._v2_cloud_flow_prefetch_worker = worker
        worker.start()
        return True

    def _v2_current_flow_prefetch_request_snapshot(
        self,
        worker,
        request_state,
        request_epoch: int,
        request_identity,
        generation: int,
        scope,
    ):
        """Return current authority only while this exact prefetch owns it.

        Preference SSE updates deliberately keep the authority generation.  A
        generation-only callback guard therefore cannot distinguish a queued
        pre-update completion from the current preference revision.  Bind the
        worker, state, transport epoch, scope and launch-snapshot identity.
        """

        if self.__dict__.get("_v2_cloud_flow_prefetch_worker") is not worker:
            return None
        if self.__dict__.get("_v2_cloud_authority_state") is not request_state:
            return None
        if int(self.__dict__.get("_v2_cloud_transport_epoch") or 0) != int(
            request_epoch
        ):
            return None
        if getattr(self, "_v2_view_mode", None) != ViewMode.FLOW:
            return None
        if _cloud_scope_identity(scope) != _cloud_scope_identity(
            self._v2_cloud_scope_for_mode(ViewMode.FLOW)
        ):
            return None
        current = request_state.current(scope)
        if current is not None and str(getattr(current, "query_hash", "") or ""):
            # Foreground server queries are independent projections of the
            # same base revision.  Keep validating this worker against the
            # unfiltered base page rather than the query surface.
            current = self.__dict__.get("_v2_cloud_flow_base_snapshot")
        if _flow_prefetch_snapshot_identity(current) == request_identity:
            return current

        # The request still owns the worker slot, but its launch snapshot has
        # been superseded in the same generation (most commonly by a column-
        # preference SSE).  Retire it and continue from the exact current page;
        # never restore or report failure from the obsolete snapshot.
        cancel = getattr(worker, "cancel", None)
        if callable(cancel):
            cancel()
        self._v2_clear_flow_prefetch_progress_banner(owner=worker)
        self._v2_cloud_flow_prefetch_worker = None
        current_generation = request_state.current_generation(scope)
        if current is not None and current_generation is not None:
            self._v2_start_flow_prefetch(scope, current_generation, current)
        return None

    def _v2_on_flow_prefetch_request_progress(
        self,
        worker,
        request_state,
        request_epoch: int,
        request_identity,
        generation: int,
        scope,
        loaded: int,
        total: int,
    ) -> None:
        if self._v2_current_flow_prefetch_request_snapshot(
            worker,
            request_state,
            request_epoch,
            request_identity,
            generation,
            scope,
        ) is None:
            return
        self._v2_on_flow_prefetch_progress(
            generation,
            scope,
            loaded,
            total,
            owner=worker,
        )

    def _v2_on_flow_prefetch_request_failed(
        self,
        worker,
        request_state,
        request_epoch: int,
        request_identity,
        generation: int,
        scope,
        error,
    ) -> None:
        if self._v2_current_flow_prefetch_request_snapshot(
            worker,
            request_state,
            request_epoch,
            request_identity,
            generation,
            scope,
        ) is None:
            return
        self._v2_on_flow_prefetch_failed(
            generation,
            scope,
            error,
            owner=worker,
        )

    def _v2_on_flow_prefetch_request_loaded(
        self,
        worker,
        request_state,
        request_epoch: int,
        request_identity,
        generation: int,
        scope,
        snapshot,
    ) -> None:
        if self._v2_current_flow_prefetch_request_snapshot(
            worker,
            request_state,
            request_epoch,
            request_identity,
            generation,
            scope,
        ) is None:
            return
        self._v2_on_flow_prefetch_loaded(
            generation,
            scope,
            snapshot,
            owner=worker,
        )

    def _v2_on_flow_prefetch_progress(
        self,
        generation: int,
        scope,
        loaded: int,
        total: int,
        *,
        owner=None,
    ) -> None:
        if (
            getattr(self, "_v2_view_mode", None) != ViewMode.FLOW
            or _cloud_scope_identity(scope)
            != _cloud_scope_identity(self._v2_cloud_scope_for_mode(ViewMode.FLOW))
            or self.__dict__.get("_v2_cloud_flow_query_hash")
            or self.__dict__.get("_v2_cloud_flow_pending_query_hash")
        ):
            return
        clean_total = max(1, int(total or 0))
        clean_loaded = max(0, min(int(loaded or 0), clean_total))
        message = t("status.cloud.flow_cache_progress").format(
                loaded=clean_loaded,
                total=int(total or 0),
            )
        self._v2_set_data_state_banner(
            message,
            tone="loading",
            progress_value=(clean_loaded, clean_total),
        )
        self._v2_cloud_flow_prefetch_banner_active = True
        self._v2_cloud_flow_prefetch_banner_owner = (
            owner or self.__dict__.get("_v2_cloud_flow_prefetch_worker")
        )

    def _v2_clear_flow_prefetch_progress_banner(self, *, owner=None) -> None:
        """Clear only a progress banner still owned by FLOW cache warming."""

        if not bool(
            self.__dict__.get("_v2_cloud_flow_prefetch_banner_active")
        ):
            return
        current_owner = self.__dict__.get("_v2_cloud_flow_prefetch_banner_owner")
        if owner is not None and current_owner is not owner:
            return
        self._v2_set_data_state_banner("")

    def _v2_on_flow_prefetch_failed(
        self,
        generation: int,
        scope,
        error,
        *,
        owner=None,
    ) -> None:
        terminal_worker = owner or self.__dict__.get("_v2_cloud_flow_prefetch_worker")
        self._v2_clear_flow_prefetch_progress_banner(owner=terminal_worker)
        self._v2_cloud_flow_complete_action = None
        if (
            owner is None
            or self.__dict__.get("_v2_cloud_flow_prefetch_worker") is owner
        ):
            self._v2_cloud_flow_prefetch_worker = None
        if _flow_query_failure_requires_fail_closed(error):
            self._v2_retire_flow_query_for_authority_failure(error)
            if _is_cloud_auth_failure(error):
                self._v2_handle_cloud_auth_failure(error)
                return
            state = self.__dict__.get("_v2_cloud_authority_state")
            current_generation = (
                state.current_generation(scope) if state is not None else None
            )
            if current_generation is not None:
                self._v2_on_authoritative_view_failed(
                    current_generation,
                    scope,
                    error,
                )
            return
        log_exception(error, context="cloud_authority.flow_prefetch")
        if (
            self.__dict__.get("_v2_cloud_flow_search_dialog") is not None
            or self.__dict__.get("_v2_cloud_flow_deferred_search_dialog") is not None
        ):
            message = _ui_error_message(
                "status.cloud.flow_query_unavailable",
                error,
                context="cloud_authority.flow_prefetch_search",
            )
            self._v2_finish_flow_query_search_failure(message)
        if self.__dict__.get("_v2_cloud_flow_query_hash") or self.__dict__.get(
            "_v2_cloud_flow_pending_query_hash"
        ):
            # Cache warming is ancillary to the revision-bound query currently
            # owning the visible loading/result state.
            return
        self._v2_set_data_state_banner(
            t("status.cloud.flow_cache_failed"),
            tone="warning",
        )
        progress = getattr(self, "_v2_data_state_progress", None)
        if progress is not None:
            progress.setTextVisible(False)

    def _v2_on_flow_prefetch_loaded(
        self,
        generation: int,
        scope,
        snapshot,
        *,
        owner=None,
    ) -> None:
        state = self.__dict__.get("_v2_cloud_authority_state")
        if (
            state is None
            or getattr(self, "_v2_view_mode", None) != ViewMode.FLOW
            or _cloud_scope_identity(scope)
            != _cloud_scope_identity(self._v2_cloud_scope_for_mode(ViewMode.FLOW))
        ):
            return
        terminal_worker = owner or self.__dict__.get("_v2_cloud_flow_prefetch_worker")
        self._v2_clear_flow_prefetch_progress_banner(owner=terminal_worker)
        if (
            owner is None
            or self.__dict__.get("_v2_cloud_flow_prefetch_worker") is owner
        ):
            self._v2_cloud_flow_prefetch_worker = None
        query_active = bool(
            self.__dict__.get("_v2_cloud_flow_query_hash")
            or self.__dict__.get("_v2_cloud_flow_pending_query_hash")
        )
        if query_active:
            rows, _flat_layout, metadata = self._v2_cloud_grid_rows_with_metadata(
                snapshot,
                ViewMode.FLOW,
            )
            self._v2_cloud_flow_base_snapshot = snapshot
            self._v2_cloud_flow_base_rows = list(rows)
            self._v2_cloud_flow_base_next_cursor = ""
            self._v2_cloud_flow_base_total_count = int(
                getattr(snapshot, "base_total_count", len(rows)) or len(rows)
            )
            self._v2_cloud_flow_base_logical_hash = str(
                getattr(snapshot, "base_logical_hash", "")
                or getattr(snapshot, "logical_hash", "")
            )
            self._v2_cloud_flow_base_verified_complete = bool(
                len(rows) == self._v2_cloud_flow_base_total_count
                and str(getattr(snapshot, "result_content_hash", "") or "")
                == str(getattr(snapshot, "full_content_hash", "") or "")
            )
            self.__dict__.setdefault("_v2_cloud_row_metadata", {}).update(metadata)
            if (
                self.__dict__.get("_v2_cloud_flow_search_dialog") is not None
                and self.__dict__.get("_v2_cloud_flow_search_query")
            ):
                self._v2_finish_flow_query_from_complete_base()
            self._v2_run_flow_complete_action()
            return
        active = self.__dict__.get("_v2_cloud_snapshot_worker")
        if active is not None and active.isRunning():
            active.cancel()
        self._v2_cloud_snapshot_worker = None
        self._v2_cloud_flow_prefetch_worker = None
        dialog = self.__dict__.get("_v2_cloud_flow_search_dialog")
        search = str(self.__dict__.get("_v2_cloud_flow_search_query") or "")
        self._v2_cloud_flow_pending_cursor = ""
        self._v2_cloud_flow_pending_query_cursor = ""
        current_generation = state.current_generation(scope)
        if current_generation is None:
            return
        state.restore(scope, snapshot, generation=current_generation)
        self._v2_on_authoritative_view_loaded(current_generation, scope, snapshot)
        if dialog is not None and search:
            from PyQt6.QtCore import QTimer

            dialog._authoritative_search_ready_query = search
            self._v2_cloud_flow_search_dialog = None
            self._v2_cloud_flow_search_query = ""
            QTimer.singleShot(0, dialog.search_all)
        self._v2_run_flow_complete_action()

    def _v2_maybe_request_flow_page(self, value: int) -> None:
        if getattr(self, "_v2_view_mode", None) != ViewMode.FLOW:
            return
        grid = getattr(self, "_v2_dyn_grid", None)
        if grid is None:
            return
        bar = grid.verticalScrollBar()
        if bar.maximum() - int(value) <= max(1, bar.pageStep()):
            self._v2_request_next_flow_page()

    def _v2_queue_flow_page_request_from_user_scroll(self, _action: int) -> None:
        """Check pagination after Qt finishes one explicit scrollbar action."""

        from PyQt6.QtCore import QTimer

        QTimer.singleShot(0, self._v2_maybe_request_flow_page_from_scrollbar)

    def _v2_maybe_request_flow_page_from_scrollbar(self) -> None:
        grid = getattr(self, "_v2_dyn_grid", None)
        if grid is None:
            return
        self._v2_maybe_request_flow_page(grid.verticalScrollBar().value())

    def _v2_request_next_flow_page(self, *, load_all: bool = False) -> bool:
        if getattr(self, "_v2_view_mode", None) != ViewMode.FLOW:
            return False
        prefetch = self.__dict__.get("_v2_cloud_flow_prefetch_worker")
        if (
            prefetch is not None
            and prefetch.isRunning()
            and not self.__dict__.get("_v2_cloud_flow_query_hash")
        ):
            return False
        cursor = str(self.__dict__.get("_v2_cloud_flow_next_cursor") or "")
        if not cursor:
            return False
        worker = self.__dict__.get("_v2_cloud_snapshot_worker")
        if worker is not None and worker.isRunning():
            if load_all:
                self._v2_cloud_flow_load_all = True
            return False
        state = self.__dict__.get("_v2_cloud_authority_state")
        runtime = self._v2_cloud_runtime_instance()
        scope = self.__dict__.get("_v2_cloud_flow_scope")
        generation = int(self.__dict__.get("_v2_cloud_flow_generation") or 0)
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        if (
            state is None
            or runtime is None
            or scope is None
            or snapshot is None
            or not state.is_current(scope, generation)
        ):
            return False
        self._v2_cloud_flow_load_all = bool(
            load_all or self.__dict__.get("_v2_cloud_flow_load_all")
        )
        self._v2_cloud_flow_pending_cursor = cursor
        transport_epoch = int(self.__dict__.get("_v2_cloud_transport_epoch") or 0)
        expected_query_hash = str(getattr(snapshot, "query_hash", "") or "")
        worker = CloudSnapshotWorker(
            state=state,
            runtime=runtime,
            scope=scope,
            generation=generation,
            cursor=cursor,
            expected_revision=str(getattr(snapshot, "revision", "") or ""),
            expected_logical_hash=str(
                self.__dict__.get("_v2_cloud_flow_logical_hash") or ""
            ),
            parent=self,
        )
        worker.loaded.connect(
            lambda callback_generation, callback_scope, page,
            request_worker=worker,
            request_state=state,
            request_epoch=transport_epoch,
            request_cursor=cursor,
            request_query_hash=expected_query_hash: self._v2_on_flow_page_request_loaded(
                request_worker,
                request_state,
                request_epoch,
                request_cursor,
                request_query_hash,
                callback_generation,
                callback_scope,
                page,
            )
        )
        worker.failed.connect(
            lambda callback_generation, callback_scope, error,
            request_worker=worker,
            request_state=state,
            request_epoch=transport_epoch,
            request_cursor=cursor,
            request_query_hash=expected_query_hash: self._v2_on_flow_page_request_failed(
                request_worker,
                request_state,
                request_epoch,
                request_cursor,
                request_query_hash,
                callback_generation,
                callback_scope,
                error,
            )
        )
        self._v2_retain_cloud_worker(worker)
        self._v2_cloud_snapshot_worker = worker
        worker.start()
        return True

    def _v2_flow_page_request_is_current(
        self,
        worker,
        request_state,
        request_epoch: int,
        request_cursor: str,
        expected_query_hash: str,
        generation: int,
        scope,
    ) -> bool:
        """Admit only the exact ordinary/query continuation that owns the UI."""

        if self.__dict__.get("_v2_cloud_snapshot_worker") is not worker:
            return False
        if self.__dict__.get("_v2_cloud_authority_state") is not request_state:
            return False
        if int(self.__dict__.get("_v2_cloud_transport_epoch") or 0) != int(
            request_epoch
        ):
            return False
        if str(self.__dict__.get("_v2_cloud_flow_pending_cursor") or "") != str(
            request_cursor or ""
        ):
            return False
        if not request_state.is_current(scope, generation):
            return False
        if getattr(self, "_v2_view_mode", None) != ViewMode.FLOW:
            return False
        if _cloud_scope_identity(scope) != _cloud_scope_identity(
            self._v2_cloud_scope_for_mode(ViewMode.FLOW)
        ):
            return False
        current_query_hash = str(
            getattr(self.__dict__.get("_v2_cloud_snapshot"), "query_hash", "") or ""
        )
        return current_query_hash == str(expected_query_hash or "")

    def _v2_on_flow_page_request_loaded(
        self,
        worker,
        request_state,
        request_epoch: int,
        request_cursor: str,
        expected_query_hash: str,
        generation: int,
        scope,
        page,
    ) -> None:
        if not self._v2_flow_page_request_is_current(
            worker,
            request_state,
            request_epoch,
            request_cursor,
            expected_query_hash,
            generation,
            scope,
        ):
            return
        self._v2_on_authoritative_view_loaded(generation, scope, page)

    def _v2_on_flow_page_request_failed(
        self,
        worker,
        request_state,
        request_epoch: int,
        request_cursor: str,
        expected_query_hash: str,
        generation: int,
        scope,
        error,
    ) -> None:
        if not self._v2_flow_page_request_is_current(
            worker,
            request_state,
            request_epoch,
            request_cursor,
            expected_query_hash,
            generation,
            scope,
        ):
            return
        if expected_query_hash:
            self._v2_on_flow_query_continuation_failed(
                worker,
                generation,
                scope,
                error,
            )
            return
        self._v2_on_authoritative_view_failed(generation, scope, error)

    def _v2_require_complete_flow(self, action) -> bool:
        """Defer value-enumerating UI until all FLOW filter candidates exist."""

        if getattr(self, "_v2_view_mode", None) != ViewMode.FLOW:
            return False
        loading_scope = self.__dict__.get("_v2_cloud_loading_scope")
        if self._v2_flow_base_is_complete() and (
            loading_scope is None or self._v2_flow_refresh_has_readable_base()
        ):
            return False
        self._v2_cloud_flow_complete_action = action if callable(action) else None
        self._v2_set_data_state_banner(
            t("status.cloud.loading_complete_flow"),
            tone="loading",
        )
        if loading_scope is not None:
            return True
        worker = self.__dict__.get("_v2_cloud_flow_prefetch_worker")
        if worker is None or not worker.isRunning():
            scope = self.__dict__.get("_v2_cloud_flow_scope")
            state = self.__dict__.get("_v2_cloud_authority_state")
            base = self.__dict__.get("_v2_cloud_flow_base_snapshot")
            generation = state.current_generation(scope) if state is not None else None
            if not (
                scope is not None
                and base is not None
                and generation is not None
                and self._v2_start_flow_prefetch(scope, generation, base)
            ):
                self._v2_cloud_flow_complete_action = None
                self._v2_set_data_state_banner(
                    t("status.cloud.flow_cache_failed"),
                    tone="warning",
                )
        return True

    def _v2_run_flow_complete_action(self) -> None:
        action = self.__dict__.get("_v2_cloud_flow_complete_action")
        self._v2_cloud_flow_complete_action = None
        if callable(action):
            from PyQt6.QtCore import QTimer

            QTimer.singleShot(0, action)

    def _v2_show_grid_header_menu(self, *args, **kwargs) -> None:
        super()._v2_show_grid_header_menu(*args, **kwargs)

    def show_search_dialog(self) -> None:
        super().show_search_dialog()

    def _v2_flow_base_is_complete(self) -> bool:
        rows = self.__dict__.get("_v2_cloud_flow_base_rows") or ()
        total = int(self.__dict__.get("_v2_cloud_flow_base_total_count") or 0)
        return (
            getattr(self, "_v2_view_mode", None) == ViewMode.FLOW
            and self.__dict__.get("_v2_cloud_flow_base_snapshot") is not None
            and not self.__dict__.get("_v2_cloud_flow_base_next_cursor")
            and len(rows) == total
            and bool(self.__dict__.get("_v2_cloud_flow_base_verified_complete"))
        )

    def _v2_request_flow_query(
        self,
        *,
        search: str = "",
        search_dialog=None,
        header_filters=None,
    ) -> bool:
        if getattr(self, "_v2_view_mode", None) != ViewMode.FLOW:
            return False
        if self.__dict__.get("_v2_cloud_loading_scope") is not None:
            # A mandatory SSE/revision reread owns this scope.  A query against
            # the older first page must never cancel that replacement worker.
            return False
        if self._v2_flow_base_is_complete():
            return False
        from costflow.services.grid_filter_sort import (
            serialize_header_filters,
            serialize_header_sorts,
        )

        if header_filters is None:
            compile_filters = getattr(self, "_v2_flow_server_query_filters", None)
            query_filters = (
                compile_filters()
                if callable(compile_filters)
                else (getattr(self, "_v2_grid_header_filters", {}) or {})
            )
            if query_filters is None:
                return False
        else:
            query_filters = header_filters
        query = {
            "filters": serialize_header_filters(query_filters),
            "sorts": serialize_header_sorts(
                getattr(self, "_v2_grid_header_sorts", {}) or {}
            ),
            "search": str(search or ""),
        }
        if not query["filters"] and not query["sorts"] and not query["search"]:
            return self._v2_restore_flow_base_page()
        base = self.__dict__.get("_v2_cloud_flow_base_snapshot")
        state = self.__dict__.get("_v2_cloud_authority_state")
        runtime = self._v2_cloud_runtime_instance()
        scope = self.__dict__.get("_v2_cloud_flow_scope")
        if base is None or state is None or runtime is None or scope is None:
            return False
        canonical_query = _canonical_flow_query_request(query)
        token = _flow_query_request_cursor(canonical_query)
        expected_query_hash = _flow_query_hash(canonical_query)
        prior = self.__dict__.get("_v2_cloud_snapshot_worker")
        if prior is not None and prior.isRunning():
            prior.cancel()
        # Queries for one scope can overlap while a cancelled worker's Qt
        # terminal signal is already queued.  Give every query a fresh state
        # generation so the superseded worker cannot publish into the shared
        # authority cache even before its UI callback is examined.
        generation = state.begin(scope)
        self._v2_cloud_flow_generation = generation
        transport_epoch = int(self.__dict__.get("_v2_cloud_transport_epoch") or 0)
        self._v2_cloud_flow_pending_query_cursor = token
        self._v2_cloud_flow_pending_query_hash = expected_query_hash
        self._v2_cloud_flow_pending_cursor = ""
        self._v2_cloud_flow_pending_action = None
        self._v2_cloud_flow_load_all = False
        self._v2_cloud_flow_search_dialog = search_dialog
        self._v2_cloud_flow_search_query = str(search or "")
        self._v2_clear_flow_prefetch_progress_banner()
        worker = CloudSnapshotWorker(
            state=state,
            runtime=runtime,
            scope=scope,
            generation=generation,
            cursor=token,
            expected_revision=str(getattr(base, "revision", "") or ""),
            expected_logical_hash=str(
                self.__dict__.get("_v2_cloud_flow_base_logical_hash") or ""
            ),
            query_first_page=True,
            expected_event_sequence=int(getattr(base, "event_sequence", 0) or 0),
            parent=self,
        )
        worker.loaded.connect(
            lambda callback_generation, callback_scope, snapshot,
            request_worker=worker,
            request_state=state,
            request_epoch=transport_epoch,
            request_token=token,
            request_hash=expected_query_hash: self._v2_on_flow_query_request_loaded(
                request_worker,
                request_state,
                request_epoch,
                request_token,
                request_hash,
                callback_generation,
                callback_scope,
                snapshot,
            )
        )
        worker.failed.connect(
            lambda callback_generation, callback_scope, error,
            request_worker=worker,
            request_state=state,
            request_epoch=transport_epoch,
            request_token=token,
            request_hash=expected_query_hash: self._v2_on_flow_query_request_failed(
                request_worker,
                request_state,
                request_epoch,
                request_token,
                request_hash,
                callback_generation,
                callback_scope,
                error,
            )
        )
        self._v2_retain_cloud_worker(worker)
        self._v2_cloud_snapshot_worker = worker
        worker.start()
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(t("status.cloud.loading_complete_flow"))
            hint.setStyleSheet("color: #b06000; font-weight: bold;")
        return True

    def _v2_prepare_search_rows(self, query: str, dialog) -> bool:
        """Never report a local-page miss as an authoritative FLOW miss."""

        if not self._v2_cloud_authority_active():
            return False
        if getattr(self, "_v2_view_mode", None) != ViewMode.FLOW:
            return False
        if self._v2_flow_base_is_complete():
            # A background fill can finish while a server-query subset owns
            # the grid.  A new search must scan the verified full base, not
            # that stale subset.
            if (
                self.__dict__.get("_v2_cloud_flow_query_hash")
                or self.__dict__.get("_v2_cloud_flow_pending_query_hash")
            ):
                if not self._v2_restore_complete_flow_base_for_local_action():
                    # A concurrent SSE/revision refresh owns the surface.  Keep
                    # SearchDialog pending instead of scanning the stale query
                    # subset or reporting a local false miss.
                    self._v2_cloud_flow_search_dialog = dialog
                    self._v2_cloud_flow_search_query = str(query or "")
                    self._v2_cloud_flow_deferred_search_dialog = dialog
                    self._v2_cloud_flow_deferred_search_query = str(query or "")
                    return True
                reapply = getattr(self, "_v2_apply_cloud_filters_locally", None)
                if callable(reapply):
                    reapply(only_if_active=True)
            return False
        # Free-text search is defined over the displayed cells.  Several cells
        # are localized/derived (for example split-row labels and attachment
        # counts), so a language-neutral SQL LIKE query cannot be proven
        # equivalent.  Wait for the verified complete cache, then run the exact
        # same local display search used after loading; never turn a server-side
        # semantic mismatch into a false "no matches" result.
        self._v2_cloud_flow_search_dialog = dialog
        self._v2_cloud_flow_search_query = str(query or "")
        if self.__dict__.get("_v2_cloud_loading_scope") is not None:
            self._v2_cloud_flow_deferred_search_dialog = dialog
            self._v2_cloud_flow_deferred_search_query = str(query or "")
            return True
        prefetch = self.__dict__.get("_v2_cloud_flow_prefetch_worker")
        if prefetch is None or not prefetch.isRunning():
            scope = self.__dict__.get("_v2_cloud_flow_scope")
            state = self.__dict__.get("_v2_cloud_authority_state")
            base = self.__dict__.get("_v2_cloud_flow_base_snapshot")
            generation = state.current_generation(scope) if state is not None else None
            started = bool(
                scope is not None
                and base is not None
                and generation is not None
                and self._v2_start_flow_prefetch(scope, generation, base)
            )
            if not started:
                from PyQt6.QtCore import QTimer

                QTimer.singleShot(
                    0,
                    lambda: self._v2_finish_flow_query_search_failure(
                        t("status.cloud.flow_query_unavailable")
                    ),
                )
        return True

    def _v2_flow_query_request_is_current(
        self,
        worker,
        request_state,
        request_epoch: int,
        request_token: str,
        expected_query_hash: str,
        generation: int,
        scope,
    ) -> bool:
        """Admit a query terminal only while that exact request owns the UI."""

        if self.__dict__.get("_v2_cloud_snapshot_worker") is not worker:
            return False
        if self.__dict__.get("_v2_cloud_authority_state") is not request_state:
            return False
        if int(self.__dict__.get("_v2_cloud_transport_epoch") or 0) != int(
            request_epoch
        ):
            return False
        if str(self.__dict__.get("_v2_cloud_flow_pending_query_cursor") or "") != str(
            request_token or ""
        ):
            return False
        if str(self.__dict__.get("_v2_cloud_flow_pending_query_hash") or "") != str(
            expected_query_hash or ""
        ):
            return False
        if not request_state.is_current(scope, generation):
            return False
        if getattr(self, "_v2_view_mode", None) != ViewMode.FLOW:
            return False
        return _cloud_scope_identity(scope) == _cloud_scope_identity(
            self._v2_cloud_scope_for_mode(ViewMode.FLOW)
        )

    def _v2_on_flow_query_request_loaded(
        self,
        worker,
        request_state,
        request_epoch: int,
        request_token: str,
        expected_query_hash: str,
        generation: int,
        scope,
        snapshot,
    ) -> None:
        if not self._v2_flow_query_request_is_current(
            worker,
            request_state,
            request_epoch,
            request_token,
            expected_query_hash,
            generation,
            scope,
        ):
            return
        self._v2_on_authoritative_view_loaded(generation, scope, snapshot)

    def _v2_on_flow_query_request_failed(
        self,
        worker,
        request_state,
        request_epoch: int,
        request_token: str,
        expected_query_hash: str,
        generation: int,
        scope,
        error,
    ) -> None:
        if not self._v2_flow_query_request_is_current(
            worker,
            request_state,
            request_epoch,
            request_token,
            expected_query_hash,
            generation,
            scope,
        ):
            return
        if (
            not _flow_query_failure_requires_fail_closed(error)
            and self._v2_finish_flow_query_from_complete_base()
        ):
            return
        message = _ui_error_message(
            "status.cloud.flow_query_unavailable",
            error,
            context="cloud_authority.flow_query_request",
        )
        self._v2_finish_flow_query_search_failure(message)
        if self.__dict__.get("_v2_cloud_snapshot_worker") is worker:
            self._v2_cloud_snapshot_worker = None
        if _flow_query_failure_requires_fail_closed(error):
            # A conclusive authentication/permission denial or an invalid
            # candidate invalidates the visible authority.  Never downgrade it
            # into a successful restore merely because base prefetch completed.
            self._v2_on_authoritative_view_failed(generation, scope, error)
            return
        # The query candidate failed, not the already verified base page.  Keep
        # that page visible and read-only, make the failure explicit, and allow
        # SearchDialog/header filters to retry immediately.
        self._v2_cloud_loading_scope = None
        self._v2_cloud_page_unavailable_reason = dict(
            getattr(message, "error_state", {}) or {}
        ) or {"message_key": "status.cloud.flow_query_unavailable"}
        self._v2_update_transient_read_only_state()

    def _v2_on_flow_query_continuation_failed(
        self,
        worker,
        generation: int,
        scope,
        error,
    ) -> None:
        """Finish a multi-page query without scanning its partial first page."""

        if (
            not _flow_query_failure_requires_fail_closed(error)
            and self._v2_finish_flow_query_from_complete_base()
        ):
            return
        message = _ui_error_message(
            "status.cloud.flow_query_unavailable",
            error,
            context="cloud_authority.flow_query_continuation",
        )
        self._v2_finish_flow_query_search_failure(message)
        if self.__dict__.get("_v2_cloud_snapshot_worker") is worker:
            self._v2_cloud_snapshot_worker = None
        if _flow_query_failure_requires_fail_closed(error):
            self._v2_on_authoritative_view_failed(generation, scope, error)
            return
        self._v2_cloud_flow_pending_cursor = ""
        self._v2_cloud_flow_load_all = False
        self._v2_cloud_flow_pending_action = None
        self._v2_restore_flow_base_page()
        self._v2_cloud_page_unavailable_reason = dict(
            getattr(message, "error_state", {}) or {}
        ) or {"message_key": "status.cloud.flow_query_unavailable"}
        self._v2_update_transient_read_only_state()

    def _v2_retire_flow_query_for_authority_failure(self, error) -> None:
        """Terminate pending query UI before a prefetch failure closes authority."""

        message = _ui_error_message(
            "status.cloud.flow_query_unavailable",
            error,
            context="cloud_authority.flow_prefetch_authority_failure",
        )
        self._v2_finish_flow_query_search_failure(message)
        worker = self.__dict__.get("_v2_cloud_snapshot_worker")
        if worker is not None:
            cancel = getattr(worker, "cancel", None)
            if callable(cancel):
                cancel()
        self._v2_cloud_snapshot_worker = None

    def _v2_defer_flow_search_for_reload(self) -> None:
        """Preserve a pending free-text search across one mandatory reread."""

        dialog = self.__dict__.get("_v2_cloud_flow_search_dialog")
        search = str(self.__dict__.get("_v2_cloud_flow_search_query") or "")
        if dialog is not None and search:
            dialog._authoritative_search_ready_query = ""
            self._v2_cloud_flow_deferred_search_dialog = dialog
            self._v2_cloud_flow_deferred_search_query = search
        self._v2_cloud_flow_search_dialog = None
        self._v2_cloud_flow_search_query = ""
        self._v2_cloud_flow_pending_query_cursor = ""
        self._v2_cloud_flow_pending_query_hash = ""
        self._v2_cloud_flow_pending_cursor = ""
        self._v2_cloud_flow_pending_action = None
        self._v2_cloud_flow_load_all = False

    def _v2_resume_deferred_flow_search(self) -> bool:
        """Resume a deferred search only against the replacement authority."""

        dialog = self.__dict__.get("_v2_cloud_flow_deferred_search_dialog")
        search = str(
            self.__dict__.get("_v2_cloud_flow_deferred_search_query") or ""
        )
        if dialog is None or not search:
            return False
        self._v2_cloud_flow_deferred_search_dialog = None
        self._v2_cloud_flow_deferred_search_query = ""
        self._v2_cloud_flow_search_dialog = dialog
        self._v2_cloud_flow_search_query = search
        if self._v2_flow_base_is_complete():
            from PyQt6.QtCore import QTimer

            self._v2_cloud_flow_search_dialog = None
            self._v2_cloud_flow_search_query = ""
            dialog._authoritative_search_ready_query = search
            QTimer.singleShot(0, dialog.search_all)
            return True
        # Free-text display semantics require the complete verified cache.
        # ``_v2_prepare_search_rows`` starts/reuses that fill and owns failure.
        self._v2_prepare_search_rows(search, dialog)
        return True

    def _v2_finish_flow_query_search_failure(self, message: str | None = None) -> None:
        """Make a failed authoritative FLOW search explicit and retryable."""

        dialog = self.__dict__.get("_v2_cloud_flow_search_dialog") or self.__dict__.get(
            "_v2_cloud_flow_deferred_search_dialog"
        )
        search = str(
            self.__dict__.get("_v2_cloud_flow_search_query")
            or self.__dict__.get("_v2_cloud_flow_deferred_search_query")
            or ""
        )
        self._v2_cloud_flow_pending_query_cursor = ""
        self._v2_cloud_flow_pending_query_hash = ""
        self._v2_cloud_flow_pending_cursor = ""
        self._v2_cloud_flow_pending_action = None
        self._v2_cloud_flow_load_all = False
        self._v2_cloud_flow_search_dialog = None
        self._v2_cloud_flow_search_query = ""
        self._v2_cloud_flow_deferred_search_dialog = None
        self._v2_cloud_flow_deferred_search_query = ""
        if dialog is None or not search:
            return
        dialog._authoritative_search_ready_query = ""
        dialog.matches = []
        dialog.match_index = -1
        results = getattr(dialog, "lst_results", None)
        if results is not None:
            results.clear()
            results.addItem(message or t("status.cloud.flow_query_unavailable"))
        query_input = getattr(dialog, "txt_query", None)
        if query_input is not None:
            query_input.setEnabled(True)
        search_button = getattr(dialog, "btn_search", None)
        if search_button is not None:
            search_button.setEnabled(True)

    def _v2_finish_flow_query_from_complete_base(self) -> bool:
        """Finish a late failed query from the now-complete verified base."""

        if not self._v2_flow_base_is_complete():
            return False
        if not self._v2_restore_complete_flow_base_for_local_action():
            return False
        reapply = getattr(self, "_v2_apply_cloud_filters_locally", None)
        if callable(reapply):
            reapply(only_if_active=True)
        return True

    def _v2_restore_complete_flow_base_for_local_action(self) -> bool:
        """Retire a query subset and expose the verified full FLOW base."""

        if not self._v2_flow_base_is_complete():
            return False
        return self._v2_restore_flow_base_page()

    def _v2_flow_refresh_has_readable_base(self) -> bool:
        """Keep locally verified rows readable while refreshing the identical scope."""
        loading = self.__dict__.get("_v2_cloud_loading_scope")
        if loading is None or not self._v2_flow_base_is_complete():
            return False
        identity = _cloud_scope_identity(loading)
        base = self.__dict__.get("_v2_cloud_flow_base_snapshot")
        current = self.__dict__.get("_v2_cloud_snapshot")
        return all(identity[:4]) and (
            identity == _cloud_scope_identity(getattr(base, "scope", None))
            == _cloud_scope_identity(getattr(current, "scope", None))
            == _cloud_scope_identity(self._v2_cloud_scope_for_mode(ViewMode.FLOW))
        )

    def _v2_restore_flow_base_page(self) -> bool:
        refreshing = self.__dict__.get("_v2_cloud_loading_scope") is not None
        if refreshing and not self._v2_flow_refresh_has_readable_base():
            return False
        base = self.__dict__.get("_v2_cloud_flow_base_snapshot")
        scope = self.__dict__.get("_v2_cloud_flow_scope")
        state = self.__dict__.get("_v2_cloud_authority_state")
        generation = int(self.__dict__.get("_v2_cloud_flow_generation") or 0)
        if (
            base is None
            or scope is None
            or state is None
            or not state.is_current(scope, generation)
        ):
            return False
        dialog = self.__dict__.get("_v2_cloud_flow_search_dialog")
        search = str(self.__dict__.get("_v2_cloud_flow_search_query") or "")
        current = self.__dict__.get("_v2_cloud_snapshot")
        retiring_query = bool(
            self.__dict__.get("_v2_cloud_flow_query_hash")
            or self.__dict__.get("_v2_cloud_flow_pending_query_hash")
            or str(getattr(current, "query_hash", "") or "")
        )
        if retiring_query and not refreshing:
            worker = self.__dict__.get("_v2_cloud_snapshot_worker")
            if worker is not None:
                cancel = getattr(worker, "cancel", None)
                if callable(cancel):
                    cancel()
            # Cancellation cannot retract an already queued Qt terminal. Move
            # authority generation before restoring the base so every prior
            # query first/continuation callback is unconditionally stale.
            generation = state.begin(scope)
            self._v2_cloud_flow_generation = generation
            self._v2_cloud_snapshot_worker = None
        self._v2_cloud_flow_pending_cursor = ""
        self._v2_cloud_flow_pending_query_cursor = ""
        self._v2_cloud_flow_pending_query_hash = ""
        self._v2_cloud_flow_pending_action = None
        self._v2_cloud_flow_load_all = False
        # A presentation-only restore must leave the replacement worker and its
        # authority generation in charge of publishing the next revision.
        if not refreshing:
            state.restore(scope, base, generation=generation)
        rows, flat_layout = self._v2_cloud_grid_rows(base, ViewMode.FLOW)
        display, footer = self._v2_cloud_financial_binding(base, ViewMode.FLOW, rows)
        display_rows, display_flat_layout = self._v2_cloud_local_display_rows(
            rows,
            ViewMode.FLOW,
            flat_layout,
            complete=not bool(
                getattr(base, "has_more", False)
                or getattr(base, "next_cursor", "")
            ),
        )
        self._v2_set_cloud_flow_presentation_source(
            rows,
            complete=not bool(
                getattr(base, "has_more", False)
                or getattr(base, "next_cursor", "")
            ),
            flat_layout=flat_layout,
        )
        self._v2_bind_download_scope(self._v2_dyn_grid, base, complete=self._v2_snapshot_is_locally_complete(base))
        self._v2_dyn_grid.apply_authoritative_rows(
            rows=display_rows,
            mode=ViewMode.FLOW,
            hidden_keys=getattr(self, "_v2_hidden_keys", set()),
            flat_layout=display_flat_layout,
            footer=footer,
        )
        self._v2_cloud_snapshot = base
        self._v2_base_grid_rows = list(rows)
        self._v2_cloud_financial_display = display
        self._v2_cloud_flow_query_hash = ""
        self._v2_cloud_flow_pending_query_hash = ""
        self._v2_cloud_flow_next_cursor = str(
            self.__dict__.get("_v2_cloud_flow_base_next_cursor") or ""
        )
        self._v2_cloud_flow_logical_hash = str(
            self.__dict__.get("_v2_cloud_flow_base_logical_hash") or ""
        )
        self._v2_cloud_flow_total_count = int(
            self.__dict__.get("_v2_cloud_flow_base_total_count") or len(rows)
        )
        self._v2_publish_cloud_financial_surfaces(display)
        self._v2_update_header_markers()
        self._v2_update_filter_status_label()
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(
                t("status.cloud.authoritative_rows").format(
                    view=t("view.flow"),
                    loaded=len(rows),
                    total=self._v2_cloud_flow_total_count,
                )
            )
            hint.setStyleSheet("color: #107c41; font-weight: bold;")
        if dialog is not None and search:
            from PyQt6.QtCore import QTimer

            self._v2_cloud_flow_search_dialog = None
            self._v2_cloud_flow_search_query = ""
            dialog._authoritative_search_ready_query = search
            QTimer.singleShot(0, dialog.search_all)
        return True

    def _v2_set_cloud_view_footer_status(self, message_key: str) -> None:
        """Describe this view without claiming that source data was recaptured."""
        self._v2_cloud_view_footer_message_key = message_key
        if self.__dict__.get("_v2_refresh_overall_ui_state"):
            # The existing source-refresh lifecycle owns its progress/failures.
            return
        label = getattr(self, "lbl_excel_status", None)
        if label is not None:
            text = t(message_key)
            if getattr(getattr(self, "_v2_cloud_runtime", None), "business_record_update_deferred", False) is True:
                text += " · " + t("status.cloud.business_records_update_deferred")
            label.setText(text)
            label.setToolTip("")
            label.setStyleSheet("")

    def _v2_request_authoritative_view(
        self,
        mode: ViewMode | None = None,
        *,
        preserve_verified_surface: bool = False,
        expected_project_root: str = "",
        restore_cached_surface: bool = True,
        _retained_recovery_preview=None,
    ) -> bool:
        mode = mode or getattr(self, "_v2_view_mode", None)
        runtime = self._v2_cloud_runtime_instance()
        grid = getattr(self, "_v2_dyn_grid", None)
        if runtime is None or grid is None or mode is None:
            return False
        if self._v2_follow_project_owner_scope(mode):
            if grid.grid_model()._mode != mode:
                # A pending edit/history can defer the new view's read. Its
                # heading must never label the previous view's business rows.
                # Keep pending commands and the verified per-scope cache;
                # only remove the unrelated displayed surface while waiting.
                self._v2_publish_cloud_empty_state(
                    mode, t("status.cloud.pending_write_readonly")
                    if _project_owner_history_pending(self)
                    else t("status.cloud.loading_snapshot"),
                    tone="warning" if _project_owner_history_pending(self) else "loading",
                )
            return True
        if mode != ViewMode.METRICS:
            self.__dict__.pop("_v2_pending_metrics_scope", None)
        elif self.__dict__.get("_v2_metrics_scope_pids") == set():
            self._v2_retire_authoritative_view_request()
            self._v2_publish_cloud_empty_state(
                mode, t("scope.verified_project_empty.message"), tone="empty")
            widget = getattr(self, "_v2_metrics_widget", None)
            stack = getattr(self, "_v2_center_stack", None)
            if widget is not None and stack is not None:
                stack.setCurrentWidget(widget)
            return True
        state = self.__dict__.get("_v2_cloud_authority_state")
        if state is None:
            state = CloudAuthorityState()
            self._v2_cloud_authority_state = state
        scope = self._v2_cloud_scope_for_mode(mode)
        self._v2_cancel_flow_prefetch()
        prior = self.__dict__.get("_v2_cloud_snapshot_worker")
        if prior is not None:
            prior_generation = int(getattr(prior, "_generation", 0) or 0)
            loading_scope = self.__dict__.get("_v2_cloud_loading_scope")
            if (
                prior_generation > 0 and not expected_project_root
                and not bool(getattr(prior, "_cached_only", False))
                and _cloud_scope_identity(loading_scope) == _cloud_scope_identity(scope)
                and state.is_current(scope, prior_generation)
            ):
                # An own SSE signal can start this read before its HTTP ACK.
                # Bind a subsequently verified ACK to that retained read too;
                # otherwise a normal publication wait discards the edit proof.
                if (self.__dict__.get("_v2_cloud_leaf_edit_acks")
                        and self.__dict__.get("_v2_cloud_leaf_edit_binding") == self._v2_leaf_edit_binding()
                        and _cloud_scope_identity(scope) == self._v2_leaf_edit_binding()[-1]):
                    self._v2_cloud_leaf_edit_refresh_generation = prior_generation
                return True
            if prior.isRunning():
                prior.cancel()
        preload = self.__dict__.get("_v2_project_preload_worker")
        if preload is not None:
            preload.cancel()
        self._v2_project_preload_worker = None
        self._v2_project_preload_state = {"state": "loading"}
        listener_scope = self.__dict__.get("_v2_cloud_change_scope")
        if listener_scope is not None and _cloud_scope_identity(
            listener_scope
        ) != _cloud_scope_identity(scope):
            self._v2_cancel_cloud_change_listener()
        generation = state.begin(scope)
        self._v2_cloud_incremental_installation = ({
            "generation": generation, "scope": _cloud_scope_identity(scope), "root": expected_project_root,
            "grid": grid, "context": _capture_cloud_grid_context(self, mode, candidate_fallback=False).identity,
        } if expected_project_root else None)
        self._v2_cloud_project_repair_token = None
        cached_snapshot = state.current(scope)
        if (self.__dict__.get("_v2_cloud_leaf_edit_binding") != self._v2_leaf_edit_binding()
                or _cloud_scope_identity(scope) != self._v2_leaf_edit_binding()[-1]):
            self._v2_cloud_leaf_edit_acks = {}
        if (self.__dict__.get("_v2_cloud_leaf_edit_acks")
                and self.__dict__.get("_v2_cloud_leaf_edit_binding") == self._v2_leaf_edit_binding()
                and _cloud_scope_identity(scope) == self._v2_leaf_edit_binding()[-1]):
            self._v2_cloud_leaf_edit_refresh_generation = generation
        displayed_snapshot = self.__dict__.get("_v2_cloud_snapshot")
        restore_cached_scope = (
            restore_cached_surface and cached_snapshot is not None
            and _cloud_scope_identity(getattr(cached_snapshot, "scope", None))
            == _cloud_scope_identity(scope)
            and _cloud_scope_identity(getattr(displayed_snapshot, "scope", None))
            != _cloud_scope_identity(scope)
        )
        repaint_state = None
        if mode == ViewMode.FLOW:
            captured = _capture_cloud_grid_repaint_state(grid)
            pending = self.__dict__.get("_v2_cloud_pending_repaint_state")
            if not captured["identity_candidates"] and isinstance(pending, dict):
                captured = dict(pending)
            repaint_state = {
                "generation": generation,
                "scope": _cloud_scope_identity(scope),
                **captured,
            }
        elif mode == ViewMode.COST_CODE:
            # Keep presentation only within the identical verified read scope.
            pending = self.__dict__.get("_v2_cloud_pending_repaint_state")
            if (_cloud_scope_identity(getattr(displayed_snapshot, "scope", None))
                    == _cloud_scope_identity(scope)):
                captured = _capture_cloud_grid_repaint_state(grid)
            elif isinstance(pending, dict) and pending.get("scope") == _cloud_scope_identity(scope):
                captured = pending
            else:
                captured = None
            if captured is not None:
                repaint_state = {**captured, "generation": generation, "scope": _cloud_scope_identity(scope)}
        self._v2_cloud_repaint_state = repaint_state
        preview_snapshot = None
        if restore_cached_scope and mode == ViewMode.FLOW:
            # The worker can show this exact verified snapshot read-only while
            # checking freshness, without rebuilding its Grid on the GUI thread.
            preview_snapshot = cached_snapshot
            restore_cached_scope = False
        if restore_cached_scope:
            # A normal view switch may revisit a scope whose exact revision and
            # content hash were already verified in this session. Repaint that
            # target scope immediately while the worker performs the cheap
            # online manifest check; never leave another view's rows visible.
            self._v2_on_authoritative_view_loaded(
                generation,
                scope,
                cached_snapshot,
                local_repaint=True,
            )
        # Keep an already verified same-scope surface while checking freshness.
        # The loading scope fences edits; a failed read retains it read-only.
        # A response never becomes business data until fully validated.
        self._v2_cloud_loading_scope = scope
        self._v2_update_cloud_grid_editability()
        current_snapshot = self.__dict__.get("_v2_cloud_snapshot")
        preserve_ack_surface = (
            current_snapshot is not None
            and _cloud_scope_identity(getattr(current_snapshot, "scope", None))
            == _cloud_scope_identity(scope)
            and (
                bool(preserve_verified_surface)
                or _snapshot_has_complete_last_known_view(current_snapshot)
            )
        )
        preserve_verified_surface = (
            restore_cached_scope
            or preserve_ack_surface
            or str(
                self.__dict__.get(
                    "_v2_preserve_verified_surface_for_preference_view"
                )
                or ""
            )
            == mode.value
            and current_snapshot is not None
            and _cloud_scope_identity(getattr(current_snapshot, "scope", None))
            == _cloud_scope_identity(scope)
        )
        resume_load_all = bool(
            mode == ViewMode.FLOW
            and self.__dict__.get("_v2_cloud_flow_resume_load_all")
        )
        resume_action = self.__dict__.get("_v2_cloud_flow_resume_action")
        self._v2_set_cloud_view_footer_status("status.cloud.loading_snapshot")
        if not preserve_verified_surface:
            self._v2_cloud_snapshot_state_descriptor = {
                "state": "loading",
                "missing_requirements": (),
            }
            self._v2_publish_cloud_empty_state(
                mode,
                t("status.cloud.loading_snapshot"),
                tone="loading",
            )
        if mode == ViewMode.FLOW:
            self._v2_cloud_flow_scope = scope
            self._v2_cloud_flow_generation = generation
            self._v2_cloud_flow_resume_load_all = resume_load_all
            self._v2_cloud_flow_resume_action = resume_action
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None and not preserve_verified_surface:
            hint.setText(t("status.cloud.loading_snapshot"))
            hint.setStyleSheet("color: #b06000; font-weight: bold;")
        prepare = None
        if mode == ViewMode.FLOW or mode in _PREPARED_FACT_GRID_MODES:
            context = _capture_cloud_grid_context(
                self, mode, hidden_keys=self._v2_hidden_keys_for_mode(mode), candidate_fallback=False,
            )
            prepare = partial(_prepare_cloud_grid, context, search_store=getattr(runtime, "_cache", None))
        self._v2_cloud_prepared_grid = None
        # Only a recovery timer can supply the exact already-displayed preview.
        # It skips the optional display read, not the authoritative load below.
        skip_last_known_preview = (
            _retained_recovery_preview is not None
            and not expected_project_root
            and preserve_verified_surface
            and self._v2_has_retained_flow_recovery_preview(scope, _retained_recovery_preview)
        )
        worker = CloudSnapshotWorker(
            state=state,
            runtime=runtime,
            scope=scope,
            generation=generation,
            prepare_snapshot=prepare,
            preview_snapshot=preview_snapshot,
            **({"grouped_flow_preview": True} if mode == ViewMode.FLOW and context.group_by_cost_code
               and callable(getattr(runtime, "load_grouped_flow_preview", None)) else {}),
            **({"skip_last_known_preview": True} if skip_last_known_preview else {}),
            **({"expected_project_root": expected_project_root} if expected_project_root else {}),
            parent=self,
        )
        load_progress = getattr(worker, "load_progress", None)
        if load_progress is not None:
            load_progress.connect(self._v2_on_snapshot_load_progress)
        worker.prepared.connect(self._v2_on_cloud_grid_prepared)
        self._v2_manual_remark_read_serial = int(self.__dict__.get("_v2_manual_remark_read_serial") or 0) + 1
        read_token = (self._v2_manual_remark_read_serial, generation, _cloud_scope_identity(scope),
                      self.__dict__.get("_v2_cloud_transport_epoch"))
        worker.loaded.connect(lambda g, sc, snap, token=read_token:
            self._v2_manual_remark_read_loaded(g, sc, snap, token))
        worker.last_known.connect(self._v2_on_last_known_view_loaded)
        worker.failed.connect(self._v2_on_authoritative_view_failed)
        preparation = getattr(worker, "project_preparation", None)
        if preparation is not None:
            preparation.connect(self._v2_on_project_preparation)
            self._v2_project_preload_worker = worker
        self._v2_retain_cloud_worker(worker)
        self._v2_cloud_snapshot_worker = worker
        worker.start()
        return True

    def _v2_on_snapshot_load_progress(self, generation, scope, result) -> None:
        state = self.__dict__.get("_v2_cloud_authority_state")
        mode = getattr(self, "_v2_view_mode", None)
        if (state is None or not state.is_current(scope, generation) or mode is None
                or _cloud_scope_identity(scope) != _cloud_scope_identity(self._v2_cloud_scope_for_mode(mode))
                or self.__dict__.get("_v2_cloud_loading_scope") is None):
            return
        displayed = self.__dict__.get("_v2_cloud_snapshot")
        if (displayed is not None
                and _cloud_scope_identity(displayed.scope) == _cloud_scope_identity(scope)
                and _snapshot_has_complete_last_known_view(displayed)):
            return  # This transfer is in the background while the complete table is usable.
        from costflow.services.i18n import current_language

        english = current_language().startswith("en")
        stage = result.get("stage")
        received, total = max(0, int(result.get("received", 0))), max(0, int(result.get("total", 0)))
        value = None
        if stage == "download":
            if total and received <= total:
                percent = min(99, received * 100 // total)
                message = (f"Downloading latest cloud data: {percent}% ({received:,}/{total:,} bytes); verification pending"
                           if english else f"正在下载最新云端数据：{percent}%（{received:,}/{total:,} 字节），尚待核验")
                value = (percent, 100)
            else:
                message = (f"Downloading latest cloud data: {received:,} bytes received; total unknown"
                           if english else f"正在下载最新云端数据：已接收 {received:,} 字节，总大小未知")
        elif stage == "verify":
            message = "Download received; verifying cloud revision and content" if english else "数据已接收，正在核验云端版本与内容"
        elif stage == "prepare":
            message = "Cloud data verified; preparing the current view" if english else "云端数据已核验，正在准备当前视图"
        else:
            message = "Requesting latest cloud data; waiting for server response" if english else "正在请求最新云端数据，等待服务器响应"
        self._v2_set_data_state_banner(message, tone="loading", progress_value=value)

    def _v2_on_project_preparation(self, generation, scope, source, result) -> None:
        state = self.__dict__.get("_v2_cloud_authority_state")
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        if (state is None or not state.is_current(scope, generation)
                or _cloud_scope_identity(scope) != _cloud_scope_identity(getattr(snapshot, "scope", None))
                or source != getattr(snapshot, "source_manifest", None)):
            return
        self._v2_project_preload_state = dict(result)
        hint = getattr(self, "lbl_table_hint", None)
        prior = self.__dict__.get("_v2_project_preload_hint", "")
        baseline = self.__dict__.get("_v2_project_preload_hint_base", "")
        if hint is None or hint.text() not in {"", prior, baseline}:
            return
        status = result["state"]
        message = t("status.cloud.project_preparation." + status).format(
                    done=result.get("done", 0), total=result.get("total", 0))
        if baseline:
            message = baseline + " | " + message
        self._v2_project_preload_hint = message
        hint.setText(message)
        hint.setStyleSheet("color: #b06000;" if status == "failed" else "color: #666;")

    def _v2_load_authoritative_view_for_export(self, mode: ViewMode) -> bool:
        """Synchronously bind the exact verified cloud scope before taking an export snapshot."""

        runtime = self._v2_cloud_runtime_instance()
        grid = getattr(self, "_v2_dyn_grid", None)
        if runtime is None or grid is None:
            return False
        state = self.__dict__.get("_v2_cloud_authority_state")
        if state is None:
            state = CloudAuthorityState()
            self._v2_cloud_authority_state = state
        scope = self._v2_cloud_scope_for_mode(mode)
        generation = state.begin(scope)
        snapshot = state.load(runtime, scope, generation=generation)
        self._v2_on_authoritative_view_loaded(
            generation,
            scope,
            snapshot,
            local_repaint=True,
        )
        published = self.__dict__.get("_v2_cloud_snapshot")
        if published is not snapshot:
            return False
        if mode != ViewMode.FLOW:
            return True
        while bool(getattr(published, "has_more", False)):
            cursor = str(getattr(published, "next_cursor", "") or "")
            if not cursor:
                return False
            self._v2_cloud_flow_pending_cursor = cursor
            page = state.load_page(
                runtime,
                scope,
                generation=generation,
                cursor=cursor,
                expected_revision=snapshot.revision,
                expected_logical_hash=snapshot.logical_hash,
            )
            self._v2_on_authoritative_view_loaded(
                generation,
                scope,
                page,
                local_repaint=True,
            )
            next_published = self.__dict__.get("_v2_cloud_snapshot")
            if next_published is published:
                return False
            published = next_published
        return bool(
            published is not None
            and len(getattr(published, "rows", ()))
            == int(getattr(published, "total_count", 0) or 0)
        )

    def _v2_repaint_current_authoritative_view(self) -> bool:
        """Republish the verified current scope without issuing business HTTP."""
        runtime = self._v2_cloud_runtime_instance()
        grid = getattr(self, "_v2_dyn_grid", None)
        mode = getattr(self, "_v2_view_mode", None)
        state = self.__dict__.get("_v2_cloud_authority_state")
        if runtime is None or grid is None or mode is None or state is None:
            return False
        prior = self.__dict__.get("_v2_cloud_snapshot_worker")
        if prior is not None and prior.isRunning():
            return False
        scope = self._v2_cloud_scope_for_mode(mode)
        snapshot = state.current(scope)
        generation = state.current_generation(scope)
        if (
            snapshot is None
            or generation is None
            or snapshot is not self.__dict__.get("_v2_cloud_snapshot")
        ):
            return False
        self._v2_on_authoritative_view_loaded(
            generation,
            scope,
            snapshot,
            local_repaint=True,
        )
        return self.__dict__.get("_v2_cloud_snapshot") is snapshot

    def _v2_restore_cached_authoritative_view(self, mode: ViewMode | None = None) -> bool:
        """Show a previously verified view without downloading it again.

        View switching is presentation navigation.  The in-memory authority
        state already keeps verified snapshots per exact scope; reuse one when
        available and attach its SSE listener from the saved event sequence.
        A missing or explicitly invalidated snapshot still falls through to
        the normal online load path.
        """

        target_mode = mode or getattr(self, "_v2_view_mode", None)
        grid = getattr(self, "_v2_dyn_grid", None)
        state = self.__dict__.get("_v2_cloud_authority_state")
        runtime = self._v2_cloud_runtime_instance()
        if (
            runtime is None
            or bool(self.__dict__.get("_v2_cloud_session_loss_applied"))
            or str(self.__dict__.get("_v2_cloud_fail_closed_reason") or "")
            or grid is None
            or not isinstance(target_mode, ViewMode)
            or state is None
        ):
            return False
        if target_mode == ViewMode.METRICS and self.__dict__.get("_v2_metrics_scope_pids") == set():
            # The wire's empty project tuple is the all-project cache key; it
            # cannot represent an explicit empty metrics selection.
            return False
        scope = self._v2_cloud_scope_for_mode(target_mode)
        snapshot = state.current(scope)
        if snapshot is None:
            return False
        is_current = getattr(runtime, "is_view_snapshot_current", None)
        if callable(is_current):
            if not is_current(snapshot):
                # Mutations/SSE invalidate runtime dependencies, including views
                # that were not visible when the change arrived. A retained UI
                # snapshot must respect that boundary before local reuse.
                state.invalidate(scope)
                return False
            # The target has current authority even if the previous view was
            # showing a last-known surface while its own request was pending.
            self._v2_cloud_showing_last_known = False
            page_reason = self.__dict__.get("_v2_cloud_page_unavailable_reason")
            if isinstance(page_reason, dict) and page_reason.get("message_key") == "status.cloud.last_known_readonly":
                self._v2_cloud_page_unavailable_reason = ""
        worker = self.__dict__.get("_v2_cloud_snapshot_worker")
        if worker is not None and worker.isRunning():
            # A worker for another view must not turn a cached view switch into
            # another download. Cancel that superseded request, then repaint
            # the already verified target snapshot locally. If this scope had
            # been invalidated, ``state.current(scope)`` above would be empty
            # and the normal online load path would remain mandatory.
            worker.cancel()
            self._v2_cloud_snapshot_worker = None
        self._v2_cloud_loading_scope = None
        generation = state.begin(scope)
        retained = self.__dict__.get("_v2_flow_display_projection")
        if target_mode == ViewMode.FLOW:
            key = self._v2_flow_projection_reuse_key(snapshot)
            reuse_projection = retained is not None and key is not None and retained["key"] == key
            base = retained or self.__dict__.get("_v2_flow_dirty_projection")
            reuse_base = (base is not None and key is not None
                          and base.get("base_key") == self._v2_flow_projection_reuse_key(
                              snapshot, base_only=True)[:-1])
            # Even an untouched display must pass the worker's current-session
            # checks. A filter-only change can retain canonical facts, while
            # its display is still prepared off UI and its totals rebound.
            prepare = None if reuse_projection else partial(
                _prepare_cloud_grid,
                _capture_cloud_grid_context(self, target_mode, candidate_fallback=False),
                base_projection=base if reuse_base else None, search_store=getattr(runtime, "_cache", None),
            )
            self._v2_publish_cloud_empty_state(
                target_mode, t("status.cloud.loading_snapshot"), tone="loading")
            if reuse_projection:
                # The synchronous loading reset clears the visible model and
                # its cache. Keep one private projection, never stale rows on
                # screen; publication still waits for authorization below.
                self._v2_flow_display_projection = retained
            self._v2_cloud_loading_scope = scope
            self._v2_update_cloud_grid_editability()
            worker = CloudSnapshotWorker(
                state=state, runtime=runtime, scope=scope, generation=generation,
                prepare_snapshot=prepare,
                cached_snapshot=snapshot, parent=self,
            )
            worker.prepared.connect(self._v2_on_cloud_grid_prepared)
            worker.loaded.connect(self._v2_on_cached_authoritative_view_prepared)
            worker.failed.connect(self._v2_on_cached_authoritative_view_failed)
            self._v2_retain_cloud_worker(worker)
            self._v2_cloud_snapshot_worker = worker
            worker.start()
            return True
        self._v2_on_authoritative_view_loaded(
            generation,
            scope,
            snapshot,
            local_repaint=True,
        )
        if self.__dict__.get("_v2_cloud_snapshot") is not snapshot:
            return False
        self._v2_ensure_cloud_change_listener(scope, snapshot)
        return True

    def _v2_on_cached_authoritative_view_prepared(self, generation, scope, snapshot) -> None:
        """Publish a local display only while its original authority is current."""
        state = self.__dict__.get("_v2_cloud_authority_state")
        mode = getattr(self, "_v2_view_mode", None)
        if (state is None or mode != ViewMode.FLOW
                or _cloud_scope_identity(scope) != _cloud_scope_identity(self._v2_cloud_scope_for_mode(mode))):
            return
        runtime = self._v2_cloud_runtime_instance()
        current = getattr(runtime, "is_view_snapshot_current", None)
        if (runtime is None or self.__dict__.get("_v2_cloud_session_loss_applied")
                or self.__dict__.get("_v2_cloud_fail_closed_reason")):
            return
        if not state.is_current(scope, generation):
            worker = self.__dict__.get("_v2_cloud_snapshot_worker")
            if int(getattr(worker, "_generation", -1)) == generation:
                self._v2_cloud_snapshot_worker = None
                self._v2_request_authoritative_view(mode, restore_cached_surface=False)
            return
        self._v2_cloud_snapshot_worker = None
        if state.current(scope) is not snapshot or callable(current) and not current(snapshot):
            state.invalidate(scope)
            self._v2_request_authoritative_view(mode, restore_cached_surface=False)
            return
        retained = self.__dict__.get("_v2_flow_display_projection")
        if not (retained is not None
                and retained["key"] == self._v2_flow_projection_reuse_key(snapshot)):
            pending = self.__dict__.get("_v2_cloud_prepared_grid")
            if (pending is None or pending[0] != generation
                    or pending[1].context.identity != _capture_cloud_grid_context(
                        self, mode, candidate_fallback=False).identity):
                # Local settings or edit state changed during authorization.
                # Prepare the current display off UI rather than reuse old rows.
                self._v2_restore_cached_authoritative_view(mode)
                return
        self._v2_cloud_loading_scope = None
        self._v2_on_authoritative_view_loaded(generation, scope, snapshot, local_repaint=True)
        if self.__dict__.get("_v2_cloud_snapshot") is snapshot:
            self._v2_set_cloud_view_footer_status("status.cloud.current_view_verified")
            self._v2_ensure_cloud_change_listener(scope, snapshot)
            if _project_owner_history_pending(self):
                self._v2_set_cloud_view_footer_status("status.cloud.pending_write_readonly")

    def _v2_on_cached_authoritative_view_failed(self, generation, scope, error) -> None:
        """A display error must end preparation without discarding pending edits."""
        state = self.__dict__.get("_v2_cloud_authority_state")
        mode = getattr(self, "_v2_view_mode", None)
        if (state is None or mode != ViewMode.FLOW
                or _cloud_scope_identity(scope) != _cloud_scope_identity(self._v2_cloud_scope_for_mode(mode))):
            return
        if not state.is_current(scope, generation):
            worker = self.__dict__.get("_v2_cloud_snapshot_worker")
            if int(getattr(worker, "_generation", -1)) != generation:
                return
            self._v2_cloud_snapshot_worker = None
            self._v2_cloud_loading_scope = None
            self._v2_cloud_prepared_grid = None
            self._v2_request_authoritative_view(mode, restore_cached_surface=False)
            return
        self._v2_cloud_snapshot_worker = None
        self._v2_cloud_loading_scope = None
        self._v2_cloud_prepared_grid = None
        if _is_cloud_auth_failure(error):
            self._v2_handle_cloud_auth_failure(error)
            return
        if isinstance(error, (SnapshotVerificationError, SnapshotValidationError)):
            state.invalidate(scope)
            self._v2_request_authoritative_view(mode, restore_cached_surface=False)
            return
        self._v2_publish_cloud_candidate_error(
            ViewMode(str(scope.view_key)),
            _ui_error_message("status.cloud.local_display_failed", error,
                              context="cloud_authority.cached_display"),
        )

    def _v2_retire_authoritative_view_request(self) -> None:
        """Cancel one superseded view request without starting another read."""

        self._v2_cloud_project_repair_token = None
        worker = self.__dict__.get("_v2_cloud_snapshot_worker")
        if worker is not None:
            cancel = getattr(worker, "cancel", None)
            if callable(cancel):
                cancel()
        state = self.__dict__.get("_v2_cloud_authority_state")
        if state is not None:
            state.cancel()
        # A view without a valid project scope must also retire the previous
        # scope's SSE subscription.  Otherwise a queued event can reload the
        # old project after the UI has deliberately published an empty scope.
        self._v2_cancel_cloud_change_listener()
        self._v2_cancel_flow_prefetch()
        self._v2_cloud_snapshot_worker = None
        self._v2_cloud_loading_scope = None

    def _v2_on_cloud_grid_prepared(self, generation, scope, snapshot, prepared) -> None:
        state = self.__dict__.get("_v2_cloud_authority_state")
        if state is None or not state.is_current(scope, generation) or prepared is None:
            return
        mode = getattr(self, "_v2_view_mode", None)
        if (mode != prepared.context.mode
                or _cloud_scope_identity(scope) != _cloud_scope_identity(self._v2_cloud_scope_for_mode(mode))):
            return
        self._v2_cloud_prepared_grid = (generation, prepared)

    def _v2_flow_projection_reuse_key(self, snapshot, *, base_only=False):
        """Bind one untouched display to complete facts and applied local filters."""
        from costflow.services.cloud_view_authority import ValidatedViewSnapshot
        from costflow.services.flow_row_store import FlowRowStore

        rows = getattr(snapshot, "rows", None)
        tuple_snapshot = isinstance(snapshot, ValidatedViewSnapshot) and type(rows) is tuple
        if (not (isinstance(rows, FlowRowStore) or tuple_snapshot)
                or not self._v2_snapshot_is_locally_complete(snapshot)
                or self.__dict__.get("_v2_cloud_mutation_queue")
                or self.__dict__.get("_v2_cloud_mutation_context")
                or self.__dict__.get("_v2_cloud_leaf_edit_acks")
                or self.__dict__.get("_v2_cloud_last_mutation_error")
                or self.__dict__.get("_v2_cloud_local_presentation_error")
                or self.__dict__.get("_v2_cloud_filter_state_error")
                or self.__dict__.get("_v2_flash_record_ids")
                or self.__dict__.get("_v2_cloud_active_mutation")
                or self.__dict__.get("_v2_cloud_flow_query_hash")
                or self.__dict__.get("_v2_cloud_flow_pending_query_hash")):
            return None
        from costflow.services.grid_filter_sort import (
            serialize_header_filters,
            serialize_header_sorts,
        )

        widget = getattr(self, "_v2_project_filter", None)
        project = widget.state() if widget is not None else None
        project_filter = {name: getattr(project, name, None) for name in
                          ("keyword", "include_terms", "exclude_terms", "mode", "match_mode", "confirmed")}
        project_filter["selected_names"] = sorted(getattr(project, "selected_names", ()) or ())
        _matcher, sources, statuses, conditions, _logic = self._v2_cloud_panel_filter_state("flow")
        combo = self._v2_collect_combo_filter_payload()
        if conditions and not combo.get("conditions"):
            return None
        filters = canonical_content_hash({
            "project": project_filter, "sources": sorted(sources), "statuses": sorted(statuses), "combo": combo,
            "headers": serialize_header_filters(self._v2_grid_header_filters or {}),
            "sorts": serialize_header_sorts(self._v2_grid_header_sorts or {}),
        })
        # Tuple rows are reusable only for this exact validated snapshot. Keep
        # filters last: working-set changes compare the preceding identity.
        context = _capture_cloud_grid_context(self, ViewMode.FLOW, candidate_fallback=False)
        if base_only:
            # Grouping and split visibility affect private display children,
            # not canonical facts. All other context and authority guards stay.
            context = replace(context, group_by_cost_code=False, hide_split_rows=False)
        return (id(snapshot) if tuple_snapshot else None,
                snapshot_presentation_identity(snapshot),
                context.identity,
                False if base_only else bool(self._v2_flow_group_by_cost_code),
                False if base_only else bool(self._v2_hide_split_rows), filters)

    def _v2_retain_flow_display_projection(self, snapshot, *, previous=None, restored_display=False, restored_entry=None):
        key = self._v2_flow_projection_reuse_key(snapshot)
        if previous is None:
            previous = self.__dict__.get("_v2_flow_display_projection")
        self._v2_flow_display_projection = None
        self._v2_flow_dirty_projection = None
        if key is None:
            return
        grid = self._v2_dyn_grid
        model = grid.grid_model()
        if self.__dict__.get("_v2_flow_projection_model") is not model:
            model.dataChanged.connect(self._v2_invalidate_flow_display_projection)
            model.modelReset.connect(self._v2_invalidate_flow_display_projection)
            self._v2_flow_projection_model = model
        footer_rows = grid._footer_model.rows()
        # Filtering changes the visible subset, not these already isolated
        # children. Keep only this authority/context generation in the same
        # projection; model edits and context changes still invalidate it.
        private_children = (dict(previous.get("private_children") or {})
                            if previous is not None and previous["key"][:-1] == key[:-1] else {})
        display_rows = model.row_snapshot()
        from costflow.services.flow_ready_grid import FlowGroupedRows

        if isinstance(display_rows, FlowGroupedRows):
            # The directory owns leaves created later by painting or editing too.
            private_children = display_rows.children
        elif not restored_display:
            from costflow.services.flow_ready_grid import ReadyGridRow

            for row in display_rows:
                if row.is_group:
                    continue
                if isinstance(row, ReadyGridRow) and row.group_parent is not None:
                    private_children[row.ready.ids[row.position]] = row
                elif "_canonical_row_id" in row.raw_cells:
                    private_children[str(row.raw_cells["_canonical_row_id"])] = row
        self._v2_flow_display_projection = {
            "key": key, "base_key": self._v2_flow_projection_reuse_key(snapshot, base_only=True)[:-1],
            "snapshot": snapshot, "base_rows": self._v2_base_grid_rows,
            "rows": display_rows, "private_children": private_children,
            "flat_layout": self._v2_cloud_flow_presentation_source_flat_layout,
            "source_rows": self._v2_cloud_flow_presentation_source_rows,
            "display_flat_layout": bool(grid._authoritative_flat_layout),
            "metadata": self._v2_cloud_row_metadata.copy(),
            "derived_ids": set(self._v2_cloud_derived_row_ids),
            "display": self._v2_cloud_financial_display,
            "footer": footer_rows[0] if footer_rows else None,
            "download_filter_key": self.__dict__.get("_v2_download_external_filter_key", ""),
        }
        projection = self._v2_flow_display_projection
        source_rows = projection["source_rows"]
        base_rows = projection["base_rows"]
        # Retain the full view and two recently used filtered results. Entries
        # reference the same private children; they never retain an older snapshot.
        reuse_previous = (previous is not None and previous["snapshot"] is snapshot
                          and previous["key"][:-1] == key[:-1] and not previous.get("dirty_row_ids"))
        if reuse_previous:
            projection["selection_index"] = previous.get("selection_index")
        else:
            pending = self.__dict__.get("_v2_cloud_prepared_grid")
            prepared = pending[1] if pending is not None else None
            if (prepared is not None and prepared.display is not None
                    and prepared.snapshot_identity == snapshot_presentation_identity(snapshot)
                    and prepared.context.identity == _capture_cloud_grid_context(self, ViewMode.FLOW, candidate_fallback=False).identity):
                projection["selection_index"] = prepared.display.selection_index
        projection["selection_transitions"] = previous.get("selection_transitions", []) if reuse_previous else []
        projection["header_choices"] = previous.get("header_choices", {}) if reuse_previous else {}
        recent = dict(previous.get("filtered_projections", {})) if reuse_previous else {}
        retained_fields = ("source_rows", "rows", "display_flat_layout", "metadata", "derived_ids", "display", "footer")
        entry = {name: projection[name] for name in retained_fields}
        if reuse_previous and restored_entry is not None and model.has_row_sequence(restored_entry["rows"]):
            entry["selection_stats"] = restored_entry.get("selection_stats", {})
        if (source_rows is base_rows or len(source_rows) == len(base_rows)
                and all(row.row_id == base.row_id for row, base in zip(source_rows, base_rows, strict=True))):
            projection["complete_projection"] = entry
        else:
            if reuse_previous:
                projection["complete_projection"] = previous.get("complete_projection")
            if restored_entry is not None:
                recent = {filter_key: value for filter_key, value in recent.items() if value is not restored_entry}
            recent.pop(key[-1], None)
            recent[key[-1]] = entry
            if len(recent) > 2:
                del recent[next(iter(recent))]
        projection["filtered_projections"] = recent

    def _v2_invalidate_flow_display_projection(self, *args):
        if self._v2_view_mode == ViewMode.FLOW:
            previous = (self.__dict__.get("_v2_flow_display_projection")
                        or self.__dict__.get("_v2_flow_dirty_projection"))
            self._v2_flow_display_projection = None
            self._v2_flow_dirty_projection = None
            # A bounded dataChanged range identifies private rows that must be
            # reconstructed from the verified snapshot. A reset/unknown range
            # still invalidates everything; the old display is never reusable.
            if previous is None or len(args) < 2:
                return
            left, right = args[:2]
            if not hasattr(left, "isValid") or not hasattr(right, "isValid"):
                return
            model = self._v2_dyn_grid.grid_model()
            snapshot = self.__dict__.get("_v2_cloud_snapshot")
            if (snapshot is not previous["snapshot"] or self._v2_flow_projection_reuse_key(snapshot) is None
                    or not left.isValid() or not right.isValid()
                    or left.model() is not model or right.model() is not model
                    or right.row() < left.row() or right.row() - left.row() >= 256):
                return
            dirty = set(previous.get("dirty_row_ids") or ())
            for row in model.rows()[left.row():right.row() + 1]:
                if row.is_group:
                    return
                canonical_id = str(row.raw_cells.get("_canonical_row_id") or row.row_id)
                if canonical_id not in previous["metadata"]:
                    return
                dirty.add(canonical_id)
            if not dirty or len(dirty) > 256:
                return
            self._v2_flow_dirty_projection = {**previous, "dirty_row_ids": frozenset(dirty)}

    def _v2_on_last_known_view_loaded(self, generation, scope, snapshot) -> None:
        state = self.__dict__.get("_v2_cloud_authority_state")
        if state is None or not state.is_current(scope, generation):
            return
        current = self.__dict__.get("_v2_cloud_snapshot")
        if current is not None and _cloud_scope_identity(current.scope) == _cloud_scope_identity(scope):
            if (not self.__dict__.get("_v2_cloud_showing_last_known")
                    or snapshot.event_sequence <= current.event_sequence):
                return
        if not _snapshot_has_complete_last_known_view(snapshot):
            return
        worker = self.__dict__.get("_v2_cloud_snapshot_worker")
        self._v2_on_authoritative_view_loaded(generation, scope, snapshot, local_repaint=True)
        if self.__dict__.get("_v2_cloud_snapshot") is not snapshot:
            return
        offline = bool(getattr(self._v2_cloud_runtime_instance(), "offline_read_identity", None))
        self._v2_cloud_snapshot_worker = None if offline else worker
        self._v2_cloud_loading_scope = None if offline else scope
        self._v2_cloud_showing_last_known = True
        self._v2_set_cloud_view_footer_status("status.cloud.last_known_readonly")
        self._v2_cloud_page_unavailable_reason = {"message_key": "status.cloud.last_known_readonly"}
        self._v2_update_transient_read_only_state()
        self._v2_set_data_state_banner(t("status.cloud.last_known_readonly"), tone="warning")

    def _v2_on_authoritative_view_loaded(
        self,
        generation,
        scope,
        snapshot,
        *,
        local_repaint: bool = False,
    ) -> None:
        state = self.__dict__.get("_v2_cloud_authority_state")
        if state is None or not state.is_current(scope, generation):
            return
        mode = ViewMode(str(getattr(scope, "view_key", "")))
        if mode != getattr(self, "_v2_view_mode", None):
            return
        target_scope = self._v2_cloud_scope_for_mode(mode)
        if _cloud_scope_identity(scope) != _cloud_scope_identity(target_scope):
            # A completed request for the previous project/view can still have
            # a queued Qt signal after navigation.  Never let that stale result
            # clear the new worker reference or repaint rows from another scope.
            return
        self._v2_cloud_project_repair_token = None
        pending = self.__dict__.get("_v2_cloud_prepared_grid")
        if (pending is not None and pending[0] == generation
                and pending[1].snapshot_identity == snapshot_presentation_identity(snapshot)):
            context = _capture_cloud_grid_context(
                self, mode, hidden_keys=self._v2_hidden_keys_for_mode(mode), candidate_fallback=False,
            )
            if pending[1].context.identity != context.identity:
                worker = self.__dict__.get("_v2_cloud_snapshot_worker")
                if worker is not None:
                    worker.cancel()
                self._v2_cloud_snapshot_worker = None
                # Rebuild the new context on the worker too; synchronously
                # restoring this cached snapshot would repeat the whole Grid.
                self._v2_request_authoritative_view(
                    mode, preserve_verified_surface=True, restore_cached_surface=False)
                return
        current = self.__dict__.get("_v2_cloud_snapshot")
        snapshot_state = str(getattr(snapshot, "state", "") or "")
        if (not local_repaint and snapshot_state in {"building", "incomplete", "failed"}
                and _snapshot_has_complete_last_known_view(current)
                and _cloud_scope_identity(current.scope) == _cloud_scope_identity(scope)):
            # The server has reported progress, not a replacement data set.
            # Keep the published model, selection, and totals together.
            self._v2_cloud_loading_scope = None
            self._v2_cloud_snapshot_worker = None
            self._v2_cloud_showing_last_known = True
            key = ("status.cloud.results_pending" if snapshot_state == "building"
                   else "status.cloud.results_unavailable")
            self._v2_cloud_page_unavailable_reason = {"message_key": key}
            self._v2_set_cloud_view_footer_status("status.cloud.last_known_readonly")
            self._v2_update_transient_read_only_state()
            self._v2_schedule_cloud_read_recovery(scope, generation)
            return
        was_last_known = bool(self.__dict__.get("_v2_cloud_showing_last_known"))
        if not local_repaint:
            recovery = self.__dict__.get("_v2_cloud_read_recovery_timer")
            if recovery is not None:
                recovery.stop()
            self._v2_cloud_read_recovery_attempts = 0
            self._v2_cloud_showing_last_known = False
            self._v2_cloud_snapshot_worker = None
        pending_cursor = str(
            self.__dict__.get("_v2_cloud_flow_pending_cursor") or ""
        )
        pending_query_cursor = str(
            self.__dict__.get("_v2_cloud_flow_pending_query_cursor") or ""
        )
        incomplete_message = ""
        if snapshot_state not in {"ready", "verified_empty"}:
            self._v2_cloud_loading_scope = None
            missing_requirements = tuple(
                getattr(snapshot, "missing_requirements", ()) or ()
            )
            self._v2_cloud_snapshot_state_descriptor = {
                "state": snapshot_state,
                "missing_requirements": missing_requirements,
            }
            message, tone, color = _localized_snapshot_state_message(
                snapshot_state,
                missing_requirements,
            )
            # An incomplete projection with verified rows is not an empty
            # project.  Preserve and show the bounded partial authority in a
            # read-only state with an explicit error banner; only a true zero
            # row incomplete/building/failed candidate is rendered empty.
            if snapshot_state == "incomplete" and int(
                getattr(snapshot, "total_count", 0) or 0
            ) > 0:
                incomplete_message = message
            else:
                self._v2_publish_cloud_empty_state(mode, message, tone=tone)
                # ``_v2_publish_cloud_empty_state`` owns the visual reset and
                # records a generic loading/error tone.  Restore the precise
                # semantic state so a later language toggle says "preparing",
                # "failed", or "incomplete" instead of reverting to loading.
                self._v2_cloud_snapshot_state_descriptor = {
                    "state": snapshot_state,
                    "missing_requirements": missing_requirements,
                }
                hint = getattr(self, "lbl_table_hint", None)
                if hint is not None:
                    hint.setStyleSheet(f"color: {color}; font-weight: bold;")
                self._v2_cloud_publication_error = message
                if not local_repaint:
                    self._v2_ensure_cloud_change_listener(scope, snapshot)
                return
        else:
            self._v2_cloud_snapshot_state_descriptor = {}
        if (
            mode == ViewMode.FLOW
            and pending_query_cursor
            and str(getattr(snapshot, "page_cursor", "") or "")
            == pending_query_cursor
        ):
            self._v2_on_authoritative_flow_query_loaded(snapshot)
            return
        if (
            mode == ViewMode.FLOW
            and str(getattr(snapshot, "page_cursor", "") or "")
            and self._v2_flow_base_is_complete()
            and not str(getattr(snapshot, "query_hash", "") or "")
        ):
            # A cancelled ordinary page worker may already have queued its
            # signal.  Query terminals were admitted above because they still
            # own a search/filter UI even after the independent base prefetch
            # became complete.
            return
        if mode == ViewMode.FLOW and str(getattr(snapshot, "page_cursor", "") or ""):
            if str(getattr(snapshot, "page_cursor", "") or "") != pending_cursor:
                state.invalidate(scope)
                self._v2_publish_cloud_candidate_error(
                    mode,
                    _semantic_cloud_message("status.cloud.flow_cursor_mismatch"),
                )
                return
            self._v2_on_authoritative_flow_page_loaded(snapshot)
            return
        update_master_buttons = getattr(self, "_v2_update_master_edit_buttons", None)
        if callable(update_master_buttons):
            update_master_buttons()
        if not local_repaint:
            self._v2_cloud_loading_scope = None
        # Column visibility, grouping, outline levels and freeze are this
        # device's presentation state.  A cloud snapshot must not overwrite
        # them or make a local display action depend on business-data I/O.
        self._v2_hidden_keys = self._v2_hidden_keys_for_mode(mode)
        if mode in {
            ViewMode.PROJECT_BUDGET,
            ViewMode.PAYMENT,
            ViewMode.METRICS,
            ViewMode.COST_REPORT,
        }:
            try:
                display, _footer = self._v2_cloud_financial_binding(snapshot, mode, ())
                widget_payload = (getattr(snapshot, "presentation", {}) or {}).get("widget_payload")
                validate_cloud_composite_financial_metrics(display, widget_payload)
            except CloudFinancialDisplayError as exc:
                state.discard(scope, generation)
                self._v2_publish_cloud_candidate_error(
                    mode,
                    _ui_error_message(
                        "status.cloud.financial_invalid",
                        exc,
                        context="cloud_authority.financial_display.page",
                    ),
                )
                return
            try:
                self._v2_accept_cloud_project_catalog(snapshot)
            except SnapshotVerificationError as exc:
                state.discard(scope, generation)
                self._v2_publish_cloud_candidate_error(
                    mode,
                    _ui_error_message(
                        "status.cloud.data_unavailable",
                        exc,
                        context="cloud_authority.snapshot_verification.page",
                    ),
                )
                return
            if self._v2_publish_authoritative_composite(snapshot, mode):
                self._v2_cloud_snapshot = snapshot
                self._v2_cloud_financial_display = display
                # Composite widgets do not use the main grid footer.  A cached
                # revisit can publish here without passing through the loading
                # empty-state path, so explicitly retire the previous grid
                # view's fixed summary instead of leaving stale business data.
                self._v2_update_grid_summary_bar()
                self._v2_cloud_page_unavailable_reason = ""
                self._v2_cloud_sse_unavailable_reason = ""
                budget_warning_message = _budget_allocation_warning_message(display)
                budget_warning_identity = _budget_allocation_warning_identity(display, scope)
                budget_warning_dismissed = self._v2_data_state_warning_is_dismissed(
                    budget_warning_identity
                )
                if incomplete_message:
                    self._v2_cloud_publication_error = incomplete_message
                else:
                    self._v2_update_transient_read_only_state()
                if not local_repaint:
                    self._v2_ensure_cloud_change_listener(scope, snapshot)
                self._v2_cloud_publication_error = incomplete_message
                self._v2_restore_cloud_mutation_failure_hint()
                hint = getattr(self, "lbl_table_hint", None)
                if (
                    budget_warning_message
                    and not budget_warning_dismissed
                    and not incomplete_message
                    and not self.__dict__.get("_v2_cloud_last_mutation_error")
                    and hint is not None
                ):
                    hint.setText(budget_warning_message)
                    hint.setStyleSheet("color: #7a4b00; font-weight: bold;")
                self._v2_set_data_state_banner(
                    incomplete_message or budget_warning_message,
                    tone=(
                        "error"
                        if incomplete_message
                        else "warning"
                        if budget_warning_message
                        else "neutral"
                    ),
                    dismissal_identity=(
                        budget_warning_identity if not incomplete_message else ""
                    ),
                )
                self._v2_finish_cloud_preference_refresh(mode)
                navigation_displayed = getattr(self, "_nav_complete_authoritative_navigation", None)
                if callable(navigation_displayed):
                    navigation_displayed(snapshot)
                ledger_displayed = getattr(self, "_v2_ledger_authority_displayed", None)
                if callable(ledger_displayed):
                    ledger_displayed(snapshot)
            else:
                state.discard(scope, generation)
            return
        installed = self.__dict__.get("_v2_cloud_grid_installation")
        retained = self.__dict__.get("_v2_flow_display_projection")
        if not (mode == ViewMode.FLOW and local_repaint and retained is not None
                and retained["key"] == self._v2_flow_projection_reuse_key(snapshot)):
            retained = None
        flow_reuse_key = self._v2_flow_projection_reuse_key(snapshot) if mode == ViewMode.FLOW else None
        reuse_installation = bool(
            was_last_known and not local_repaint
            and (mode in _PREPARED_FACT_GRID_MODES
                 or mode == ViewMode.FLOW and installed is not None and (
                     not self._v2_cloud_flow_local_presentation_active() and installed.get("flow_key") is None
                     or flow_reuse_key is not None and installed.get("flow_key") == flow_reuse_key))
            and installed is not None
            and installed.get("generation") == generation
            and installed["identity"] == snapshot_presentation_identity(snapshot)
            and installed["context"] == _capture_cloud_grid_context(self, mode, candidate_fallback=False).identity
            and installed["grid"] is self._v2_dyn_grid
            and installed["model"] is self._v2_dyn_grid.grid_model()
            and installed["model"].has_row_sequence(installed["rows"])
        )
        if retained is not None:
            rows, flat_layout = retained["base_rows"], retained["flat_layout"]
            self._v2_cloud_row_metadata = retained["metadata"].copy()
            self._v2_cloud_derived_row_ids = set(retained["derived_ids"])
        elif reuse_installation:
            rows, flat_layout = self._v2_base_grid_rows, installed["flat_layout"]
        else:
            rows, flat_layout = self._v2_cloud_grid_rows(snapshot, mode)
        if (
            not local_repaint
            and mode == ViewMode.PROJECT_INFO
            and str(getattr(scope, "project_id", "") or "") == "__org__"
            and not tuple(getattr(scope, "project_ids", ()) or ())
        ):
            accept_catalog = getattr(self, "_nav_accept_cloud_catalog", None)
            if callable(accept_catalog):
                owner_keys = (
                    "_v2_cloud_project_catalog_ids", "_v2_cloud_project_owner_aliases",
                    "_v2_cloud_project_owner_binding", "_v2_cloud_project_owner_context",
                    "_nav_cloud_project_catalog", "_nav_cloud_project_catalog_revision",
                )
                old_owner_state = {key: self.__dict__.get(key) for key in owner_keys}
                try:
                    accept_catalog(rows, snapshot)
                except Exception as exc:  # noqa: BLE001 - reject the whole catalog candidate
                    self.__dict__.update(old_owner_state)
                    state.discard(scope, generation)
                    self._v2_publish_cloud_candidate_error(
                        mode,
                        _ui_error_message(
                            "status.cloud.data_unavailable", exc,
                            context="cloud_authority.project_catalog.snapshot",
                        ),
                    )
                    return
            refresh_scoped = getattr(
                self,
                "_v2_refresh_scoped_workbench_authority",
                None,
            )
            if callable(refresh_scoped):
                refresh_scoped()
        filter_scoped_rows = getattr(
            self,
            "_nav_filter_cloud_authoritative_rows",
            None,
        )
        if callable(filter_scoped_rows):
            rows = filter_scoped_rows(rows, mode)
        try:
            if retained is not None:
                display, footer = retained["display"], retained["footer"]
            elif reuse_installation:
                display, footer = self._v2_cloud_financial_display, installed["footer"]
            else:
                display, footer = self._v2_cloud_financial_binding(snapshot, mode, rows)
        except CloudFinancialDisplayError as exc:
            state.discard(scope, generation)
            self._v2_publish_cloud_candidate_error(
                mode,
                _ui_error_message(
                    "status.cloud.financial_invalid",
                    exc,
                    context="cloud_authority.financial_display.snapshot",
                ),
            )
            return
        try:
            self._v2_accept_cloud_project_catalog(snapshot)
        except SnapshotVerificationError as exc:
            state.discard(scope, generation)
            self._v2_publish_cloud_candidate_error(
                mode,
                _ui_error_message(
                    "status.cloud.data_unavailable",
                    exc,
                    context="cloud_authority.snapshot_verification.snapshot",
                ),
            )
            return
        stack = getattr(self, "_v2_center_stack", None)
        if stack is not None:
            stack.setCurrentWidget(self._v2_dyn_grid)
        presentation_complete = self._v2_snapshot_is_locally_complete(snapshot)
        if mode == ViewMode.FLOW:
            if not reuse_installation:
                self._v2_set_cloud_flow_presentation_source(
                    retained["source_rows"] if retained is not None else rows,
                    complete=presentation_complete,
                    flat_layout=flat_layout,
                )
            if retained is not None:
                self._v2_download_external_filter_key = retained["download_filter_key"]
        self._v2_bind_download_scope(self._v2_dyn_grid, snapshot, complete=presentation_complete)
        if not reuse_installation:
            if retained is not None:
                display_rows, display_flat_layout = retained["rows"], retained["display_flat_layout"]
            else:
                pending = self.__dict__.get("_v2_cloud_prepared_grid")
                prepared = pending[1] if pending is not None and pending[0] == generation else None
                if (prepared is not None and prepared.display is not None
                        and prepared.snapshot_identity == snapshot_presentation_identity(snapshot)
                        and prepared.context.identity == _capture_cloud_grid_context(self, mode, candidate_fallback=False).identity
                        and (rows is prepared.rows or len(rows) == len(prepared.rows)
                             and all(left is right for left, right in zip(rows, prepared.rows, strict=True)))):
                    display_rows, display_flat_layout = prepared.display.rows, prepared.display.flat_layout
                    self._v2_cloud_row_metadata = prepared.display.metadata
                    self._v2_cloud_derived_row_ids = set(prepared.display.derived_ids)
                else:
                    display_rows, display_flat_layout = self._v2_cloud_local_display_rows(
                        rows, mode, flat_layout, complete=presentation_complete,
                    )
            incremental = self.__dict__.get("_v2_cloud_incremental_installation")
            source = getattr(snapshot, "source_manifest", None)
            if (incremental is not None and incremental["generation"] == generation
                    and incremental["scope"] == _cloud_scope_identity(scope)
                    and incremental["grid"] is self._v2_dyn_grid and source is not None
                    and incremental["root"] == source.content_hash
                    and getattr(source, "content_hash_schema", "") == "project_bucket_root.v2"
                    and incremental["context"] == _capture_cloud_grid_context(self, mode, candidate_fallback=False).identity):
                self._v2_dyn_grid.reconcile_authoritative_rows(rows=display_rows, footer=footer)
            else:
                self._v2_dyn_grid.apply_authoritative_rows(
                    rows=display_rows,
                    mode=mode,
                    columns=directory_columns(snapshot, mode, getattr(self, "_v2_hidden_keys", set())),
                    hidden_keys=getattr(self, "_v2_hidden_keys", set()),
                    flat_layout=display_flat_layout,
                    footer=footer,
                    frozen_count=int(
                        (
                            getattr(self, "_v2_frozen_count_by_mode", {}) or {}
                        ).get(mode.value, 0)
                        or 0
                    ),
                    collapsed_groups=self._v2_collapsed_groups_for_mode(mode),
                )
            self._v2_cloud_incremental_installation = None
            if (mode == ViewMode.FLOW and (not self._v2_cloud_flow_local_presentation_active() or flow_reuse_key is not None)
                    or mode in _PREPARED_FACT_GRID_MODES and getattr(snapshot, "source_manifest", None) is not None):
                model = self._v2_dyn_grid.grid_model()
                self._v2_cloud_grid_installation = {
                    "identity": snapshot_presentation_identity(snapshot),
                    "generation": generation, "flow_key": flow_reuse_key,
                    "context": _capture_cloud_grid_context(self, mode, candidate_fallback=False).identity,
                    "grid": self._v2_dyn_grid, "model": model,
                    "rows": model.row_snapshot(),
                    "flat_layout": flat_layout, "footer": footer,
                }
            else:
                self._v2_cloud_grid_installation = None
        repaint_state = self.__dict__.pop("_v2_cloud_repaint_state", None)
        if (
            mode in {ViewMode.FLOW, ViewMode.COST_CODE}
            and isinstance(repaint_state, dict)
            and repaint_state.get("generation") == generation
            and repaint_state.get("scope") == _cloud_scope_identity(scope)
        ):
            _restore_cloud_grid_repaint_state(self._v2_dyn_grid, repaint_state)
        if mode in {ViewMode.FLOW, ViewMode.COST_CODE}:
            self.__dict__.pop("_v2_cloud_pending_repaint_state", None)
        self._v2_cloud_snapshot = snapshot
        if not local_repaint:
            self._v2_cloud_page_unavailable_reason = ""
            self._v2_cloud_sse_unavailable_reason = ""
        # Retain the owned base when the confirmed navigation still uses each
        # identical row. The display projection is bound to that base list.
        if (not reuse_installation or len(rows) != len(self._v2_base_grid_rows)
                or rows is not self._v2_base_grid_rows
                and any(a is not b for a, b in zip(rows, self._v2_base_grid_rows, strict=True))):
            self._v2_base_grid_rows = canonical_row_sequence(rows)
        self._v2_cloud_financial_display = display
        if mode == ViewMode.FLOW:
            self._v2_cloud_flow_next_cursor = str(
                getattr(snapshot, "next_cursor", "") or ""
            )
            self._v2_cloud_flow_logical_hash = str(
                getattr(snapshot, "logical_hash", "") or snapshot.content_hash
            )
            self._v2_cloud_flow_total_count = int(
                getattr(snapshot, "total_count", len(rows)) or len(rows)
            )
            if self._v2_cloud_flow_total_count < len(rows):
                state.invalidate(scope)
                self._v2_publish_cloud_candidate_error(
                    mode,
                    _semantic_cloud_message("status.cloud.flow_count_too_small"),
                )
                return
            self._v2_cloud_flow_base_snapshot = snapshot
            self._v2_cloud_flow_base_rows = canonical_row_sequence(rows)
            self._v2_cloud_flow_base_next_cursor = self._v2_cloud_flow_next_cursor
            self._v2_cloud_flow_base_total_count = int(
                getattr(snapshot, "base_total_count", self._v2_cloud_flow_total_count)
                or self._v2_cloud_flow_total_count
            )
            self._v2_cloud_flow_base_logical_hash = str(
                getattr(snapshot, "base_logical_hash", self._v2_cloud_flow_logical_hash)
                or self._v2_cloud_flow_logical_hash
            )
            self._v2_cloud_flow_query_hash = ""
            self._v2_cloud_flow_base_verified_complete = bool(
                not self._v2_cloud_flow_next_cursor
                and len(rows) == self._v2_cloud_flow_base_total_count
                and str(getattr(snapshot, "result_content_hash", "") or "")
                == str(getattr(snapshot, "full_content_hash", "") or "")
            )
        self._v2_publish_cloud_financial_surfaces(display)
        if not local_repaint:
            self._v2_set_cloud_view_footer_status(
                "status.cloud.data_unavailable_generic"
                if incomplete_message else "status.cloud.current_view_verified"
            )
        budget_warning_message = _budget_allocation_warning_message(display)
        budget_warning_identity = _budget_allocation_warning_identity(display, scope)
        budget_warning_dismissed = self._v2_data_state_warning_is_dismissed(
            budget_warning_identity
        )
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            if incomplete_message:
                hint.setText(incomplete_message)
            elif snapshot_state == "verified_empty":
                hint.setText(t("status.cloud.current_scope_empty"))
            elif budget_warning_message and not budget_warning_dismissed:
                hint.setText(budget_warning_message)
            else:
                message = _authoritative_snapshot_hint(snapshot, mode, rows)
                self._v2_project_preload_hint_base = message
                hint.setText(message)
            hint.setStyleSheet(
                (
                    "color: #b3261e;"
                    if incomplete_message
                    else "color: #107c41;"
                    if snapshot_state == "verified_empty"
                    else "color: #7a4b00;"
                    if budget_warning_message and not budget_warning_dismissed
                    else "color: #107c41;"
                )
                + " font-weight: bold;"
            )
        self._v2_cloud_publication_error = incomplete_message
        if incomplete_message:
            self._v2_set_data_state_banner(incomplete_message, tone="error")
        elif snapshot_state == "verified_empty":
            self._v2_set_data_state_banner(
                t("status.cloud.current_scope_empty"),
                tone="empty",
            )
        elif budget_warning_message:
            self._v2_set_data_state_banner(
                budget_warning_message,
                tone="warning",
                dismissal_identity=budget_warning_identity,
            )
        else:
            self._v2_set_data_state_banner("")
        if incomplete_message:
            self._v2_cloud_publication_error = incomplete_message
            self._v2_update_cloud_grid_editability()
        else:
            self._v2_update_transient_read_only_state()
        if not local_repaint:
            self._v2_ensure_cloud_change_listener(scope, snapshot)
        self._v2_restore_cloud_mutation_failure_hint()
        self._v2_finish_cloud_preference_refresh(mode)
        reapply_local_filters = getattr(self, "_v2_apply_cloud_filters_locally", None)
        if mode == ViewMode.FLOW and retained is None and not reuse_installation:
            # The authorized worker display is the complete generation. Make
            # its private children available before selecting the local subset.
            self._v2_retain_flow_display_projection(snapshot)
        if callable(reapply_local_filters) and retained is None and not (mode == ViewMode.FLOW and reuse_installation):
            # Cached revisits, SSE snapshots and complete responses must all
            # preserve every local filter/sort state.  This reprojects the
            # verified in-memory rows and never issues a request.
            reapply_local_filters(only_if_active=True)
        read_proof = self.__dict__.get("_v2_manual_remark_install_candidate")
        if (not local_repaint and not incomplete_message and read_proof is not None
                and read_proof[1:] == (generation, _cloud_scope_identity(scope),
                                      self.__dict__.get("_v2_cloud_transport_epoch"))
                and self._v2_snapshot_is_locally_complete(snapshot)):
            self._v2_manual_remark_verified_read = read_proof
            self._v2_manual_remark_verified_snapshot = snapshot_presentation_identity(snapshot)
            self._v2_update_cloud_grid_editability()
            self._v2_restore_failed_leaf_drafts(read_proof)
        self._v2_update_cloud_grid_editability()
        self._v2_restore_waiting_edit_drafts()
        if any((entry.get("context") or {}).get("manual_remark_binding")
               for entry in self.__dict__.get("_v2_cloud_mutation_queue") or ()):
            self._v2_start_next_authoritative_mutation()
        self._v2_overlay_leaf_edit_values()
        self._v2_update_cloud_grid_editability()
        if not incomplete_message and _project_owner_history_pending(self):
            # The completed read is still validated normally. Retain the write
            # warning after the ordinary transient/loading banner is retired.
            self._v2_set_cloud_view_footer_status("status.cloud.pending_write_readonly")
            self._v2_set_data_state_banner(t("status.cloud.pending_write_readonly"), tone="warning")
        navigation_displayed = getattr(self, "_nav_complete_authoritative_navigation", None)
        if callable(navigation_displayed):
            navigation_displayed(snapshot)
        ledger_displayed = getattr(self, "_v2_ledger_authority_displayed", None)
        if callable(ledger_displayed):
            ledger_displayed(snapshot)
        if mode == ViewMode.FLOW:
            self._v2_update_header_markers()
            self._v2_update_filter_status_label()
            projection = self.__dict__.get("_v2_flow_display_projection")
            # The same publication may already have retained its complete or filtered
            # projection above. A draft/model edit invalidates it synchronously.
            if (projection is None or projection["snapshot"] is not snapshot
                    or projection.get("dirty_row_ids")
                    or projection["base_rows"] is not self._v2_base_grid_rows
                    or projection["display"] is not self._v2_cloud_financial_display
                    or projection["key"] != self._v2_flow_projection_reuse_key(snapshot)
                    or not self._v2_dyn_grid.grid_model().has_row_sequence(projection["rows"])):
                self._v2_retain_flow_display_projection(snapshot, previous=retained)
            installation = self.__dict__.get("_v2_cloud_grid_installation")
            if installation is not None:
                # Filters may have replaced the initial model rows. Bind reuse
                # to the final displayed model, including its filter footer.
                installation["rows"] = self._v2_dyn_grid.grid_model().row_snapshot()
                installation["flow_key"] = self._v2_flow_projection_reuse_key(snapshot)
                footers = self._v2_dyn_grid._footer_model.rows()
                installation["footer"] = footers[0] if footers else None
        if not local_repaint and mode == ViewMode.FLOW:
            self._v2_resume_deferred_flow_search()
        if not local_repaint and mode == ViewMode.FLOW and self.__dict__.pop(
            "_v2_cloud_flow_resume_load_all",
            False,
        ):
            action = self.__dict__.pop("_v2_cloud_flow_resume_action", None)
            self._v2_cloud_flow_pending_action = action
            if self._v2_cloud_flow_next_cursor:
                self._v2_request_next_flow_page(load_all=True)
            elif callable(action):
                from PyQt6.QtCore import QTimer

                QTimer.singleShot(0, action)
        if not local_repaint and mode == ViewMode.PROJECT_INFO:
            complete_branch = getattr(
                self,
                "_nav_complete_pending_dynamic_branch",
                None,
            )
            if callable(complete_branch):
                complete_branch()
        if not local_repaint and mode == ViewMode.FLOW:
            if self._v2_flow_base_is_complete():
                self._v2_run_flow_complete_action()
            else:
                # Reapplying a persisted, server-compilable filter above may
                # have started a foreground query and advanced the authority
                # generation.  Cache warming is independent of that query, so
                # bind it to the current generation and the retained base page
                # instead of silently dropping it under the stale load token.
                current_generation = state.current_generation(scope)
                base_snapshot = self.__dict__.get(
                    "_v2_cloud_flow_base_snapshot"
                )
                if current_generation is not None and base_snapshot is not None:
                    self._v2_start_flow_prefetch(
                        scope,
                        current_generation,
                        base_snapshot,
                    )

    def _v2_publish_flow_query_candidate_error(self, message: str) -> None:
        """Fail closed and terminate every query-owned SearchDialog state."""

        self._v2_finish_flow_query_search_failure(message)
        self._v2_publish_cloud_candidate_error(ViewMode.FLOW, message)

    def _v2_on_authoritative_flow_query_loaded(self, snapshot) -> None:
        """Publish a server query first page, then fill its verified cursor chain."""
        base = self.__dict__.get("_v2_cloud_flow_base_snapshot")
        if base is None or (
            snapshot.revision != base.revision
            or snapshot.projection_revision != base.projection_revision
            or snapshot.event_sequence != base.event_sequence
            or snapshot.preferences_revision != base.preferences_revision
            or snapshot.base_logical_hash
            != self.__dict__.get("_v2_cloud_flow_base_logical_hash")
            or snapshot.base_total_count
            != int(self.__dict__.get("_v2_cloud_flow_base_total_count") or 0)
            or not snapshot.query_hash
            or snapshot.query_hash
            != str(self.__dict__.get("_v2_cloud_flow_pending_query_hash") or "")
        ):
            self._v2_publish_flow_query_candidate_error(
                _semantic_cloud_message("status.cloud.flow_base_changed")
            )
            return
        rows, flat_layout = self._v2_cloud_grid_rows(snapshot, ViewMode.FLOW)
        try:
            display, footer = self._v2_cloud_financial_binding(
                snapshot,
                ViewMode.FLOW,
                rows,
            )
            display_rows, display_flat_layout = self._v2_cloud_local_display_rows(
                rows,
                ViewMode.FLOW,
                flat_layout,
                complete=not bool(
                    getattr(snapshot, "has_more", False)
                    or getattr(snapshot, "next_cursor", "")
                ),
            )
            self._v2_set_cloud_flow_presentation_source(
                rows,
                complete=not bool(
                    getattr(snapshot, "has_more", False)
                    or getattr(snapshot, "next_cursor", "")
                ),
                flat_layout=flat_layout,
            )
            self._v2_bind_download_scope(self._v2_dyn_grid, snapshot, complete=self._v2_snapshot_is_locally_complete(snapshot))
            self._v2_dyn_grid.apply_authoritative_rows(
                rows=display_rows,
                mode=ViewMode.FLOW,
                hidden_keys=getattr(self, "_v2_hidden_keys", set()),
                flat_layout=display_flat_layout,
                footer=footer,
            )
        except (CloudFinancialDisplayError, ValueError) as exc:
            self._v2_publish_flow_query_candidate_error(
                _ui_error_message(
                    "status.cloud.flow_query_invalid",
                    exc,
                    context="cloud_authority.flow_query",
                ),
            )
            return
        self._v2_cloud_snapshot = snapshot
        self._v2_base_grid_rows = list(rows)
        self._v2_cloud_financial_display = display
        self._v2_cloud_flow_query_hash = snapshot.query_hash
        self._v2_cloud_flow_logical_hash = snapshot.logical_hash
        self._v2_cloud_flow_total_count = snapshot.total_count
        self._v2_cloud_flow_next_cursor = snapshot.next_cursor
        self._v2_cloud_flow_pending_query_cursor = ""
        self._v2_cloud_flow_pending_query_hash = ""
        self._v2_publish_cloud_financial_surfaces(display)
        self._v2_update_header_markers()
        self._v2_update_filter_status_label()
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(
                t("status.cloud.authoritative_rows").format(
                    view=t("view.flow"), loaded=len(rows), total=snapshot.total_count
                )
            )
            hint.setStyleSheet("color: #107c41; font-weight: bold;")
        dialog = self.__dict__.get("_v2_cloud_flow_search_dialog")
        search = str(self.__dict__.get("_v2_cloud_flow_search_query") or "")
        load_all_for_search = bool(dialog is not None and search and snapshot.has_more)
        self._v2_cloud_flow_load_all = load_all_for_search
        if dialog is not None and search:
            from PyQt6.QtCore import QTimer

            dialog.btn_replace_all.setEnabled(not snapshot.has_more)
            dialog.btn_replace_all.setToolTip(
                '' if not snapshot.has_more else _ui_t('search.replace_all.load_all_pages.tooltip')
            )
            dialog._authoritative_search_ready_query = search
            if snapshot.has_more:
                self._v2_cloud_flow_pending_action = dialog.search_all
            else:
                self._v2_cloud_flow_search_dialog = None
                self._v2_cloud_flow_search_query = ""
                QTimer.singleShot(0, dialog.search_all)
        if load_all_for_search:
            from PyQt6.QtCore import QTimer

            QTimer.singleShot(0, lambda: self._v2_request_next_flow_page(load_all=True))

    def _v2_publish_flow_page_candidate_error(self, message: str) -> None:
        """Reject a bad continuation and finish any query-owned search UI."""

        current = self.__dict__.get("_v2_cloud_snapshot")
        if str(getattr(current, "query_hash", "") or ""):
            self._v2_finish_flow_query_search_failure(message)
        self._v2_publish_cloud_candidate_error(ViewMode.FLOW, message)

    def _v2_on_authoritative_flow_page_loaded(self, page) -> None:
        """Append one verified same-revision flow page without recomputing prior rows."""
        mode = ViewMode.FLOW
        current = self.__dict__.get("_v2_cloud_snapshot")
        if current is None:
            self._v2_publish_flow_page_candidate_error(
                _semantic_cloud_message("status.cloud.flow_continuation_without_base"),
            )
            return
        expected_total = int(self.__dict__.get("_v2_cloud_flow_total_count") or 0)
        expected_hash = str(self.__dict__.get("_v2_cloud_flow_logical_hash") or "")
        if (
            page.revision != current.revision
            or page.projection_revision != current.projection_revision
            or page.event_sequence != current.event_sequence
            or page.total_count != expected_total
            or page.logical_hash != expected_hash
        ):
            self._v2_publish_flow_page_candidate_error(
                _semantic_cloud_message("status.cloud.flow_page_changed"),
            )
            return
        current_keys = {str(row.get("row_key") or "") for row in current.rows}
        page_keys = [str(row.get("row_key") or "") for row in page.rows]
        if len(set(page_keys)) != len(page_keys) or current_keys.intersection(page_keys):
            self._v2_publish_flow_page_candidate_error(
                _semantic_cloud_message("status.cloud.flow_continuation_duplicate"),
            )
            return
        known_keys = set(current_keys)
        for row, row_key in zip(page.rows, page_keys, strict=True):
            parent_key = str(row.get("parent_row_key") or "")
            if parent_key and (parent_key == row_key or parent_key not in known_keys):
                self._v2_publish_flow_page_candidate_error(
                    _semantic_cloud_message(
                        "status.cloud.flow_continuation_parent_missing"
                    ),
                )
                return
            known_keys.add(row_key)
        combined_rows = (*current.rows, *page.rows)
        if len(combined_rows) > expected_total or (
            not page.has_more and len(combined_rows) != expected_total
        ):
            self._v2_publish_flow_page_candidate_error(
                _semantic_cloud_message("status.cloud.flow_continuation_count_mismatch"),
            )
            return
        closing_hash = (
            str(getattr(page, "result_content_hash", "") or "")
            if str(getattr(page, "query_hash", "") or "")
            else str(getattr(page, "full_content_hash", "") or "")
        )
        if not page.has_more and canonical_flow_content_hash(combined_rows) != closing_hash:
            self._v2_publish_flow_page_candidate_error(
                _semantic_cloud_message("status.cloud.flow_continuation_hash_mismatch"),
            )
            return
        page_grid_rows, flat_layout, metadata = self._v2_cloud_grid_rows_with_metadata(
            page,
            mode,
        )
        assembled = replace(
            current,
            rows=tuple(combined_rows),
            next_cursor=page.next_cursor,
            has_more=page.has_more,
            total_count=page.total_count,
            logical_hash=page.logical_hash,
        )
        appendable_layout = (
            flat_layout
            and bool(getattr(self._v2_dyn_grid, "_authoritative_flat_layout", False))
            and not self._v2_cloud_flow_local_presentation_active()
        )
        if appendable_layout:
            base_rows = list(self.__dict__.get("_v2_base_grid_rows") or ())
            base_rows.extend(page_grid_rows)
            self._v2_cloud_row_metadata.update(metadata)
        else:
            # FLOW is normally hierarchical: detail rows retain their verified
            # parent_row_key and later pages may introduce additional groups.
            # The paging contract above has already closed revision, logical
            # hash, duplicate identity, parent presence, count and final hash.
            # Rebuild from that verified cumulative snapshot instead of
            # rejecting correct non-flat authority or trying to append it as a
            # flat model page.
            base_rows, assembled_flat_layout, metadata = (
                self._v2_cloud_grid_rows_with_metadata(assembled, mode)
            )
            self._v2_cloud_row_metadata = metadata
        try:
            display, footer = self._v2_cloud_financial_binding(
                assembled,
                mode,
                base_rows,
            )
            if appendable_layout:
                self._v2_dyn_grid.append_authoritative_rows(
                    rows=page_grid_rows,
                    footer=footer,
                )
            else:
                display_rows, display_flat_layout = self._v2_cloud_local_display_rows(
                    base_rows,
                    mode,
                    assembled_flat_layout,
                    complete=not bool(
                        getattr(assembled, "has_more", False)
                        or getattr(assembled, "next_cursor", "")
                    ),
                )
                self._v2_dyn_grid.apply_authoritative_rows(
                    rows=display_rows,
                    mode=mode,
                    hidden_keys=getattr(self, "_v2_hidden_keys", set()),
                    flat_layout=display_flat_layout,
                    footer=footer,
                )
        except (CloudFinancialDisplayError, ValueError) as exc:
            self._v2_publish_flow_page_candidate_error(
                _ui_error_message(
                    "status.cloud.flow_continuation_invalid",
                    exc,
                    context="cloud_authority.flow_continuation",
                ),
            )
            return
        state = self.__dict__.get("_v2_cloud_authority_state")
        scope = self.__dict__.get("_v2_cloud_flow_scope")
        generation = int(self.__dict__.get("_v2_cloud_flow_generation") or 0)
        if state is None or scope is None or not state.is_current(scope, generation):
            return
        state.restore(scope, assembled, generation=generation)
        self._v2_cloud_snapshot = assembled
        self._v2_bind_download_scope(self._v2_dyn_grid, assembled,
                                     complete=self._v2_snapshot_is_locally_complete(assembled))
        self._v2_cloud_page_unavailable_reason = ""
        self._v2_base_grid_rows = base_rows
        self._v2_set_cloud_flow_presentation_source(
            base_rows,
            complete=not bool(
                getattr(assembled, "has_more", False)
                or getattr(assembled, "next_cursor", "")
            ),
            flat_layout=(
                bool(getattr(self._v2_dyn_grid, "_authoritative_flat_layout", False))
                if appendable_layout
                else assembled_flat_layout
            ),
        )
        self._v2_cloud_financial_display = display
        self._v2_publish_cloud_financial_surfaces(display)
        self._v2_cloud_flow_pending_cursor = ""
        self._v2_cloud_flow_next_cursor = page.next_cursor
        if not str(getattr(assembled, "query_hash", "") or ""):
            self._v2_cloud_flow_base_snapshot = assembled
            self._v2_cloud_flow_base_rows = list(base_rows)
            self._v2_cloud_flow_base_next_cursor = page.next_cursor
            self._v2_cloud_flow_base_total_count = expected_total
            self._v2_cloud_flow_base_logical_hash = expected_hash
            self._v2_cloud_flow_base_verified_complete = not page.has_more
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(
                t("status.cloud.authoritative_rows").format(
                    view=t("view.flow"), loaded=len(base_rows), total=expected_total
                )
            )
            hint.setStyleSheet("color: #107c41; font-weight: bold;")
        self._v2_update_transient_read_only_state()
        from PyQt6.QtCore import QTimer

        if page.has_more and self.__dict__.get("_v2_cloud_flow_load_all"):
            QTimer.singleShot(0, lambda: self._v2_request_next_flow_page(load_all=True))
            return
        if not page.has_more:
            self._v2_cloud_flow_load_all = False
            action = self.__dict__.get("_v2_cloud_flow_pending_action")
            self._v2_cloud_flow_pending_action = None
            self._v2_cloud_flow_search_dialog = None
            self._v2_cloud_flow_search_query = ""
            if callable(action):
                QTimer.singleShot(0, action)

    def _v2_cloud_financial_binding(
        self,
        snapshot,
        mode: ViewMode,
        rows,
        *,
        complete_local_result: bool = False,
        footer_scope=None,
    ):
        """Bind one verified snapshot to footer/status/cards/export surfaces."""
        presentation = getattr(snapshot, "presentation", {}) or {}
        metadata = presentation.get("metadata") if isinstance(presentation, dict) else None
        contract = metadata.get("financial_contract") if isinstance(metadata, dict) else None
        scope_status_summary = (
            metadata.get("scope_status_summary") if isinstance(metadata, dict) else None
        )
        authoritative_footer = (
            metadata.get("authoritative_footer")
            if mode == ViewMode.FLOW
            and not complete_local_result
            and isinstance(metadata, dict)
            else None
        )
        if mode == ViewMode.FLOW and not complete_local_result and not isinstance(
            authoritative_footer, dict
        ):
            raise CloudFinancialDisplayError("authoritative FLOW footer is missing")
        scope = getattr(snapshot, "scope", None)
        rows = canonical_row_sequence(rows)
        contract_counts = None
        if authoritative_footer is not None and mode == ViewMode.FLOW and rows:
            from costflow.services.flow_ready_grid import ReadyGridRow

            if isinstance(rows[0], ReadyGridRow):
                contract_counts = rows[0].ready.contract_row_counts(rows)
        display = build_cloud_financial_display(
            rows=rows,
            contract_row_counts=contract_counts,
            columns=visible_columns(mode, getattr(self, "_v2_hidden_keys", set())),
            view_key=mode.value,
            scope_key=str(getattr(scope, "project_id", "") or ""),
            snapshot_revision=str(getattr(snapshot, "revision", "") or ""),
            financial_contract=contract,
            authoritative_footer=authoritative_footer,
            expected_query_hash=str(getattr(snapshot, "query_hash", "") or ""),
            expected_total_count=int(getattr(snapshot, "total_count", 0) or 0),
            expected_result_content_hash=str(
                getattr(snapshot, "result_content_hash", "") or ""
            ),
            language=current_language(),
            footer_scope=footer_scope,
            scope_status_summary=scope_status_summary,
        )
        columns = visible_columns(mode, getattr(self, "_v2_hidden_keys", set()))
        footer = None
        if display.footer_cells and columns:
            footer_label_key = (
                "status.filtered_total"
                if footer_scope is not None
                and str(getattr(footer_scope, "kind", "project")) != "project"
                else "status.authoritative_total"
            )
            footer = GridRow(
                row_id="__totals__",
                record_id=-1,
                level=0,
                is_group=True,
                cells={
                    columns[0].key: t(footer_label_key),
                    **display.footer_cells,
                },
                raw_cells=dict(display.footer_raw_cells),
                cell_bold={columns[0].key, *display.footer_cells},
            )
        return display, footer

    def _v2_cost_code_external_filter_active(self) -> bool:
        """Return whether a non-header detail filter owns the current result."""

        self._v2_cloud_filter_state_error = ""

        def fail_closed(error: Exception, *, source: str) -> bool:
            message = _ui_error_message(
                "status.cloud.filter_state_invalid",
                error,
                context=f"cloud_authority.cost_code_filter_state.{source}",
            )
            self._v2_cloud_filter_state_error = message
            self._v2_publish_local_presentation_error(message)
            return True

        project_filter = getattr(self, "_v2_project_filter", None)
        if project_filter is not None:
            try:
                state = project_filter.state()
                if state is not None and not state.is_empty():
                    return True
            except Exception as exc:
                return fail_closed(exc, source="project")
        panel = getattr(self, "_v2_combo_panel", None)
        if panel is not None:
            try:
                conditions = getattr(panel, "applied_conditions", panel.conditions)()
                if any(not condition.is_empty() for condition in conditions):
                    return True
            except Exception as exc:
                return fail_closed(exc, source="combo")
        for method_name in ("selected_sources", "selected_statuses"):
            method = getattr(self, method_name, None)
            if callable(method):
                try:
                    if set(method() or ()):
                        return True
                except Exception as exc:
                    return fail_closed(exc, source=method_name)
        return bool(
            getattr(self, "_v2_summary_drilldown_active", False)
            or getattr(self, "_v2_project_drilldown_key", "")
        )

    def _v2_cloud_filtered_rows_and_footer_scope(
        self,
        rows,
        mode: ViewMode,
        *,
        external_filter_active: bool = False,
    ):
        """Apply cloud header state and retain its explicit financial scope."""

        if mode != ViewMode.COST_CODE:
            self._v2_cloud_filter_state_error = ""
            return self._v2_apply_header_filters_to_rows(rows), None
        from costflow.services.grid_filter_sort import (
            apply_cost_code_filter_scope,
            apply_header_state_to_hierarchy,
            derive_cost_code_filter_scope,
        )

        filters = getattr(self, "_v2_grid_header_filters", {}) or {}
        sorts = getattr(self, "_v2_grid_header_sorts", {}) or {}
        footer_scope = derive_cost_code_filter_scope(
            rows,
            filters,
            external_filter_active=(
                external_filter_active or self._v2_cost_code_external_filter_active()
            ),
        )
        if footer_scope.kind != "cost_code_subset":
            return self._v2_apply_header_filters_to_rows(rows), footer_scope
        projected = apply_cost_code_filter_scope(rows, footer_scope)
        if sorts:
            columns = self._v2_dyn_grid.grid_model().columns() if self._v2_dyn_grid else []
            projected = apply_header_state_to_hierarchy(
                projected,
                {},
                sorts,
                column_keys={column.key for column in columns} or None,
                aggregate_keys={
                    column.key
                    for column in columns
                    if bool(getattr(column, "is_amount", False))
                    and not bool(getattr(column, "is_percent", False))
                },
            )
        return projected, footer_scope

    def _v2_bind_download_scope(self, grid, snapshot, *, complete: bool) -> None:
        bind = getattr(grid, "set_download_scope", None)
        if callable(bind):
            from costflow.services.download_selection import download_session_identity
            from costflow.services.grid_filter_sort import serialize_header_filters

            grid._download_session_identity = download_session_identity(self)
            grid._download_snapshot = snapshot
            local_filters = serialize_header_filters(self.__dict__.get("_v2_grid_header_filters") or {})
            authority = (_cloud_scope_identity(getattr(snapshot, "scope", None)),
                         str(getattr(snapshot, "revision", "")))
            bind((*authority, str(getattr(snapshot, "query_hash", "")),
                  len(getattr(snapshot, "rows", ()) or ())),
                 complete=complete, authority_token=authority,
                 query_token=(_flow_download_filter_key(snapshot), canonical_content_hash(local_filters),
                              self.__dict__.get("_v2_download_external_filter_key", "")))

    @staticmethod
    def _v2_snapshot_is_locally_complete(snapshot) -> bool:
        """Return whether the snapshot rows are a complete verified working set."""

        if snapshot is None:
            return False
        state = str(getattr(snapshot, "state", "ready") or "ready")
        if state not in {"ready", "verified_empty"}:
            return False
        if tuple(getattr(snapshot, "missing_requirements", ()) or ()):
            return False
        if bool(getattr(snapshot, "has_more", False)) or str(
            getattr(snapshot, "next_cursor", "") or ""
        ):
            return False
        source_rows = getattr(snapshot, "rows", ()) or ()
        total_count = int(getattr(snapshot, "total_count", len(source_rows)) or 0)
        return len(source_rows) == total_count

    @staticmethod
    def _v2_cloud_leaf_identities(rows) -> set[str]:
        identities: set[str] = set()
        for row in rows or ():
            row_kind = str(row.raw_cells.get("row_kind") or "").strip().casefold()
            if row.is_group or row_kind in {"group", "header"}:
                continue
            identity = str(
                row.raw_cells.get("_canonical_row_id") or row.row_id or ""
            ).strip()
            if identity:
                identities.add(identity)
        return identities

    def _v2_cloud_cost_totals_note(self) -> str:
        """Return totals only from the verified contract for this cloud view."""
        if self.__dict__.get("_v2_cloud_runtime") is None:
            return ""
        display = self.__dict__.get("_v2_cloud_financial_display")
        mode = getattr(getattr(self, "_v2_view_mode", None), "value", "")
        if display is None or str(getattr(display, "view_key", "") or "") != mode:
            return ""
        metrics = dict(getattr(display, "project_metrics", {}) or {})
        required = ("budget_amount", "incurred_cost", "pending_cost", "dynamic_cost")
        if any(key not in metrics for key in required):
            return ""
        return t("status.cost_totals").format(
            budget=float(metrics["budget_amount"] or 0.0),
            incurred=float(metrics["incurred_cost"] or 0.0),
            pending=float(metrics["pending_cost"] or 0.0),
            dynamic=float(metrics["dynamic_cost"] or 0.0),
        )

    def _v2_publish_cloud_financial_surfaces(self, display) -> None:
        """Publish only values already present in ``display``; never recalculate."""
        grid = self.__dict__.get("_v2_dyn_grid")
        freeze_status = getattr(self, "_v2_update_freeze_status", None)
        if grid is not None and callable(freeze_status):
            freeze_status(grid.frozen_count())
        summary = getattr(self, "_v2_grid_summary_bar", None)
        if summary is not None:
            summary.setText(display.fixed_summary_text)
        strip = getattr(self, "_v2_metric_strip", None)
        if strip is None:
            return
        if display.view_key != ViewMode.COST_SUMMARY.value:
            strip.setVisible(False)
            return
        from costflow.views.shell import theme

        metrics = display.project_metrics
        cards = [
            (
                t("summary.card.projects"),
                f"{display.project_count:,}",
                theme.ACCENT,
            ),
            (
                t("summary.card.budget"),
                f"${metrics.get('budget_amount', 0.0):,.2f}",
                "#2F6FED",
            ),
            (
                t("summary.card.dynamic_cost"),
                f"${metrics.get('dynamic_cost', 0.0):,.2f}",
                "#16A34A",
            ),
            (
                t("summary.card.incurred"),
                f"${metrics.get('incurred_cost', 0.0):,.2f}",
                "#0E9F8E",
            ),
            (
                t("summary.card.pending"),
                f"${metrics.get('pending_cost', 0.0):,.2f}",
                "#D9941F",
            ),
            (
                t("summary.card.remaining_unpaid"),
                f"${metrics.get('remaining_unpaid', 0.0):,.2f}",
                "#6366F1",
            ),
        ]
        strip.set_cards(cards)
        strip.setVisible(True)

    def _v2_apply_header_filters(self) -> None:
        """Filter verified cloud rows without re-entering legacy presenters/DAO."""
        mode = getattr(self, "_v2_view_mode", None)
        if (mode == ViewMode.FLOW and self.__dict__.get("_v2_cloud_flow_query_hash")
                and self._v2_flow_base_is_complete()):
            if not self._v2_restore_flow_base_page():
                self._v2_update_header_markers()
                self._v2_update_filter_status_label()
                return
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        if not self._v2_cloud_authority_active():
            super()._v2_apply_header_filters()
            return
        if snapshot is None:
            return
        grid = getattr(self, "_v2_dyn_grid", None)
        if not isinstance(mode, ViewMode) or grid is None:
            return
        if mode == ViewMode.FLOW and not self._v2_flow_base_is_complete():
            compile_filters = getattr(self, "_v2_flow_server_query_filters", None)
            compiled = compile_filters() if callable(compile_filters) else None
            if compiled is None:
                # The compiler owns the explicit unsupported-condition banner.
                # Keep the last verified surface intact rather than presenting
                # a filter over only the first loaded page.
                self._v2_update_header_markers()
                self._v2_update_filter_status_label()
                return
            if not self._v2_request_flow_query(
                search="",
                header_filters=compiled,
            ):
                self._v2_set_data_state_banner(
                    t("status.cloud.flow_query_unavailable"),
                    tone="error",
                )
            self._v2_update_header_markers()
            self._v2_update_filter_status_label()
            return
        if not self._v2_apply_cloud_filters_locally():
            self._v2_apply_current_cloud_rows_locally()
        self._v2_update_header_markers()

    def _v2_ensure_cloud_change_listener(self, scope, snapshot) -> None:
        if self.__dict__.pop("_v2_skip_cloud_change_listener_once", False):
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(t("status.cloud.live_unavailable"))
                hint.setStyleSheet("color: #b06000; font-weight: bold;")
            return
        runtime = self._v2_cloud_runtime_instance()
        subscribe = getattr(runtime, "subscribe_scope_changes", None)
        if getattr(runtime, "offline_read_identity", None) or not callable(subscribe):
            return
        current = self.__dict__.get("_v2_cloud_change_worker")
        current_scope = self.__dict__.get("_v2_cloud_change_scope")
        if (
            current is not None
            and current.isRunning()
            and _cloud_scope_identity(current_scope) == _cloud_scope_identity(scope)
        ):
            return
        generation = self._v2_cancel_cloud_change_listener()
        worker = CloudChangeListenerWorker(
            runtime=runtime,
            scope=scope,
            generation=generation,
            last_event_id=int(getattr(snapshot, "event_sequence", 0) or 0),
            parent=self,
        )
        worker.changed.connect(self._v2_on_cloud_scope_changed)
        worker.failed.connect(self._v2_on_cloud_change_listener_failed)
        self._v2_retain_cloud_worker(worker)
        self._v2_cloud_change_worker = worker
        self._v2_cloud_change_scope = scope
        worker.start()

    def _v2_cancel_cloud_change_listener(self) -> int:
        generation = int(self.__dict__.get("_v2_cloud_change_generation") or 0) + 1
        self._v2_cloud_change_generation = generation
        worker = self.__dict__.get("_v2_cloud_change_worker")
        if worker is not None and worker.isRunning():
            worker.cancel()
        self._v2_cloud_change_worker = None
        self._v2_cloud_change_scope = None
        return generation

    def _v2_prepare_indexed_flow_grid_updates(self, snapshot, changed_rows):
        """Preflight changed positions in both complete mutable display bases."""
        from costflow.services.flow_row_store import FlowRowStore

        store = snapshot.rows
        if not isinstance(store, FlowRowStore):
            return None
        updates = []
        identities = [row.row_id for row in changed_rows]
        if len(set(identities)) != len(identities):
            raise ValueError("incremental FLOW display identities are duplicated")
        for name in ("_v2_base_grid_rows", "_v2_cloud_flow_base_rows"):
            rows = self.__dict__.get(name)
            if not isinstance(rows, list) or len(rows) != len(store):
                raise ValueError("incremental FLOW display base is incomplete")
            for row in changed_rows:
                position = store.row_id_to_position.get(row.row_id)
                if position is None or rows[position].row_id != row.row_id:
                    raise ValueError("incremental FLOW display position changed")
                updates.append((rows, position, row))
        return updates

    def _v2_on_cloud_scope_changed(self, generation, scope, event) -> None:
        if int(generation) != int(self.__dict__.get("_v2_cloud_change_generation") or 0):
            return
        active_scope = self.__dict__.get("_v2_cloud_change_scope")
        if _cloud_scope_identity(active_scope) != _cloud_scope_identity(scope):
            return
        if _cloud_scope_identity(getattr(event, "scope", None)) != _cloud_scope_identity(scope):
            return
        try:
            mode = ViewMode(str(getattr(scope, "view_key", "") or ""))
        except ValueError:
            return
        if mode != getattr(self, "_v2_view_mode", None):
            return
        target_scope = self._v2_cloud_scope_for_mode(mode)
        if _cloud_scope_identity(scope) != _cloud_scope_identity(target_scope):
            return
        invalidate_ledger = getattr(self, "_v2_invalidate_financial_ledger_candidates", None)
        if callable(invalidate_ledger):
            invalidate_ledger()
        if getattr(event, "project_delta_applied", False) and self._v2_request_committed_project_display(event):
            return
        if str(getattr(event, "event_type", "") or "") == "stream_disconnected":
            self._v2_on_cloud_transport_disconnected(scope)
            return
        if str(getattr(event, "event_type", "") or "") in {"snapshot_pending", "snapshot_unavailable"}:
            own_pending = (event.event_type == "snapshot_pending"
                           and getattr(event, "publication_pending_code", "") in {
                               "runtime_snapshot_pending", "runtime_transfer_pending"}
                           and self._v2_leaf_edit_event_is_own(event))
            if not own_pending:
                # Gaps, disconnect/revalidation waits and foreign events have
                # no locally verified causal link to a successful own command.
                self._v2_cloud_leaf_edit_acks = {}
                self._v2_cloud_leaf_edit_pending_generation = None
                self._v2_cloud_leaf_edit_epoch = int(self.__dict__.get("_v2_cloud_leaf_edit_epoch") or 0) + 1
            key = "results_pending" if event.event_type == "snapshot_pending" else "results_unavailable"
            self._v2_cloud_page_unavailable_reason = {"message_key": "status.cloud." + key}
            self._v2_cloud_showing_last_known = self.__dict__.get("_v2_cloud_snapshot") is not None
            self._v2_update_transient_read_only_state()
            if getattr(event, "publication_pending_code", "") == "source_flow_preparing":
                current_state = self.__dict__.get("_v2_cloud_authority_state")
                current_generation = current_state.current_generation(scope) if current_state is not None else 0
                binding = (_cloud_scope_identity(scope), getattr(event, "operation_id", ""),
                    current_state, current_generation, self._v2_cloud_runtime_instance())
                if self.__dict__.get("_v2_source_flow_wait_binding") != binding:
                    self._v2_source_flow_wait_binding = binding
                    if current_state is not None:
                        self._v2_schedule_cloud_read_recovery(scope, current_generation, delay_ms=5000)
            return
        state = self.__dict__.get("_v2_cloud_authority_state")
        if state is None:
            return
        payload = getattr(event, "payload", None)
        acks = self.__dict__.get("_v2_cloud_leaf_edit_acks") or {}
        active = self.__dict__.get("_v2_cloud_active_mutation") or {}
        own_event = self._v2_leaf_edit_event_is_own(event)
        if (acks or (active.get("context") or {}).get("leaf_edit_contract")) and not own_event:
            self._v2_cloud_leaf_edit_acks = {}
            self._v2_cloud_leaf_edit_pending_generation = None
            self._v2_cloud_leaf_edit_epoch = int(self.__dict__.get("_v2_cloud_leaf_edit_epoch") or 0) + 1
            self._v2_update_cloud_grid_editability()
        personal_history = self.__dict__.get("_v2_undo_stack")
        if (str(getattr(event, "actor_id", "") or "") == str(self.__dict__.get("_v2_cloud_account_id") or "")
                and callable(getattr(personal_history, "request_refresh", None))):
            personal_history.request_refresh()
        if isinstance(payload, dict) and isinstance(payload.get("source_meta"), dict):
            accept_source_meta = getattr(self, "_v2_accept_source_meta", None)
            if callable(accept_source_meta):
                accept_source_meta(payload["source_meta"])
            if str(getattr(event, "entity_type", "") or "") == "source_metadata":
                # The notification updates the label immediately. Revalidate
                # its small snapshot so restart/offline restore keeps that same
                # authoritative success, without invalidating financial views.
                refresh_source_status = getattr(self, "_v2_request_source_status", None)
                if callable(refresh_source_status):
                    refresh_source_status(force=True)
        if str(getattr(event, "entity_type", "") or "") in {"source_metadata", "edit_history"}:
            unconfirmed_ack = any(ack.get("unconfirmed_operation") for ack in acks.values())
            if unconfirmed_ack or (active.get("context") or {}).get("unconfirmed_operation"):
                self._v2_update_cloud_grid_editability()
            if unconfirmed_ack:
                # An isolated history wake-up also converges through the
                # existing verified snapshot retry; no indefinite input fence.
                self._v2_schedule_cloud_read_recovery(scope, state.current_generation(scope))
            return
        if bool(getattr(event, "source_status_refresh", False)):
            request_source_status = getattr(self, "_v2_request_source_status", None)
            if callable(request_source_status):
                request_source_status(force=True)
        if str(getattr(event, "entity_type", "") or "") in {
            "project_master",
            "project_profile",
            "user_project_permission",
            "permission_rule",
        }:
            # Keep the existing directory usable while a complete Project Info
            # revision is loaded.  Successful validation replaces it atomically;
            # a failed refresh must not make the current project disappear.
            if (str(getattr(event, "entity_type", "") or "") != "project_profile"
                    or self._v2_profile_event_needs_catalog_read(scope)):
                self._v2_request_navigation_project_catalog(force=True)
        if str(getattr(event, "entity_type", "") or "") == "user_column_pref":
            view_key = str(getattr(event, "entity_id", "") or "").strip()
            if view_key == str(getattr(scope, "view_key", "") or ""):
                raw = payload if isinstance(payload, dict) else {}
                preferences = raw.get("preferences_json")
                if not isinstance(preferences, dict):
                    preferences = raw.get("preferences")
                if isinstance(preferences, dict):
                    flow_page_request_active = bool(
                        mode == ViewMode.FLOW
                        and self.__dict__.get("_v2_cloud_flow_pending_cursor")
                        and self.__dict__.get("_v2_cloud_snapshot_worker") is not None
                    )
                    flow_query_request_active = bool(
                        mode == ViewMode.FLOW
                        and (
                            self.__dict__.get("_v2_cloud_flow_pending_query_hash")
                            or (
                                self.__dict__.get("_v2_cloud_flow_query_hash")
                                and self.__dict__.get("_v2_cloud_flow_pending_cursor")
                            )
                        )
                    )
                    revision = str(raw.get("revision") or getattr(event, "revision", "") or "")
                    updated = state.apply_preference_update(
                        scope,
                        preferences=preferences,
                        revision=revision,
                        event_sequence=int(getattr(event, "sequence", 0) or 0),
                    )
                    if updated is not None:
                        self._v2_cloud_snapshot = updated
                        if mode == ViewMode.FLOW:
                            base = self.__dict__.get(
                                "_v2_cloud_flow_base_snapshot"
                            )
                            if base is not None:
                                self._v2_cloud_flow_base_snapshot = (
                                    _flow_snapshot_with_preference_authority(
                                        base,
                                        updated,
                                    )
                                )
                            old_prefetch = self.__dict__.get(
                                "_v2_cloud_flow_prefetch_worker"
                            )
                            if old_prefetch is not None:
                                self._v2_cancel_flow_prefetch()
                                current_generation = state.current_generation(scope)
                                refreshed_base = self.__dict__.get(
                                    "_v2_cloud_flow_base_snapshot"
                                )
                                if (
                                    refreshed_base is not None
                                    and current_generation is not None
                                ):
                                    self._v2_start_flow_prefetch(
                                        scope,
                                        current_generation,
                                        refreshed_base,
                                    )
                            if flow_query_request_active:
                                search = str(
                                    self.__dict__.get(
                                        "_v2_cloud_flow_search_query"
                                    )
                                    or ""
                                )
                                dialog = self.__dict__.get(
                                    "_v2_cloud_flow_search_dialog"
                                )
                                if self._v2_flow_base_is_complete():
                                    if self._v2_finish_flow_query_from_complete_base():
                                        return
                                elif self._v2_request_flow_query(
                                    search=search,
                                    search_dialog=dialog,
                                ):
                                    return
                                message = t("status.cloud.flow_query_unavailable")
                                worker = self.__dict__.get(
                                    "_v2_cloud_snapshot_worker"
                                )
                                if worker is not None:
                                    cancel = getattr(worker, "cancel", None)
                                    if callable(cancel):
                                        cancel()
                                self._v2_cloud_snapshot_worker = None
                                self._v2_finish_flow_query_search_failure(message)
                                self._v2_set_data_state_banner(
                                    message,
                                    tone="error",
                                )
                            elif flow_page_request_active:
                                old_worker = self.__dict__.get(
                                    "_v2_cloud_snapshot_worker"
                                )
                                if old_worker is not None:
                                    cancel = getattr(old_worker, "cancel", None)
                                    if callable(cancel):
                                        cancel()
                                self._v2_cloud_snapshot_worker = None
                                self._v2_cloud_flow_pending_cursor = ""
                                if self._v2_request_next_flow_page(
                                    load_all=bool(
                                        self.__dict__.get("_v2_cloud_flow_load_all")
                                    )
                                ):
                                    return
                                self._v2_cloud_page_unavailable_reason = {
                                    "message_key": "status.cloud.page_unavailable"
                                }
                                self._v2_update_transient_read_only_state()
                    return
        current = self.__dict__.get("_v2_cloud_snapshot")
        if (
            str(getattr(event, "event_type", "") or "") == "snapshot_reloaded"
            and isinstance(payload, dict)
            and payload.get("incremental_verified") is not True
            and not self.__dict__.get("_v2_cloud_showing_last_known")
            and current is not None
            and str(getattr(event, "revision", "") or "") == current.revision
            and int(getattr(event, "sequence", 0) or 0) == current.event_sequence
            and str(getattr(event, "content_hash", "") or "") == current.content_hash
        ):
            paging = payload.get("paging")
            paging = paging if isinstance(paging, dict) else {}
            if (
                str(paging.get("logical_hash") or "") == current.logical_hash
                and str(paging.get("full_content_hash") or "")
                == current.full_content_hash
                and int(paging.get("total_count") or 0) == current.total_count
            ):
                self._v2_cloud_sse_unavailable_reason = ""
                self._v2_update_transient_read_only_state()
                return
        if (
            str(getattr(event, "event_type", "") or "") == "snapshot_reloaded"
            and isinstance(payload, dict)
            and (payload.get("incremental_verified") is True or getattr(event, "flow_display_delta", None) is not None)
        ):
            try:
                snapshot = state.apply_flow_incremental(scope, event)
                changed_snapshot = replace(
                    snapshot,
                    rows=(event.flow_display_delta.upserts if getattr(event, "flow_display_delta", None) is not None
                          else tuple(payload.get("incremental_rows") or ())),
                )
                changed_grid_rows, flat_layout, metadata = (
                    self._v2_cloud_grid_rows_with_metadata(
                        changed_snapshot,
                        ViewMode.FLOW,
                    )
                )
                if not flat_layout:
                    raise ValueError("incremental FLOW rows are not flat")
                source_delta = getattr(event, "flow_display_delta", None)
                source_update = source_delta is not None and source_delta.source_update
                source_bases = {}
                if source_update:
                    changed_by_id = {row.row_id: row for row in changed_grid_rows}
                    for name in ("_v2_base_grid_rows", "_v2_cloud_flow_base_rows"):
                        old_rows = self.__dict__.get(name) or ()
                        by_id = {row.row_id: row for row in old_rows}
                        if len(by_id) != len(old_rows):
                            raise ValueError("source FLOW display base has duplicate identities")
                        by_id.update(changed_by_id)
                        source_bases[name] = [by_id[identity] for identity in snapshot.rows.identity_order]
                    old_sources = current.payload.get("candidate_sources") if current is not None else None
                    new_sources = snapshot.payload.get("candidate_sources")
                    # Upserts above already carry the new edit routes. Existing rows
                    # keep their directories when the verified catalogs are equal.
                    if not new_sources or old_sources != new_sources:
                        source_bases = _rebind_flow_candidate_directories(snapshot, source_bases)
                    base_updates = None
                else:
                    base_updates = self._v2_prepare_indexed_flow_grid_updates(snapshot, changed_grid_rows)
                local_presentation = self._v2_cloud_flow_local_presentation_active()
                if not local_presentation:
                    if source_update:
                        self._v2_dyn_grid.reconcile_authoritative_rows(rows=source_bases["_v2_cloud_flow_base_rows"])
                    else:
                        self._v2_dyn_grid.patch_authoritative_rows(rows=changed_grid_rows)
            except Exception:
                # The normal invalidation path below remains the fail-closed
                # authority fallback for any malformed or stale delta.
                pass
            else:
                if source_update:
                    self.__dict__.update(source_bases)
                    for identity in source_delta.deletes:
                        self.__dict__.setdefault("_v2_cloud_row_metadata", {}).pop(identity, None)
                elif base_updates is not None:
                    for rows, position, row in base_updates:
                        rows[position] = row
                else:
                    changed_by_id = {row.row_id: row for row in changed_grid_rows}
                    for name in ("_v2_base_grid_rows", "_v2_cloud_flow_base_rows"):
                        self.__dict__[name] = [
                            changed_by_id.get(row.row_id, row)
                            for row in self.__dict__.get(name) or ()
                        ]
                self.__dict__.setdefault("_v2_cloud_row_metadata", {}).update(metadata)
                self._v2_cloud_snapshot = snapshot
                self._v2_cloud_flow_base_snapshot = snapshot
                self._v2_cloud_flow_logical_hash = snapshot.logical_hash
                self._v2_cloud_flow_base_logical_hash = snapshot.base_logical_hash
                self._v2_cloud_flow_total_count = snapshot.total_count
                self._v2_cloud_flow_base_total_count = snapshot.base_total_count
                self._v2_cloud_flow_next_cursor = ""
                self._v2_cloud_flow_base_next_cursor = ""
                self._v2_cloud_flow_base_verified_complete = True
                footer_valid = False
                reapply_local_filters = getattr(
                    self,
                    "_v2_apply_cloud_filters_locally",
                    None,
                )
                local_filters_reapplied = bool(
                    callable(reapply_local_filters)
                    and reapply_local_filters(only_if_active=True, incremental=True)
                )
                if local_filters_reapplied:
                    # Rebuild the current working set from the newly patched
                    # complete base. Reusing the previous working rows would
                    # make an active local filter or sort stale after SSE.
                    footer_valid = True
                else:
                    try:
                        display, footer = self._v2_cloud_financial_binding(
                            snapshot,
                            ViewMode.FLOW,
                            self._v2_cloud_flow_base_rows,
                        )
                    except CloudFinancialDisplayError:
                        pass
                    else:
                        self._v2_set_cloud_flow_presentation_source(
                            self._v2_cloud_flow_base_rows,
                            complete=True,
                            flat_layout=True,
                        )
                        if local_presentation:
                            self._v2_apply_current_cloud_flow_presentation(footer=footer, incremental=True,
                                changed_rows=changed_grid_rows if not source_update and getattr(event, "flow_display_delta", None) is not None else None)
                        else:
                            self._v2_dyn_grid.set_footer_row(footer)
                        self._v2_cloud_financial_display = display
                        self._v2_publish_cloud_financial_surfaces(display)
                        footer_valid = True
                hint = getattr(self, "lbl_table_hint", None)
                if hint is not None:
                    hint.setText(
                        t("status.cloud.authoritative_rows").format(
                            view=t("view.flow"),
                            loaded=snapshot.total_count,
                            total=snapshot.total_count,
                        )
                    )
                    hint.setStyleSheet("color: #107c41; font-weight: bold;")
                if footer_valid:
                    if source_update:
                        if _cloud_scope_identity(self.__dict__.get("_v2_cloud_loading_scope")) == _cloud_scope_identity(scope):
                            # This checked successor now owns the display. An
                            # older concurrent full read must not clear it on
                            # a later version-fence failure (or publish old rows).
                            worker = self.__dict__.get("_v2_cloud_snapshot_worker")
                            if worker is not None:
                                worker.cancel()
                            state.begin(scope)
                            self._v2_cloud_snapshot_worker = None
                            self._v2_cloud_loading_scope = None
                            self._v2_cloud_prepared_grid = None
                        timer = self.__dict__.get("_v2_cloud_read_recovery_timer")
                        if timer is not None:
                            timer.stop()
                        self._v2_source_flow_wait_binding = None
                        self._v2_cloud_showing_last_known = False
                        self._v2_cloud_page_unavailable_reason = None
                        self._v2_update_transient_read_only_state()
                    return
        if (own_event and (active.get("context") or {}).get("leaf_edit_observed_event") is event):
            # The same in-flight command still owns the busy fence. Its ACK
            # invalidates runtime authority before the completion callback
            # requests a verified read. Starting that read here lets the ACK
            # invalidate it mid-validation and retire the edit's own proof.
            # Keep the exact signal for ACK matching; do not authorize data
            # or input from SSE, and leave foreign/gap events on the read path.
            return
        if mode == ViewMode.FLOW:
            self._v2_defer_flow_search_for_reload()
        state.invalidate(scope)
        clear_scoped_workbenches = getattr(
            self,
            "_v2_clear_scoped_workbench_authority",
            None,
        )
        if callable(clear_scoped_workbenches):
            clear_scoped_workbenches(
                t("status.cloud.scope_revalidating")
            )
        prefetch_permissions = getattr(
            self,
            "_v2_prefetch_business_permissions",
            None,
        )
        if callable(prefetch_permissions):
            prefetch_permissions(force=True)
        mode = ViewMode(str(getattr(scope, "view_key", "")))
        # A valid same-scope SSE invalidation is only a signal to perform an
        # authoritative reread. It is not business row data, so keep the last
        # verified surface visible and read-only while that reread is pending;
        # the normal verification/failure path still rejects an invalid
        # replacement and never applies values from the event payload.
        self._v2_request_authoritative_view(
            mode,
            preserve_verified_surface=True,
        )

    def _v2_on_cloud_transport_disconnected(self, scope) -> None:
        """Hide stale authority immediately while the runtime reconnects."""
        self._v2_cloud_leaf_edit_acks = {}
        self._v2_cloud_leaf_edit_pending_generation = None
        state = self.__dict__.get("_v2_cloud_authority_state")
        current = self.__dict__.get("_v2_cloud_snapshot")
        if state is not None and current is not None:
            self._v2_cloud_transport_epoch = (
                int(self.__dict__.get("_v2_cloud_transport_epoch") or 0) + 1
            )
            self._v2_cloud_sse_unavailable_reason = {
                "message_key": "status.cloud.live_readonly",
                "diagnostics_id": "",
            }
            self._v2_update_transient_read_only_state()
            return
        loading_scope = self.__dict__.get("_v2_cloud_loading_scope")
        worker = self.__dict__.get("_v2_cloud_snapshot_worker")
        generation = int(getattr(worker, "_generation", 0) or 0)
        current_refresh = (
            state is not None
            and generation > 0
            and _cloud_scope_identity(loading_scope) == _cloud_scope_identity(scope)
            and state.is_current(scope, generation)
        )
        if state is not None and not current_refresh:
            state.invalidate(scope)
        self._v2_cloud_transport_epoch = (
            int(self.__dict__.get("_v2_cloud_transport_epoch") or 0) + 1
        )
        clear_permissions = getattr(self, "_v2_clear_permission_snapshot", None)
        if callable(clear_permissions):
            clear_permissions()
        clear_project_mapping = getattr(
            self,
            "_v2_clear_project_mapping_workers",
            None,
        )
        if callable(clear_project_mapping):
            clear_project_mapping(
                reason=t("status.cloud.connection_mapping_cancelled"),
                notify=True,
            )
        clear_scoped_workbenches = getattr(
            self,
            "_v2_clear_scoped_workbench_authority",
            None,
        )
        if callable(clear_scoped_workbenches):
            clear_scoped_workbenches(t("status.cloud.connection_scope_hidden"))
        mode = ViewMode(str(getattr(scope, "view_key", "")))
        resume_load_all = bool(
            mode == ViewMode.FLOW
            and self.__dict__.get("_v2_cloud_flow_load_all")
            and self.__dict__.get("_v2_cloud_flow_next_cursor")
        )
        resume_action = self.__dict__.get("_v2_cloud_flow_pending_action")
        self._v2_publish_cloud_empty_state(
            mode,
            _semantic_cloud_message("status.cloud.connection_stale_hidden"),
        )
        if resume_load_all:
            self._v2_cloud_flow_resume_load_all = True
            self._v2_cloud_flow_resume_action = resume_action

    def _v2_on_cloud_change_listener_failed(self, generation, scope, error) -> None:
        if int(generation) != int(self.__dict__.get("_v2_cloud_change_generation") or 0):
            return
        if _cloud_scope_identity(
            self.__dict__.get("_v2_cloud_change_scope")
        ) != _cloud_scope_identity(scope):
            return
        try:
            mode = ViewMode(str(getattr(scope, "view_key", "") or ""))
        except ValueError:
            return
        if mode != getattr(self, "_v2_view_mode", None):
            return
        target_scope = self._v2_cloud_scope_for_mode(mode)
        if _cloud_scope_identity(scope) != _cloud_scope_identity(target_scope):
            return
        if _is_cloud_auth_failure(error):
            self._v2_handle_cloud_auth_failure(error)
            return
        self._v2_cancel_cloud_change_listener()
        state = self.__dict__.get("_v2_cloud_authority_state")
        if state is not None:
            state.invalidate(scope)
        prefetch_permissions = getattr(
            self,
            "_v2_prefetch_business_permissions",
            None,
        )
        if callable(prefetch_permissions):
            prefetch_permissions(force=True)
        message = _ui_error_message("status.cloud.listener_unavailable", error,
                                    context="cloud_authority._v2_on_cloud_change_listener_failed")
        current = self.__dict__.get("_v2_cloud_snapshot")
        if current is not None and _cloud_scope_identity(current.scope) == _cloud_scope_identity(scope):
            self._v2_set_data_state_banner(message, tone="warning")
        else:
            self._v2_publish_cloud_empty_state(mode, message)
        # Revalidate the snapshot once, but do not immediately attach another
        # listener to the same failed transport and create an unbounded
        # fail/reload/resubscribe loop.  A later refresh/reconnect retries it.
        self._v2_skip_cloud_change_listener_once = True
        self._v2_request_authoritative_view(mode, preserve_verified_surface=True)

    def _v2_publish_authoritative_composite(
        self,
        snapshot,
        mode: ViewMode,
    ) -> bool:
        """Publish composite views only from their explicit server presentation."""
        composite_modes = {
            ViewMode.PROJECT_BUDGET,
            ViewMode.PAYMENT,
            ViewMode.METRICS,
            ViewMode.COST_REPORT,
        }
        if mode not in composite_modes:
            return False
        kind = str((snapshot.presentation or {}).get("kind") or "")
        if kind != mode.value:
            self._v2_publish_cloud_candidate_error(
                mode,
                _semantic_cloud_message(
                    "status.cloud.presentation_missing",
                    view=mode.value,
                ),
            )
            return False
        if mode == ViewMode.COST_REPORT:
            return self._v2_publish_cloud_cost_report(snapshot)
        if mode == ViewMode.PAYMENT:
            return self._v2_publish_cloud_payment(snapshot)
        if mode == ViewMode.METRICS:
            return self._v2_publish_cloud_metrics(snapshot)
        return self._v2_publish_cloud_project_budget(snapshot)

    def _v2_publish_cloud_cost_report(self, snapshot) -> bool:
        widget = getattr(self, "_v2_cost_report_widget", None)
        stack = getattr(self, "_v2_center_stack", None)
        widget_payload = (snapshot.presentation or {}).get("widget_payload")
        raw_snapshots = (
            widget_payload.get("snapshots") if isinstance(widget_payload, dict) else None
        )
        schema_version = (
            str(widget_payload.get("schema_version") or "")
            if isinstance(widget_payload, dict)
            else ""
        )
        capture_action = (
            widget_payload.get("capture_action") if isinstance(widget_payload, dict) else None
        )
        history_action = (
            widget_payload.get("history_action") if isinstance(widget_payload, dict) else None
        )
        export_authority = (
            str(widget_payload.get("export_authority") or "")
            if isinstance(widget_payload, dict)
            else ""
        )
        if (
            widget is None
            or stack is None
            or schema_version != "cost_report_widget.v1"
            or not isinstance(raw_snapshots, list)
            or export_authority != "cloud_snapshot_payload"
        ):
            self._v2_publish_cloud_candidate_error(
                ViewMode.COST_REPORT,
                _semantic_cloud_message("status.cloud.cost_report_incomplete"),
            )
            return False
        if not _valid_cost_report_capture_action(
            capture_action
        ) or not _valid_cost_report_history_action(history_action):
            self._v2_publish_cloud_candidate_error(
                ViewMode.COST_REPORT,
                _semantic_cloud_message(
                    "status.cloud.cost_report_lifecycle_invalid"
                ),
            )
            return False
        row_ids = {
            str((row.get("values") or {}).get("id") or row.get("entity_id") or "")
            for row in snapshot.rows
        }
        lifecycle_actions: dict[str, dict[str, Any]] = {}
        for row in snapshot.rows:
            snapshot_id = str((row.get("values") or {}).get("id") or row.get("entity_id") or "")
            descriptor = (row.get("row_actions") or {}).get("snapshot_lifecycle")
            project_id = str((row.get("values") or {}).get("project_id") or "")
            if not _valid_cost_report_lifecycle_action(
                descriptor,
                snapshot_id=snapshot_id,
                project_id=project_id,
            ):
                self._v2_publish_cloud_candidate_error(
                    ViewMode.COST_REPORT,
                    _semantic_cloud_message(
                        "status.cloud.cost_report_lifecycle_invalid"
                    ),
                )
                return False
            lifecycle_actions[snapshot_id] = dict(descriptor)
        snapshots = []
        required = {"id", "project_id", "label", "created_at", "author", "total_dynamic"}
        for item in raw_snapshots:
            if not isinstance(item, dict):
                self._v2_publish_cloud_candidate_error(
                    ViewMode.COST_REPORT,
                    _semantic_cloud_message("status.cloud.cost_report_invalid"),
                )
                return False
            values = dict(item)
            if any(key not in values for key in required):
                self._v2_publish_cloud_candidate_error(
                    ViewMode.COST_REPORT,
                    _semantic_cloud_message("status.cloud.cost_report_incomplete"),
                )
                return False
            if str(values["id"]) not in row_ids:
                self._v2_publish_cloud_candidate_error(
                    ViewMode.COST_REPORT,
                    _semantic_cloud_message(
                        "status.cloud.cost_report_identity_mismatch"
                    ),
                )
                return False
            snapshots.append(
                {
                    "id": str(values["id"]),
                    "project_id": str(values["project_id"]),
                    "project_name": str(values.get("project_name") or values["project_id"]),
                    "label": str(values.get("label") or ""),
                    "created_at": values.get("created_at"),
                    "author": str(values.get("author") or ""),
                    "total_dynamic": values.get("total_dynamic"),
                }
            )
        if {str(item["id"]) for item in raw_snapshots} != row_ids:
            self._v2_publish_cloud_candidate_error(
                ViewMode.COST_REPORT,
                _semantic_cloud_message("status.cloud.cost_report_rows_incomplete"),
            )
            return False
        self._v2_cloud_cost_report_actions = {
            "capture": dict(capture_action),
            "history": dict(history_action),
            "export_authority": export_authority,
        }
        self._v2_cloud_cost_report_payloads = {
            str(item["id"]): dict(item) for item in raw_snapshots
        }
        self._v2_cloud_cost_report_lifecycle = lifecycle_actions
        widget.load_snapshots(snapshots)
        stack.setCurrentWidget(widget)
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(
                t("status.cloud.authoritative_cost_reports").format(count=len(snapshots))
            )
            hint.setStyleSheet("color: #107c41; font-weight: bold;")
        return True

    def _v2_publish_cloud_payment(self, snapshot) -> bool:
        widget_payload = (snapshot.presentation or {}).get("widget_payload")
        widget = getattr(self, "_v2_payment_widget", None)
        stack = getattr(self, "_v2_center_stack", None)
        if not isinstance(widget_payload, dict) or widget is None or stack is None:
            self._v2_publish_cloud_candidate_error(
                ViewMode.PAYMENT,
                _semantic_cloud_message("status.cloud.payment_incomplete"),
            )
            return False
        try:
            if str(widget_payload.get("schema_version") or "") != "payment_widget.v1":
                raise ValueError("payment widget schema is unsupported")
            if str(widget_payload.get("granularity") or "") != "month":
                raise ValueError("payment canonical granularity must be month")
            by_granularity = widget_payload.get("timelines_by_granularity")
            required_granularities = {"month", "week", "half_month", "quarter"}
            if (
                not isinstance(by_granularity, dict)
                or set(by_granularity) != required_granularities
            ):
                raise ValueError("payment granularity projections are incomplete")
            canonical_timelines = _payment_timeline_payload_map(widget_payload.get("timelines"))
            month_timelines = _payment_timeline_payload_map(by_granularity["month"])
            if canonical_timelines != month_timelines:
                raise ValueError("payment canonical timeline does not match month projection")
            selected_granularity = str(widget.current_granularity() or "")
            if selected_granularity not in required_granularities:
                raise ValueError("payment selected granularity is unsupported")
            timelines = _payment_timelines_from_payload(
                _payment_timeline_payload_map(by_granularity[selected_granularity])
            )
            _require_mapping_keys(
                widget_payload,
                {
                    "desc_by_code",
                    "project_names",
                    "amounts_by_project",
                    "combined_by_code",
                    "all_codes",
                    "budget_total_by_project",
                    "incurred_total_by_project",
                },
            )
            widget.load(
                timelines,
                desc_by_code=dict(widget_payload["desc_by_code"]),
                project_names=dict(widget_payload["project_names"]),
                amounts_by_project=_payment_amounts_from_payload(
                    widget_payload["amounts_by_project"],
                    widget_payload.get("amount_cost_code_keys_by_project", {}),
                ),
                combined_by_code=dict(widget_payload["combined_by_code"]),
                all_codes=list(widget_payload["all_codes"]),
                budget_total_by_project=dict(widget_payload["budget_total_by_project"]),
                incurred_total_by_project=dict(widget_payload["incurred_total_by_project"]),
            )
        except (TypeError, ValueError) as exc:
            self._v2_publish_cloud_candidate_error(
                ViewMode.PAYMENT,
                _ui_error_message(
                    "status.cloud.payment_invalid",
                    exc,
                    context="cloud_authority.payment_payload",
                ),
            )
            return False
        stack.setCurrentWidget(widget)
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(_authoritative_payment_hint(len(timelines)))
            hint.setStyleSheet("color: #107c41; font-weight: bold;")
        return True

    def _v2_on_payment_granularity_changed(self, _granularity: str) -> None:
        """Reload payment authority; never aggregate business rows locally in cloud mode."""
        if self._v2_cloud_authority_active():
            snapshot = self.__dict__.get("_v2_cloud_snapshot")
            snapshot_view = str(getattr(getattr(snapshot, "scope", None), "view_key", "") or "")
            if snapshot is not None and snapshot_view == ViewMode.PAYMENT.value:
                self._v2_publish_cloud_payment(snapshot)
            else:
                self._v2_request_authoritative_view(ViewMode.PAYMENT)
            return
        self._v2_load_payment_view()

    def _v2_publish_cloud_metrics(self, snapshot) -> bool:
        widget_payload = (snapshot.presentation or {}).get("widget_payload")
        widget = getattr(self, "_v2_metrics_widget", None)
        stack = getattr(self, "_v2_center_stack", None)
        if not isinstance(widget_payload, dict) or widget is None or stack is None:
            self._v2_publish_cloud_candidate_error(
                ViewMode.METRICS,
                _semantic_cloud_message("status.cloud.metrics_incomplete"),
            )
            return False
        try:
            if str(widget_payload.get("schema_version") or "") != "metrics_widget.v1":
                raise ValueError("metrics widget schema is unsupported")
            required = {"building", "benchmark", "contract", "available_benchmarks"}
            if any(key not in widget_payload for key in required):
                raise ValueError("metrics widget payload is incomplete")
            mutation_descriptors: dict[tuple[str, str, str], dict[str, Any]] = {}
            building = _metric_table_from_payload(
                widget_payload["building"],
                kind="building",
                mutation_descriptors=mutation_descriptors,
            )
            benchmark = _metric_table_from_payload(
                widget_payload["benchmark"],
                kind="benchmark",
                mutation_descriptors=mutation_descriptors,
            )
            contract = _metric_table_from_payload(
                widget_payload["contract"],
                kind="contract",
                mutation_descriptors=mutation_descriptors,
            )
            benchmarks = widget_payload.get(
                "available_benchmark_keys",
                widget_payload["available_benchmarks"],
            )
            if not isinstance(benchmarks, list) or any(
                not isinstance(value, str) or not value for value in benchmarks
            ):
                raise TypeError("metrics benchmark options are malformed")
            from costflow.cost_logic import canonical_area_type

            benchmarks = [canonical_area_type(value) for value in benchmarks]
            if any(not value for value in benchmarks):
                raise ValueError("metrics benchmark identity is malformed")
        except (TypeError, ValueError) as exc:
            self._v2_publish_cloud_candidate_error(
                ViewMode.METRICS,
                _ui_error_message(
                    "status.cloud.metrics_invalid",
                    exc,
                    context="cloud_authority.metrics_payload",
                ),
            )
            return False
        self._v2_cloud_metrics_mutations = mutation_descriptors
        widget.set_benchmark_options(benchmarks)
        widget.load(building, benchmark, contract)
        stack.setCurrentWidget(widget)
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(
                t("status.cloud.authoritative_metrics").format(
                    count=sum(len(table.rows) for table in (building, benchmark, contract))
                )
            )
            hint.setStyleSheet("color: #107c41; font-weight: bold;")
        return True

    def _v2_publish_cloud_project_budget(self, snapshot) -> bool:
        widget_payload = (snapshot.presentation or {}).get("widget_payload")
        widget = getattr(self, "_v2_budget_workbook", None)
        stack = getattr(self, "_v2_center_stack", None)
        if not isinstance(widget_payload, dict) or widget is None or stack is None:
            self._v2_publish_cloud_candidate_error(
                ViewMode.PROJECT_BUDGET,
                _semantic_cloud_message("status.cloud.project_budget_incomplete"),
            )
            return False
        try:
            if str(widget_payload.get("schema_version") or "") != "project_budget_widget.v1":
                raise ValueError("project budget widget schema is unsupported")
            versions = widget_payload.get("versions")
            if not isinstance(versions, list) or any(
                not isinstance(version, dict) for version in versions
            ):
                raise TypeError("project budget versions are malformed")
            version_ids = {str(version.get("version_id") or "") for version in versions}
            if "" in version_ids:
                raise ValueError("project budget version identity is missing")
            action_descriptors: dict[str, dict[str, Any]] = {}
            row_version_ids: set[str] = set()
            for row in snapshot.rows:
                version_id = str((row.get("values") or {}).get("version_id") or row["row_key"])
                row_version_ids.add(version_id)
                descriptor = (row.get("row_actions") or {}).get("budget_version")
                if not isinstance(descriptor, dict):
                    raise ValueError("project budget action descriptor is missing")
                action_descriptors[version_id] = dict(descriptor)
            if row_version_ids != version_ids or set(action_descriptors) != version_ids:
                raise ValueError("project budget row/version identity mismatch")
            from costflow.services.project_directory import current_project_directory

            directory = current_project_directory(self)
            directory_scope = tuple(getattr(snapshot.scope, "project_ids", ()) or ())
            if str(snapshot.scope.project_id) != "__org__":
                directory_scope = (str(snapshot.scope.project_id),)
            widget.load_authoritative(
                widget_payload,
                action_descriptors=action_descriptors,
                submit_action=self._v2_submit_cloud_descriptor_action,
                project_directory=directory,
                directory_revision=self.__dict__.get("_nav_cloud_project_catalog_revision", ""),
                directory_project_ids=directory_scope or None,
                directory_context=(self.__dict__.get("_v2_cloud_account_id"),
                                   self.__dict__.get("_v2_cloud_org_id"),
                                   self.__dict__.get("_v2_cloud_transport_epoch")),
            )
            if directory is None:
                self._v2_request_navigation_project_catalog()
        except (TypeError, ValueError) as exc:
            self._v2_publish_cloud_candidate_error(
                ViewMode.PROJECT_BUDGET,
                _ui_error_message(
                    "status.cloud.project_budget_invalid",
                    exc,
                    context="cloud_authority.project_budget_payload",
                ),
            )
            return False
        stack.setCurrentWidget(widget)
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(t("status.cloud.authoritative_project_budget"))
            hint.setStyleSheet("color: #107c41; font-weight: bold;")
        return True

    def _v2_submit_cloud_descriptor_action(
        self,
        descriptor: dict[str, Any],
        operation: str,
        payload: dict[str, Any],
    ) -> bool:
        """Submit one server-supplied row action without deriving local authority."""
        allowed = descriptor.get("operations")
        if (
            not isinstance(allowed, list)
            or operation not in allowed
            or not str(descriptor.get("entity_type") or "")
            or not str(descriptor.get("entity_id") or "")
            or not str(descriptor.get("expected_revision") or "")
            or not isinstance(descriptor.get("payload"), dict)
        ):
            raise ValueError("cloud row action descriptor is invalid")
        factory = self.__dict__.get("_v2_cloud_mutation_factory")
        if factory is None:
            from costflow.services.cloud_runtime import MutationCommand

            factory = MutationCommand
        operation_id = uuid.uuid4().hex
        merged_payload = dict(descriptor["payload"])
        merged_payload.update(dict(payload or {}))
        kwargs = {
            "operation": str(operation),
            "entity_type": str(descriptor["entity_type"]),
            "entity_id": str(descriptor["entity_id"]),
            "field_key": "",
            "expected_revision": str(descriptor["expected_revision"]),
            "payload": merged_payload,
            "idempotency_key": operation_id,
            "client_mutation_id": operation_id,
        }
        self._v2_cloud_mutation_context = {
            "factory": factory,
            "kwargs": kwargs,
            "proposed_value": merged_payload,
        }
        return self._v2_dispatch_authoritative_mutation(factory(**kwargs))

    def _v2_submit_cloud_field_descriptor(
        self,
        descriptor: dict[str, Any],
        new_value: Any,
    ) -> bool:
        """Submit one composite-widget field descriptor through cloud authority."""
        field_key = str(descriptor.get("field_key") or "")
        operation = str(descriptor.get("operation") or "")
        if not _valid_metric_mutation_descriptor(descriptor, field=field_key):
            raise ValueError("cloud field mutation descriptor is invalid")
        factory = self.__dict__.get("_v2_cloud_mutation_factory")
        if factory is None:
            from costflow.services.cloud_runtime import MutationCommand

            factory = MutationCommand
        operation_id = uuid.uuid4().hex
        payload = dict(descriptor["payload"])
        payload["new_value"] = new_value
        kwargs = {
            "operation": operation,
            "entity_type": str(descriptor["entity_type"]),
            "entity_id": str(descriptor["entity_id"]),
            "field_key": field_key,
            "expected_revision": str(descriptor["expected_revision"]),
            "payload": payload,
            "idempotency_key": operation_id,
            "client_mutation_id": operation_id,
        }
        self._v2_cloud_mutation_context = {
            "factory": factory,
            "kwargs": kwargs,
            "proposed_value": new_value,
        }
        self._v2_dispatch_authoritative_mutation(factory(**kwargs))
        return True

    def _v2_on_authoritative_view_failed(self, generation, scope, error) -> None:
        state = self.__dict__.get("_v2_cloud_authority_state")
        if state is None:
            return
        if not state.is_current(scope, generation):
            # Session re-registration advances the runtime authority epoch
            # before the worker can emit its terminal verification failure.
            # Ignore genuinely retired workers, but never leave the *visible*
            # worker's scope displaying an endless loading state when no
            # successor request owns the UI.
            worker = self.__dict__.get("_v2_cloud_snapshot_worker")
            loading_scope = self.__dict__.get("_v2_cloud_loading_scope")
            try:
                mode = ViewMode(str(getattr(scope, "view_key", "")))
            except ValueError:
                return
            target_scope = self._v2_cloud_scope_for_mode(mode)
            current_visible_failure = (
                int(getattr(worker, "_generation", 0) or 0) == int(generation)
                and mode == getattr(self, "_v2_view_mode", None)
                and _cloud_scope_identity(loading_scope)
                == _cloud_scope_identity(scope)
                and _cloud_scope_identity(target_scope)
                == _cloud_scope_identity(scope)
            )
            if not current_visible_failure:
                return
            self._v2_cloud_snapshot_worker = None
            self._v2_cloud_loading_scope = None
            error_state = {
                "message_key": "status.cloud.data_unavailable",
                "diagnostics_id": record_error_diagnostic(
                    error,
                    context="cloud_authority._v2_on_authoritative_view_failed.stale_current",
                ),
            }
            self._v2_publish_cloud_candidate_error(
                mode,
                _localized_cloud_state(error_state),
                error_state=error_state,
            )
            return
        if self.__dict__.get("_v2_cloud_flow_deferred_search_dialog") is not None:
            self._v2_finish_flow_query_search_failure(
                _ui_error_message(
                    "status.cloud.flow_query_unavailable",
                    error,
                    context="cloud_authority.deferred_flow_search",
                )
            )
        if _is_cloud_auth_failure(error):
            self._v2_handle_cloud_auth_failure(error)
            return
        mode = ViewMode(str(getattr(scope, "view_key", "")))
        if mode != getattr(self, "_v2_view_mode", None):
            return
        target_scope = self._v2_cloud_scope_for_mode(mode)
        if _cloud_scope_identity(scope) != _cloud_scope_identity(target_scope):
            return
        self._v2_cloud_project_repair_token = None
        signature = _cloud_scope_identity(scope)
        publication_pending = (
            isinstance(error, CloudRuntimeError)
            and not isinstance(error, SnapshotVerificationError)
            and getattr(error, "status_code", 0) == 503
            and getattr(error, "code", "") in {"runtime_snapshot_pending", "runtime_transfer_pending"}
            and not _is_cloud_transport_failure(error)
        )
        self._v2_cloud_publication_wait_binding = (
            (signature, self._v2_cloud_runtime_instance(), state, generation)
            if publication_pending else None
        )
        repairable = (isinstance(error, CloudRuntimeError) and not isinstance(error, SnapshotVerificationError)
                and getattr(error, "status_code", 0) == 503
                and getattr(error, "code", "") == "runtime_project_repair_required"
                and not _is_cloud_transport_failure(error)
                and all(signature[:4]) and signature[2] != "__org__"
                and signature[4] in {(), (signature[2],)})
        if mode == ViewMode.FLOW:
            # A value-enumerating UI action is meaningful only for the exact
            # successful cache fill that queued it.  Never replay a stale menu
            # click after a failed refresh or a later unrelated revision.
            self._v2_cloud_flow_complete_action = None
        own_pending = (isinstance(error, CloudRuntimeError) and not isinstance(error, SnapshotVerificationError)
                       and getattr(error, "status_code", 0) == 503
                       and getattr(error, "code", "") in {"runtime_snapshot_pending", "runtime_transfer_pending"}
                       and not _is_cloud_transport_failure(error)
                       and self.__dict__.get("_v2_cloud_leaf_edit_refresh_generation") == generation
                       and self.__dict__.get("_v2_cloud_leaf_edit_binding") == self._v2_leaf_edit_binding())
        self._v2_cloud_leaf_edit_pending_generation = generation if own_pending else None
        if not own_pending:
            self._v2_cloud_leaf_edit_acks = {}
        pending_cursor = str(self.__dict__.get("_v2_cloud_flow_pending_cursor") or "")
        current = self.__dict__.get("_v2_cloud_snapshot")
        if (
            current is not None
            and _cloud_scope_identity(getattr(current, "scope", None))
            == _cloud_scope_identity(scope)
            and _is_transient_cloud_read_failure(error)
        ):
            self._v2_cloud_snapshot_worker = None
            self._v2_cloud_loading_scope = None
            self._v2_cloud_showing_last_known = True
            self._v2_set_cloud_view_footer_status("status.cloud.last_known_readonly")
            message_key = "status.cloud.last_known_readonly"
            if not _is_cloud_transport_failure(error) and getattr(error, "status_code", 0) >= 500:
                pending = getattr(error, "code", "") in {"runtime_snapshot_pending", "runtime_transfer_pending"}
                message_key = "status.cloud.results_pending" if pending else "status.cloud.results_unavailable"
            if repairable:
                message_key = "status.cloud.project_repair_required"
            message = _ui_error_message(
                message_key,
                error,
                context="cloud_authority._v2_on_authoritative_view_failed.cached",
            )
            self._v2_cloud_page_unavailable_reason = dict(
                getattr(message, "error_state", {})
            )
            self._v2_set_data_state_banner(message, tone="error")
            self._v2_update_transient_read_only_state()
            if repairable:
                self._v2_cloud_project_repair_token = self._v2_project_repair_binding(scope)
            self._v2_schedule_cloud_read_recovery(scope, generation)
            return
        if (
            mode == ViewMode.FLOW
            and pending_cursor
            and current is not None
            and isinstance(error, CloudRuntimeError)
            and not isinstance(error, SnapshotVerificationError)
            and (
                int(getattr(error, "status_code", 0) or 0) >= 500
                or str(getattr(error, "code", "") or "")
                in {
                    "auth_backend_unavailable",
                    "session_backend_unavailable",
                    "transport_unavailable",
                }
            )
        ):
            self._v2_cloud_snapshot_worker = None
            self._v2_cloud_loading_scope = None
            self._v2_cloud_page_unavailable_reason = {
                "message_key": "status.cloud.page_unavailable",
                "transport_unavailable": _is_cloud_transport_failure(error),
                "diagnostics_id": record_error_diagnostic(
                    error,
                    context="cloud_authority._v2_on_authoritative_view_failed.page",
                ),
            }
            self._v2_update_transient_read_only_state()
            from PyQt6.QtCore import QTimer

            expected_generation = int(generation)

            def resume_failed_cursor() -> None:
                active_state = self.__dict__.get("_v2_cloud_authority_state")
                if (
                    active_state is not None
                    and active_state.is_current(scope, expected_generation)
                    and str(self.__dict__.get("_v2_cloud_flow_pending_cursor") or "")
                    == pending_cursor
                ):
                    self._v2_request_next_flow_page()

            QTimer.singleShot(1_000, resume_failed_cursor)
            return
        publication_pending = (
            isinstance(error, CloudRuntimeError)
            and not isinstance(error, SnapshotVerificationError)
            and getattr(error, "status_code", 0) == 503
            and getattr(error, "code", "") in {"runtime_snapshot_pending", "runtime_transfer_pending"}
        )
        state.invalidate(scope)
        self._v2_cloud_loading_scope = None
        error_state = {
            "message_key": (
                "status.cloud.project_repair_required" if repairable else
                "status.cloud.results_pending" if publication_pending else
                "status.cloud.data_unavailable"
            ),
            "diagnostics_id": record_error_diagnostic(
                error,
                context="cloud_authority._v2_on_authoritative_view_failed",
            ),
        }
        self._v2_publish_cloud_candidate_error(
            mode,
            _localized_cloud_state(error_state),
            error_state=error_state,
        )
        if repairable:
            self._v2_cloud_project_repair_token = self._v2_project_repair_binding(scope)
        elif _is_transient_cloud_read_failure(error):
            # A first load has no verified surface to retain. Bind the wait to
            # the new read generation after invalidating the failed candidate.
            self._v2_cloud_snapshot_worker = None
            recovery_generation = state.begin(scope)
            if publication_pending:
                self._v2_cloud_publication_wait_binding = (
                    signature, self._v2_cloud_runtime_instance(), state, recovery_generation,
                )
            self._v2_schedule_cloud_read_recovery(scope, recovery_generation, False)

    def _v2_has_retained_flow_recovery_preview(self, scope, witness) -> bool:
        snapshot_ref, grid_ref, model_ref, epoch = witness
        snapshot, grid, model = snapshot_ref(), grid_ref(), model_ref()
        return (
            snapshot is not None and grid is not None and model is not None
            and self.__dict__.get("_v2_view_mode") == ViewMode.FLOW
            and getattr(scope, "view_key", None) == ViewMode.FLOW.value
            and self.__dict__.get("_v2_cloud_showing_last_known") is True
            and self.__dict__.get("_v2_cloud_snapshot") is snapshot
            and self.__dict__.get("_v2_cloud_flow_base_snapshot") is snapshot
            and self.__dict__.get("_v2_cloud_transport_epoch") == epoch
            and _cloud_scope_identity(getattr(snapshot, "scope", None)) == _cloud_scope_identity(scope)
            and _snapshot_has_complete_last_known_view(snapshot)
            and self.__dict__.get("_v2_cloud_flow_base_verified_complete") is True
            and not self.__dict__.get("_v2_cloud_flow_base_next_cursor")
            and not self.__dict__.get("_v2_cloud_flow_query_hash")
            and not self.__dict__.get("_v2_cloud_flow_pending_cursor")
            and not self.__dict__.get("_v2_cloud_flow_pending_query_cursor")
            and getattr(self, "_v2_dyn_grid", None) is grid
            and grid.isVisible() and grid.grid_model() is model
            and model._mode == ViewMode.FLOW
        )

    def _v2_schedule_cloud_read_recovery(self, scope, generation: int, cached_surface: bool = True, *, delay_ms=None) -> None:
        """Recover transient reads with backoff, never replaying a business operation."""

        prior = self.__dict__.get("_v2_cloud_read_recovery_timer")
        if prior is not None:
            prior.stop()
            prior.deleteLater()
        self._v2_cloud_read_recovery_timer = None
        state = self.__dict__.get("_v2_cloud_authority_state")
        runtime = self._v2_cloud_runtime_instance()
        mode = ViewMode(str(scope.view_key))
        retained_preview = None
        if cached_surface and mode == ViewMode.FLOW:
            grid = getattr(self, "_v2_dyn_grid", None)
            snapshot = self.__dict__.get("_v2_cloud_snapshot")
            if snapshot is not None and grid is not None:
                from weakref import ref

                # A stopped timer may remain owned by the window after an
                # authoritative replacement. Do not pin its old rows/model.
                model = grid.grid_model()
                try:
                    witness = (ref(snapshot), ref(grid), ref(model),
                               self.__dict__.get("_v2_cloud_transport_epoch"))
                except TypeError:
                    pass  # unsupported wrappers retain the current read path
                else:
                    if self._v2_has_retained_flow_recovery_preview(scope, witness):
                        retained_preview = witness
        binding = (_cloud_scope_identity(scope), runtime, state)
        previous_binding = self.__dict__.get("_v2_cloud_read_recovery_binding")
        if previous_binding is not None and previous_binding != binding:
            self._v2_cloud_read_recovery_attempts = 0
        self._v2_cloud_read_recovery_binding = binding
        attempt = min(int(self.__dict__.get("_v2_cloud_read_recovery_attempts") or 0), 5)
        publication_wait = self.__dict__.get("_v2_cloud_publication_wait_binding") == (
            _cloud_scope_identity(scope), runtime, state, generation,
        )
        slow_probe = not cached_surface and attempt >= 3 and not publication_wait
        self._v2_cloud_read_recovery_attempts = attempt + 1
        timer = QTimer(self)
        timer.setSingleShot(True)

        def resume() -> None:
            if (
                self.__dict__.get("_v2_close_requested")
                or self._v2_cloud_runtime_instance() is not runtime
                or self.__dict__.get("_v2_cloud_authority_state") is not state
                or state is None or not state.is_current(scope, generation)
                or self.__dict__.get("_v2_cloud_loading_scope") is not None
                or (cached_surface and not self.__dict__.get("_v2_cloud_showing_last_known"))
                or (not cached_surface and self.__dict__.get("_v2_cloud_snapshot") is not None)
                or mode != getattr(self, "_v2_view_mode", None)
                or _cloud_scope_identity(self._v2_cloud_scope_for_mode(mode)) != _cloud_scope_identity(scope)
            ):
                return
            source_wait = self.__dict__.get("_v2_source_flow_wait_binding")
            if (source_wait is not None and source_wait[0] == _cloud_scope_identity(scope)
                    and source_wait[2:] == (state, generation, runtime)):
                # Keep the original five-second deadline visible as a failure.
                # The live stream can still deliver a fully verified successor;
                # old rows remain explicitly last-known and non-editable.
                self._v2_cloud_page_unavailable_reason = {"message_key": "status.cloud.results_unavailable"}
                self._v2_set_data_state_banner(t("status.cloud.results_unavailable"), tone="error")
                self._v2_update_transient_read_only_state()
                return
            preview_options = (
                {"_retained_recovery_preview": retained_preview}
                if retained_preview is not None
                and self._v2_has_retained_flow_recovery_preview(scope, retained_preview)
                else {}
            )
            self._v2_request_authoritative_view(mode, preserve_verified_surface=cached_surface, **preview_options)

        timer.timeout.connect(resume)
        self._v2_cloud_read_recovery_timer = timer
        interval = 60_000 if slow_probe else min(30_000, 1_000 * 2**attempt)
        timer.start(interval if delay_ms is None else delay_ms)

    def _v2_publish_cloud_candidate_error(
        self,
        mode,
        message: str,
        *,
        error_state: dict[str, object] | None = None,
    ) -> None:
        """Reject an unverified candidate and remove every prior business surface."""
        self._v2_cloud_loading_scope = None
        self._v2_discard_authoritative_candidate(mode)
        self._v2_publish_cloud_empty_state(mode, message)
        semantic_state = error_state or getattr(message, "error_state", None)
        self._v2_cloud_snapshot_state_descriptor = {
            "state": "semantic_error",
            "error_state": dict(
                semantic_state
                or {"message_key": "status.cloud.data_unavailable_generic"}
            ),
        }
        self._v2_cloud_publication_error = str(message)

    def _v2_publish_local_presentation_error(self, message: str) -> None:
        """Report a local rendering failure without discarding verified data."""

        clean_message = str(message or "").strip()
        # A local sort/filter/layout repaint failure is not an authority
        # failure.  Keeping it separate prevents one transient display problem
        # from disabling later edits and jobs against the still-verified
        # snapshot.
        self._v2_cloud_local_presentation_error = clean_message
        self._v2_invalidate_flow_display_projection()
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(clean_message)
            hint.setStyleSheet("color: #b3261e; font-weight: bold;")
        self._v2_set_data_state_banner(clean_message, tone="error")

    def _v2_clear_local_presentation_error(self, snapshot, mode, rows) -> None:
        """Clear only a recovered local display error, preserving cloud state."""

        filter_state_error = self.__dict__.get("_v2_cloud_filter_state_error")
        if filter_state_error:
            self._v2_publish_local_presentation_error(filter_state_error)
            return

        previous = str(
            self.__dict__.get("_v2_cloud_local_presentation_error") or ""
        ).strip()
        if not previous:
            return
        self._v2_cloud_local_presentation_error = ""
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None and hint.text() == previous:
            hint.setText(_authoritative_snapshot_hint(snapshot, mode, rows))
            hint.setStyleSheet("")
        banner = getattr(self, "_v2_data_state_banner", None)
        if banner is not None and banner.text() == previous:
            self._v2_set_data_state_banner("")

    def _v2_publish_cloud_empty_state(
        self,
        mode,
        message: str,
        *,
        tone: str = "error",
    ) -> None:
        self._v2_set_cloud_view_footer_status(
            "status.cloud.loading_snapshot" if tone == "loading"
            else "status.cloud.current_view_verified" if tone == "empty"
            else "status.cloud.data_unavailable_generic"
        )
        if tone != "loading":
            self.__dict__.pop("_nav_pending_authoritative_cascade", None)
        if mode == ViewMode.COST_CODE:
            repaint = self.__dict__.get("_v2_cloud_repaint_state")
            if isinstance(repaint, dict):
                self._v2_cloud_pending_repaint_state = dict(repaint)
        self._v2_clear_cloud_publication_state(mode)
        semantic_state = getattr(message, "error_state", None)
        if semantic_state:
            self._v2_cloud_snapshot_state_descriptor = {
                "state": "semantic_error",
                "error_state": dict(semantic_state),
            }
        elif tone == "empty":
            self._v2_cloud_snapshot_state_descriptor = {
                "state": "verified_empty",
                "missing_requirements": (),
            }
            self._v2_cloud_publication_error = ""
        elif tone == "loading":
            self._v2_cloud_snapshot_state_descriptor = {
                "state": "loading",
                "missing_requirements": (),
            }
        grid = getattr(self, "_v2_dyn_grid", None)
        if grid is not None:
            if mode == ViewMode.FLOW:
                captured = _capture_cloud_grid_repaint_state(grid)
                if captured["identity_candidates"]:
                    self._v2_cloud_pending_repaint_state = captured
            stack = getattr(self, "_v2_center_stack", None)
            if stack is not None:
                stack.setCurrentWidget(grid)
            self._v2_bind_download_scope(grid, None, complete=False)
            grid.apply_authoritative_rows(
                rows=[],
                mode=mode,
                hidden_keys=getattr(self, "_v2_hidden_keys", set()),
            )
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(str(message))
            color = {
                "empty": "#107c41",
                "loading": "#b06000",
            }.get(tone, "#b3261e")
            hint.setStyleSheet(f"color: {color}; font-weight: bold;")
        self._v2_set_data_state_banner(str(message), tone=tone)

    def _v2_data_state_warning_is_dismissed(self, identity: str) -> bool:
        """Return whether the current user dismissed this warning category/scope."""
        clean_identity = str(identity or "").strip()
        if not clean_identity:
            return False
        get_pref = getattr(self, "_v2_local_display_pref_get", None)
        if not callable(get_pref):
            return False
        stored = get_pref("dismissed_data_state_warning_ids", {})
        if not isinstance(stored, dict):
            return False
        current_user = str(self._current_user_id() or "local")
        identities = stored.get(current_user, ())
        return clean_identity in identities if isinstance(identities, (list, tuple)) else False

    def _v2_dismiss_data_state_banner(self) -> None:
        """Dismiss this warning category and scope for the current user."""
        identity = str(
            self.__dict__.get("_v2_data_state_banner_dismissal_identity") or ""
        ).strip()
        if not identity:
            return
        get_pref = getattr(self, "_v2_local_display_pref_get", None)
        set_pref = getattr(self, "_v2_local_display_pref_set", None)
        if callable(get_pref) and callable(set_pref):
            stored = get_pref("dismissed_data_state_warning_ids", {})
            stored = dict(stored) if isinstance(stored, dict) else {}
            current_user = str(self._current_user_id() or "local")
            existing = stored.get(current_user, ())
            identities = [
                str(value)
                for value in existing
                if isinstance(value, str) and value != identity
            ] if isinstance(existing, (list, tuple)) else []
            identities.append(identity)
            stored[current_user] = identities[-128:]
            set_pref("dismissed_data_state_warning_ids", stored)
        hint = getattr(self, "lbl_table_hint", None)
        banner = getattr(self, "_v2_data_state_banner", None)
        if hint is not None and banner is not None and hint.text() == banner.text():
            hint.setText("")
            hint.setStyleSheet("")
        self._v2_set_data_state_banner("")

    def _v2_set_data_state_banner(
        self,
        message: str,
        *,
        tone: str = "error",
        dismissal_identity: str = "",
        progress_value: tuple[int, int] | None = None,
    ) -> None:
        """Publish loading, empty, or failure state inside the data card."""

        # Any general banner publication supersedes ownership of the prior
        # FLOW-cache progress.  The progress publisher marks itself active
        # again only after this method returns.
        self._v2_cloud_flow_prefetch_banner_active = False
        self._v2_cloud_flow_prefetch_banner_owner = None
        banner = getattr(self, "_v2_data_state_banner", None)
        if banner is None:
            return
        container = getattr(self, "_v2_data_state_banner_container", None)
        dismiss_button = getattr(self, "_v2_data_state_banner_dismiss_btn", None)
        progress = getattr(self, "_v2_data_state_progress", None)
        clean_message = str(message or "").strip()
        clean_identity = str(dismissal_identity or "").strip()
        if clean_identity and self._v2_data_state_warning_is_dismissed(clean_identity):
            clean_message = ""
        self.__dict__["_v2_data_state_banner_dismissal_identity"] = (
            clean_identity if clean_message and tone == "warning" else ""
        )
        banner.setText(clean_message)
        if not clean_message:
            banner.setVisible(False)
            if dismiss_button is not None:
                dismiss_button.setVisible(False)
            if container is not None:
                container.setVisible(False)
            if progress is not None:
                progress.setVisible(False)
            return
        palette = {
            "loading": ("#7a4b00", "#fff7e6", "#f0c36d"),
            "warning": ("#7a4b00", "#fff7e6", "#f0c36d"),
            "empty": ("#315d44", "#eef8f1", "#a9d7b7"),
            "error": ("#8a1c1c", "#fff1f0", "#efaaa6"),
        }
        foreground, background, border = palette.get(tone, palette["error"])
        banner.setStyleSheet(
            "font-size: 13px; font-weight: 600; padding: 10px 12px; "
            f"color: {foreground}; background: {background}; "
            f"border: 1px solid {border}; border-radius: 7px;"
        )
        banner.setVisible(True)
        if dismiss_button is not None:
            dismiss_button.setText(_ui_t("common.close"))
            dismiss_button.setToolTip(_ui_t("common.close"))
            dismiss_button.setAccessibleName(_ui_t("common.close"))
            dismiss_button.setStyleSheet(
                "QToolButton { font-size: 13px; font-weight: 600; "
                "padding: 6px 12px; min-height: 20px; "
                f"color: {foreground}; background: {background}; "
                f"border: 1px solid {border}; border-radius: 7px; }} "
                f"QToolButton:hover, QToolButton:focus {{ border: 2px solid {foreground}; }}"
            )
            dismiss_button.setVisible(bool(clean_identity and tone == "warning"))
        if container is not None:
            container.setVisible(True)
        if progress is not None:
            if tone == "loading" and progress_value is not None:
                value, maximum = progress_value
                progress.setRange(0, max(1, int(maximum)))
                progress.setValue(max(0, min(int(value), max(1, int(maximum)))))
                progress.setTextVisible(True)
            elif tone == "loading":
                progress.setRange(0, 0)
                progress.setTextVisible(False)
            else:
                progress.setTextVisible(False)
            progress.setVisible(tone == "loading")

    def _v2_clear_cloud_publication_state(self, mode: ViewMode) -> None:
        """Remove every UI-side reference to the rejected or stale revision."""
        if mode == ViewMode.FLOW:
            self._v2_flow_display_projection = None
            self._v2_flow_dirty_projection = None
            self._v2_reset_flow_paging()
        self._v2_cloud_snapshot = None
        self._v2_cloud_prepared_grid = None
        self._v2_cloud_grid_installation = None
        self._v2_cloud_row_metadata = {}
        self._v2_cloud_derived_row_ids = set()
        self._v2_cloud_financial_display = None
        self._v2_base_grid_rows = []
        summary = getattr(self, "_v2_grid_summary_bar", None)
        if summary is not None:
            summary.clear()
        strip = getattr(self, "_v2_metric_strip", None)
        if strip is not None:
            clear_cards = getattr(strip, "set_cards", None)
            if callable(clear_cards):
                clear_cards([])
            strip.setVisible(False)
        if mode == ViewMode.COST_REPORT:
            self._v2_cloud_cost_report_actions = {}
            self._v2_cloud_cost_report_payloads = {}
            self._v2_cloud_cost_report_lifecycle = {}
            widget = getattr(self, "_v2_cost_report_widget", None)
            if widget is not None:
                widget.clear_authoritative()
        elif mode == ViewMode.PAYMENT:
            widget = getattr(self, "_v2_payment_widget", None)
            if widget is not None:
                widget.clear_authoritative()
        elif mode == ViewMode.METRICS:
            self._v2_cloud_metrics_mutations = {}
            widget = getattr(self, "_v2_metrics_widget", None)
            if widget is not None:
                widget.clear_authoritative()
        elif mode == ViewMode.PROJECT_BUDGET:
            widget = getattr(self, "_v2_budget_workbook", None)
            if widget is not None:
                widget.clear_authoritative()

    def _v2_cloud_grid_rows(self, snapshot, mode: ViewMode) -> tuple[list[GridRow], bool]:
        pending = self.__dict__.get("_v2_cloud_prepared_grid")
        state = self.__dict__.get("_v2_cloud_authority_state")
        prepared = pending[1] if pending else None
        context = (_capture_cloud_grid_context(self, mode, candidate_fallback=False)
                   if prepared is not None else None)
        if (prepared is not None and state is not None
                and state.is_current(snapshot.scope, pending[0])
                and prepared.snapshot_identity == snapshot_presentation_identity(snapshot)
                and prepared.context.identity == context.identity):
            rows, flat_layout, metadata = prepared.rows, prepared.flat_layout, prepared.metadata
        else:
            rows, flat_layout, metadata = self._v2_cloud_grid_rows_with_metadata(snapshot, mode)
        self._v2_cloud_row_metadata = metadata
        self._v2_cloud_derived_row_ids = set()
        return rows, flat_layout

    def _v2_cloud_flow_local_presentation_active(self) -> bool:
        return bool(
            getattr(self, "_v2_hide_split_rows", False)
            or getattr(self, "_v2_flow_group_by_cost_code", False)
        )

    def _v2_set_cloud_flow_presentation_source(
        self,
        rows,
        *,
        complete: bool,
        flat_layout: bool,
    ) -> None:
        """Remember the current canonical FLOW working set for local controls.

        The full verified base, a server query result, and a locally filtered
        result are different things.  Presentation controls must project the
        exact working set currently on screen; they must never silently restore
        the full base or turn their derived rows into authority data.
        """

        # The caller owns this canonical working set; display projection copies
        # before structural edits. Retain the list instead of duplicating all
        # references every time one verified leaf changes.
        self._v2_cloud_flow_presentation_source_rows = rows if isinstance(rows, list) else canonical_row_sequence(rows or ())
        self._v2_cloud_flow_presentation_source_complete = bool(complete)
        self._v2_cloud_flow_presentation_source_flat_layout = bool(flat_layout)

    def _v2_cloud_local_display_rows(
        self, rows, mode: ViewMode, flat_layout: bool, *, complete: bool = False,
        retained_children=None,
    ) -> tuple[list[GridRow], bool]:
        """Derive this device's display without changing canonical authority."""
        result = _prepare_flow_display(
            rows, mode, flat_layout, complete=complete,
            metadata=self.__dict__.get("_v2_cloud_row_metadata") or {},
            derived_ids=self.__dict__.get("_v2_cloud_derived_row_ids") or (),
            group_by_cost_code=bool(getattr(self, "_v2_flow_group_by_cost_code", False)),
            hide_split_rows=bool(getattr(self, "_v2_hide_split_rows", False)),
            language=current_language(), retained_children=retained_children,
        )
        self._v2_cloud_row_metadata = result.metadata
        self._v2_cloud_derived_row_ids = result.derived_ids
        return result.rows, result.flat_layout

    def _v2_apply_current_cloud_flow_presentation(self, *, footer=None, incremental=False, changed_rows=None) -> bool:
        """Repaint current verified FLOW rows locally; never request authority."""

        if not self._v2_cloud_authority_active():
            return False
        if getattr(self, "_v2_view_mode", None) != ViewMode.FLOW:
            return False
        grid = getattr(self, "_v2_dyn_grid", None)
        if grid is None:
            return True
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        source_rows = self.__dict__.get("_v2_cloud_flow_presentation_source_rows")
        if source_rows is None:
            source_rows = self.__dict__.get("_v2_base_grid_rows")
        canonical_rows = list(source_rows or ())
        working_complete = bool(
            self.__dict__.get("_v2_cloud_flow_presentation_source_complete", False)
        )
        working_flat_layout = bool(
            self.__dict__.get(
                "_v2_cloud_flow_presentation_source_flat_layout",
                getattr(grid, "_authoritative_flat_layout", False),
            )
        )
        if snapshot is None:
            # A load already in progress will apply the current switches when
            # it publishes. Otherwise report that there is no local source so
            # the caller can perform the one necessary initial read instead of
            # silently accepting a display click that can never repaint.
            return bool(self.__dict__.get("_v2_cloud_snapshot_worker"))
        target_scope = self._v2_cloud_scope_for_mode(ViewMode.FLOW)
        if _cloud_scope_identity(getattr(snapshot, "scope", None)) != _cloud_scope_identity(
            target_scope
        ):
            return False
        if footer is None:
            try:
                _display, footer = self._v2_cloud_financial_binding(
                    snapshot,
                    ViewMode.FLOW,
                    canonical_rows,
                    complete_local_result=working_complete,
                )
            except CloudFinancialDisplayError:
                # A verified mutation receipt must not escape through the Qt
                # event loop merely because an older/incomplete local row set
                # cannot prove a footer identity.  Keep the existing footer and
                # still repaint the canonical leaves/group headers; the normal
                # complete Flow snapshot path recomputes the authoritative
                # footer below.
                footer_model = getattr(grid, "_footer_model", None)
                footer_rows = footer_model.rows() if footer_model is not None else ()
                footer = copy.deepcopy(footer_rows[0]) if footer_rows else None
        model = grid.grid_model()
        if (incremental and changed_rows is not None and working_complete and working_flat_layout
                and self._v2_hide_split_rows and not self._v2_flow_group_by_cost_code
                and not model.matrix_mode() and model._mode == ViewMode.FLOW
                and bool(getattr(grid, "_authoritative_flat_layout", False))
                and model.rowCount() == len(canonical_rows)
                and [column.key for column in model.columns()] ==
                    [column.key for column in visible_columns(ViewMode.FLOW, getattr(self, "_v2_hidden_keys", set()))]
                and all(not row.is_group and str(row.raw_cells.get("row_kind") or "") not in {"group", "header"}
                        and model.row_for_id(row.row_id) is not None for row in changed_rows)):
            # A verified same-membership leaf delta over an unfiltered flat
            # surface cannot change hiding/grouping. Keep the existing private
            # display rows and isolate only the changed leaves, rather than
            # deepcopy/reconcile the complete presentation after every edit.
            grid.patch_authoritative_rows(rows=copy.deepcopy(changed_rows))
            grid.set_footer_row(footer)
            self._v2_bind_download_scope(grid, snapshot, complete=working_complete)
            self._v2_clear_local_presentation_error(snapshot, ViewMode.FLOW, canonical_rows)
            return True
        display_rows, flat_layout = self._v2_cloud_local_display_rows(
            canonical_rows,
            ViewMode.FLOW,
            working_flat_layout,
            complete=working_complete,
        )
        captured = _capture_cloud_grid_repaint_state(grid)
        self._v2_bind_download_scope(grid, snapshot, complete=working_complete)
        model = grid.grid_model()
        target_keys = [column.key for column in visible_columns(ViewMode.FLOW, getattr(self, "_v2_hidden_keys", set()))]
        preserve_model = (incremental and not model.matrix_mode() and model._mode == ViewMode.FLOW
                          and [column.key for column in model.columns()] == target_keys
                          and bool(getattr(grid, "_authoritative_flat_layout", False)) == bool(flat_layout))
        if preserve_model:
            grid.reconcile_authoritative_rows(rows=display_rows, footer=footer)
        else:
            grid.apply_authoritative_rows(
                rows=display_rows,
                mode=ViewMode.FLOW,
                hidden_keys=getattr(self, "_v2_hidden_keys", set()),
                flat_layout=flat_layout,
                footer=footer,
                frozen_count=int(
                    (getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(
                        ViewMode.FLOW.value,
                        0,
                    )
                    or 0
                ),
                collapsed_groups=self._v2_collapsed_groups_for_mode(ViewMode.FLOW),
            )
        _restore_cloud_grid_repaint_state(grid, captured)
        self._v2_clear_local_presentation_error(
            snapshot,
            ViewMode.FLOW,
            canonical_rows,
        )
        return True

    def _v2_apply_current_cloud_rows_locally(
        self,
        *,
        record_ids=None,
        row_ids=None,
        incremental=False,
    ) -> bool:
        """Repaint local display state without issuing a business request.

        This is the shared boundary for project/combo/source/status filters,
        summary display filters and transient row highlighting.  These actions
        operate on the verified in-memory snapshot; only a scope change, cache
        invalidation or explicit data refresh is allowed to request authority.
        """

        if not self._v2_cloud_authority_active():
            return False
        mode = getattr(self, "_v2_view_mode", None)
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        grid = getattr(self, "_v2_dyn_grid", None)
        if not isinstance(mode, ViewMode) or snapshot is None or grid is None:
            # If the initial snapshot is already loading, a presentation click
            # must not create a second worker.  The new state will be applied
            # by the publication path.
            return bool(self.__dict__.get("_v2_cloud_snapshot_worker"))
        target_scope = self._v2_cloud_scope_for_mode(mode)
        if _cloud_scope_identity(getattr(snapshot, "scope", None)) != _cloud_scope_identity(
            target_scope
        ):
            return False

        base_rows = canonical_row_sequence(self.__dict__.get("_v2_base_grid_rows") or ())
        retained_children = None
        retained_projection = None
        if mode == ViewMode.FLOW and self._v2_flow_group_by_cost_code:
            retained = self.__dict__.get("_v2_flow_display_projection")
            key = self._v2_flow_projection_reuse_key(snapshot)
            # Filters select a new working set; untouched private children do
            # not depend on that selection. The preceding key components bind
            # authority, permissions/display context and grouping settings.
            if key is not None and retained is not None and retained["key"][:-1] == key[:-1]:
                retained_projection = retained
        rows = base_rows
        if row_ids is not None:
            keep_row_ids = {str(value) for value in row_ids if str(value)}
        elif record_ids is not None:
            allowed_ids = {int(value) for value in record_ids}
            keep_row_ids = {
                str(row.row_id)
                for row in rows
                if not row.is_group and int(row.record_id) in allowed_ids
            }
        if row_ids is not None or record_ids is not None:
            from costflow.services.grid_filter_sort import retain_row_ancestors

            rows = retain_row_ancestors(rows, keep_row_ids)

        # Identity selection only reads canonical rows. FLOW also performs its
        # non-mutating header selection before isolating the result below. Other
        # views retain their established pre-filter display isolation boundary.
        if mode != ViewMode.FLOW:
            rows = copy.deepcopy(rows)

        if mode == ViewMode.COST_SUMMARY:
            summary_filter = getattr(self, "_v2_cost_summary_filter_for_presenter", None)
            if callable(summary_filter):
                contract = summary_filter()
                rows = [row for row in rows if contract.matches(row.raw_cells)]
            filter_rows = getattr(self, "_v2_filter_cost_summary_rows", None)
            if callable(filter_rows):
                rows = list(filter_rows(rows))

        if mode == ViewMode.FLOW:
            self._v2_cloud_filter_state_error = ""
            # Grouping creates private children below. Selection must remain
            # read-only here so those children need only one isolation copy.
            grouping = bool(self._v2_flow_group_by_cost_code)
            cached_header = None
            full_input = record_ids is None and row_ids is None
            if (full_input and retained_projection is not None
                    and retained_projection["snapshot"] is snapshot and not retained_projection.get("dirty_row_ids")
                    and retained_projection["base_rows"] is self._v2_base_grid_rows):
                recent = retained_projection.get("filtered_projections", {})
                entry = recent.get(key[-1])
                if entry is not None and entry.get("full_input_key") == key:
                    cached_header = entry["source_rows"]
            rows = cached_header if cached_header is not None else self._v2_apply_header_filters_to_rows(
                rows, isolate_result=not grouping, apply_flash=not grouping,
            )
            footer_scope = None
        else:
            rows, footer_scope = self._v2_cloud_filtered_rows_and_footer_scope(
                rows,
                mode,
                external_filter_active=(record_ids is not None or row_ids is not None),
            )
        complete = self._v2_snapshot_is_locally_complete(snapshot)
        if mode == ViewMode.FLOW:
            complete = complete and self._v2_flow_base_is_complete()
        # Filter syntax may change without changing the selected ordered facts.
        # The existing reuse guard binds the snapshot, permissions, grouping,
        # language and absence of edits/errors. Reuse its whole projection only
        # for that exact working set; changed subsets still rebuild their totals.
        matching_projection = None
        if complete and retained_projection is not None:
            if retained_projection["snapshot"] is snapshot and not retained_projection.get("dirty_row_ids"):
                # A column checkbox and a panel condition can select exactly
                # the same ordered canonical objects. Compare the two bounded
                # results before rebuilding their group headers and money totals.
                for entry in reversed(retained_projection.get("filtered_projections", {}).values()):
                    prior_rows = entry["source_rows"]
                    if len(rows) == len(prior_rows) and all(
                        row is old for row, old in zip(rows, prior_rows, strict=True)
                    ):
                        matching_projection = entry
                        break
            for candidate in (retained_projection, retained_projection.get("complete_projection")):
                if (candidate is not None and len(rows) == len(candidate["source_rows"])
                        and all(row.row_id == previous.row_id for row, previous in
                            zip(rows, candidate["source_rows"], strict=True))):
                    matching_projection = candidate
                    break
        same_projection = matching_projection is not None and matching_projection is retained_projection
        try:
            if matching_projection is not None:
                display, footer = matching_projection["display"], matching_projection["footer"]
            else:
                display, footer = self._v2_cloud_financial_binding(
                    snapshot, mode, rows,
                    complete_local_result=(mode == ViewMode.FLOW and complete),
                    footer_scope=footer_scope,
                )
        except CloudFinancialDisplayError as exc:
            self._v2_publish_local_presentation_error(
                _ui_error_message(
                    "status.cloud.financial_invalid",
                    exc,
                    context="cloud_authority.local_presentation",
                ),
            )
            return True
        if (mode == ViewMode.FLOW and not complete
                and self._v2_cloud_leaf_identities(rows) != self._v2_cloud_leaf_identities(base_rows)):
            footer = None

        flat_layout = not any(
            int(getattr(row, "cost_code_level", 0) or 0) for row in rows
        )
        display_rows = rows
        if mode == ViewMode.FLOW:
            self._v2_set_cloud_flow_presentation_source(
                rows,
                complete=complete,
                flat_layout=flat_layout,
            )
            if matching_projection is not None:
                display_rows, flat_layout = matching_projection["rows"], matching_projection["display_flat_layout"]
                self._v2_cloud_row_metadata = matching_projection["metadata"].copy()
                self._v2_cloud_derived_row_ids = set(matching_projection["derived_ids"])
            else:
                if retained_projection is not None:
                    retained_children = retained_projection.get("private_children")
                display_rows, flat_layout = self._v2_cloud_local_display_rows(
                    rows, mode, flat_layout, complete=complete, retained_children=retained_children,
                )
            if grouping and not same_projection:
                self._v2_apply_import_flash(display_rows)
        transitions = None
        if (retained_projection is not None and retained_projection["snapshot"] is snapshot
                and not retained_projection.get("dirty_row_ids") and matching_projection is not None
                and not same_projection and not incremental):
            transitions = retained_projection.setdefault("selection_transitions", [])
        captured = _capture_cloud_grid_repaint_state(
            grid, target_rows=display_rows if retained_projection is not None else None,
            transitions=transitions,
            selection_index=retained_projection.get("selection_index") if retained_projection is not None else None,
        )
        # Capture panel conditions only when their local filtering result is
        # applied. Editing an unapplied panel or repainting the table must not
        # reset the user's download choices.
        project_widget = getattr(self, "_v2_project_filter", None)
        project_state = project_widget.state() if project_widget is not None else None
        project_filter = {key: getattr(project_state, key, None) for key in
                          ("keyword", "include_terms", "exclude_terms", "mode", "match_mode", "confirmed")}
        project_filter["selected_names"] = sorted(getattr(project_state, "selected_names", ()) or ())
        self._v2_download_external_filter_key = canonical_content_hash({
            "project": project_filter,
            "combo": self._v2_collect_combo_filter_payload(),
            "source": self._v2_collect_source_filter_payload(),
        })
        self._v2_bind_download_scope(grid, snapshot, complete=complete)
        model = grid.grid_model()
        target_keys = [column.key for column in visible_columns(mode, getattr(self, "_v2_hidden_keys", set()))]
        preserve_model = (incremental and mode == ViewMode.FLOW and not model.matrix_mode() and model._mode == mode
                          and [column.key for column in model.columns()] == target_keys
                          and bool(getattr(grid, "_authoritative_flat_layout", False)) == bool(flat_layout))
        if same_projection:
            # Keep the installed model and geometry. Download/filter metadata
            # and visible markers below still follow the newly applied filter.
            pass
        elif preserve_model:
            grid.reconcile_authoritative_rows(rows=display_rows, footer=footer)
        else:
            grid.apply_authoritative_rows(
                rows=display_rows,
                mode=mode,
                columns=directory_columns(snapshot, mode, getattr(self, "_v2_hidden_keys", set())),
                hidden_keys=getattr(self, "_v2_hidden_keys", set()),
                flat_layout=flat_layout,
                footer=footer,
                frozen_count=int(
                    (getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(
                        mode.value,
                        0,
                    )
                    or 0
                ),
                collapsed_groups=self._v2_collapsed_groups_for_mode(mode),
            )
        grid.grid_model()._costflow_filter_scope = footer_scope
        if matching_projection is None or retained_projection is None or retained_projection.get("dirty_row_ids"):
            _restore_cloud_grid_repaint_state(grid, captured)
        else:
            # A reset invalidates the old selection signal's context. The target
            # rows have already been published and validated for this generation.
            self._v2_flow_restoring_selection = (matching_projection, snapshot, key)
            try:
                _restore_cloud_grid_repaint_state(grid, captured)
            finally:
                self.__dict__.pop("_v2_flow_restoring_selection", None)
        self._v2_clear_local_presentation_error(snapshot, mode, rows)
        self._v2_cloud_financial_display = display
        self._v2_publish_cloud_financial_surfaces(display)
        if mode == ViewMode.FLOW and not complete:
            self._v2_set_data_state_banner(
                t("status.cloud.local_view_incomplete"),
                tone="warning",
            )
        self._v2_update_header_markers()
        self._v2_update_filter_status_label()
        self._v2_overlay_leaf_edit_values()
        self._v2_update_cloud_grid_editability()
        if mode == ViewMode.FLOW:
            # The model reset above clears the window field. Carry only the
            # already validated generation captured before that local repaint.
            self._v2_retain_flow_display_projection(
                snapshot, previous=retained_projection, restored_display=transitions is not None,
                restored_entry=matching_projection,
            )
            projection = self._v2_flow_display_projection
            if projection is not None and full_input:
                entry = projection["filtered_projections"].get(projection["key"][-1])
                if entry is not None and entry["rows"] is projection["rows"]:
                    entry["full_input_key"] = projection["key"]
        return True

    def _v2_cloud_grid_rows_with_metadata(
        self,
        snapshot,
        mode: ViewMode,
        *,
        hidden_keys=None,
        prepared_context=None,
        cancelled=None,
        query_index=None,
        row_adapter=None,
    ) -> tuple[list[GridRow], bool, dict[str, dict[str, Any]]]:
        from costflow.services.flow_column_values import freeze_bound_columns, pack_flow_values
        from costflow.services.flow_row_store import FlowEditBindings, FlowValueDict

        context = prepared_context or _capture_cloud_grid_context(self, mode, hidden_keys=hidden_keys)
        custom_columns = directory_columns(snapshot, mode, context.hidden_keys)
        if custom_columns is not None:
            context = replace(context, columns=tuple(custom_columns))
        columns = context.columns
        all_keys = {column.key for column in columns}
        display_keys = ({column.key for column in visible_columns(mode, set())}
                        if mode == ViewMode.FLOW else all_keys)
        column_by_key = {column.key: column for column in columns}
        from costflow.views.grid_columns import FlowGridRow

        row_type = FlowGridRow if mode == ViewMode.FLOW else GridRow

        def format_flow_cell(key, value, source):
            column = column_by_key.get(key)
            return _display_value(value, field_key=key, source_values=source,
                language=context.language, is_amount=bool(getattr(column, "is_amount", False)),
                is_percent=bool(getattr(column, "is_percent", False)))

        # These FLOW columns display the raw scalar verbatim. Context-sensitive
        # fields (amounts, contract aliases, attachment, translated detail) use
        # the same formatter as the grid delegate.
        plain_fields = {"request_no", "flow_type", "flow_status", "recognized_project_name",
                        "recognized_vendor_name", "recognized_cost_code", "payee", "payer", "remark",
                        "request_date", "project_name", "flow_url", "flow_date"}
        display_cache = FlowDisplayCache(format_flow_cell, plain_keys={
            c.key for c in columns if c.key in plain_fields and not c.is_amount and not c.is_percent
        })
        field_profiles = {}
        alias_profiles = {}
        value_layouts = {}
        bound_column_layouts = {}
        url_values = {}
        presentation = getattr(snapshot, "presentation", {}) or {}
        contract = presentation.get("contract") if isinstance(presentation, dict) else {}
        raw_aliases = contract.get("field_aliases") if isinstance(contract, dict) else {}
        contract_aliases = raw_aliases if isinstance(raw_aliases, dict) else {}
        snapshot_payload = getattr(snapshot, "payload", {}) or {}
        candidate_sources = (
            snapshot_payload.get("candidate_sources")
            if isinstance(snapshot_payload, dict)
            else {}
        )
        if not isinstance(candidate_sources, dict) or not candidate_sources:
            candidate_sources = context.candidate_sources
        source_rows = snapshot.rows
        bound_contracts = mode in {ViewMode.FLOW, ViewMode.COST_CODE, ViewMode.OFF_PROCESS_COST} and "contract_ledger" in candidate_sources
        if bound_contracts:
            from costflow.services.cloud_dropdown_candidates import contract_candidate_binder

            saved = row_adapter.get("contracts") if row_adapter is not None else None
            if saved is None:
                candidate_sources = dict(candidate_sources)
                bind = contract_candidate_binder(candidate_sources, retain_flow_values=mode == ViewMode.FLOW,
                    allocation_lines=mode in {ViewMode.FLOW, ViewMode.COST_CODE}
                    and candidate_sources.get("contract_ledger", {}).get("allocation_selection_version") == 1)
                if row_adapter is not None:
                    row_adapter["contracts"] = candidate_sources, bind
            else:
                candidate_sources, bind = saved
            source_rows = map(bind, source_rows)
        parsed_candidate_sources = row_adapter.setdefault("dropdowns", {}) if row_adapter is not None else {}
        rows: list[GridRow] = []
        flat_layout = True
        metadata: dict[str, dict[str, Any]] = {}
        is_admin_user = context.is_admin
        for index, item in enumerate(source_rows):
            if cancelled is not None and cancelled.is_set():
                return [], True, {}
            row_key = str(item.get("row_key") or item.get("entity_id") or f"row-{index}")
            if row_key in metadata:
                raise ValueError("validated cloud snapshot contains a duplicate row identity")
            source_values = item.get("values")
            if not isinstance(source_values, (dict, FlowColumnValues, FlowCellOverlay)):
                source_values = {
                    str(key): value
                    for key, value in item.items()
                    if key
                    not in {
                        "row_key",
                        "entity_id",
                        "entity_type",
                        "field_revisions",
                        "editable_fields",
                    }
                }
            elif mode != ViewMode.FLOW or isinstance(source_values, dict):
                source_values = dict(source_values)
                if mode == ViewMode.FLOW:
                    # Normalize compatibility rows just like verified cached
                    # rows. Private display copies can share immutable facts.
                    source_values = pack_flow_values(source_values, value_layouts)
            if mode == ViewMode.FLOW:
                if bound_contracts and type(source_values) is FlowCellOverlay:
                    # The adapter has finished binding this owned fact. Canonical
                    # and grouped display rows each keep their own mutable overlays.
                    source_values = freeze_bound_columns(source_values, bound_column_layouts)
                plan = _flow_display_alias_plan(source_values, display_keys, contract_aliases, alias_profiles)
                display_values, display_aliases = _resolve_cloud_display_values(
                    source_values, visible_keys=display_keys, contract_aliases=contract_aliases,
                    column_fields_only=True, alias_plan=plan)
            else:
                display_values = _cloud_display_values(source_values, visible_keys=display_keys,
                    contract_aliases=contract_aliases)
                display_aliases = None
            if mode == ViewMode.COST_SUMMARY and "summary_project_number" in source_values:
                display_values["summary_project_id"] = source_values.get("summary_project_number") or ""
            if mode == ViewMode.SUPPLIER:
                # The column is a business number, as in the local presenter.
                # Keep the source UID untouched for raw cells and mutations.
                display_values["vendor_id"] = source_values.get("vendor_number") or ""
            editable = {str(key) for key in item.get("editable_fields", ()) if str(key) in all_keys}
            if not is_admin_user:
                editable.discard("flow_amount")
            readonly = all_keys - editable
            if mode == ViewMode.FLOW:
                profile_key = frozenset(editable)
                profile = field_profiles.get(profile_key)
                if profile is None:
                    profile = (profile_key, frozenset(readonly))
                    if len(field_profiles) < 256:
                        field_profiles[profile_key] = profile
                editable, readonly = (FlowFieldSet(fields) for fields in profile)
            bindings = item.get("field_mutations") or {}
            if mode == ViewMode.FLOW and isinstance(bindings, FlowEditBindings):
                field_mutations = bindings if is_admin_user else bindings.without("flow_amount")
            else:
                field_mutations = dict(bindings)
                if not is_admin_user:
                    field_mutations.pop("flow_amount", None)
            dropdown_sources: dict[str, _SharedDropdownCandidatePayload] = {}
            # Candidate source is a fixed template field. Expanding every
            # identity/revision/payload route here defeats compact bindings.
            for field_key, descriptor in _cloud_dropdown_descriptors(field_mutations):
                if not isinstance(descriptor, dict):
                    continue
                source_key = str(descriptor.get("options_source") or "").strip()
                if not source_key:
                    continue
                shared_source = parsed_candidate_sources.get(source_key)
                if shared_source is None:
                    shared_source = _shared_candidate_payload(candidate_sources, source_key)
                    parsed_candidate_sources[source_key] = shared_source
                dropdown_sources[str(field_key)] = shared_source
            cells = (FlowDisplayCells(source_values, display_values, display_cache, aliases=display_aliases)
                     if mode == ViewMode.FLOW else {
                str(key): _display_value(
                    value,
                    field_key=str(key),
                    source_values=source_values,
                    language=context.language,
                    is_amount=bool(
                        getattr(column_by_key.get(str(key)), "is_amount", False)
                    ),
                    is_percent=bool(
                        getattr(column_by_key.get(str(key)), "is_percent", False)
                    ),
                )
                for key, value in display_values.items()
            })
            semantic_edit_values: dict[str, str] = {}
            for field_key, source in dropdown_sources.items():
                display_value = str(cells.get(field_key) or "").strip()
                raw_value = str(source_values.get(field_key) or "").strip()
                semantic_value = source.semantic_value(display_value, raw_value)
                if semantic_value is not None:
                    semantic_edit_values[field_key] = semantic_value
            contract_ids = source_values.get("contract_ids")
            if isinstance(contract_ids, list):
                semantic_edit_values["attributed_contract"] = (
                    str(source_values.get("allocation_line_id") or "")
                    if source_values.get("_contract_allocation_selection") else " | ".join(str(value) for value in contract_ids))
                if mode == ViewMode.OFF_PROCESS_COST:
                    semantic_edit_values["op_attributed_contract"] = " | ".join(str(value) for value in contract_ids)
            footer_own = dict(item.get("footer_own") or {})
            raw_additions = {
                "__footer_own": footer_own,
                # The desktop delegate uses this presentation-only marker to
                # avoid offering legacy local multi-select restructuring when
                # the cloud contract exposes a row-scoped typed mutation.
                "__cloud_authoritative": True,
                "lineage": dict(item.get("lineage") or {}),
            }
            raw_cells = (FlowCellOverlay(source_values, raw_additions)
                         if mode == ViewMode.FLOW and isinstance(source_values, (FlowColumnValues, FlowCellOverlay))
                         else {**{str(key): value for key, value in source_values.items()}, **raw_additions})
            if dropdown_sources:
                raw_cells["__cloud_dropdown_sources"] = dropdown_sources
            if mode in {ViewMode.FLOW, ViewMode.COST_CODE}:
                # Released 2.2.3 servers carry the authoritative attachment URL
                # in ``attachment`` while the client renders that visible cell
                # as a localized yes/no/count label.  Preserve the validated
                # wire value under a non-display key before ``cells`` can
                # overwrite it.  Newer servers may already provide ``flow_url``;
                # this remains additive and backward compatible in both cases.
                link_value = (
                    raw_cells.get("flow_url")
                    or raw_cells.get("url")
                    or raw_cells.get("attachment")
                )
                flow_url = url_values.get(link_value) if type(link_value) is str else None
                if flow_url is None:
                    flow_url = normalize_authoritative_url(link_value)
                    if type(link_value) is str and len(url_values) < 4096:
                        url_values[link_value] = flow_url
                if flow_url:
                    raw_cells["flow_url"] = flow_url
                    cells["flow_url"] = flow_url
            cost_code_level = _safe_int(item.get("cost_code_level"), default=0)
            row = row_type(
                row_id=row_key,
                record_id=_safe_int(item.get("record_id"), default=-1),
                level=_safe_int(item.get("level"), default=0),
                is_group=bool(item.get("is_group")),
                background=str(item.get("background") or "") or None,
                cells=cells,
                raw_cells=raw_cells,
                semantic_edit_values=semantic_edit_values,
                editable_override=editable,
                readonly_override=readonly,
                cell_backgrounds={
                    str(key): str(value)
                    for key, value in dict(item.get("cell_backgrounds") or {}).items()
                    if str(key) in all_keys and str(value)
                },
                cell_fg={
                    str(key): str(value)
                    for key, value in dict(item.get("cell_fg") or {}).items()
                    if str(key) in all_keys and str(value)
                },
                cell_bold={
                    str(key)
                    for key in item.get("cell_bold", ())
                    if str(key) in all_keys
                },
                tooltips={
                    str(key): value
                    for key, value in dict(item.get("tooltips") or {}).items()
                    if str(key) in all_keys
                },
                merge_group=str(item.get("merge_group") or "") or None,
                shared_columns={str(key) for key in item.get("shared_columns", ()) if str(key)},
                span_overrides={
                    str(key): str(value)
                    for key, value in dict(item.get("span_overrides") or {}).items()
                },
                cost_code_level=cost_code_level,
                default_collapsed=bool(item.get("default_collapsed")),
                source_key=str(item.get("source_key") or ""),
                record_key=str(item.get("record_key") or ""),
                source_row_id=str(item.get("row_id") or ""),
                parent_row_key=str(item.get("parent_row_key") or ""),
                footer_own=footer_own,
            )
            if mode in {ViewMode.FLOW, ViewMode.COST_CODE}:
                # Older published snapshots may contain recognition styling on
                # the source field. Render the retained raw source unchanged.
                row.cell_backgrounds.pop("sw_cost_code", None)
                row.tooltips.pop("sw_cost_code", None)
                if not row.is_group and str(source_values.get("row_kind") or "") not in {"header", "budget"}:
                    for source_field in ("flow_cost_code", "_source_sw_cost_code", "sw_cost_code"):
                        if source_field in source_values:
                            raw_code = source_values[source_field]
                            row.cells["sw_cost_code"] = "" if raw_code is None else str(raw_code)
                            break
            if mode == ViewMode.COST_CODE:
                pending_field = "subject_unincurred_dynamic_cost"
                if not row.is_group or cost_code_level not in {1, 2}:
                    # A retained/older snapshot must not advertise a write that
                    # the authoritative mutation contract explicitly rejects.
                    row.editable_override.discard(pending_field)
                    row.readonly_override.add(pending_field)
                    field_mutations.pop(pending_field, None)
                    if row.is_group and cost_code_level == 3:
                        row.tooltips[pending_field] = t_for_language(
                            "ui.edit.pending.level_required", context.language
                        )
            pending_contract_restore = contract_restore_reason(source_values.get("warning_flags")) is not None
            if isinstance(contract_ids, list) and len(contract_ids) > 1 and not pending_contract_restore:
                row.tooltips["attributed_contract"] = t_for_language("contract.attribution.multiple", context.language).format(count=len(contract_ids))
            if mode == ViewMode.FLOW:
                row.discard_unused_styles()
            if cost_code_level or row.parent_row_key or row.level:
                flat_layout = False
            if query_index is not None and isinstance(row.cells, FlowDisplayCells):
                query_keys, query_records = query_index
                row.cells.bind_search(query_keys, query_records[row_key])
            rows.append(row)
            field_revisions = item.get("field_revisions") or {}
            metadata[row_key] = {
                "entity_type": str(item.get("entity_type") or mode.value),
                "entity_id": str(item.get("entity_id") or row_key),
                "row_revision": str(
                    item["row_revision"] if "row_revision" in item else snapshot.revision
                ),
                "field_revisions": (field_revisions if mode == ViewMode.FLOW
                                    and isinstance(field_revisions, FlowValueDict) else dict(field_revisions)),
                "field_mutations": field_mutations,
                "source_key": row.source_key,
                "record_key": row.record_key,
                "source_row_id": row.source_row_id,
                "parent_row_key": row.parent_row_key,
            }
            if pending_contract_restore:
                # Derived from retained authority, never a source remark or
                # an optimistic cell label. Only explicit contract edits use it.
                metadata[row_key]["contract_pending_restore"] = True
        if mode == ViewMode.COST_SUMMARY and any("summary_project_number" in row.raw_cells for row in rows):
            rows.sort(key=lambda row: (
                str(row.raw_cells.get("summary_cost_owner") or "").casefold(),
                str(row.raw_cells.get("summary_project_type") or "").casefold(),
                str(row.cells.get("summary_project_id") or "").casefold(),
                str(row.cells.get("summary_project_name") or "").casefold(),
            ))
        return rows, flat_layout, metadata

    def _v2_retranslate_loaded_cloud_rows(self) -> None:
        """Re-render system semantics from authoritative raw cells in memory.

        A language toggle must not issue a second API request or infer semantic
        identity from the previously translated text.  The published snapshot
        contract and every ``GridRow.raw_cells`` mapping already contain the
        stable source values, so rehydrate all live/base row collections from
        those values and repaint the current model only.
        """

        footer_key = self.__dict__.get("_v2_cloud_view_footer_message_key")
        if footer_key:
            self._v2_set_cloud_view_footer_status(footer_key)
        mode = getattr(self, "_v2_view_mode", None)
        if not isinstance(mode, ViewMode):
            return
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        state_descriptor = self.__dict__.get(
            "_v2_cloud_snapshot_state_descriptor"
        )
        if snapshot is None:
            if isinstance(state_descriptor, dict) and state_descriptor.get("state"):
                if state_descriptor.get("state") == "semantic_error":
                    message = _localized_cloud_state(
                        state_descriptor.get("error_state")
                    )
                    tone = "error"
                    color = "#b3261e"
                else:
                    message, tone, color = _localized_snapshot_state_message(
                        str(state_descriptor.get("state") or ""),
                        tuple(state_descriptor.get("missing_requirements") or ()),
                    )
                hint = getattr(self, "lbl_table_hint", None)
                if hint is not None:
                    hint.setText(message)
                    hint.setStyleSheet(f"color: {color}; font-weight: bold;")
                self._v2_cloud_publication_error = message
                self._v2_set_data_state_banner(message, tone=tone)
            return
        presentation = getattr(snapshot, "presentation", {}) or {}
        contract = presentation.get("contract") if isinstance(presentation, dict) else {}
        raw_aliases = contract.get("field_aliases") if isinstance(contract, dict) else {}
        contract_aliases = raw_aliases if isinstance(raw_aliases, dict) else {}
        visible_columns_for_mode = visible_columns(
            mode,
            getattr(self, "_v2_hidden_keys", set()),
        )
        visible_keys = {column.key for column in visible_columns_for_mode}
        display_keys = ({column.key for column in visible_columns(mode, set())}
                        if mode == ViewMode.FLOW else visible_keys)
        column_by_key = {column.key: column for column in visible_columns_for_mode}
        seen: set[int] = set()

        def rehydrate(rows) -> None:
            for row in rows or ():
                identity = id(row)
                if identity in seen:
                    continue
                seen.add(identity)
                raw_cells = getattr(row, "raw_cells", None)
                cells = getattr(row, "cells", None)
                if not isinstance(raw_cells, Mapping) or not isinstance(cells, MutableMapping):
                    continue
                source_values = {
                    str(key): value
                    for key, value in raw_cells.items()
                    if key not in {"__footer_own", "lineage"}
                }
                source_values.update(
                    {
                        str(key): value
                        for key, value in row.semantic_edit_values.items()
                    }
                )
                display_values = _cloud_display_values(
                    source_values,
                    visible_keys=display_keys,
                    contract_aliases=contract_aliases,
                    column_fields_only=mode == ViewMode.FLOW,
                )
                cells.update(
                    {
                        str(key): _display_value(
                            value,
                            field_key=str(key),
                            source_values=source_values,
                            is_amount=bool(
                                getattr(column_by_key.get(str(key)), "is_amount", False)
                            ),
                            is_percent=bool(
                                getattr(column_by_key.get(str(key)), "is_percent", False)
                            ),
                        )
                        for key, value in display_values.items()
                    }
                )

        grid = getattr(self, "_v2_dyn_grid", None)
        model = grid.grid_model() if grid is not None else None
        rehydrate(model.rows() if model is not None else ())
        rehydrate(self.__dict__.get("_v2_base_grid_rows"))
        rehydrate(self.__dict__.get("_v2_cloud_flow_base_rows"))
        rehydrate(self.__dict__.get("_v2_cloud_flow_presentation_source_rows"))
        if model is not None and model.rowCount() and model.columnCount():
            model.dataChanged.emit(
                model.index(0, 0),
                model.index(model.rowCount() - 1, model.columnCount() - 1),
            )
            grid.viewport().update()
        if mode == ViewMode.FLOW and self._v2_cloud_flow_local_presentation_active():
            # Synthetic local headers are language-dependent display rows.
            # Rebuild them from canonical working rows; never translate or
            # persist their previous rendered strings.
            self._v2_apply_current_cloud_flow_presentation()

        snapshot_state = str(getattr(snapshot, "state", "") or "")
        display = self.__dict__.get("_v2_cloud_financial_display")
        budget_warning_message = ""
        budget_warning_identity = ""
        budget_warning_dismissed = False
        if display is not None:
            localized = replace(
                display,
                summary_text=cloud_financial_summary_text(
                    view_key=display.view_key,
                    detail_count=display.visible_detail_count,
                    amount=display.detail_amount_total,
                    contract_count=display.contract_count,
                    contract_line_count=display.contract_line_count,
                    language=current_language(),
                ),
            )
            self._v2_cloud_financial_display = localized
            self._v2_publish_cloud_financial_surfaces(localized)
            budget_warning_message = _budget_allocation_warning_message(localized)
            budget_warning_identity = _budget_allocation_warning_identity(
                localized,
                getattr(snapshot, "scope", None),
            )
            if (
                budget_warning_message
                and snapshot_state != "verified_empty"
                and not self.__dict__.get("_v2_cloud_publication_error")
                and not self.__dict__.get("_v2_cloud_last_mutation_error")
            ):
                if not self._v2_data_state_warning_is_dismissed(
                    budget_warning_identity
                ):
                    hint = getattr(self, "lbl_table_hint", None)
                    if hint is not None:
                        hint.setText(budget_warning_message)
                        hint.setStyleSheet("color: #7a4b00; font-weight: bold;")
                    self._v2_set_data_state_banner(
                        budget_warning_message,
                        tone="warning",
                        dismissal_identity=budget_warning_identity,
                    )
                else:
                    budget_warning_dismissed = True

        if snapshot_state not in {"ready", "verified_empty"}:
            message, tone, color = _localized_snapshot_state_message(
                snapshot_state,
                tuple(getattr(snapshot, "missing_requirements", ()) or ()),
            )
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(message)
                hint.setStyleSheet(f"color: {color}; font-weight: bold;")
            self._v2_cloud_publication_error = message
            self._v2_set_data_state_banner(message, tone=tone)
            return
        if (
            snapshot_state in {"ready", "verified_empty"}
            and not self.__dict__.get("_v2_cloud_last_mutation_error")
        ):
            transient_message = self._v2_update_transient_read_only_state()
            if transient_message:
                hint = getattr(self, "lbl_table_hint", None)
                self._v2_set_data_state_banner(
                    hint.text() if hint is not None else transient_message,
                    tone="warning",
                )
            elif snapshot_state == "verified_empty":
                empty_message = t("status.cloud.current_scope_empty")
                hint = getattr(self, "lbl_table_hint", None)
                if hint is not None:
                    hint.setText(empty_message)
                    hint.setStyleSheet("color: #107c41; font-weight: bold;")
                self._v2_set_data_state_banner(empty_message, tone="empty")
            elif budget_warning_message and not budget_warning_dismissed:
                hint = getattr(self, "lbl_table_hint", None)
                if hint is not None:
                    hint.setText(budget_warning_message)
                    hint.setStyleSheet("color: #7a4b00; font-weight: bold;")
                self._v2_set_data_state_banner(
                    budget_warning_message,
                    tone="warning",
                    dismissal_identity=budget_warning_identity,
                )
            elif not budget_warning_message:
                self._v2_set_data_state_banner("")

    def _v2_submit_authoritative_cell_edit(
        self,
        row_id,
        col_key,
        old_value,
        new_value,
        *,
        authority_snapshot=None,
        authority_meta=None,
        authority_mode=None,
        refresh_dialog=None,
        commands_out=None,
        restore_auto=False,
    ) -> bool:
        runtime = self._v2_cloud_runtime_instance()
        snapshot = authority_snapshot or self.__dict__.get("_v2_cloud_snapshot")
        meta = authority_meta or (self.__dict__.get("_v2_cloud_row_metadata") or {}).get(
            str(row_id)
        )
        mode = authority_mode or getattr(self, "_v2_view_mode", ViewMode.FLOW)
        if runtime is None:
            return False
        # Explicit re-entry of the exact failed cell restores its established
        # retry/discard path; ordinary refreshes never put it into the queue.
        grid = getattr(self, "_v2_dyn_grid", None)
        retry_model = grid.grid_model() if grid is not None else None
        if (str(row_id), str(col_key)) in self._v2_isolated_failed_leaf_cells(retry_model):
            for isolated in self._v2_isolated_failed_leaf_contexts():
                contract = isolated["leaf_edit_contract"]
                descriptor = ((meta or {}).get("field_mutations") or {}).get(str(col_key)) or {}
                if (descriptor.get("entity_type"), descriptor.get("entity_id"), descriptor.get("field_key")) == contract["identity"]:
                    isolated["leaf_edit_binding"] = self._v2_leaf_edit_binding()
                    self._v2_cloud_mutation_context = isolated
                    break
        retained = self.__dict__.get("_v2_cloud_mutation_context") or {}
        if retained.get("retain_leaf_input") and retained.get("leaf_edit_binding") == self._v2_leaf_edit_binding():
            grid = getattr(self, "_v2_dyn_grid", None)
            model = grid.grid_model() if grid is not None else None
            if (str(row_id), str(col_key)) not in self._v2_pending_leaf_edit_cells(model):
                return False
            if str(new_value or "") == str(retained.get("verified_retry_value") or ""):
                if retained.get("failed_leaf_marker"):
                    marker = retained["failed_leaf_marker"]
                    store = getattr(self.__dict__.get("_v2_undo_stack"), "store", None)
                    identity = (str(self.__dict__.get("_v2_cloud_org_id") or ""),
                                str(self.__dict__.get("_v2_cloud_account_id") or ""))
                    try:
                        if store.resolve_failed_leaf(identity, marker["request_id"], marker) is not True:
                            raise ValueError("failed discard was not committed")
                    except Exception as error:
                        log_exception(error, context="cloud_authority.discard_failed_leaf")
                        self._v2_overlay_leaf_edit_values()
                        hint = getattr(self, "lbl_table_hint", None)
                        if hint is not None:
                            hint.setText(t("status.cloud.draft_store_failed"))
                        return True
                if retained.get("isolation_runtime") is not None:
                    key = (retained.get("scope_identity"), tuple(retained["leaf_edit_contract"]["identity"]))
                    self.__dict__.get("_v2_isolated_failed_leaf_inputs", {}).pop(key, None)
                self._v2_cloud_mutation_context = {}
                self._v2_cloud_last_mutation_error = ""
                self._v2_update_transient_read_only_state()
                return True
        manual_incurred = (((meta or {}).get("field_mutations") or {}).get(str(col_key)) or {}).get("payload", {}).get("field_key") == "incurred_manual"
        pending_contract_choice = (
            str(col_key) == "attributed_contract"
            and (meta or {}).get("contract_pending_restore") is True
        )
        pending_descriptor = ((meta or {}).get("field_mutations") or {}).get(str(col_key)) or {}
        retrying_unsaved = next((entry
            for entry in CloudAuthorityMixin._v2_current_unsaved_edits(self)
            if entry["command"].entity_type == pending_descriptor.get("entity_type")
            and entry["command"].entity_id == pending_descriptor.get("entity_id")
            and entry["context"].get("field_key") == str(col_key)), None)
        if (old_value == new_value and not restore_auto and not manual_incurred
                and not pending_contract_choice and not retrying_unsaved):
            message = t("status.cloud.edit_no_change")
            if refresh_dialog is not None:
                status_label = getattr(refresh_dialog, "status_label", None)
                if status_label is not None:
                    status_label.setText(message)
                    status_label.setStyleSheet("color:#137333;font-weight:bold;")
            else:
                hint = getattr(self, "lbl_table_hint", None)
                if hint is not None:
                    hint.setText(message)
                    hint.setStyleSheet("color:#137333;font-weight:bold;")
            return True
        if snapshot is None or not meta:
            if commands_out is not None:
                return False
            if refresh_dialog is not None:
                refresh_dialog.set_authority_unavailable(
                    {"message_key": "status.cloud.snapshot_edit_rejected"}
                )
            else:
                self._v2_publish_cloud_empty_state(
                    mode,
                    _semantic_cloud_message("status.cloud.snapshot_edit_rejected"),
                )
            return True
        descriptor = (meta.get("field_mutations") or {}).get(str(col_key))
        if not isinstance(descriptor, dict):
            if commands_out is not None:
                return False
            if refresh_dialog is not None:
                refresh_dialog.set_authority_unavailable(
                    {"message_key": "status.cloud.mutation_contract_missing"}
                )
            else:
                self._v2_publish_cloud_empty_state(
                    mode,
                    _semantic_cloud_message("status.cloud.mutation_contract_missing"),
                )
            return True
        operation = str(descriptor.get("operation") or "")
        entity_type = str(descriptor.get("entity_type") or "")
        entity_id = str(descriptor.get("entity_id") or "")
        descriptor_field_key = str(descriptor.get("field_key") or "")
        visible_field_key = str(col_key)
        field_key = (
            visible_field_key
            if (
                entity_type,
                descriptor_field_key,
                visible_field_key,
            )
            == ("flow_amount_override", "amount", "flow_amount")
            else descriptor_field_key
        )
        base_payload = descriptor.get("payload")
        if (entity_type == "cost_code_override" and isinstance(base_payload, dict)
                and base_payload.get("field_key") == "unincurred"
                and _safe_int(base_payload.get("cost_code_level"), default=0) not in {1, 2}):
            # Cover programmatic/paste paths too; do not reserve a pending key
            # or submit a forbidden L3 value even with an old descriptor.
            if commands_out is not None:
                return False
            if refresh_dialog is None:
                self._v2_patch_cloud_grid_field(
                    row_id, col_key, self._v2_cloud_raw_cell_value(row_id, col_key, old_value),
                    semantic_value=old_value,
                )
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(t("ui.edit.pending.level_required"))
            if refresh_dialog is not None:
                refresh_dialog.set_authority_unavailable(
                    {"message_key": "ui.edit.pending.level_required"}
                )
            return True
        if (
            not operation
            or operation == "field.update"
            or not entity_type
            or not entity_id
            or field_key != visible_field_key
            or not isinstance(base_payload, dict)
        ):
            if commands_out is not None:
                return False
            if refresh_dialog is not None:
                refresh_dialog.set_authority_unavailable(
                    {"message_key": "status.cloud.mutation_contract_invalid"}
                )
            else:
                self._v2_publish_cloud_empty_state(
                    mode,
                    _semantic_cloud_message("status.cloud.mutation_contract_invalid"),
                )
            return True
        factory = self.__dict__.get("_v2_cloud_mutation_factory")
        if factory is None:
            from costflow.services.cloud_runtime import MutationCommand

            factory = MutationCommand
        field_revisions = meta.get("field_revisions") or {}
        expected_revision = str(
            field_revisions[str(col_key)]
            if str(col_key) in field_revisions
            else meta["row_revision"]
        )
        revision_scope = str(descriptor.get("revision_scope") or "row").strip().casefold()
        if revision_scope not in {"field", "row", "collection"}:
            if commands_out is not None:
                return False
            if refresh_dialog is not None:
                refresh_dialog.set_authority_unavailable(
                    {"message_key": "status.cloud.mutation_contract_invalid"}
                )
            else:
                self._v2_publish_cloud_empty_state(
                    mode,
                    _semantic_cloud_message("status.cloud.mutation_contract_invalid"),
                )
            return True
        operation_id = uuid.uuid4().hex
        payload = dict(base_payload)
        payload["new_value"] = new_value
        if entity_type == "flow_amount_override":
            affected = payload.get("affected_row_ids")
            if not isinstance(affected, list) or not affected or len(set(affected)) != len(affected):
                if commands_out is not None:
                    return False
                self._v2_publish_local_presentation_error(t("flow_amount.scope.unavailable"))
                return True
            if len(affected) > 1:
                if commands_out is not None:
                    return False  # A pasted cell cannot silently become a whole-flow operation.
                from PyQt6.QtWidgets import QMessageBox

                question = QMessageBox(self)
                question.setWindowTitle(t("flow_amount.scope.title"))
                question.setText(t("flow_amount.scope.confirm").format(
                    count=len(affected), projects="、".join(payload.get("project_ids") or ()), value=new_value))
                question.setDetailedText("\n".join(affected))
                question.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                question.setDefaultButton(QMessageBox.StandardButton.No)
                if question.exec() != QMessageBox.StandardButton.Yes:
                    if refresh_dialog is not None:
                        refresh_dialog.reload_rows()
                    else:
                        self._v2_patch_cloud_grid_field(row_id, col_key,
                            self._v2_cloud_raw_cell_value(row_id, col_key, old_value))
                    return True
                current = (refresh_dialog.authority_context(mode).get("snapshot") if refresh_dialog is not None
                           else self.__dict__.get("_v2_cloud_snapshot"))
                if current is not snapshot:
                    self._v2_publish_local_presentation_error(t("flow_amount.scope.unavailable"))
                    return True
            payload["operation_scope"] = "flow"
        if entity_type == "split_row" and descriptor_field_key == "attributed_contract":
            grid = getattr(refresh_dialog, "grid", None) if refresh_dialog is not None else getattr(self, "_v2_dyn_grid", None)
            model = grid.grid_model() if grid is not None else None
            row = next((item for item in model.rows() if item.row_id == str(row_id)), None) if model is not None else None
            source = ((row.raw_cells.get("__cloud_dropdown_sources") or {}).get("attributed_contract") or {}) if row else {}
            option = next((item for item in source.get("options") or () if item.get("value") == new_value), None)
            if new_value and (option is None or type(option.get("revision")) is not int):
                if commands_out is not None:
                    return False
                if refresh_dialog is not None:
                    refresh_dialog.set_authority_unavailable({"message_key": "status.cloud.mutation_contract_invalid"})
                else:
                    self._v2_publish_local_presentation_error(t("status.cloud.mutation_contract_invalid"))
                return True
            payload["expected_allocation_revision"] = option["revision"] if option else 0
        if restore_auto:
            if entity_type != "cost_code_override" or payload.get("field_key") != "incurred_manual":
                return False
            payload["restore_auto"] = True
        leaf_contract = None
        if refresh_dialog is None and authority_snapshot is None and commands_out is None:
            grid = getattr(self, "_v2_dyn_grid", None)
            model = grid.grid_model() if grid is not None else None
            row = next((item for item in model.rows() if item.row_id == str(row_id)), None) if model is not None else None
            leaf_contract = self._v2_leaf_edit_contract(row, str(col_key))
            if leaf_contract is not None and self.__dict__.get("_v2_cloud_leaf_edit_binding") == self._v2_leaf_edit_binding():
                ack = self._v2_latest_leaf_edit_ack(leaf_contract)
                if (ack is not None and (ack["source"], ack["record_id"]) == (leaf_contract["source"], leaf_contract["record_id"])
                        and ack["revision"] > int(expected_revision)):
                    expected_revision = str(ack["revision"])
        if retrying_unsaved is not None:
            original = retrying_unsaved["command"]
            original_context = retrying_unsaved["context"]
            # New input/new UUID does not consent to rebasing an invisible cloud
            # change. The original CAS and base survive snapshot refreshes.
            dependency_keys = {"new_value", "expected_allocation_revision"}
            compatible = (
                original_context.get("scope_identity") == _cloud_scope_identity(getattr(snapshot, "scope", None))
                and (original.operation, original.revision_scope, original.field_key)
                == (operation, revision_scope, field_key)
                and str(original.expected_revision or "") != ""
                and {k: v for k, v in original.payload.items() if k not in dependency_keys}
                == {k: v for k, v in payload.items() if k not in dependency_keys}
            )
            if not compatible:
                # Keep even a newer typed value in memory, but never guess an
                # altered operation/scope/dependency contract or send it.
                original_context["proposed_value"] = new_value
                original_context["unsaved_conflict"] = True
                grid = getattr(refresh_dialog, "grid", None) if refresh_dialog is not None else getattr(self, "_v2_dyn_grid", None)
                model = grid.grid_model() if grid is not None else None
                position = model.row_for_id(str(row_id)) if model is not None else None
                if position is not None:
                    row = model.rows()[position]
                    original_context["unsaved_display_value"] = row.cells.get(str(col_key), new_value)
                    row.semantic_edit_values[str(col_key)] = original_context.get("old_value")
                self._v2_overlay_queued_edit_values()
                label = getattr(refresh_dialog, "status_label", None) if refresh_dialog is not None else getattr(self, "lbl_table_hint", None)
                if label is not None:
                    label.setText(self._v2_unsaved_edit_message((retrying_unsaved,)))
                    label.setStyleSheet("color:#b3261e;font-weight:bold;")
                return commands_out is None
            expected_revision = str(original.expected_revision)
            old_value = original_context.get("old_value")
            if new_value == original.payload.get("new_value") and "expected_allocation_revision" in original.payload:
                payload["expected_allocation_revision"] = original.payload["expected_allocation_revision"]
        command = factory(
            operation=operation,
            entity_type=entity_type,
            entity_id=entity_id,
            field_key=field_key,
            expected_revision=expected_revision,
            revision_scope=revision_scope,
            payload=payload,
            idempotency_key=operation_id,
            client_mutation_id=operation_id,
        )
        if commands_out is not None:
            commands_out.append(command)
            return True
        self._v2_cloud_mutation_context = {
            "factory": factory,
            "kwargs": {
                "operation": operation,
                "entity_type": entity_type,
                "entity_id": entity_id,
                "field_key": field_key,
                "expected_revision": expected_revision,
                "revision_scope": revision_scope,
                "payload": payload,
                "idempotency_key": operation_id,
                "client_mutation_id": operation_id,
            },
            "row_id": str(row_id),
            "field_key": str(col_key),
            "old_value": old_value,
            "old_raw_value": self._v2_cloud_raw_cell_value(
                str(row_id), str(col_key), old_value
            ),
            "scope_identity": _cloud_scope_identity(getattr(snapshot, "scope", None)),
            "authority_snapshot": snapshot,
            "authority_meta": dict(meta),
            "proposed_value": new_value,
            "refresh_scoped_dialog": refresh_dialog,
            "leaf_edit_contract": leaf_contract,
            "leaf_edit_binding": self._v2_leaf_edit_binding() if leaf_contract else None,
        }
        if not self._v2_dispatch_authoritative_mutation(command):
            # setData already painted the proposal. A pre-dispatch rejection
            # sent nothing, so retire that optimistic value and its semantic
            # edit token; otherwise an identical retry becomes a local no-op.
            context = self._v2_cloud_mutation_context
            if context.get("local_draft_save_failed"):
                # This proposal exists only in memory. Do not revert it, clear
                # it, enqueue it, or imply it will survive application exit.
                self._v2_overlay_queued_edit_values()
                return True
            if refresh_dialog is None:
                self._v2_patch_cloud_grid_field(
                    row_id, col_key, context["old_raw_value"],
                    semantic_value=old_value,
                )
            else:
                self._v2_refresh_scoped_dialog_after_mutation({"context": context})
            self._v2_cloud_mutation_context = {}
            self._v2_restore_cloud_mutation_failure_hint()
        return True

    def _v2_submit_authoritative_cell_edits(self, changes, *, dialog=None, mutation_dialog=None):
        from PyQt6.QtWidgets import QMessageBox

        commands = []
        context = dialog.authority_context(dialog.current_mode) if dialog is not None else {}
        metadata = (context.get("row_metadata") if dialog is not None else self.__dict__.get("_v2_cloud_row_metadata")) or {}
        for row_id, column, old, new in changes:
            if str(row_id) not in metadata or dialog is not None and context.get("snapshot") is None:
                QMessageBox.warning(self, t("undo_history.title"), t("status.cloud.snapshot_edit_rejected"))
                return False
            if not self._v2_submit_authoritative_cell_edit(
                row_id, column, old, new, commands_out=commands,
                authority_snapshot=context.get("snapshot"), authority_meta=metadata.get(str(row_id)),
                authority_mode=dialog.current_mode if dialog is not None else None,
                refresh_dialog=dialog,
            ):
                QMessageBox.warning(self, t("undo_history.title"), t("status.cloud.mutation_contract_invalid"))
                return False
        if not commands:
            return True
        self._v2_cloud_mutation_context = {"refresh_scoped_dialog": dialog, "batch_edit_count": len(commands)}
        if mutation_dialog is not None:
            import weakref

            self._v2_cloud_mutation_context["mutation_dialog"] = weakref.ref(mutation_dialog)
            self._v2_cloud_mutation_context["mutation_dialog_generation"] = getattr(mutation_dialog, "_replacement_generation", None)
        return self._v2_dispatch_authoritative_mutation(tuple(commands))

    def _v2_submit_scoped_authoritative_cell_edit(
        self,
        dialog,
        row_id,
        col_key,
        old_value,
        new_value,
    ) -> bool:
        """Submit a scoped-grid edit from that dialog's verified snapshot only."""
        mode = dialog.current_mode
        context = dialog.authority_context(mode)
        snapshot = context.get("snapshot")
        metadata = dict(context.get("row_metadata") or {})
        return self._v2_submit_authoritative_cell_edit(
            row_id,
            col_key,
            old_value,
            new_value,
            authority_snapshot=snapshot,
            authority_meta=metadata.get(str(row_id)),
            authority_mode=mode,
            refresh_dialog=dialog,
        )

    def _v2_cloud_preferences(self, mode: ViewMode | str | None = None) -> dict[str, Any]:
        """Return only preferences carried by the currently verified snapshot."""
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        if snapshot is None:
            return {}
        expected = str(getattr(mode, "value", mode) or "")
        actual = str(getattr(getattr(snapshot, "scope", None), "view_key", "") or "")
        if expected and expected != actual:
            return {}
        return dict(getattr(snapshot, "preferences", {}) or {})

    def _v2_submit_cloud_preference_patch(
        self,
        *,
        view_key: str,
        patch: dict[str, Any],
    ) -> bool:
        """Serialize display-preference edits without invalidating verified rows."""
        clean_view_key = str(view_key or "")
        if not clean_view_key or self._v2_cloud_runtime_instance() is None:
            return False
        active = self.__dict__.get("_v2_cloud_active_mutation") or {}
        active_context = dict(active.get("context") or {})
        loading_scope = self.__dict__.get("_v2_cloud_loading_scope")
        preference_busy = (
            str(active_context.get("preference_view_key") or "") == clean_view_key
            or str(getattr(loading_scope, "view_key", "") or "") == clean_view_key
        )
        if preference_busy:
            pending = self.__dict__.setdefault(
                "_v2_pending_cloud_preference_patches", {}
            ).setdefault(clean_view_key, {})
            pending.update(dict(patch))
            self._v2_update_cloud_mutation_pending_hint()
            return True
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        snapshot_view = str(
            getattr(getattr(snapshot, "scope", None), "view_key", "") or ""
        )
        if snapshot is None or snapshot_view != clean_view_key:
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(t("status.cloud.preferences_rejected"))
                hint.setStyleSheet("color: #b3261e; font-weight: bold;")
            return False
        preferences = dict(getattr(snapshot, "preferences", {}) or {})
        preferences.update(dict(patch))
        return self._v2_submit_cloud_preferences(
            view_key=clean_view_key,
            preferences=preferences,
        )

    def _v2_finish_cloud_preference_refresh(self, mode: ViewMode) -> None:
        """Flush the last coalesced preference after its fresh revision is verified."""
        view_key = mode.value
        if (
            str(
                self.__dict__.get(
                    "_v2_preserve_verified_surface_for_preference_view"
                )
                or ""
            )
            == view_key
        ):
            self._v2_preserve_verified_surface_for_preference_view = ""
        pending = self.__dict__.setdefault(
            "_v2_pending_cloud_preference_patches", {}
        ).pop(view_key, None)
        if not pending:
            return
        from PyQt6.QtCore import QTimer

        QTimer.singleShot(
            0,
            lambda view_key=view_key, pending=dict(pending): (
                self._v2_submit_cloud_preference_patch(
                    view_key=view_key,
                    patch=pending,
                )
            ),
        )

    def _v2_cloud_hidden_keys(self, snapshot, mode: ViewMode) -> set[str]:
        defaults = set()
        default_provider = getattr(self, "_v2_default_hidden_keys_for_mode", None)
        if callable(default_provider):
            defaults = set(default_provider(mode) or ())
        preferences = dict(getattr(snapshot, "preferences", {}) or {})
        hidden = preferences.get("hidden_columns", ())
        if not isinstance(hidden, list) or any(not isinstance(key, str) for key in hidden):
            return defaults
        return defaults | set(hidden)

    def _v2_submit_cloud_preferences(
        self,
        *,
        view_key: str,
        preferences: dict[str, Any],
    ) -> bool:
        """Persist a complete per-user view preference blob through cloud authority."""
        runtime = self._v2_cloud_runtime_instance()
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        if runtime is None:
            return False
        snapshot_view = str(getattr(getattr(snapshot, "scope", None), "view_key", "") or "")
        if snapshot is None or snapshot_view != str(view_key):
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(t("status.cloud.preferences_rejected"))
                hint.setStyleSheet("color: #b3261e; font-weight: bold;")
            return False
        factory = self.__dict__.get("_v2_cloud_mutation_factory")
        if factory is None:
            from costflow.services.cloud_runtime import MutationCommand

            factory = MutationCommand
        operation_id = uuid.uuid4().hex
        kwargs = {
            "operation": "upsert",
            "entity_type": "user_column_pref",
            "entity_id": str(view_key),
            "field_key": "",
            "expected_revision": str(snapshot.preferences_revision),
            "payload": {
                "view_key": str(view_key),
                "preferences": dict(preferences),
            },
            "idempotency_key": operation_id,
            "client_mutation_id": operation_id,
        }
        self._v2_cloud_mutation_context = {
            "factory": factory,
            "kwargs": kwargs,
            "proposed_value": dict(preferences),
            "preference_view_key": str(view_key),
        }
        return self._v2_dispatch_authoritative_mutation(factory(**kwargs))

    def _v2_submit_authoritative_action(
        self,
        *,
        operation: str,
        entity_type: str,
        entity_id: str,
        payload: dict[str, Any] | None = None,
        metadata_row_id: str | None = None,
        create: bool = False,
    ) -> bool:
        """Submit one structural UI action without touching local business state."""
        runtime = self._v2_cloud_runtime_instance()
        if runtime is None:
            return False
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        if snapshot is None:
            self._v2_publish_cloud_empty_state(
                getattr(self, "_v2_view_mode", ViewMode.FLOW),
                _semantic_cloud_message("status.cloud.business_action_rejected"),
            )
            return False
        metadata = self.__dict__.get("_v2_cloud_row_metadata") or {}
        row_meta = metadata.get(str(metadata_row_id or entity_id))
        needs_parent = entity_type == "split_row" and operation == "insert" and bool((payload or {}).get("parent_row_id"))
        if (not create or needs_parent) and (
            not row_meta or row_meta.get("row_revision") in (None, "")
        ):
            message_key = "status.cloud.selected_row_version_missing"
            self._v2_cloud_last_mutation_error = {"message_key": message_key}
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(_semantic_cloud_message(message_key))
                hint.setStyleSheet("color: #b3261e; font-weight: bold;")
            # Reject before enqueueing, but retain the last verified rows.
            return False
        factory = self.__dict__.get("_v2_cloud_mutation_factory")
        if factory is None:
            from costflow.services.cloud_runtime import MutationCommand

            factory = MutationCommand
        expected_revision = "0" if create else str(row_meta["row_revision"])
        if needs_parent:
            payload = {**(payload or {}), "parent_expected_revision": str(row_meta["row_revision"])}
        operation_id = uuid.uuid4().hex
        kwargs = {
            "operation": str(operation),
            "entity_type": str(entity_type),
            "entity_id": str(entity_id),
            "field_key": "",
            "expected_revision": expected_revision,
            "payload": dict(payload or {}),
            "idempotency_key": operation_id,
            "client_mutation_id": operation_id,
        }
        self._v2_cloud_mutation_context = {
            "factory": factory,
            "kwargs": kwargs,
            "proposed_value": dict(payload or {}),
        }
        return self._v2_dispatch_authoritative_mutation(factory(**kwargs))

    def _v2_cloud_row_payload(self, row_id: str) -> dict[str, Any]:
        """Return raw values from the currently verified row, never a local DAO."""
        grid = getattr(self, "_v2_dyn_grid", None)
        model = grid.grid_model() if grid is not None else None
        if model is None:
            return {}
        for row in model.rows():
            if str(row.row_id) == str(row_id):
                payload = dict(row.raw_cells or {})
                payload.setdefault("row_id", str(row.row_id))
                payload.setdefault("record_id", int(row.record_id))
                payload.setdefault("level", int(row.level))
                return payload
        return {}

    def _v2_cloud_metadata_row_id(self, entity_id: str) -> str:
        for row_id, metadata in (self.__dict__.get("_v2_cloud_row_metadata") or {}).items():
            if str(metadata.get("entity_id") or "") == str(entity_id):
                return str(row_id)
        return ""

    def _v2_submit_authoritative_action_batch(
        self,
        actions: list[dict[str, Any]],
        *,
        mutation_dialog=None,
    ) -> bool:
        """Submit one atomic typed batch from the background worker."""
        runtime = self._v2_cloud_runtime_instance()
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        if runtime is None:
            return False
        if snapshot is None:
            if mutation_dialog is not None:
                return False
            self._v2_publish_cloud_empty_state(
                getattr(self, "_v2_view_mode", ViewMode.FLOW),
                _semantic_cloud_message("status.cloud.business_actions_rejected"),
            )
            return False
        factory = self.__dict__.get("_v2_cloud_mutation_factory")
        if factory is None:
            from costflow.services.cloud_runtime import MutationCommand

            factory = MutationCommand
        metadata = self.__dict__.get("_v2_cloud_row_metadata") or {}
        commands = []

        def reject_missing_version() -> bool:
            message_key = "status.cloud.selected_row_version_missing"
            self._v2_cloud_last_mutation_error = {"message_key": message_key}
            message = _semantic_cloud_message(message_key)
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(message)
                hint.setStyleSheet("color: #b3261e; font-weight: bold;")
            banner = getattr(self, "_v2_set_data_state_banner", None)
            if callable(banner):
                banner(message, tone="error")
            # A stale row must not erase the verified grid or report success.
            return False

        for action in actions:
            create = bool(action.get("create"))
            entity_id = str(action.get("entity_id") or "")
            row_id = str(action.get("metadata_row_id") or entity_id)
            row_meta = metadata.get(row_id)
            if mutation_dialog is not None and not row_meta:
                return False
            if not create and not row_meta:
                return reject_missing_version()
            expected_revision = (
                "0"
                if create
                else action.get("expected_revision", row_meta["row_revision"])
            )
            if expected_revision in (None, ""):
                if mutation_dialog is not None:
                    return False
                return reject_missing_version()
            operation_id = uuid.uuid4().hex
            commands.append(
                factory(
                    operation=str(action.get("operation") or ""),
                    entity_type=str(action.get("entity_type") or ""),
                    entity_id=entity_id,
                    field_key="",
                    expected_revision=str(expected_revision),
                    payload=dict(action.get("payload") or {}),
                    idempotency_key=operation_id,
                    client_mutation_id=operation_id,
                )
            )
        if not commands:
            return True
        self._v2_cloud_mutation_context = {}
        if mutation_dialog is not None:
            import weakref

            self._v2_cloud_mutation_context["mutation_dialog"] = weakref.ref(mutation_dialog)
        return self._v2_dispatch_authoritative_mutation(tuple(commands))

    def _v2_dispatch_authoritative_mutation(self, command) -> bool:
        if not self._v2_isolated_failed_leaf_allows(command, self.__dict__.get("_v2_cloud_mutation_context") or {}):
            return False
        self._v2_flow_display_projection = None
        self._v2_flow_dirty_projection = None
        runtime = self._v2_cloud_runtime_instance()
        if runtime is None:
            return False
        personal_history = self.__dict__.get("_v2_undo_stack")
        history_gate = getattr(personal_history, "blocks_new_edits", None)
        scoped_history_gate = getattr(personal_history, "blocks_command", None)
        blocked = _project_owner_history_pending(self) or (scoped_history_gate(command) if callable(scoped_history_gate) else (
            callable(history_gate) and history_gate() or getattr(personal_history, "pending", None)))
        reason = getattr(personal_history, "block_reason", None) or {}
        # Acceptance of a NEW durable proposal is separate from permission to
        # transmit it. The network gate below still fences unresolved originals.
        from costflow.services.manual_remark_protocol import capture_manual_remark_binding
        from costflow.services.waiting_draft_recovery import waiting_draft_supported
        manual_binding = (capture_manual_remark_binding(command,
            (self.__dict__.get("_v2_cloud_mutation_context") or {}).get("leaf_edit_contract"))
            if (not isinstance(command, (tuple, list)) and getattr(command, "entity_type", None) == "split_row"
                and self._v2_snapshot_is_locally_complete(self.__dict__.get("_v2_cloud_snapshot"))) else None)
        defer_for_receipt = (blocked and not _project_owner_history_pending(self)
                             and reason.get("code") == "pending_request"
                             and (manual_binding is not None or waiting_draft_supported(command,
                                 self.__dict__.get("_v2_cloud_mutation_context") or {}))
                             and (getattr(personal_history, "pending", None) or {}).get("kind")
                                 in {"mutation_single", "mutation_batch"}
                             and bool((self.__dict__.get("_v2_cloud_mutation_context") or {}).get("field_key"))
                             and callable(getattr(getattr(personal_history, "store", None), "save_draft", None)))
        if blocked and not defer_for_receipt:
            reason = reason or {"message_key": "undo_history.resolve_pending"}
            self._v2_cloud_last_mutation_error = dict(reason)
            message = t(reason["message_key"])
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(message)
                hint.setStyleSheet("color: #b3261e; font-weight: bold;")
            banner = getattr(self, "_v2_set_data_state_banner", None)
            if callable(banner):
                banner(message, tone="error")
            return False
        mutation_context = dict(self.__dict__.get("_v2_cloud_mutation_context") or {})
        if defer_for_receipt:
            mutation_context["waiting_for_receipt"] = True
            mutation_context["never_submitted"] = True
            if manual_binding is not None:
                mutation_context["manual_remark_binding"] = manual_binding
        scoped_dialog = mutation_context.get("refresh_scoped_dialog")
        grid = getattr(scoped_dialog, "grid", None) if scoped_dialog is not None else getattr(self, "_v2_dyn_grid", None)
        model = grid.grid_model() if grid is not None else None
        pending_allowed = (mutation_context.get("leaf_edit_contract") is not None
                           and (mutation_context.get("row_id"), mutation_context.get("field_key"))
                           in self._v2_pending_leaf_edit_cells(model))
        if not pending_allowed and (self.__dict__.get("_v2_cloud_showing_last_known") or scoped_dialog is None and (
            self.__dict__.get("_v2_cloud_loading_scope") is not None
            or str(self.__dict__.get("_v2_cloud_publication_error") or "")
        )):
            self._v2_cloud_last_mutation_error = {"message_key": "status.cloud.edit_rejected_incomplete"}
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(t("status.cloud.edit_rejected_incomplete"))
                hint.setStyleSheet("color: #b3261e; font-weight: bold;")
            return False
        queue = self.__dict__.setdefault("_v2_cloud_mutation_queue", [])
        active = self.__dict__.get("_v2_cloud_active_mutation")
        from costflow.services.queued_edits import (
            MAX_WAITING_EDITS,
            command_identity,
            replacement_index,
        )

        entry = {"command": command, "context": mutation_context}
        replacing = replacement_index(queue, entry)
        if replacing is None and len(queue) >= MAX_WAITING_EDITS:
            self._v2_cloud_last_mutation_error = {"message_key": "status.cloud.queue_full"}
            return False
        previous = queue[replacing] if replacing is not None else None
        if previous:
            for key in ("old_value", "old_raw_value"):
                mutation_context[key] = previous.get("context", {}).get(key)
            prior_context = previous.get("context") or {}
            if prior_context.get("manual_remark_binding"):
                # Editing again after receipt confirmation must not coalesce
                # away the fresh-read barrier or its durably advanced own token.
                if manual_binding != prior_context["manual_remark_binding"]:
                    return False
                from dataclasses import replace
                command = replace(command, expected_revision=previous["command"].expected_revision)
                entry["command"] = command
                mutation_context.update({key: prior_context[key] for key in (
                    "manual_remark_binding", "manual_remark_read_boundary", "waiting_for_receipt", "never_submitted", "recoverable_failed_retry")
                    if key in prior_context})
                if mutation_context.get("kwargs"):
                    mutation_context["kwargs"] = {**mutation_context["kwargs"], "expected_revision": command.expected_revision}
        unsaved_key = None
        if not isinstance(command, (tuple, list)) and mutation_context.get("field_key"):
            identity = (str(self.__dict__.get("_v2_cloud_org_id") or ""),
                        str(self.__dict__.get("_v2_cloud_account_id") or ""))
            if all(identity):
                unsaved_key = (*identity, *command_identity(command))
        if not self._v2_save_edit_draft(entry, "queued", replaced=previous):
            if unsaved_key is not None:
                mutation_context["local_draft_save_failed"] = True
                row_position = model.row_for_id(mutation_context["row_id"]) if model is not None else None
                if row_position is not None:
                    mutation_context["unsaved_display_value"] = model.rows()[row_position].cells.get(mutation_context["field_key"])
                # Retain only the small input/display record, not an entire
                # authority snapshot for each failed cell.
                retained_context = {key: mutation_context.get(key) for key in (
                    "row_id", "field_key", "proposed_value", "old_value", "scope_identity",
                    "local_draft_save_failed", "unsaved_display_value")}
                if scoped_dialog is not None:
                    import weakref

                    retained_context["unsaved_dialog"] = weakref.ref(scoped_dialog)
                self.__dict__.setdefault("_v2_cloud_unsaved_edits", {})[unsaved_key] = {
                    "command": command, "context": retained_context}
                self._v2_cloud_mutation_context = mutation_context
            return False
        # Only successful durable acceptance of this explicit replacement may
        # retire the isolated display. Failed local persistence leaves it intact.
        if not isinstance(command, (tuple, list)):
            for isolated in self._v2_isolated_failed_leaf_contexts():
                if (command.entity_type, command.entity_id, command.field_key) == isolated["leaf_edit_contract"]["identity"]:
                    key = (isolated.get("scope_identity"), tuple(isolated["leaf_edit_contract"]["identity"]))
                    self.__dict__.get("_v2_isolated_failed_leaf_inputs", {}).pop(key, None)
        if unsaved_key is not None:
            # Only the new, explicitly submitted cell entry can supersede this
            # memory proposal. Old ACK/remove callbacks never touch this map.
            (self.__dict__.get("_v2_cloud_unsaved_edits") or {}).pop(unsaved_key, None)
        if active is None and not queue:
            self._v2_cloud_last_mutation_error = ""
            self._v2_cloud_last_mutation_diagnostics_raw = ""
        if replacing is None:
            queue.append(entry)
        else:
            queue[replacing] = entry
        if active is None:
            self._v2_start_next_authoritative_mutation()
        else:
            self._v2_update_cloud_mutation_pending_hint()
        self._v2_update_cloud_grid_editability()
        return True

    def _v2_start_next_authoritative_mutation(self) -> None:
        if self.__dict__.get("_v2_cloud_active_mutation") is not None:
            return
        if (self.__dict__.get("_v2_cloud_session_loss_applied")
                or (self.__dict__.get("_v2_cloud_mutation_context") or {}).get("retain_leaf_input")):
            return
        runtime = self._v2_cloud_runtime_instance()
        queue = self.__dict__.setdefault("_v2_cloud_mutation_queue", [])
        if runtime is None or not queue:
            return
        personal_history = self.__dict__.get("_v2_undo_stack")
        history_gate = getattr(personal_history, "blocks_new_edits", None)
        scoped_history_gate = getattr(personal_history, "blocks_command", None)
        if (scoped_history_gate(queue[0]["command"]) if callable(scoped_history_gate)
                else callable(history_gate) and history_gate()):
            self._v2_update_cloud_mutation_pending_hint()
            return
        entry = queue[0]
        if not self._v2_isolated_failed_leaf_allows(entry["command"], entry.get("context") or {}):
            return
        if (entry.get("context") or {}).get("local_draft_save_failed"):
            return
        if (entry.get("context") or {}).get("manual_remark_binding") and not self._v2_manual_remark_ready(entry):
            return
        if not self._v2_save_edit_draft(entry, "inflight"):
            return
        queue.pop(0)
        self._v2_cloud_mutation_generation = (
            int(self.__dict__.get("_v2_cloud_mutation_generation") or 0) + 1
        )
        generation = self._v2_cloud_mutation_generation
        entry["generation"] = generation
        self._v2_cloud_active_mutation = entry
        self._v2_update_cloud_grid_editability()
        command = entry["command"]
        if not str(dict(entry.get("context") or {}).get("preference_view_key") or ""):
            self._v2_preserve_verified_surface_for_preference_view = ""
        self._v2_update_cloud_mutation_pending_hint()
        worker = CloudMutationWorker(
            runtime=runtime,
            command=command,
            generation=generation,
            pending_store=getattr(personal_history, "store", None)
            if callable(getattr(runtime, "get_edit_history", None)) else None,
            pending_identity=(str(self.__dict__.get("_v2_cloud_org_id") or ""),
                              str(self.__dict__.get("_v2_cloud_account_id") or "")),
            parent=self,
        )
        worker.completed.connect(self._v2_on_authoritative_mutation_completed)
        worker.failed.connect(self._v2_on_authoritative_mutation_failed)
        self._v2_retain_cloud_worker(worker)
        self._v2_cloud_mutation_worker = worker
        worker.start()

    def _v2_update_cloud_mutation_pending_hint(self) -> None:
        if CloudAuthorityMixin._v2_current_unsaved_edits(self):
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(CloudAuthorityMixin._v2_unsaved_edit_message(self))
                hint.setStyleSheet("color: #b3261e; font-weight: bold;")
            return
        entry = self.__dict__.get("_v2_cloud_active_mutation") or {}
        command = entry.get("command")
        if command is None:
            queue = self.__dict__.get("_v2_cloud_mutation_queue") or ()
            if queue and (queue[0].get("context") or {}).get("waiting_for_receipt"):
                hint = getattr(self, "lbl_table_hint", None)
                if hint is not None:
                    hint.setText(t("status.cloud.draft_waiting_receipt"))
                    hint.setStyleSheet("color: #b06000; font-weight: bold;")
            return
        queued = len(self.__dict__.get("_v2_cloud_mutation_queue") or ())
        field_key = str(getattr(command, "field_key", "") or "")
        suffix = t("status.cloud.pending_suffix").format(count=queued) if queued else ""
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            if field_key:
                message = t("status.cloud.saving_field").format(
                    field=_localized_mutation_field(field_key)
                )
            else:
                message = t("status.cloud.saving_change")
            hint.setText(message + suffix)
            hint.setStyleSheet("color: #b06000; font-weight: bold;")

    def _v2_take_active_mutation(self, generation: int):
        entry = self.__dict__.get("_v2_cloud_active_mutation")
        if entry is None or int(entry.get("generation") or 0) != int(generation):
            return None
        self._v2_cloud_active_mutation = None
        self._v2_cloud_mutation_worker = None
        return entry

    def _v2_continue_authoritative_mutations(
        self,
        *,
        refresh: bool = True,
        preserve_verified_surface: bool = False,
    ) -> None:
        self._v2_overlay_queued_edit_values()
        if self.__dict__.get("_v2_cloud_mutation_queue"):
            self._v2_start_next_authoritative_mutation()
            return
        if refresh:
            self._v2_request_authoritative_view(
                preserve_verified_surface=preserve_verified_surface,
            )
        else:
            # SSE can publish the result before its ACK retires the active
            # request. Re-evaluate all fences even when no reread is needed.
            self._v2_update_cloud_grid_editability()

    def _v2_apply_completed_cloud_preference(self, entry, result) -> ViewMode | None:
        """Apply a preference mutation acknowledgement without reloading rows."""

        context = dict(entry.get("context") or {})
        view_key = str(context.get("preference_view_key") or "").strip()
        if not view_key:
            return None
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        scope = getattr(snapshot, "scope", None)
        if (
            snapshot is None
            or str(getattr(scope, "view_key", "") or "") != view_key
        ):
            return None
        raw = getattr(result, "payload", None)
        raw = raw if isinstance(raw, dict) else {}
        preferences = raw.get("preferences_json")
        if not isinstance(preferences, dict):
            preferences = raw.get("preferences")
        if not isinstance(preferences, dict):
            preferences = context.get("proposed_value")
        if not isinstance(preferences, dict):
            return None
        preference_revision = str(
            raw.get("revision") or getattr(result, "revision", "") or ""
        ).strip()
        state = self.__dict__.get("_v2_cloud_authority_state")
        if state is None or not preference_revision:
            return None
        updated = state.apply_preference_update(
            scope,
            preferences=preferences,
            revision=preference_revision,
            event_sequence=int(getattr(result, "event_sequence", 0) or 0),
        )
        if updated is None:
            return None
        self._v2_cloud_snapshot = updated
        mode = ViewMode(view_key)
        return mode

    def _v2_rebase_queued_entity_mutations(self, entry, result) -> None:
        """Advance queued edits that share the completed revision authority."""
        from dataclasses import replace

        completed = entry.get("command") if isinstance(entry, dict) else None
        if completed is None:
            return
        commands = tuple(completed) if isinstance(completed, (list, tuple)) else (completed,)
        results = tuple(result) if isinstance(result, (list, tuple)) else (result,)
        if len(commands) != len(results):
            return

        def authority(command):
            scope = str(command.revision_scope or "row")
            return command.entity_type, command.entity_id, scope, command.field_key if scope == "field" else ""

        boundaries, final_revisions = {}, {}
        for command, response in zip(commands, results, strict=True):
            key = authority(command)
            previous = str(command.expected_revision or "")
            following = str(getattr(response, "revision", "") or "")
            if len(commands) == 1:
                following = str(dict(entry.get("context") or {}).get("ack_superseded_revision") or following)
            if previous and following:
                boundaries.setdefault(key, set()).add(previous)
                final_revisions[key] = following

        for queued in self.__dict__.get("_v2_cloud_mutation_queue") or ():
            pending = queued.get("command") if isinstance(queued, dict) else None
            if pending is None:
                continue
            sequence = tuple(pending) if isinstance(pending, (list, tuple)) else (pending,)
            updated = []
            for command in sequence:
                key = authority(command)
                following = final_revisions.get(key)
                if following and str(command.expected_revision or "") in boundaries.get(key, ()):
                    command = replace(command, expected_revision=following)
                updated.append(command)
            previous_context = dict(queued.get("context") or {})
            queued["command"] = tuple(updated) if isinstance(pending, (list, tuple)) else updated[0]
            if not isinstance(pending, (list, tuple)) and updated[0] != pending:
                context = dict(queued.get("context") or {})
                if context.get("kwargs"):
                    context["kwargs"] = {**context["kwargs"], "expected_revision": updated[0].expected_revision}
                    queued["context"] = context
            if queued["command"] != pending and previous_context.get("manual_remark_binding"):
                queued["context"] = {**queued.get("context", {}), "manual_remark_read_boundary":
                    int(self.__dict__.get("_v2_manual_remark_read_serial") or 0)}
            if queued["command"] != pending and (previous_context.get("waiting_for_receipt")
                    or previous_context.get("recoverable_failed_retry")):
                # Commit the new token while the proposal is still provably
                # unsent. Crash recovery must not resurrect the stale token.
                if not self._v2_save_edit_draft(queued, "queued"):
                    queued["command"] = pending
                    queued["context"] = {**previous_context, "local_draft_save_failed": True}

    def _v2_amount_ack_contract(self, entry) -> dict[str, str] | None:
        """Return the explicit local-ACK contract for supported amount fields."""

        command = entry.get("command") if isinstance(entry, dict) else None
        if command is None or isinstance(command, (list, tuple)):
            return None
        if str(getattr(command, "revision_scope", "row") or "row") != "row":
            return None
        identity = (
            str(getattr(command, "entity_type", "") or ""),
            str(getattr(command, "field_key", "") or ""),
        )
        return {
            ("split_row", "split_amount"): {
                "entity_type": "split_row",
                "field_key": "split_amount",
                "payload_value_key": "split_amount",
                "payload_identity_key": "row_id",
                "payload_revision_key": "revision",
            },
            ("flow_amount_override", "flow_amount"): {
                "entity_type": "flow_amount_override",
                "field_key": "flow_amount",
                "payload_value_key": "flow_amount",
                "payload_identity_key": "record_id",
                "payload_revision_key": "authoritative_revision",
            },
        }.get(identity)

    def _v2_cloud_raw_cell_value(self, row_id, field_key, fallback):
        grid = getattr(self, "_v2_dyn_grid", None)
        model = grid.grid_model() if grid is not None else None
        rows = model.rows() if model is not None else ()
        row = next(
            (candidate for candidate in rows if candidate.row_id == str(row_id)),
            None,
        )
        if row is None:
            return fallback
        return row.raw_cells.get(str(field_key), fallback)

    def _v2_patch_cloud_grid_field(
        self,
        row_id,
        field_key,
        raw_value,
        *,
        related_row_ids=(),
        semantic_value=None,
    ) -> bool:
        """Patch one confirmed grid field without changing projection identity."""

        grid = getattr(self, "_v2_dyn_grid", None)
        model = grid.grid_model() if grid is not None else None
        rows = model.rows() if model is not None else ()
        amount_fields = {column.key for column in model.columns() if column.is_amount} if model is not None else set()
        targets = {str(row_id)} | {
            str(candidate) for candidate in related_row_ids if str(candidate)
        }

        def patch_row(row):
            raw_cells = {**row.raw_cells, str(field_key): raw_value}
            cells = {
                **row.cells,
                str(field_key): _display_value(
                    raw_value,
                    field_key=str(field_key),
                    source_values=raw_cells,
                    is_amount=str(field_key) in amount_fields,
                ),
            }
            semantic_values = {**row.semantic_edit_values, str(field_key):
                               raw_value if semantic_value is None else semantic_value}
            return replace(
                row,
                cells=cells,
                raw_cells=raw_cells,
                semantic_edit_values=semantic_values,
            )

        patched_rows = [
            patch_row(row)
            for row in rows
            if str(row.row_id) in targets
            or str(row.raw_cells.get("_canonical_row_id") or "") in targets
        ]
        visible_patched = bool(patched_rows)
        if visible_patched:
            try:
                grid.patch_authoritative_rows(rows=patched_rows)
            except ValueError:
                if getattr(self, "_v2_view_mode", None) == ViewMode.FLOW:
                    # A locally grouped FLOW grid contains derived headers and
                    # leaf identities.  Its totals must be rebuilt from the
                    # canonical working set below rather than patched as if it
                    # were an authoritative flat snapshot.
                    visible_patched = False
                else:
                    # Hierarchical authoritative views (for example COST_CODE)
                    # still have stable row identities.  Replacing only the
                    # matching row preserves their outline while repainting the
                    # confirmed value; no full view reload is necessary.
                    model.replace_flat_rows_by_id(patched_rows)
        source_patched = False
        for attribute in (
            "_v2_base_grid_rows",
            "_v2_cloud_flow_base_rows",
            "_v2_cloud_flow_presentation_source_rows",
        ):
            base_rows = self.__dict__.get(attribute)
            if isinstance(base_rows, list):
                matching_rows = [
                    row
                    for row in base_rows
                    if str(row.row_id) in targets
                    or str(row.raw_cells.get("_canonical_row_id") or "") in targets
                ]
                source_patched = source_patched or bool(matching_rows)
                self.__dict__[attribute] = [
                    patch_row(row)
                    if str(row.row_id) in targets
                    or str(row.raw_cells.get("_canonical_row_id") or "") in targets
                    else row
                    for row in base_rows
                ]
        return visible_patched or source_patched

    def _v2_apply_completed_amount_mutation(self, entry, result) -> bool | str | None:
        """Apply a verified supported amount receipt while projection catches up."""

        command = entry.get("command") if isinstance(entry, dict) else None
        contract = self._v2_amount_ack_contract(entry)
        if contract is None:
            return None
        entity_type = contract["entity_type"]
        field_key = contract["field_key"]
        payload_value_key = contract["payload_value_key"]
        payload_identity_key = contract["payload_identity_key"]
        payload_revision_key = contract["payload_revision_key"]
        entity_id = str(getattr(command, "entity_id", "") or "")
        expected_revision = str(getattr(command, "expected_revision", "") or "")
        completed_context = dict(entry.get("context") or {})
        next_revision = str(
            completed_context.get("ack_superseded_revision")
            or getattr(result, "revision", "")
            or ""
        )
        payload = getattr(result, "payload", None)
        content_hash = str(getattr(result, "content_hash", "") or "")
        event_sequence = _safe_int(getattr(result, "event_sequence", 0), default=0)
        context = dict(entry.get("context") or {})
        row_id = str(context.get("row_id") or "")
        scoped_dialog = context.get("refresh_scoped_dialog")
        current_snapshot = (
            context.get("authority_snapshot")
            if scoped_dialog is not None
            else self.__dict__.get("_v2_cloud_snapshot")
        )
        current_scope = _cloud_scope_identity(getattr(current_snapshot, "scope", None))
        target_scope = (
            current_scope
            if scoped_dialog is not None
            else _cloud_scope_identity(self._v2_cloud_scope_for_mode(self._v2_view_mode))
        )
        retired = scoped_dialog is None and (
            context.get("scope_identity") != current_scope
            or context.get("scope_identity") != target_scope
        )
        if retired:
            # Navigation can finish before this successful response arrives.
            # Verify its original authority, without patching or granting
            # editability to the newly visible view (or a still-loading scope).
            current_snapshot = context.get("authority_snapshot")
            current_scope = _cloud_scope_identity(getattr(current_snapshot, "scope", None))
        metadata_by_row = (
            {row_id: dict(context.get("authority_meta") or {})}
            if scoped_dialog is not None or retired
            else self.__dict__.get("_v2_cloud_row_metadata") or {}
        )
        metadata = metadata_by_row.get(row_id)
        edited_descriptor = (
            dict(metadata.get("field_mutations") or {}).get(field_key)
            if isinstance(metadata, dict)
            else None
        )
        edited_revision = (
            str(dict(metadata.get("field_revisions") or {}).get(field_key) or "")
            if isinstance(metadata, dict)
            else ""
        )
        current_event_sequence = _safe_int(
            getattr(current_snapshot, "event_sequence", 0), default=0
        )
        receipt_valid = bool(
            row_id
            and entity_id
            and expected_revision
            and next_revision
            and event_sequence
            and isinstance(payload, dict)
            and payload.get(payload_value_key) is not None
            and str(payload.get(payload_identity_key) or "") == entity_id
            and str(payload.get(payload_revision_key) or "") == next_revision
            and content_hash == canonical_content_hash(payload)
            and context.get("scope_identity") == current_scope
            and isinstance(metadata, dict)
            and isinstance(edited_descriptor, dict)
            and str(edited_descriptor.get("entity_type") or "") == entity_type
            and str(edited_descriptor.get("entity_id") or "") == entity_id
            and str(edited_descriptor.get("revision_scope") or "row").casefold()
            == "row"
        )
        superseded = bool(
            receipt_valid
            and event_sequence <= current_event_sequence
            and edited_revision
            and edited_revision != expected_revision
        )
        if superseded:
            entry_context = entry.get("context") if isinstance(entry, dict) else None
            if isinstance(entry_context, dict):
                entry_context["ack_superseded_revision"] = edited_revision
            return True
        if not (
            receipt_valid
            and event_sequence > current_event_sequence
            and edited_revision == expected_revision
        ):
            return False
        if retired:
            return "retired"

        metadata_updates = {}
        for candidate_row_id, candidate_metadata in metadata_by_row.items():
            if not isinstance(candidate_metadata, dict):
                continue
            candidate_mutations = dict(candidate_metadata.get("field_mutations") or {})
            candidate_descriptor = candidate_mutations.get(field_key)
            if not (
                isinstance(candidate_descriptor, dict)
                and str(candidate_descriptor.get("entity_type") or "") == entity_type
                and str(candidate_descriptor.get("entity_id") or "") == entity_id
                and str(candidate_descriptor.get("revision_scope") or "row").casefold()
                == "row"
            ):
                continue
            candidate_revisions = dict(candidate_metadata.get("field_revisions") or {})
            if str(candidate_revisions.get(field_key) or "") != expected_revision:
                return False
            field_revisions = candidate_revisions
            field_mutations = {
                str(key): dict(descriptor)
                for key, descriptor in candidate_mutations.items()
                if isinstance(descriptor, dict)
            }
            for candidate_key, descriptor in field_mutations.items():
                if (
                    str(descriptor.get("entity_type") or "") == entity_type
                    and str(descriptor.get("entity_id") or "") == entity_id
                    and str(descriptor.get("revision_scope") or "row").casefold()
                    == "row"
                ):
                    descriptor["expected_revision"] = next_revision
                    field_revisions[candidate_key] = next_revision
            updated_metadata = dict(candidate_metadata)
            if (
                str(candidate_metadata.get("entity_type") or "") == entity_type
                and str(candidate_metadata.get("entity_id") or "") == entity_id
            ):
                updated_metadata["row_revision"] = next_revision
            updated_metadata["field_revisions"] = field_revisions
            updated_metadata["field_mutations"] = field_mutations
            metadata_updates[str(candidate_row_id)] = updated_metadata

        if scoped_dialog is not None:
            return True
        if not self._v2_patch_cloud_grid_field(
            row_id,
            field_key,
            payload[payload_value_key],
            related_row_ids=metadata_updates,
        ):
            return False
        metadata_by_row.update(metadata_updates)
        # A flow-total override changes every leaf presentation for the source
        # record plus local FLOW group totals and the financial footer.  Rebuild
        # that derived surface from the patched canonical working set.  A split
        # ACK is already row-scoped and must retain the visible row/model rather
        # than replacing it from a potentially older presentation source.
        if (
            entity_type == "flow_amount_override"
            and getattr(self, "_v2_view_mode", None) == ViewMode.FLOW
        ):
            if not self._v2_apply_current_cloud_flow_presentation():
                return False
        return True

    def _v2_restore_invalid_amount_ack(self, entry, *, error_state=None) -> None:
        pending = list(self.__dict__.get("_v2_cloud_mutation_queue") or ())
        failed_command = entry.get("command") if isinstance(entry, dict) else None

        def depends_on_failed_authority(candidate) -> bool:
            command = candidate.get("command") if isinstance(candidate, dict) else None
            if (
                failed_command is None
                or command is None
                or isinstance(failed_command, (list, tuple))
                or isinstance(command, (list, tuple))
            ):
                return False
            failed_scope = str(
                getattr(failed_command, "revision_scope", "row") or "row"
            )
            candidate_scope = str(
                getattr(command, "revision_scope", "row") or "row"
            )
            if (
                str(getattr(command, "entity_type", "") or "")
                != str(getattr(failed_command, "entity_type", "") or "")
                or str(getattr(command, "entity_id", "") or "")
                != str(getattr(failed_command, "entity_id", "") or "")
                or candidate_scope != failed_scope
            ):
                return False
            return failed_scope != "field" or str(
                getattr(command, "field_key", "") or ""
            ) == str(getattr(failed_command, "field_key", "") or "")

        dependent = []
        independent = []
        for candidate in pending:
            (dependent if depends_on_failed_authority(candidate) else independent).append(
                candidate
            )
        self._v2_cloud_mutation_queue = independent
        for candidate in (entry, *dependent):
            self._v2_save_edit_draft(candidate, "review")
            context = (
                dict(candidate.get("context") or {})
                if isinstance(candidate, dict)
                else {}
            )
            row_id = str(context.get("row_id") or "")
            field_key = str(context.get("field_key") or "")
            if context.get("refresh_scoped_dialog") is not None:
                self._v2_refresh_scoped_dialog_after_mutation(candidate)
                continue
            if row_id and field_key:
                restore_value = self._v2_cloud_raw_cell_value(
                    row_id,
                    field_key,
                    context.get("old_raw_value", context.get("old_value")),
                )
                self._v2_patch_cloud_grid_field(row_id, field_key, restore_value)
        self._v2_cloud_last_mutation_error = error_state or {
            "message_key": "status.cloud.error.mutation_failed",
            "diagnostics_id": "",
        }
        self._v2_cloud_publication_error = self._v2_cloud_last_mutation_error
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(
                t("status.cloud.edit_failed_restore").format(
                    error=_localized_cloud_state(self._v2_cloud_last_mutation_error)
                )
            )
            hint.setStyleSheet("color: #b3261e; font-weight: bold;")

    def _v2_apply_committed_flow_display(self, result) -> bool:
        from costflow.services.cloud_runtime import ChangeEvent

        if getattr(self, "_v2_view_mode", None) != ViewMode.FLOW:
            return False
        scope = self._v2_cloud_scope_for_mode(ViewMode.FLOW)
        current = self.__dict__.get("_v2_cloud_snapshot")
        if current is None or _cloud_scope_identity(current.scope) != _cloud_scope_identity(scope):
            return False
        matches = [delta for delta in getattr(result, "flow_display_deltas", ())
                   if _cloud_scope_identity(delta.envelope.manifest.scope) == _cloud_scope_identity(scope)]
        if len(matches) != 1:
            return False
        delta = matches[0]
        target = delta.envelope.manifest
        if current.content_hash == target.content_hash and current.event_sequence >= target.event_sequence:
            return True
        if _cloud_scope_identity(self.__dict__.get("_v2_cloud_change_scope")) != _cloud_scope_identity(scope):
            return False
        receipt = result.payload["committed_delta"]
        event = ChangeEvent(target.event_sequence, scope, target.revision, target.content_hash, "snapshot_reloaded",
            payload=delta.envelope.payload, client_mutation_id=receipt["client_mutation_id"],
            operation_id=receipt["operation_id"], entity_type="split_row", field_key="remark", flow_display_delta=delta)
        self._v2_on_cloud_scope_changed(int(self.__dict__.get("_v2_cloud_change_generation") or 0), scope, event)
        return getattr(self.__dict__.get("_v2_cloud_snapshot"), "content_hash", None) == target.content_hash

    def _v2_request_committed_project_display(self, result) -> bool:
        if not getattr(result, "financial_candidates", ()) and not getattr(result, "project_delta_applied", False):
            return False
        mode = getattr(self, "_v2_view_mode", None)
        if mode not in _PREPARED_FACT_GRID_MODES or self.__dict__.get("_v2_cloud_showing_last_known"):
            return False
        snapshot = self.__dict__.get("_v2_cloud_snapshot")
        scope = self._v2_cloud_scope_for_mode(mode)
        if snapshot is None or _cloud_scope_identity(snapshot.scope) != _cloud_scope_identity(scope):
            return False
        candidates = [candidate for candidate in getattr(result, "financial_candidates", ())
                      if candidate.project_id == scope.project_id and candidate.org_id == scope.org_id
                      and candidate.project_store is not None]
        if len(candidates) == 1:
            root = candidates[0].project_store.bucket_index.root
        elif not candidates and getattr(result, "project_delta_applied", False):
            runtime = self._v2_cloud_runtime_instance()
            facts = runtime.peek_verified_snapshot(replace(scope, view_key="project_facts")) if runtime is not None else None
            if facts is None or getattr(facts.manifest, "content_hash_schema", "") != "project_bucket_root.v2":
                return False
            root = facts.manifest.content_hash
        else:
            return False
        if getattr(getattr(snapshot, "source_manifest", None), "content_hash", None) == root:
            return True
        return self._v2_request_authoritative_view(mode, preserve_verified_surface=True, expected_project_root=root)

    def _v2_on_authoritative_mutation_completed(self, generation, result) -> None:
        entry = self._v2_take_active_mutation(generation)
        if entry is None:
            return
        self._v2_notify_mutation_dialog(entry, "completed")
        personal_history = self.__dict__.get("_v2_undo_stack")
        if callable(getattr(personal_history, "request_refresh", None)):
            personal_history.request_refresh()
        is_preference_mutation = bool(
            str(
                dict(entry.get("context") or {}).get("preference_view_key")
                or ""
            ).strip()
        )
        preference_mode = self._v2_apply_completed_cloud_preference(entry, result)
        if self._v2_apply_committed_flow_display(result) or self._v2_request_committed_project_display(result):
            self._v2_save_edit_draft(entry, "accepted", remove=True)
            self._v2_rebase_queued_entity_mutations(entry, result)
            self._v2_refresh_scoped_dialog_after_mutation(entry)
            self._v2_continue_authoritative_mutations(refresh=False)
            return
        amount_applied = self._v2_apply_completed_amount_mutation(entry, result)
        if amount_applied == "retired":
            self._v2_save_edit_draft(entry, "accepted", remove=True)
            self._v2_continue_authoritative_mutations(preserve_verified_surface=True)
            return
        if amount_applied is not None:
            if amount_applied:
                self._v2_save_edit_draft(entry, "accepted", remove=True)
                self._v2_rebase_queued_entity_mutations(entry, result)
                self._v2_refresh_scoped_dialog_after_mutation(entry)
            else:
                self._v2_save_edit_draft(entry, "review")
                self._v2_restore_invalid_amount_ack(entry)
            self._v2_continue_authoritative_mutations(refresh=False)
            return
        leaf_applied = self._v2_accept_leaf_edit_ack(entry, result)
        if leaf_applied == "retired":
            self._v2_save_edit_draft(entry, "accepted", remove=True)
            self._v2_continue_authoritative_mutations(preserve_verified_surface=True)
            return
        if leaf_applied is False:
            self._v2_save_edit_draft(entry, "review")
            self._v2_retain_failed_leaf_input(entry, {"message_key": "status.cloud.error.mutation_failed"})
            return
        self._v2_save_edit_draft(entry, "accepted", remove=True)
        self._v2_rebase_queued_entity_mutations(entry, result)
        self._v2_refresh_scoped_dialog_after_mutation(entry)
        if is_preference_mutation:
            self._v2_continue_authoritative_mutations(refresh=False)
            if preference_mode is not None:
                self._v2_finish_cloud_preference_refresh(preference_mode)
                self._v2_update_transient_read_only_state()
            return
        if (not self.__dict__.get("_v2_cloud_mutation_queue")
                and not self.__dict__.get("_v2_cloud_publication_error")):
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(t("status.cloud.saved_awaiting_results"))
                hint.setStyleSheet("color: #b06000; font-weight: bold;")
        self._v2_continue_authoritative_mutations(
            preserve_verified_surface=True,
        )

    def _v2_on_authoritative_mutation_failed(self, generation, error) -> None:
        entry = self._v2_take_active_mutation(generation)
        if entry is None:
            return
        from costflow.services.failed_leaf_recovery import failure_marker
        from costflow.services.pending_edit import DEFINITIVE_REJECTION_STATUSES
        command = entry.get("command")
        if command is not None and not isinstance(command, (tuple, list)):
            marker = failure_marker(command, (entry.get("context") or {}).get("leaf_edit_contract"),
                                    getattr(error, "status_code", None))
            if marker is not None:
                entry["context"] = {**entry.get("context", {}), "failed_leaf_marker": marker}
        draft_saved = self._v2_save_edit_draft(entry, "failed" if getattr(error, "status_code", None)
                                             in DEFINITIVE_REJECTION_STATUSES else "uncertain")
        if (entry.get("context") or {}).get("leaf_edit_contract") is not None:
            self._v2_cloud_leaf_edit_acks = {}
            self._v2_cloud_leaf_edit_pending_generation = None
        if _is_cloud_auth_failure(error):
            self._v2_cloud_leaf_edit_acks = {}
            self._v2_notify_mutation_dialog(entry, "failed", _localized_cloud_state(_mutation_error_state(error)))
            self._v2_handle_cloud_auth_failure(error)
            return
        personal_history = self.__dict__.get("_v2_undo_stack")
        history_gate = getattr(personal_history, "blocks_new_edits", None)
        from costflow.services.pending_edit import PendingEditInProgress

        if isinstance(error, PendingEditInProgress):
            # The other window can finish before this callback is delivered.
            # This attempt was not sent, irrespective of any earlier delivery.
            self.__dict__.setdefault("_v2_cloud_mutation_queue", []).insert(0, entry)
            if not draft_saved:
                # Keep the input in memory and the last durable draft intact.
                # The ordinary failure hint defers to queued inputs; this local
                # save failure must stay visible without reverting those inputs.
                hint = getattr(self, "lbl_table_hint", None)
                if hint is not None:
                    hint.setText(t("status.cloud.draft_store_failed"))
                    hint.setStyleSheet("color: #b3261e; font-weight: bold;")
                return
            self._v2_notify_mutation_dialog(entry, "waiting")
            if callable(history_gate):
                history_gate()
                personal_history.request_refresh()
            self._v2_cloud_last_mutation_error = ""
            return
        scoped_history_gate = getattr(personal_history, "blocks_command", None)
        if (scoped_history_gate(entry.get("command")) if callable(scoped_history_gate)
                else callable(history_gate) and history_gate()):
            self._v2_cloud_pending_retry_entry = entry
            self._v2_notify_mutation_dialog(entry, "pending")
            personal_history.request_refresh()
            self._v2_cloud_last_mutation_error = ""
            # Retain this exact uncertain request, but retire its busy surface
            # with a fresh read. Other explicit commands keep their own OCC;
            # none is rebased over or substituted for the unknown original.
            self._v2_request_authoritative_view(preserve_verified_surface=True)
            if self.__dict__.get("_v2_cloud_mutation_queue"):
                self._v2_start_next_authoritative_mutation()
            return
        retry_entry = None
        use_cloud = False
        self._v2_cloud_last_mutation_diagnostics_raw = str(error)
        dialog_conflict = _is_revision_conflict(error) and bool(dict(entry.get("context") or {}).get("mutation_dialog"))
        if dialog_conflict:
            # A batch has multiple independent OCC tokens. The single-field
            # override dialog cannot authorize rebasing all of those tokens.
            self._v2_cloud_last_mutation_error = {"message_key": "dlg.off_process_payment.conflict",
                                                "diagnostics_id": str(getattr(error, "diagnostics_id", "") or "")}
        elif _is_revision_conflict(error):
            resolver = self.__dict__.get("_v2_cloud_conflict_resolver")
            if resolver is None:
                from costflow.views.cloud_revision_conflict_dialog import (
                    resolve_cloud_revision_conflict,
                )

                resolver = resolve_cloud_revision_conflict
            context = entry.get("context") or {}
            decision = resolver(
                self,
                error,
                context.get("proposed_value"),
            )
            decision_value = str(getattr(decision, "value", decision) or "").casefold()
            use_cloud = decision_value == "use_cloud"
            if decision_value == "override":
                kwargs = dict(context.get("kwargs") or {})
                operation_id = uuid.uuid4().hex
                kwargs.update(
                    expected_revision=str(getattr(error, "current_revision", "") or ""),
                    idempotency_key=operation_id,
                    client_mutation_id=operation_id,
                )
                factory = context.get("factory")
                if factory is not None and kwargs["expected_revision"]:
                    context["kwargs"] = kwargs
                    retry_entry = {
                        "command": factory(**kwargs),
                        "context": context,
                    }
            if retry_entry is None:
                self._v2_cloud_last_mutation_error = _mutation_error_state(error)
        else:
            self._v2_cloud_last_mutation_error = _mutation_error_state(error)
        if (retry_entry is None and not use_cloud
                and (entry.get("context") or {}).get("leaf_edit_contract") is not None):
            contract = (entry.get("context") or {}).get("leaf_edit_contract") or {}
            if (draft_saved and getattr(error, "status_code", None) in {400, 409, 422}
                    and contract.get("automatic") is False and contract.get("field_key") == "remark"
                    and getattr(entry.get("command"), "entity_type", None) == "split_row"):
                context = dict(entry["context"])
                context.update(retain_leaf_input=True,
                    isolation_runtime=self.__dict__.get("_v2_cloud_runtime"),
                    isolation_epoch=self.__dict__.get("_v2_cloud_transport_epoch"),
                    isolation_read_boundary=int(self.__dict__.get("_v2_manual_remark_read_serial") or 0))
                key = (context.get("scope_identity"), tuple(contract["identity"]))
                self.__dict__.setdefault("_v2_isolated_failed_leaf_inputs", {})[key] = context
                self._v2_cloud_mutation_context = {}
                self._v2_overlay_leaf_edit_values()
                self._v2_update_cloud_grid_editability()
                self._v2_request_authoritative_view(preserve_verified_surface=True, restore_cached_surface=False)
                return
            self._v2_retain_failed_leaf_input(entry, self._v2_cloud_last_mutation_error)
            return
        if (entry.get("context") or {}).get("leaf_edit_contract") is not None:
            self._v2_cloud_leaf_edit_acks = {}
        if retry_entry is None and self._v2_amount_ack_contract(entry) is not None:
            self._v2_restore_invalid_amount_ack(
                entry,
                error_state=self._v2_cloud_last_mutation_error,
            )
            self._v2_continue_authoritative_mutations(refresh=False)
            return
        if retry_entry is not None:
            self.__dict__.setdefault("_v2_cloud_mutation_queue", []).insert(0, retry_entry)
        if self._v2_cloud_last_mutation_error:
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(
                    t("status.cloud.edit_failed_restore").format(
                        error=_localized_cloud_state(
                            self._v2_cloud_last_mutation_error
                        )
                    )
                )
                hint.setStyleSheet("color: #b3261e; font-weight: bold;")
        if retry_entry is None:
            self._v2_notify_mutation_dialog(entry, "conflict" if dialog_conflict else "failed",
                                           _localized_cloud_state(self._v2_cloud_last_mutation_error))
            self._v2_refresh_scoped_dialog_after_mutation(entry)
        self._v2_continue_authoritative_mutations(
            preserve_verified_surface=bool(dict(entry.get("context") or {}).get("mutation_dialog")),
        )

    def _v2_retain_failed_leaf_input(self, entry, error_state) -> None:
        self._v2_cloud_leaf_edit_acks = {}
        self._v2_cloud_leaf_edit_pending_generation = None
        context = dict(entry.get("context") or {})
        context["retain_leaf_input"] = True
        self._v2_cloud_mutation_context = context
        self._v2_cloud_last_mutation_error = error_state
        self._v2_cloud_publication_error = error_state
        self._v2_overlay_leaf_edit_values()
        self._v2_update_cloud_grid_editability()
        self._v2_restore_cloud_mutation_failure_hint()

    def _v2_notify_mutation_dialog(self, entry, state: str, message: str = "") -> None:
        from PyQt6 import sip

        reference = dict(entry.get("context") or {}).get("mutation_dialog")
        dialog = reference() if reference is not None else None
        if dialog is not None and not sip.isdeleted(dialog):
            generation = dict(entry.get("context") or {}).get("mutation_dialog_generation")
            if generation is not None and generation != getattr(dialog, "_replacement_generation", None):
                return
            dialog.mutation_state_changed(state, message)

    def _v2_refresh_scoped_dialog_after_mutation(self, entry) -> None:
        dialog = dict(entry.get("context") or {}).get("refresh_scoped_dialog")
        if dialog is None:
            return
        dialog_refresh = getattr(dialog, "request_authority_refresh", None)
        if callable(dialog_refresh):
            dialog_refresh()
            return
        refresh = getattr(self, "_v2_request_scoped_workbench_bundle", None)
        if callable(refresh):
            refresh(dialog)

    def _v2_restore_cloud_mutation_failure_hint(self) -> None:
        if CloudAuthorityMixin._v2_current_unsaved_edits(self):
            CloudAuthorityMixin._v2_update_cloud_mutation_pending_hint(self)
            return
        error_state = self.__dict__.get("_v2_cloud_last_mutation_error") or ""
        if not error_state or self.__dict__.get("_v2_cloud_active_mutation") is not None:
            return
        if self.__dict__.get("_v2_cloud_mutation_queue"):
            return
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(
                t("status.cloud.edit_failed_retained" if (self.__dict__.get("_v2_cloud_mutation_context") or {}).get("retain_leaf_input")
                  else "status.cloud.edit_failed_restored").format(
                    error=_localized_cloud_state(error_state)
                )
            )
            hint.setStyleSheet("color: #b3261e; font-weight: bold;")

    def _v2_start_authoritative_job(self, command) -> bool:
        runtime = self._v2_cloud_runtime_instance()
        if runtime is None:
            return False
        scope = getattr(command, "scope", None)
        signature = _cloud_scope_identity(scope)
        repair = (self.__dict__.get("_v2_cloud_project_repair_token") is not None
                  and getattr(command, "job_type", "") == "recalculate_project_rollups"
                  and self.__dict__.get("_v2_cloud_project_repair_token") == self._v2_project_repair_binding(scope)
                  and signature == _cloud_scope_identity(self._v2_cloud_scope_for_mode(
                      getattr(self, "_v2_view_mode", ViewMode.FLOW)))
                  and not any(self.__dict__.get(key) for key in (
                      "_v2_cloud_session_loss_applied", "_v2_cloud_fail_closed_reason",
                      "_v2_cloud_sse_unavailable_reason", "_v2_presence_unavailable_reason",
                      "_v2_cloud_active_mutation", "_v2_cloud_mutation_queue")))
        if (self.__dict__.get("_v2_cloud_loading_scope") is not None
                or bool(self.__dict__.get("_v2_cloud_publication_error")) and not repair):
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(t("status.cloud.job_rejected_incomplete"))
                hint.setStyleSheet("color: #b3261e; font-weight: bold;")
            return False
        if not all(signature[:4]):
            raise ValueError("cloud job scope is incomplete")
        workers = self.__dict__.setdefault("_v2_cloud_job_workers_by_scope", {})
        previous = workers.get(signature)
        if previous is not None and previous.isRunning():
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(t("status.cloud.job_already_running"))
                hint.setStyleSheet("color: #b06000; font-weight: bold;")
            return False
        workers.pop(signature, None)
        if repair:
            self._v2_cloud_project_repair_token = None
        generation = int(self.__dict__.get("_v2_cloud_job_generation") or 0) + 1
        self._v2_cloud_job_generation = generation
        worker = CloudJobWorker(
            runtime=runtime,
            command=command,
            generation=generation,
            parent=self,
        )
        worker.progress.connect(self._v2_on_authoritative_job_progress)
        worker.completed.connect(self._v2_on_authoritative_job_completed)
        worker.failed.connect(self._v2_on_authoritative_job_failed)
        self._v2_retain_cloud_worker(worker)
        self._v2_cloud_job_worker = worker
        workers[signature] = worker
        self.__dict__.setdefault("_v2_cloud_job_scope_by_generation", {})[generation] = signature
        worker.start()
        return True

    def _v2_start_authoritative_job_type(
        self,
        job_type: str,
        *,
        payload: dict[str, Any] | None = None,
    ) -> bool:
        """Build one idempotent server job for the active authoritative scope."""
        factory = self.__dict__.get("_v2_cloud_job_factory")
        if factory is None:
            from costflow.services.cloud_runtime import JobCommand

            factory = JobCommand
        operation_id = uuid.uuid4().hex
        mode = getattr(self, "_v2_view_mode", ViewMode.FLOW)
        command = factory(
            job_type=str(job_type),
            scope=self._v2_cloud_scope_for_mode(mode),
            payload=dict(payload or {}),
            idempotency_key=operation_id,
            client_job_id=operation_id,
        )
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            from costflow.services.i18n import translator

            job_key = f"job.type.{job_type}"
            job_label = t(job_key) if translator().has(job_key) else t("common.unknown")
            hint.setText(t("status.cloud.job_starting").format(job=job_label))
            hint.setStyleSheet("color: #b06000; font-weight: bold;")
        return self._v2_start_authoritative_job(command)

    def _v2_on_authoritative_job_progress(self, generation, status) -> None:
        if int(generation) not in self.__dict__.get("_v2_cloud_job_scope_by_generation", {}):
            return
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(
                t("status.cloud.job_progress").format(
                    progress=float(getattr(status, "progress", 0) or 0)
                )
            )

    def _v2_on_authoritative_job_completed(self, generation, status) -> None:
        signature = self._v2_finish_authoritative_job(generation)
        if signature is None:
            return
        current_scope = self._v2_cloud_scope_for_mode(getattr(self, "_v2_view_mode", ViewMode.FLOW))
        if _cloud_scope_identity(current_scope) == signature:
            self._v2_request_authoritative_view()

    def _v2_on_authoritative_job_failed(self, generation, error) -> None:
        if self._v2_finish_authoritative_job(generation) is None:
            return
        if _is_cloud_auth_failure(error):
            self._v2_handle_cloud_auth_failure(error)
            return
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(
                _ui_error_message(
                    "status.cloud.job_failed",
                    error,
                    context="cloud_authority._v2_on_authoritative_job_failed",
                )
            )
            hint.setStyleSheet("color: #b3261e; font-weight: bold;")

    def _v2_finish_authoritative_job(self, generation: int):
        generation = int(generation)
        scopes = self.__dict__.setdefault("_v2_cloud_job_scope_by_generation", {})
        signature = scopes.pop(generation, None)
        if signature is None:
            return None
        workers = self.__dict__.setdefault("_v2_cloud_job_workers_by_scope", {})
        worker = workers.get(signature)
        if worker is not None and int(getattr(worker, "_generation", 0)) == generation:
            workers.pop(signature, None)
            if self.__dict__.get("_v2_cloud_job_worker") is worker:
                self._v2_cloud_job_worker = None
        return signature

    def _v2_retain_cloud_worker(self, worker) -> None:
        """Keep Qt threads alive until their terminal signal; never block the UI."""
        workers = self.__dict__.setdefault("_v2_cloud_workers", [])
        workers.append(worker)
        finished = getattr(worker, "finished", None)
        if finished is None or not callable(getattr(finished, "connect", None)):
            return

        finished.connect(self._v2_queue_finished_cloud_worker_release)

    def _v2_queue_finished_cloud_worker_release(self) -> None:
        """Release a finished worker on the next owner-thread event-loop turn."""
        from PyQt6.QtCore import QTimer

        worker = self.sender()
        if worker is None:
            return
        QTimer.singleShot(0, lambda worker=worker: self._v2_release_finished_cloud_worker(worker))

    def _v2_release_finished_cloud_worker(self, worker) -> None:
        if self.__dict__.get("_v2_project_preload_worker") is worker:
            self._v2_project_preload_worker = None
        workers = self.__dict__.setdefault("_v2_cloud_workers", [])
        try:
            workers.remove(worker)
        except ValueError:
            pass
        from costflow.workers.cloud_runtime_worker import CloudSnapshotWorker as SnapshotWorkerType

        if isinstance(worker, SnapshotWorkerType):
            # The online worker no longer needs its optional old preview after
            # its terminal signal; do not retain an extra previous revision.
            worker._preview_snapshot = None
            if worker._cached_only:
                if self.__dict__.get("_v2_cloud_snapshot_worker") is worker:
                    self._v2_cloud_snapshot_worker = None
                worker._cached_snapshot = None
                worker._prepared_rows = None
                worker._prepared_identity = None
                worker._prepare_snapshot = None
                worker._state = None
                worker._runtime = None
                # The owner may have destroyed its Qt child before this
                # queued release; Python references still need clearing above.
                from PyQt6 import sip

                if not sip.isdeleted(worker):
                    # External wait/isRunning holders remain valid.
                    worker.setParent(None)


def _missing_presentation_value(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _cloud_display_values(
    source_values: dict[str, Any],
    *,
    visible_keys: set[str],
    contract_aliases: dict[str, Any],
    column_fields_only: bool = False,
) -> dict[str, Any]:
    """Resolve canonical visible fields without translating business values."""

    return _resolve_cloud_display_values(source_values, visible_keys=visible_keys,
        contract_aliases=contract_aliases, column_fields_only=column_fields_only,
        resolve_aliases=False)[0]


def _flow_display_alias_plan(source, visible_keys, contract_aliases, profiles):
    """Compile column positions and alias routes within one prepared Grid."""
    if type(source) is FlowCellOverlay and type(source.base) is FlowColumnValues:
        layout = source.base.layout
        key = (id(layout), tuple(source.changes), frozenset(source.deleted))
        changes = source.changes
    elif type(source) is FlowColumnValues:
        layout = source.layout
        key = (id(layout), (), frozenset())
        changes = {}
    else:
        return None
    cached = profiles.get(key)
    if cached is not None and cached[0] is layout:
        return cached[1]
    if len(profiles) >= 256:
        return None  # Unknown layouts retain the ordinary resolver.
    columns = tuple((name, None if name in changes else layout[name])
                    for name in visible_keys if name in source)
    plan = {}
    for name, aliases in contract_aliases.items():
        if name not in visible_keys or not aliases:
            continue
        available = tuple(str(alias) for alias in aliases
                          if str(alias) != name and str(alias) in source)
        if available:
            plan[name] = available
    compiled = (columns, plan)
    profiles[key] = (layout, compiled)  # Keep the layout alive; never cache values.
    return compiled


def _resolve_cloud_display_values(source_values, *, visible_keys, contract_aliases,
                                  column_fields_only=False, alias_plan=None, resolve_aliases=True):
    """Return visible values and their exact source overrides together."""

    if type(alias_plan) is tuple:
        columns, alias_plan = alias_plan
        if column_fields_only:
            values = source_values.base.cells if type(source_values) is FlowCellOverlay else source_values.cells
            changes = source_values.changes if type(source_values) is FlowCellOverlay else {}
            display_values = {key: changes[key] if position is None else values[position]
                              for key, position in columns}
        else:
            display_values = dict(source_values)
    else:
        display_values = ({key: source_values[key] for key in visible_keys if key in source_values}
                          if column_fields_only else dict(source_values))
    # Preserve the ordinary cell constructor's override semantics for values
    # such as NaN, without repeating source lookups for every visible field.
    resolved_aliases = ({key: value for key, value in display_values.items() if value != value}
                        if resolve_aliases else {})
    for visible_key in visible_keys if alias_plan is None else alias_plan:
        current = display_values.get(visible_key)
        if not _missing_presentation_value(current):
            continue
        aliases = (contract_aliases if alias_plan is None else alias_plan).get(visible_key) or ()
        for alias in aliases:
            alias_value = source_values.get(str(alias))
            if _missing_presentation_value(alias_value):
                continue
            display_values[visible_key] = alias_value
            resolved_aliases[visible_key] = alias_value
            break
    visible_key = "flow_detail"
    if visible_key in visible_keys and _missing_presentation_value(
        display_values.get(visible_key)
    ):
        stable_key = standard_field_key_for_grid_key(visible_key) or visible_key
        if not _missing_presentation_value(source_values.get(stable_key)):
            display_values[visible_key] = source_values[stable_key]
            resolved_aliases[visible_key] = source_values[stable_key]
        else:
            definition = maybe_field(stable_key)
            if definition is not None:
                for source_column in definition.source_columns:
                    if _missing_presentation_value(source_values.get(source_column)):
                        continue
                    display_values[visible_key] = source_values[source_column]
                    resolved_aliases[visible_key] = source_values[source_column]
                    break
    return display_values, resolved_aliases


def _display_value(
    value: Any,
    *,
    field_key: str = "",
    source_values: dict[str, Any] | None = None,
    is_amount: bool = False,
    is_percent: bool = False,
    language: str | None = None,
) -> str:
    from costflow.constants import (
        BUCKET_TRANSLATION_KEYS,
        SPLIT_ROW_LEVEL_LABELS,
        split_row_type_key,
    )
    from costflow.dynamic_cost import parse_in_dynamic_override
    from costflow.text_utils import attachment_display, parse_int

    language = language or current_language()
    translate = partial(t_for_language, lang=language)
    source = source_values if source_values is not None else {}
    if value is None:
        return "—" if field_key.startswith("csd_") else ""
    if field_key in {
        "include_in_dynamic",
        "contract_standalone",
        "op_include_dynamic",
        "over_paid",
        "project_info_show_in_cost_summary",
    }:
        parsed = parse_in_dynamic_override(value)
        if parsed is not None:
            return translate("common.yes" if parsed else "common.no")
    if field_key in {"cc_code", "cost_code"}:
        semantic = str(
            source.get("cost_code_key")
            or source.get("scope_cost_code_key")
            or ""
        )
        bucket_key = BUCKET_TRANSLATION_KEYS.get(semantic)
        if bucket_key:
            return translate(bucket_key)
    if field_key == "fee_category":
        from costflow.cost_logic import fee_category_translation_key

        semantic = source.get("fee_category_key", value)
        return translate(fee_category_translation_key(semantic))
    if field_key == "fee_notes":
        count = source.get("fee_leaf_code_count")
        if count not in {None, ""}:
            try:
                return translate("fee_category.notes.leaf_count").format(count=int(count))
            except (TypeError, ValueError):
                pass
    if field_key == "led_award_status":
        message_key = contract_award_status_translation_key(value)
        if message_key:
            return translate(message_key)
    if field_key == "period_label":
        period_key = str(source.get("period_key") or "")
        if period_key:
            from costflow.services.payment_timeline import period_label_for_language

            return period_label_for_language(
                period_key,
                str(source.get("granularity") or "half_month"),
                language,
            )
    if field_key == "attachment":
        attachment_count = source.get("attachment_count")
        legacy_value = str(value or "").strip()
        if attachment_count in {None, ""} and (
            legacy_value.startswith("有/")
            or legacy_value.casefold().startswith("yes/")
        ):
            attachment_count = parse_int(legacy_value)
        return attachment_display(value, attachment_count, language=language)
    if field_key == "split_row_type":
        level = source.get("level")
        if level is not None:
            return translate(split_row_type_key(level))
        text_value = str(value or "")
        if text_value.startswith("split.row_type."):
            return translate(text_value)
        legacy = {
            label: split_row_type_key(index)
            for index, label in enumerate(SPLIT_ROW_LEVEL_LABELS)
        }
        if text_value in legacy:
            return translate(legacy[text_value])
    if field_key == "sw_cost_code":
        from costflow.services.runtime_presentation import raw_flow_cost_code

        return raw_flow_cost_code(source)
    if field_key == "flow_detail":
        if str(source.get("row_kind") or "").strip() == "header":
            try:
                flow_count = int(source.get("flow_count") or 0)
            except (TypeError, ValueError):
                flow_count = 0
            if flow_count:
                return translate("presenter.flow_count").format(count=flow_count)
        if source.get("flow_detail_semantic") is True:
            reason = str(source.get("flow_reason") or source.get("desc_reason") or "").strip()
            details = str(source.get("flow_details") or source.get("desc_details") or "").strip()
            project = str(source.get("flow_project") or source.get("desc_project") or "").strip()
            parts = []
            if reason:
                parts.append(translate("flow_detail.reason").format(value=reason))
            if details:
                parts.append(translate("flow_detail.details").format(value=details))
            if project:
                parts.append(translate("flow_detail.project").format(value=project))
            if parts:
                return "\n".join(parts)
        legacy_parts = []
        legacy_prefixes = {
            "【原因】": "flow_detail.reason",
            "【明细】": "flow_detail.details",
            "【归属】": "flow_detail.project",
        }
        for line in str(value or "").splitlines():
            clean_line = line.strip()
            for prefix, translation_key in legacy_prefixes.items():
                if clean_line.startswith(prefix):
                    legacy_parts.append(
                        translate(translation_key).format(value=clean_line[len(prefix) :])
                    )
                    break
        if legacy_parts:
            return "\n".join(legacy_parts)
    if field_key == "flow_ledger_comparison":
        from costflow.services.financial_ledger import persisted_comparison_display

        return persisted_comparison_display(source.get("ledger_comparison"), language=language)[0]
    if field_key in {"attributed_contract", "op_attributed_contract"} and "contract_ids" in source:
        from costflow.services.contract_display import attributed_contract_text

        return attributed_contract_text(source, language=language)
    if field_key == "subject_contract_names":
        from costflow.services.contract_display import contract_scope_text

        entries = source.get("subject_contract_entries")
        if isinstance(entries, list):
            return contract_scope_text(entries, language=language)
    if field_key in {"project_info_area_type", "summary_area_type", "metric_area_type"}:
        area_key = {
            "building_area": "area.type.building",
            "living_area": "area.type.living",
            "建筑面积": "area.type.building",
            "总建筑面积": "area.type.building",
            "生活面积": "area.type.living",
        }.get(str(value or "").strip())
        if area_key:
            return translate(area_key)
    if field_key == "project_info_is_sub_row":
        if isinstance(value, bool):
            return translate("project.row_type.sub") if value else ""
        if str(value or "").strip() in {"子行", "sub", "sub_row", "yes", "true", "1"}:
            return translate("project.row_type.sub")
        return ""
    if field_key == "csd_code":
        if source.get("unclassified"):
            return translate("summary_detail.unclassified")
        from costflow.cost_code_display import format_cost_code_display

        return format_cost_code_display(value, source.get("code_description", "")).text
    if (is_amount or is_percent) and not isinstance(value, bool):
        raw_number = "" if value is None else str(value).strip()
        already_percent = raw_number.endswith("%")
        try:
            numeric = Decimal(raw_number.removesuffix("%").replace(",", ""))
        except (InvalidOperation, ValueError):
            numeric = None
        if numeric is not None and numeric.is_finite():
            if is_percent:
                display_percent = numeric if already_percent else numeric * Decimal(100)
                return f"{display_percent:.2f}%"
            if numeric == 0 and field_key in {
                "summary_pending_cost",
                "subject_unincurred_dynamic_cost",
                "fee_unincurred_dynamic_cost",
            }:
                # Pending zero is an authoritative numeric fact, but dense row
                # surfaces render it blank for readability. raw_cells retains 0.
                return ""
            return f"{numeric:,.2f}"
    text_value = str(value)
    # Synthetic supplier buckets are system semantics, but an arbitrary field
    # whose business value happens to equal the reserved token is still business
    # authority and must pass through unchanged.  Boolean translation is likewise
    # limited to the explicit system fields handled above.
    if field_key == "supplier_name":
        bucket_key = BUCKET_TRANSLATION_KEYS.get(text_value)
        if bucket_key:
            return translate(bucket_key)
    return text_value


def _canonical_flow_query_request(query: dict[str, Any]) -> dict[str, Any]:
    """Mirror server normalization so its response hash is predictable."""

    from costflow.views.excel_header_menu import HeaderFilterSpec

    filters: dict[str, dict[str, Any]] = {}
    for raw_key, raw_spec in dict(query.get("filters") or {}).items():
        spec = HeaderFilterSpec.from_dict(dict(raw_spec or {})).to_dict()
        normalized: dict[str, Any] = {
            "text_mode": str(spec.get("text_mode") or "contains"),
            "text_query": str(spec.get("text_query") or ""),
            "text_mode2": str(spec.get("text_mode2") or "contains"),
            "text_query2": str(spec.get("text_query2") or ""),
            "text_join": str(spec.get("text_join") or "and"),
        }
        if spec.get("selected_values") is not None:
            normalized["selected_values"] = sorted(
                set(str(value) for value in spec["selected_values"])
            )
        if spec.get("selected_colors") is not None:
            normalized["selected_colors"] = sorted(
                set(str(value) for value in spec["selected_colors"])
            )
        for bound in ("num_min", "num_max"):
            if spec.get(bound) is not None:
                normalized[bound] = float(spec[bound])
        filters[str(raw_key)] = normalized

    sorts: list[list[str]] = []
    seen_sorts: set[str] = set()
    for entry in list(query.get("sorts") or ()):
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            continue
        key, direction = str(entry[0] or ""), str(entry[1] or "")
        if key in seen_sorts:
            continue
        sorts.append([key, direction])
        seen_sorts.add(key)
    search = re.sub(
        r"[^a-z0-9\u4e00-\u9fff]+",
        "",
        str(query.get("search") or "").lower(),
    )
    return {"filters": filters, "sorts": sorts, "search": search}


def _flow_query_hash(query: dict[str, Any]) -> str:
    canonical = json.dumps(
        query,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _flow_download_filter_key(snapshot) -> str:
    """Separate verified query filters from sorting and arriving page rows."""
    query_hash = str(getattr(snapshot, "query_hash", "") or "")
    query = {"filters": {}, "sorts": [], "search": ""}
    if query_hash:
        cursor = str(getattr(snapshot, "page_cursor", "") or "")
        prefix, encoded = cursor.split(".", 1)
        value = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        if prefix == "fq1":
            query = _canonical_flow_query_request(value)
        elif prefix == "fq2" and isinstance(value, list) and len(value) == 4:
            query = _canonical_flow_query_request(value[2])
        else:
            raise ValueError("download query cursor is invalid")
        if _flow_query_hash(query) != query_hash:
            raise ValueError("download query identity changed")
    return _flow_query_hash({**query, "sorts": []})


def _flow_query_request_cursor(query: dict[str, Any]) -> str:
    raw = json.dumps(
        query,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "fq1." + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _flow_prefetch_snapshot_identity(snapshot: Any) -> tuple[Any, ...] | None:
    """Identity that must remain stable for an in-flight FLOW prefetch."""

    if snapshot is None:
        return None
    return (
        str(getattr(snapshot, "revision", "") or ""),
        str(getattr(snapshot, "projection_revision", "") or ""),
        int(getattr(snapshot, "event_sequence", 0) or 0),
        str(getattr(snapshot, "preferences_revision", "") or ""),
        str(getattr(snapshot, "content_hash", "") or ""),
        str(getattr(snapshot, "presentation_contract_version", "") or ""),
        int(getattr(snapshot, "total_count", 0) or 0),
        int(getattr(snapshot, "base_total_count", 0) or 0),
        str(getattr(snapshot, "logical_hash", "") or ""),
        str(getattr(snapshot, "base_logical_hash", "") or ""),
        str(getattr(snapshot, "query_hash", "") or ""),
        str(getattr(snapshot, "full_content_hash", "") or ""),
        str(getattr(snapshot, "result_content_hash", "") or ""),
        str(getattr(snapshot, "page_cursor", "") or ""),
        str(getattr(snapshot, "next_cursor", "") or ""),
        bool(getattr(snapshot, "has_more", False)),
        len(getattr(snapshot, "rows", ()) or ()),
    )


def _flow_snapshot_with_preference_authority(base: Any, updated: Any):
    """Apply one validated preference revision to the independent FLOW base."""

    payload = dict(getattr(base, "payload", {}) or {})
    updated_payload = dict(getattr(updated, "payload", {}) or {})
    preference_envelope = updated_payload.get("preferences")
    if not isinstance(preference_envelope, dict):
        raise SnapshotVerificationError("validated cloud preferences are malformed")
    payload["preferences"] = copy.deepcopy(preference_envelope)
    return replace(
        base,
        payload=payload,
        preferences=dict(getattr(updated, "preferences", {}) or {}),
        preferences_revision=str(
            getattr(updated, "preferences_revision", "") or ""
        ),
        content_hash=canonical_snapshot_content_hash(payload),
        event_sequence=max(
            int(getattr(base, "event_sequence", 0) or 0),
            int(getattr(updated, "event_sequence", 0) or 0),
        ),
    )


def _cloud_scope_identity(scope: Any) -> tuple[str, str, str, str, tuple[str, ...]]:
    identity = tuple(
        str(getattr(scope, field, "") or "")
        for field in ("account_id", "org_id", "project_id", "view_key")
    )
    project_ids = tuple(str(value or "") for value in (getattr(scope, "project_ids", ()) or ()))
    return (*identity, project_ids)


def _cloud_grid_row_identity_candidates(row: Any) -> set[str]:
    """Return every canonical identity candidate carried by one cloud row."""

    candidates = set()
    for attribute in ("record_id", "row_id", "id", "record_key", "source_row_id"):
        value = str(getattr(row, attribute, "") or "").strip()
        if value not in {"", "-1"}:
            candidates.add(f"{attribute}:{value}")
    raw_cells = getattr(row, "raw_cells", None)
    if isinstance(raw_cells, Mapping):
        for key in ("record_key", "project_uid", "project_id", "entity_id", "id"):
            value = str(raw_cells.get(key) or "").strip()
            if value not in {"", "-1"}:
                candidates.add(f"{key}:{value}")
    return candidates


def _capture_cloud_grid_repaint_state(grid, *, target_rows=None, transitions=None, selection_index=None) -> dict[str, Any]:
    """Capture FLOW selection before a fail-closed model reset."""

    model = grid.grid_model()
    from costflow.views.grid import GridModel

    selection = grid.selectionModel()
    state = {"scroll": grid.verticalScrollBar().value()}
    identity_candidates = set()
    if selection.hasSelection():
        rows = model.row_snapshot() if type(model) is GridModel else model.rows()
        if type(model) is GridModel:
            # Every valid GridModel cell is selectable, including read-only
            # cells. Visit a selected business row once across all columns.
            ranges = sorted((area.top(), area.bottom()) for area in selection.selection())
            if transitions is not None and target_rows is not None and ranges:
                # The caller retains this small cache for one pristine snapshot
                # and presentation context. Compare actual row objects and ranges
                # so a different ordering or a user's new selection is never reused.
                signature = tuple(ranges)
                for source, target, selected, restored in transitions:
                    if (signature == selected and len(rows) == len(source) and len(target_rows) == len(target)
                            and (rows is source or all(x is y for x, y in zip(rows, source, strict=True)))
                            and (target_rows is target or all(x is y for x, y in zip(target_rows, target, strict=True)))):
                        return {**state, "restored_ranges": restored}
                state["remember_ranges"] = (transitions, rows, target_rows, signature)
            if target_rows is not None and ranges and ranges[0] == (0, len(rows) - 1):
                # A column selection covers every source row. For a pure local
                # repaint, each target with a selected row_id is already an exact
                # match; no secondary identity can select additional rows.
                from costflow.services.flow_selection_index import ordered_row_ids

                selected_ids = {identity for identity in ordered_row_ids(rows) if identity and identity != "-1"}
                if all(identity in selected_ids for identity in ordered_row_ids(target_rows)):
                    return {**state, "all_target_rows": True, "identity_candidates": ()}
            if selection_index is not None and target_rows is not None:
                restored = selection_index.selected_ranges(rows, ranges, target_rows)
                if restored is not None:
                    return {**state, "restored_ranges": restored}
            last = -1
            for first, end in ranges:
                for i in range(max(first, last + 1), min(end + 1, len(rows))):
                    identity_candidates.update(_cloud_grid_row_identity_candidates(rows[i]))
                last = max(last, end)
        else:
            for index in selection.selectedIndexes():
                if 0 <= index.row() < len(rows):
                    identity_candidates.update(_cloud_grid_row_identity_candidates(rows[index.row()]))
    return {**state, "identity_candidates": frozenset(identity_candidates)}


def _restore_cloud_grid_repaint_state(grid, captured: dict[str, Any]) -> None:
    """Restore selection and scroll after a device-local model reset."""

    wanted_ids = captured.get("identity_candidates") or frozenset()
    if "restored_ranges" in captured:
        from PyQt6.QtCore import QItemSelection, QItemSelectionModel

        model = grid.grid_model()
        selection = QItemSelection()
        for first, last in captured["restored_ranges"]:
            selection.select(model.index(first, 0), model.index(last, 0))
        if selection:
            grid.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)
    elif captured.get("all_target_rows"):
        from PyQt6.QtCore import QItemSelection, QItemSelectionModel

        model = grid.grid_model()
        if model.rowCount():
            chosen = QItemSelection(model.index(0, 0), model.index(model.rowCount() - 1, 0))
            grid.selectionModel().select(chosen, QItemSelectionModel.SelectionFlag.ClearAndSelect)
    elif wanted_ids:
        from PyQt6.QtCore import QItemSelection, QItemSelectionModel

        from costflow.views.grid_columns import FlowGridRow

        # A tiny selection usually carries no project_uid, id, or entity_id.
        # Visit only identity domains actually present in the captured selection.
        wanted = {}
        for token in wanted_ids:
            name, _, value = token.partition(":")
            wanted.setdefault(name, set()).add(value)
        attr_keys = [(key, wanted[key]) for key in ("row_id", "record_id", "record_key", "source_row_id", "id")
                     if key in wanted]
        raw_keys = [(key, wanted[key]) for key in ("record_key", "project_uid", "project_id", "entity_id", "id")
                    if key in wanted]
        model = grid.grid_model()
        chosen = QItemSelection()
        start = None
        rows = model.rows()
        for index, row in enumerate(rows):
            if type(row) in (GridRow, FlowGridRow):
                row_fields = vars(row)
                match = any(str(row_fields.get(key) or "").strip() in values for key, values in attr_keys)
            else:
                match = any(str(getattr(row, key, "") or "").strip() in values for key, values in attr_keys)
            if not match and raw_keys:
                raw = getattr(row, "raw_cells", None)
                match = isinstance(raw, Mapping) and any(
                    str(raw.get(key) or "").strip() in values for key, values in raw_keys)
            if match and start is None:
                start = index
            elif not match and start is not None:
                chosen.select(model.index(start, 0), model.index(index - 1, 0))
                start = None
        if start is not None:
            chosen.select(model.index(start, 0), model.index(len(rows) - 1, 0))
        if chosen:
            grid.selectionModel().select(chosen, QItemSelectionModel.SelectionFlag.ClearAndSelect)
    remember = captured.get("remember_ranges")
    if remember:
        transitions, source, target, signature = remember
        restored = tuple((area.top(), area.bottom()) for area in grid.selectionModel().selection())
        transitions.append((source, target, signature, restored))
        if len(transitions) > 4:
            transitions.pop(0)
    grid.verticalScrollBar().setValue(int(captured.get("scroll") or 0))


def _safe_int(value: Any, *, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def _is_revision_conflict(error: Any) -> bool:
    return bool(
        getattr(error, "current_revision", "")
        and hasattr(error, "current_value")
        and hasattr(error, "modified_by")
        and hasattr(error, "modified_at")
    )


def _localized_mutation_field(field_key: str) -> str:
    """Translate a system field label without translating business values."""

    from costflow.views.grid_columns import COLUMN_BY_KEY, column_title_for_language

    column = COLUMN_BY_KEY.get(str(field_key or ""))
    label = str(getattr(column, "label", "") or field_key)
    return column_title_for_language(str(field_key or ""), label, current_language())


def _mutation_error_state(error: Any) -> dict[str, str]:
    """Return a language-neutral mutation failure suitable for later repaint."""

    code = str(getattr(error, "code", "") or "").casefold()
    if code in {"business_permission_denied", "permission_denied", "forbidden"}:
        key = "status.cloud.error.permission_denied"
    elif code in {"entity_not_found", "not_found"}:
        key = "status.cloud.error.entity_not_found"
    elif code in {"transport_unavailable", "service_unavailable", "http_error"}:
        key = "status.cloud.error.transport_unavailable"
    else:
        key = "status.cloud.error.mutation_failed"
    diagnostics_id = str(getattr(error, "diagnostics_id", "") or "").strip()
    return {"message_key": key, "diagnostics_id": diagnostics_id}


def _localized_mutation_error(error: Any) -> str:
    """Map server failures to stable UI text while retaining diagnostic identity."""

    return _localized_cloud_state(_mutation_error_state(error))


def _require_mapping_keys(payload: dict[str, Any], keys: set[str]) -> None:
    missing = sorted(key for key in keys if key not in payload)
    if missing:
        raise ValueError(f"missing payment fields: {', '.join(missing)}")
    mapping_keys = keys - {"all_codes"}
    if any(not isinstance(payload[key], dict) for key in mapping_keys):
        raise TypeError("payment mapping field is malformed")
    if not isinstance(payload["all_codes"], list) or any(
        not isinstance(code, str) for code in payload["all_codes"]
    ):
        raise TypeError("payment all_codes is malformed")


def _payment_timelines_from_payload(raw_timelines: Any) -> dict[str, Any]:
    from costflow.constants import UNCATEGORIZED_COST_CODE_BUCKET_ID
    from costflow.services.payment_timeline import MonthlyPaymentTimeline

    if not isinstance(raw_timelines, dict):
        raise TypeError("payment timelines are malformed")
    timelines = {}
    for project_id, raw in raw_timelines.items():
        if not isinstance(raw, dict):
            raise TypeError("payment timeline is malformed")
        clean_project_id = str(project_id or "")
        months = raw.get("months")
        by_code = raw.get("by_code")
        code_total = raw.get("code_total")
        period_keys = raw.get("period_keys", months)
        cost_code_keys = raw.get("cost_code_keys", {})
        if (
            not clean_project_id
            or not isinstance(months, list)
            or any(not isinstance(month, str) for month in months)
            or not isinstance(by_code, dict)
            or not isinstance(code_total, dict)
            or not isinstance(period_keys, list)
            or len(period_keys) != len(months)
            or any(not isinstance(period, str) for period in period_keys)
            or not isinstance(cost_code_keys, dict)
        ):
            raise TypeError("payment timeline fields are malformed")
        canonical_periods = [
            _canonical_payment_period(period) for period in period_keys
        ]
        period_map = {
            str(legacy): canonical
            for legacy, canonical in zip(months, canonical_periods, strict=True)
        }
        normalized_by_code = {}
        for code, period_values in by_code.items():
            if not isinstance(period_values, dict):
                raise TypeError("payment period values are malformed")
            canonical_code = str(cost_code_keys.get(code) or code)
            if canonical_code in {"(未识别)", "(未分类)"}:
                canonical_code = UNCATEGORIZED_COST_CODE_BUCKET_ID
            normalized_by_code[canonical_code] = {
                period_map.get(str(period), _canonical_payment_period(period)): float(
                    amount or 0.0
                )
                for period, amount in period_values.items()
            }
        timelines[clean_project_id] = MonthlyPaymentTimeline(
            project_id=clean_project_id,
            months=canonical_periods,
            by_code=normalized_by_code,
            code_total={
                (
                    UNCATEGORIZED_COST_CODE_BUCKET_ID
                    if str(cost_code_keys.get(code) or code) in {"(未识别)", "(未分类)"}
                    else str(cost_code_keys.get(code) or code)
                ): float(amount or 0.0)
                for code, amount in code_total.items()
            },
        )
    return timelines


def _canonical_payment_period(value: object) -> str:
    text = str(value or "")
    if text.endswith("上"):
        return f"{text[:-1]}H1"
    if text.endswith("下"):
        return f"{text[:-1]}H2"
    return text


def _payment_amounts_from_payload(raw_amounts: Any, raw_keys: Any) -> dict[str, Any]:
    from costflow.constants import UNCATEGORIZED_COST_CODE_BUCKET_ID

    if not isinstance(raw_amounts, dict) or not isinstance(raw_keys, dict):
        raise TypeError("payment amount maps are malformed")
    out: dict[str, dict[str, Any]] = {}
    for project_id, by_code in raw_amounts.items():
        if not isinstance(by_code, dict):
            raise TypeError("payment project amounts are malformed")
        key_map = raw_keys.get(project_id, {})
        if not isinstance(key_map, dict):
            raise TypeError("payment amount identities are malformed")
        normalized: dict[str, Any] = {}
        for legacy_code, values in by_code.items():
            code = str(key_map.get(legacy_code) or legacy_code)
            if code in {"(未识别)", "(未分类)"}:
                code = UNCATEGORIZED_COST_CODE_BUCKET_ID
            normalized[code] = values
        out[str(project_id)] = normalized
    return out


def _payment_timeline_payload_map(raw_timelines: Any) -> dict[str, Any]:
    if not isinstance(raw_timelines, dict):
        raise TypeError("payment timelines are malformed")
    if {"project_id", "months", "by_code", "code_total"}.issubset(raw_timelines):
        project_id = str(raw_timelines.get("project_id") or "")
        if not project_id:
            raise TypeError("payment timeline project is missing")
        return {project_id: raw_timelines}
    return raw_timelines


def _valid_cost_report_capture_action(value: Any) -> bool:
    return bool(
        isinstance(value, dict)
        and value.get("kind") == "server_job"
        and value.get("method") == "POST"
        and value.get("path") == "/jobs"
        and value.get("job_type") == "capture_cost_report_snapshot"
        and value.get("scope_type") == "project"
    )


def _valid_cost_report_history_action(value: Any) -> bool:
    return bool(
        isinstance(value, dict)
        and value.get("kind") == "cloud_snapshot_history"
        and value.get("method") == "GET"
        and value.get("path") == "/runtime/snapshots"
    )


def _valid_cost_report_lifecycle_action(
    value: Any,
    *,
    snapshot_id: str,
    project_id: str,
) -> bool:
    return bool(
        snapshot_id
        and project_id
        and isinstance(value, dict)
        and value.get("entity_type") == "cost_report_snapshot"
        and str(value.get("entity_id") or "") == snapshot_id
        and value.get("expected_revision") is not None
        and not isinstance(value.get("expected_revision"), bool)
        and value.get("operations") == ["delete", "restore"]
        and isinstance(value.get("payload"), dict)
        and str(value["payload"].get("project_id") or "") == project_id
    )


def _metric_table_from_payload(
    value: Any,
    *,
    kind: str,
    mutation_descriptors: dict[tuple[str, str, str], dict[str, Any]],
):
    from costflow.views.grid_columns import GridColumn
    from costflow.views.metrics_view import MetricTable

    if not isinstance(value, dict):
        raise TypeError(f"metrics {kind} table is malformed")
    required = {"columns", "rows", "group_labels", "mid_labels", "project_meta"}
    if any(key not in value for key in required):
        raise ValueError(f"metrics {kind} table is incomplete")
    raw_columns = value["columns"]
    raw_rows = value["rows"]
    group_labels = value["group_labels"]
    mid_labels = value["mid_labels"]
    project_meta = value["project_meta"]
    if (
        not isinstance(raw_columns, list)
        or not isinstance(raw_rows, list)
        or not isinstance(group_labels, dict)
        or not isinstance(mid_labels, dict)
        or not isinstance(project_meta, dict)
    ):
        raise TypeError(f"metrics {kind} table fields are malformed")
    columns = []
    column_keys: set[str] = set()
    for raw in raw_columns:
        if not isinstance(raw, dict):
            raise TypeError("metrics column is malformed")
        key = str(raw.get("key") or "")
        label = str(raw.get("label") or "")
        group_id = str(raw.get("group_id") or "")
        if not key or not label or not group_id or key in column_keys:
            raise ValueError("metrics column identity is malformed")
        column_keys.add(key)
        columns.append(
            GridColumn(
                key=key,
                label=label,
                group_id=group_id,
                editable=False,
                width=max(40, min(_safe_int(raw.get("width"), default=110), 600)),
                align="right" if bool(raw.get("is_amount")) else "left",
                dropdown="area_type" if key in {"mx_benchmark", "mc_benchmark"} else None,
                is_amount=bool(raw.get("is_amount")),
            )
        )
    rows = []
    for raw in raw_rows:
        if not isinstance(raw, dict):
            raise TypeError("metrics row is malformed")
        row_id = str(raw.get("row_id") or "")
        cells = raw.get("cells")
        semantic_cells = raw.get("semantic_cells", {})
        raw_cells = raw.get("raw_cells")
        editable_override = raw.get("editable_override", [])
        field_mutations = raw.get("field_mutations", {})
        if (
            not row_id
            or not isinstance(cells, dict)
            or not isinstance(raw_cells, dict)
            or not isinstance(semantic_cells, dict)
            or not isinstance(editable_override, list)
            or any(not isinstance(key, str) for key in editable_override)
            or not isinstance(field_mutations, dict)
        ):
            raise TypeError("metrics row fields are malformed")
        if any(str(key) not in column_keys for key in cells):
            raise ValueError("metrics row contains an unknown column")
        safe_editable: set[str] = set()
        for field in editable_override:
            descriptor = field_mutations.get(field)
            if not _valid_metric_mutation_descriptor(descriptor, field=field):
                continue
            safe_editable.add(field)
            mutation_descriptors[(kind, row_id, field)] = dict(descriptor)
        normalized_cells = dict(cells)
        normalized_cells.update(semantic_cells)
        from costflow.cost_logic import canonical_area_type

        for field in ("mx_benchmark", "mc_benchmark"):
            if field not in normalized_cells:
                continue
            semantic = canonical_area_type(normalized_cells[field])
            if semantic:
                normalized_cells[field] = semantic
        normalized_raw = dict(raw_cells)
        normalized_raw["_cloud_row_id"] = row_id
        rows.append(
            GridRow(
                row_id=row_id,
                record_id=-1,
                level=0,
                is_group=bool(raw.get("is_group")),
                cells={
                    str(key): _display_value(item)
                    for key, item in normalized_cells.items()
                },
                raw_cells=normalized_raw,
                editable_override=safe_editable,
                readonly_override=column_keys - safe_editable,
                cost_code_level=_safe_int(raw.get("cost_code_level"), default=0),
            )
        )
    raw_mid_semantics = value.get("mid_label_semantics", {})
    if not isinstance(raw_mid_semantics, dict):
        raise TypeError("metrics middle-header semantics are malformed")
    normalized_mid_labels: dict[str, tuple[str, str]] = {}
    for key, labels in mid_labels.items():
        if str(key) not in column_keys or not isinstance(labels, (list, tuple)) or len(labels) != 2:
            raise TypeError("metrics middle header is malformed")
        semantic = raw_mid_semantics.get(str(key))
        if semantic is not None:
            if not isinstance(semantic, dict):
                raise TypeError("metrics middle-header semantic is malformed")
            area_type_key = str(semantic.get("area_type_key") or "")
            value_text = str(semantic.get("value") or "")
            span_key = str(semantic.get("span_key") or "")
            if area_type_key not in {"building_area", "living_area"} or not span_key:
                raise ValueError("metrics middle-header semantic identity is malformed")
            normalized_mid_labels[str(key)] = (value_text, span_key)
            continue
        legacy_text = str(labels[0])
        span_key = str(labels[1])
        legacy_prefix = "建筑面积" if span_key.endswith("::b") else "生活面积"
        value_text = legacy_text.removeprefix(legacy_prefix).strip()
        normalized_mid_labels[str(key)] = (value_text, span_key)
    if any(not isinstance(metadata, dict) for metadata in project_meta.values()):
        raise TypeError("metrics project metadata is malformed")
    return MetricTable(
        columns=columns,
        rows=rows,
        group_labels={str(key): str(label or "") for key, label in group_labels.items()},
        mid_labels=normalized_mid_labels,
        project_meta={str(key): dict(metadata) for key, metadata in project_meta.items()},
    )


def _valid_metric_mutation_descriptor(value: Any, *, field: str) -> bool:
    return bool(
        isinstance(value, dict)
        and str(value.get("operation") or "")
        and value.get("operation") != "field.update"
        and str(value.get("entity_type") or "")
        and str(value.get("entity_id") or "")
        and str(value.get("field_key") or "") == field
        and value.get("expected_revision") is not None
        and not isinstance(value.get("expected_revision"), bool)
        and isinstance(value.get("payload"), dict)
    )


def _is_cloud_auth_failure(error: object) -> bool:
    from costflow.services.cloud_runtime import CloudRuntimeAuthError

    return isinstance(error, CloudRuntimeAuthError)


def _is_cloud_permission_failure(error: object) -> bool:
    """Return true when the server conclusively denied this business read."""

    return int(getattr(error, "status_code", 0) or 0) == 403


def _flow_query_failure_requires_fail_closed(error: object) -> bool:
    """Classify query failures that revoke or invalidate visible authority."""

    return bool(
        _is_cloud_auth_failure(error)
        or _is_cloud_permission_failure(error)
        or isinstance(error, (SnapshotVerificationError, SnapshotValidationError))
    )


def _is_terminal_cloud_session_error(error: object) -> bool:
    """Return true only when the server conclusively rejected live credentials."""

    return str(getattr(error, "code", "") or "") in {
        "invalid_token",
        "token_expired",
        "session_revoked",
        "session_expired",
        "lark_login_disabled",
        "lark_session_invalid_or_expired",
        "lark_membership_or_permissions_changed",
        "lark_employee_inactive_or_unknown",
        "lark_tenant_or_identity_rejected",
    }


def _snapshot_has_complete_last_known_view(snapshot: object) -> bool:
    if str(getattr(snapshot, "state", "")) not in {"ready", "verified_empty"}:
        return False
    if str(getattr(getattr(snapshot, "scope", None), "view_key", "")) == "flow":
        return (
            not str(getattr(snapshot, "query_hash", "") or "")
            and len(getattr(snapshot, "rows", ())) == int(getattr(snapshot, "total_count", -1))
        )
    return True


def _is_cloud_transport_failure(error: object) -> bool:
    """A pending publication or service response does not prove a broken connection."""
    if isinstance(error, SnapshotVerificationError):
        return False
    if isinstance(error, (TimeoutError, ConnectionError, OSError)):
        return True
    return isinstance(error, CloudRuntimeError) and str(getattr(error, "code", "") or "") in {
        "auth_backend_unavailable",
        "session_backend_unavailable",
        "session_refresh_unavailable",
        "transport_unavailable",
    }


def _is_transient_cloud_read_failure(error: object) -> bool:
    """Return true only when a verified cached scope remains safe to display."""
    if isinstance(error, SnapshotVerificationError):
        return False
    return _is_cloud_transport_failure(error) or (
        isinstance(error, CloudRuntimeError) and int(getattr(error, "status_code", 0) or 0) >= 500
    )


__all__ = ["CloudAuthorityMixin"]
