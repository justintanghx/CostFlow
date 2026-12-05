"""Build transport-neutral desktop snapshots from authoritative read models."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from typing import Any

from fastapi.concurrency import run_in_threadpool

from costflow.services.cloud_dropdown_candidates import (
    CONTRACT_SOURCE,
    COST_CODE_SOURCE,
    PROJECT_SOURCE,
    VENDOR_SOURCE,
    build_candidate_source_payload,
    source_keys_for_view,
    unavailable_source_payload,
)
from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
from costflow.services.scope_status_summary import HIDDEN_PROJECT_SOURCE_VIEWS

from .analysis_projections import ANALYSIS_VIEW_KEYS
from .change_events import ORG_SCOPE_KEY, canonical_content_hash
from .models import UserContext
from .read_models import ReadModelProvider, ReadModelUnavailable
from .runtime_snapshots import (
    COST_CODE_DISPLAY_FIELDS,
    attach_financial_contract,
    canonical_view_key,
    merge_runtime_pages,
    normalize_runtime_snapshot,
)
from .scope_status_summary import build_scope_status_summary
from .widget_projections import project_budget_widget_payload


def _scope_project_payload(payload: Any, user: UserContext) -> Any:
    """Return non-hidden business rows to every authenticated active user.

    ``user.project_ids`` is edit-scope compatibility metadata, not a read
    filter.  Mutation authorization remains server-side and operation-specific.
    """
    del user
    return payload

def _runtime_scope_project_rows(
    payload: Any,
    *,
    view_key: str,
    project_ids: tuple[str, ...],
    active_catalog_project_ids: tuple[str, ...],
    catalog_complete: bool,
) -> Any:
    """Filter a runtime payload by canonical project identity at the API boundary."""

    complete_sequence = not isinstance(payload, dict)
    container = dict(payload) if isinstance(payload, dict) else {"rows": list(payload or ())}
    if complete_sequence:
        container["source_complete"] = True
        container["empty_authority_verified"] = not container["rows"]
    expected = {str(value or "").strip() for value in project_ids if str(value or "").strip()}
    active = {
        str(value or "").strip()
        for value in active_catalog_project_ids
        if str(value or "").strip()
    }
    scoped_rows: list[dict[str, Any]] = []
    unidentified = 0
    outside_active_catalog = 0
    for raw in container.get("rows") or ():
        if not isinstance(raw, dict):
            unidentified += 1
            continue
        values = raw.get("values") if isinstance(raw.get("values"), dict) else {}
        project_id = str(
            raw.get("project_id")
            or values.get("project_id")
            or (raw.get("row_key") if view_key == "project_info" else "")
            or ""
        ).strip()
        if not project_id:
            unidentified += 1
            continue
        if project_id not in active:
            outside_active_catalog += 1
            continue
        if project_id not in expected:
            continue
        scoped_rows.append(dict(raw))
    container["rows"] = scoped_rows
    container["project_ids"] = sorted(expected)
    if unidentified:
        container["scope_unidentified_row_count"] = unidentified
    if outside_active_catalog:
        container["scope_excluded_row_count"] = outside_active_catalog
    container["scope_catalog_complete"] = bool(catalog_complete)
    if view_key == "project_info" and isinstance(container.get("entity_revisions"), dict):
        def revision_belongs_to_scope(raw_key: Any) -> bool:
            key = str(raw_key or "")
            if key in expected:
                return True
            parts = key.split(":")
            return len(parts) >= 2 and parts[0] == "project_info" and parts[1] in expected

        container["entity_revisions"] = {
            str(key): value
            for key, value in container["entity_revisions"].items()
            if revision_belongs_to_scope(key)
        }
    return container

async def _runtime_snapshot_payload(
    provider: ReadModelProvider,
    *,
    view_key: str,
    scope_key: str,
    user: UserContext,
    cursor: str = "",
    limit: int = 1000,
    source_keys: tuple[str, ...] = (),
    project_ids: tuple[str, ...] | None = None,
    active_catalog_project_ids: tuple[str, ...] | None = None,
    catalog_complete: bool = False,
    event_sequence: int = 0,
) -> Any:
    """Route the cloud runtime seam to the same authoritative provider as read-model APIs."""
    clean_view = canonical_view_key(view_key)
    if project_ids is None:
        project_ids = await _runtime_project_ids(provider, scope_key=scope_key, user=user)
    if active_catalog_project_ids is None:
        active_catalog_project_ids = await _runtime_project_ids(
            provider, scope_key=ORG_SCOPE_KEY, user=user
        )
    bounded = max(1, min(int(limit), 1000))
    if clean_view in {"projects", "project_master"}:
        return _scope_project_payload(await run_in_threadpool(provider.project_master), user)
    if clean_view in {"vendors", "vendor_master"}:
        return await run_in_threadpool(provider.vendor_master)
    if clean_view in {"permissions", "permission_self"}:
        return await run_in_threadpool(
            lambda: provider.permission_self(
                user=user,
                project_uid="" if scope_key == ORG_SCOPE_KEY else scope_key,
            )
        )
    if clean_view == "project_info":
        payload = _scope_project_payload(await run_in_threadpool(provider.project_info), user)
        return _runtime_scope_project_rows(
            payload,
            view_key=clean_view,
            project_ids=project_ids,
            active_catalog_project_ids=active_catalog_project_ids,
            catalog_complete=catalog_complete,
        )
    if clean_view == "cost_summary":
        return await run_in_threadpool(
            lambda: provider.cost_summary(user=user, project_ids=project_ids)
        )
    if clean_view in {"off_process_cost", "off_process_costs"}:
        payload = _scope_project_payload(await run_in_threadpool(provider.off_process_costs), user)
        return _runtime_scope_project_rows(
            payload,
            view_key="off_process_cost",
            project_ids=project_ids,
            active_catalog_project_ids=active_catalog_project_ids,
            catalog_complete=catalog_complete,
        )
    if clean_view == "cost_code_dict":
        return await run_in_threadpool(
            lambda: provider.cost_code_dict(limit=bounded, cursor=cursor)
        )
    if clean_view == "source_transactions":
        return await run_in_threadpool(
            lambda: provider.source_transactions(
                source_keys=source_keys,
                limit=bounded,
                cursor=cursor,
            )
        )
    if clean_view in {"flow", "flow_projection"}:
        event_reader = getattr(provider, "complete_flow_projection_at_event", None)
        if callable(event_reader) and int(event_sequence) > 0:
            return await run_in_threadpool(
                lambda: event_reader(
                    project_ids=project_ids,
                    limit=bounded,
                    cursor=cursor,
                    event_sequence=int(event_sequence),
                )
            )
        complete_reader = getattr(provider, "complete_flow_projection", None)
        if callable(complete_reader):
            return await run_in_threadpool(
                lambda: complete_reader(
                    project_ids=project_ids,
                    limit=bounded,
                    cursor=cursor,
                )
            )
        return await run_in_threadpool(
            lambda: provider.flow_projection(
                project_ids=project_ids,
                limit=bounded,
                cursor=cursor,
            )
        )
    if clean_view in {"project_budget", "project_budgets"}:
        if scope_key == ORG_SCOPE_KEY:
            return await _runtime_org_project_budget_payload(
                provider,
                project_ids=project_ids,
                limit=bounded,
            )
        return await run_in_threadpool(
            lambda: provider.project_budget(
                project_id=scope_key,
                limit=bounded,
                cursor=cursor,
            )
        )
    if clean_view in {"contract", "contracts", "contract_ledger"}:
        return await run_in_threadpool(
            lambda: provider.contract_ledger(
                project_ids=project_ids,
                limit=bounded,
                cursor=cursor,
            )
        )
    if clean_view in {"cost_report", "cost_reports"}:
        return await run_in_threadpool(
            lambda: provider.cost_report(
                project_ids=project_ids,
                limit=bounded,
                cursor=cursor,
            )
        )
    if clean_view == "source_metadata":
        return await run_in_threadpool(
            lambda: provider.source_metadata(limit=bounded, cursor=cursor)
        )
    if clean_view == "knowledge_base":
        return await run_in_threadpool(
            lambda: provider.knowledge_base(limit=bounded, cursor=cursor)
        )
    if clean_view == "reconciliation_results":
        return await run_in_threadpool(
            lambda: provider.reconciliation_results(limit=bounded, cursor=cursor)
        )
    if clean_view == "ai_cost_analysis":
        return await run_in_threadpool(
            lambda: provider.ai_cost_analysis(limit=bounded, cursor=cursor)
        )
    if clean_view == "source_versions":
        return await run_in_threadpool(
            lambda: provider.source_versions(limit=bounded, cursor=cursor)
        )
    if clean_view == "source_import_versions":
        return await run_in_threadpool(
            lambda: provider.source_import_versions(limit=bounded, cursor=cursor)
        )
    if clean_view in ANALYSIS_VIEW_KEYS:
        complete_reader = getattr(provider, "complete_analysis_projection", None)
        if callable(complete_reader):
            return await run_in_threadpool(
                lambda: complete_reader(
                    view_key=clean_view,
                    project_ids=project_ids,
                    limit=bounded,
                    cursor=cursor,
                )
            )
        return await run_in_threadpool(
            lambda: provider.analysis_projection(
                view_key=clean_view,
                project_ids=project_ids,
                limit=bounded,
                cursor=cursor,
            )
        )
    raise ValueError(f"unknown runtime view_key {view_key!r}")

async def _runtime_project_ids(
    provider: ReadModelProvider,
    *,
    scope_key: str,
    user: UserContext,
) -> tuple[str, ...]:
    del user
    try:
        identity_reader = getattr(provider, "active_project_ids", None)
        if callable(identity_reader):
            active = tuple(await run_in_threadpool(identity_reader))
        else:
            projects = await run_in_threadpool(provider.project_master)
            active = tuple(dict.fromkeys(
                str(row.get("project_uid") or row.get("project_id") or "").strip()
                for row in projects if str(row.get("project_uid") or row.get("project_id") or "").strip()))
    except ReadModelUnavailable:
        raise
    except Exception as exc:
        raise ReadModelUnavailable("project master is unavailable") from exc
    if scope_key == ORG_SCOPE_KEY:
        return active
    if scope_key not in active:
        raise ValueError("runtime scope references an unknown project")
    return (scope_key,)

async def _runtime_requested_project_ids(
    provider: ReadModelProvider,
    *,
    scope_key: str,
    user: UserContext,
    requested_project_ids: tuple[str, ...] = (),
) -> tuple[tuple[str, ...], tuple[str, ...], bool]:
    """Resolve an explicit verified UI scope without broadening it silently."""
    requested = tuple(
        dict.fromkeys(
            str(project_id or "").strip()
            for project_id in requested_project_ids
            if str(project_id or "").strip()
        )
    )
    if requested != tuple(requested_project_ids):
        raise ValueError("runtime project_ids must be non-empty, unique and canonical")
    active = await _runtime_project_ids(provider, scope_key=ORG_SCOPE_KEY, user=user)
    if not requested:
        if scope_key == ORG_SCOPE_KEY:
            return active, active, True
        if scope_key not in active:
            raise ValueError("runtime scope references an unknown project")
        return (scope_key,), active, False
    if scope_key != ORG_SCOPE_KEY:
        if requested != (scope_key,):
            raise ValueError("runtime project_ids do not match the single-project scope")
        if scope_key not in active:
            raise ValueError("runtime scope references an unknown project")
        return requested, active, False
    available = set(active)
    if not set(requested).issubset(available):
        raise ValueError("runtime project_ids contain an unknown project")
    return requested, active, set(requested) == available

async def _runtime_event_scope_keys(
    provider: ReadModelProvider,
    *,
    scope_key: str,
    user: UserContext,
    project_ids: tuple[str, ...] = (),
) -> tuple[str, ...]:
    if scope_key != ORG_SCOPE_KEY:
        return (scope_key, ORG_SCOPE_KEY)
    selected, _active, _complete = await _runtime_requested_project_ids(
        provider,
        scope_key=scope_key,
        user=user,
        requested_project_ids=project_ids,
    )
    return tuple(dict.fromkeys((ORG_SCOPE_KEY, *selected)))

async def _runtime_org_project_budget_payload(
    provider: ReadModelProvider,
    *,
    project_ids: tuple[str, ...],
    limit: int,
) -> dict[str, Any]:
    versions: list[dict[str, Any]] = []
    tabs: list[dict[str, Any]] = []
    revisions: dict[str, str] = {}
    generated_at = ""
    source_schema = "a8_project_budget.v1"
    source_complete = True
    for project_id in project_ids:
        pages: list[dict[str, Any]] = []
        page_cursor = ""
        seen_cursors = {page_cursor}
        for _page_index in range(10_000):
            page = await run_in_threadpool(
                lambda project_id=project_id, page_cursor=page_cursor: provider.project_budget(
                    project_id=project_id,
                    limit=limit,
                    cursor=page_cursor,
                )
            )
            if not isinstance(page, dict):
                raise ReadModelUnavailable("project budget read model returned a malformed page")
            pages.append(page)
            if not bool(page.get("has_more")):
                break
            next_cursor = str(page.get("next_cursor") or "").strip()
            if not next_cursor or next_cursor in seen_cursors:
                raise ReadModelUnavailable("project budget pagination did not advance")
            seen_cursors.add(next_cursor)
            page_cursor = next_cursor
        else:
            raise ReadModelUnavailable("project budget snapshot exceeded the maximum page count")
        merged = merge_runtime_pages("project_budget", pages)
        source_complete = source_complete and bool(merged.get("source_complete"))
        source_schema = str(merged.get("schema_version") or source_schema)
        revisions[project_id] = str(merged.get("projection_revision") or "0")
        generated_at = max(generated_at, str(merged.get("generated_at") or ""))
        versions.extend(
            {**dict(row), "project_id": project_id}
            for row in merged.get("versions") or []
            if isinstance(row, dict)
        )
        tabs.extend(
            {**dict(row), "project_id": project_id}
            for row in merged.get("tabs") or []
            if isinstance(row, dict)
        )
    payload = {
        "schema_version": source_schema,
        "project_id": ORG_SCOPE_KEY,
        "project_ids": list(project_ids),
        "versions": versions,
        "tabs": tabs,
        "has_more": False,
        "next_cursor": "",
        "projection_revision": f"project_budget:{canonical_content_hash(revisions)[:24]}",
        "generated_at": generated_at,
        "source_complete": source_complete,
        "empty_authority_verified": bool(source_complete and not versions and not tabs),
    }
    widget_payload = project_budget_widget_payload({**payload, "project_id": ORG_SCOPE_KEY})
    payload["widget_payload"] = widget_payload
    return payload

def _candidate_rows_payload(
    source_key: str,
    payload: Any,
) -> dict[str, Any]:
    if not isinstance(payload, dict) or not isinstance(payload.get("rows"), list):
        return unavailable_source_payload(source_key)
    rows = payload["rows"]
    revision = str(payload.get("projection_revision") or "").strip()
    if not revision:
        revision = canonical_content_hash(rows)
    return build_candidate_source_payload(
        source_key,
        rows,
        source_complete=payload.get("source_complete") is True,
        empty_authority_verified=payload.get("empty_authority_verified") is True,
        revision=revision,
    )

async def _runtime_cost_code_candidate_source(
    provider: ReadModelProvider,
) -> dict[str, Any]:
    pages: list[dict[str, Any]] = []
    cursor = ""
    seen_cursors = {cursor}
    for _page_index in range(10_000):
        page = await run_in_threadpool(
            lambda cursor=cursor: provider.cost_code_dict(limit=1000, cursor=cursor)
        )
        if not isinstance(page, dict):
            return unavailable_source_payload(COST_CODE_SOURCE)
        pages.append(page)
        if not bool(page.get("has_more")):
            break
        next_cursor = str(page.get("next_cursor") or "").strip()
        if not next_cursor or next_cursor in seen_cursors:
            return unavailable_source_payload(COST_CODE_SOURCE)
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    else:
        return unavailable_source_payload(COST_CODE_SOURCE)
    try:
        merged = merge_runtime_pages("cost_code_dict", pages)
    except (TypeError, ValueError):
        return unavailable_source_payload(COST_CODE_SOURCE)
    return _candidate_rows_payload(COST_CODE_SOURCE, merged)

async def _runtime_contract_candidate_payload(provider, *, project_ids):
    """Read a complete contract directory before deriving project-scoped choices."""
    if project_ids == ():
        return {"source_complete": True, "projection_revision": "0"}
    pages, cursor, seen = [], "", {""}
    reader = getattr(provider, "contract_candidate_page", None)
    if not callable(reader):
        def reader(*, project_ids, cursor):
            return provider.contract_ledger(project_ids=project_ids, limit=1000, cursor=cursor)
    for _ in range(10_000):
        page = await run_in_threadpool(reader, project_ids=project_ids or (), cursor=cursor)
        if not isinstance(page, dict):
            return {}
        pages.append(page)
        if not page.get("has_more"):
            return merge_runtime_pages("contract_ledger", pages)
        cursor = str(page.get("next_cursor") or "")
        if not cursor or cursor in seen:
            return {}
        seen.add(cursor)
    return {}


async def _runtime_dropdown_candidate_source(
    provider: ReadModelProvider,
    source_key: str,
    *,
    project_ids: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    try:
        if source_key == PROJECT_SOURCE:
            reader = getattr(provider, "project_info", None)
            if not callable(reader):
                return unavailable_source_payload(source_key)
            return _candidate_rows_payload(
                source_key,
                await run_in_threadpool(reader),
            )
        if source_key == VENDOR_SOURCE:
            reader = getattr(provider, "vendor_master", None)
            if not callable(reader):
                return unavailable_source_payload(source_key)
            rows = await run_in_threadpool(reader)
            if not isinstance(rows, list):
                return unavailable_source_payload(source_key)
            return build_candidate_source_payload(
                source_key,
                rows,
                source_complete=True,
                empty_authority_verified=True,
                revision=canonical_content_hash(rows),
            )
        if source_key == COST_CODE_SOURCE:
            reader = getattr(provider, "cost_code_dict", None)
            if not callable(reader):
                return unavailable_source_payload(source_key)
            return await _runtime_cost_code_candidate_source(provider)
        if source_key == CONTRACT_SOURCE:
            from .contract_candidates import contract_candidate_catalog

            payload = await _runtime_contract_candidate_payload(provider, project_ids=project_ids)
            return contract_candidate_catalog(payload, project_ids=project_ids)
    except Exception:
        # Candidate failure must not replace a valid read-only grid snapshot.
        # The fail-closed state is carried to the editor as visible feedback.
        return unavailable_source_payload(source_key)
    return unavailable_source_payload(source_key)

async def _runtime_dropdown_candidate_sources(
    provider: ReadModelProvider,
    *,
    view_key: str,
    project_ids: tuple[str, ...] | None = None,
) -> dict[str, dict[str, Any]]:
    source_keys = source_keys_for_view(canonical_view_key(view_key))
    payloads = await asyncio.gather(
        *(
            _runtime_dropdown_candidate_source(provider, source_key, project_ids=project_ids)
            for source_key in source_keys
        )
    )
    return dict(zip(source_keys, payloads, strict=True))

async def read_transaction_flow_candidates(cur, *, org_id, project_scopes):
    """Use the complete-reader candidate rules on the publication transaction.

    Shared master directories are read once; contract directories are read once
    per distinct selected scope. None and an empty project selection retain the
    existing all-contracts versus no-contracts meanings respectively.
    """
    if not isinstance(project_scopes, tuple) or any(scope is not None and (
            not isinstance(scope, tuple) or any(not isinstance(key, str) or not key or key != key.strip() for key in scope)
            or scope != tuple(sorted(set(scope)))) for scope in project_scopes):
        raise ValueError("FLOW candidate project scopes must be canonical")
    if not project_scopes:
        return {}
    from .postgres_read_models import PostgresReadModelProvider
    from .project_analysis_outputs import _build_with_transaction_reader

    def build(fetchall):
        provider = PostgresReadModelProvider("", org_id=org_id, query_runner=fetchall, query_runner_trust_jsonb=True)

        async def load():
            shared = {}
            for key in source_keys_for_view("flow"):
                if key != CONTRACT_SOURCE:
                    shared[key] = await _runtime_dropdown_candidate_source(provider, key)
            result = {}
            for scope in dict.fromkeys(project_scopes):
                result[scope] = {**shared, CONTRACT_SOURCE: await _runtime_dropdown_candidate_source(
                    provider, CONTRACT_SOURCE, project_ids=scope)}
            return result

        return asyncio.run(load())

    return await _build_with_transaction_reader(cur, build)


async def _runtime_complete_snapshot_payload(
    provider: ReadModelProvider,
    *,
    view_key: str,
    scope_key: str,
    user: UserContext,
    cursor: str = "",
    limit: int = 1000,
    source_keys: tuple[str, ...] = (),
    project_ids: tuple[str, ...] = (),
    preferences: dict[str, Any] | None = None,
    event_sequence: int = 0,
    presentation_contract_version: str = PRESENTATION_CONTRACT_VERSION,
    complete_flow: bool = False,
    independent_flow_financial: bool = False,
) -> dict[str, Any]:
    """Publish a complete view, with an opt-in complete FLOW transfer and legacy pages."""
    clean_view = canonical_view_key(view_key)
    if complete_flow and (clean_view != "flow" or cursor):
        raise ValueError("complete FLOW transfer requires the first FLOW scope")
    if independent_flow_financial and not complete_flow:
        raise ValueError("independent financial availability requires complete FLOW")
    if str(cursor or "").strip() and clean_view != "flow":
        raise ValueError("runtime snapshots are complete and do not accept a page cursor")
    requested_project_ids = tuple(project_ids)
    project_ids, active_catalog_project_ids, catalog_complete = (
        await _runtime_requested_project_ids(
        provider,
        scope_key=scope_key,
        user=user,
        requested_project_ids=requested_project_ids,
        )
    )
    implicit_org_scope = scope_key == ORG_SCOPE_KEY and not requested_project_ids
    if clean_view == "flow" and not complete_flow:
        page = await _runtime_snapshot_payload(
            provider,
            view_key=view_key,
            scope_key=scope_key,
            user=user,
            cursor=cursor,
            limit=limit,
            source_keys=source_keys,
            project_ids=() if implicit_org_scope else project_ids,
            active_catalog_project_ids=active_catalog_project_ids,
            catalog_complete=catalog_complete,
            event_sequence=event_sequence,
        )
        if not isinstance(page, dict):
            raise ReadModelUnavailable("flow snapshot page is malformed")
        merged = dict(page)
        merged["page_cursor"] = str(cursor or "").strip()
    elif complete_flow and callable(
        complete_reader := getattr(provider, "read_complete_flow_projection_at_event", None)
    ):
        merged = await run_in_threadpool(
            lambda: complete_reader(
                project_ids=() if implicit_org_scope else project_ids,
                event_sequence=int(event_sequence),
            )
        )
        if not isinstance(merged, dict) or merged.get("has_more") or merged.get("next_cursor"):
            raise ReadModelUnavailable("complete FLOW reader returned an incomplete result")
        # The final published encoder checks actual decoded/encoded bytes before
        # returning a cacheable body. Serializing this intermediate representation
        # only to count bytes repeats the entire table and measures the wrong
        # representation for the compact bundle protocol.
        merged["page_cursor"] = ""
    else:
        pages: list[Any] = []
        input_bytes = 0
        page_cursor = ""
        seen_cursors = {page_cursor}
        for _page_index in range(10_000):
            page = await _runtime_snapshot_payload(
                provider,
                view_key=view_key,
                scope_key=scope_key,
                user=user,
                cursor=page_cursor,
                limit=1000 if complete_flow else limit,
                source_keys=source_keys,
                project_ids=() if complete_flow and implicit_org_scope else project_ids,
                active_catalog_project_ids=active_catalog_project_ids,
                catalog_complete=catalog_complete,
                event_sequence=event_sequence,
            )
            if complete_flow:
                from .runtime_snapshot_transfer import MAX_JSON_BYTES

                if not isinstance(page, dict):
                    raise ReadModelUnavailable("flow snapshot page is malformed")
                input_bytes += await run_in_threadpool(lambda page=page: len(json.dumps(page, default=str, ensure_ascii=False).encode("utf-8")))
                if input_bytes > MAX_JSON_BYTES:
                    raise ReadModelUnavailable("complete FLOW transfer exceeds its byte limit")
                if pages and any(page.get(key) != pages[0].get(key) for key in
                                 ("logical_hash", "full_content_hash", "total_count", "output_revision")):
                    raise ReadModelUnavailable("FLOW scope changed during complete transfer")
            pages.append(page)
            if not isinstance(page, dict) or not bool(page.get("has_more")):
                break
            next_cursor = str(page.get("next_cursor") or "").strip()
            if not next_cursor or next_cursor in seen_cursors:
                raise ReadModelUnavailable("runtime snapshot pagination did not advance")
            seen_cursors.add(next_cursor)
            page_cursor = next_cursor
        else:
            raise ReadModelUnavailable("runtime snapshot exceeded the maximum page count")
        merged = await run_in_threadpool(lambda: merge_runtime_pages(view_key, pages))
        if complete_flow:
            merged["page_cursor"] = ""
    if not isinstance(merged, dict):
        rows = list(merged or [])
        merged = {
            "rows": rows,
            "source_complete": True,
            "empty_authority_verified": not rows,
        }
    else:
        merged = dict(merged)
    flow_derived_views = {
        "flow",
        "cost_summary",
        "cost_summary_detail",
        "cost_code",
        "supplier",
        "metrics",
        "fee_category",
        "payment",
    }
    coverage_reader = getattr(provider, "source_projection_coverage", None)
    scoped_coverage_reader = getattr(provider, "project_input_coverage", None)
    if not implicit_org_scope and callable(scoped_coverage_reader):
        def coverage_reader():
            return scoped_coverage_reader(project_ids=project_ids)
    if clean_view in flow_derived_views and callable(coverage_reader):
        coverage = await run_in_threadpool(coverage_reader)
        if not isinstance(coverage, dict):
            raise ReadModelUnavailable("source projection coverage returned a malformed payload")
        merged["source_projection_coverage"] = dict(coverage)
        if coverage.get("complete") is not True:
            merged["source_complete"] = False
            merged["empty_authority_verified"] = False
            merged["state"] = "incomplete"
            merged["missing_requirements"] = sorted(
                {
                    *(str(value) for value in merged.get("missing_requirements") or ()),
                    "source.projection_coverage",
                }
            )
    if scope_key == ORG_SCOPE_KEY:
        merged["project_ids"] = list(project_ids)
    else:
        merged["project_id"] = scope_key
    # Complete bundle FLOW retains source authority independently of financial
    # availability. Other views and legacy clients require their normal contract.
    financial_unavailable = False
    financial_projects = project_ids
    hidden_reader = getattr(provider, "hidden_financial_projects", None)
    if callable(hidden_reader):
        hidden = await run_in_threadpool(lambda: hidden_reader(project_ids))
        financial_projects = tuple(project for project in project_ids if project not in hidden)
    hidden_display = bool(project_ids and not financial_projects
                          and (clean_view in {"project_info", "flow", "cost_summary"}
                               or clean_view in HIDDEN_PROJECT_SOURCE_VIEWS))
    try:
        financial = None if hidden_display else await run_in_threadpool(
            lambda: provider.financial_summary(
                project_ids=() if implicit_org_scope else project_ids,
                scope_key=scope_key,
            )
        )
    except ReadModelUnavailable:
        if not independent_flow_financial:
            raise
        financial = None
        financial_unavailable = True
    if not financial_unavailable and financial is not None:
        merged = attach_financial_contract(merged, financial, scope_key=scope_key,
            project_ids=financial_projects, allow_financial_project_subset=implicit_org_scope)
    else:
        merged.pop("financial_contract", None)
    scope_status_reader = getattr(provider, "scope_status_flow_identity", None)
    if not callable(scope_status_reader):
        raise ReadModelUnavailable("scope status flow identity is unavailable")
    expected_flow_output_revision = (
        str(
            merged.get("output_revision")
            or merged.get("projection_revision")
            or ""
        ).strip()
        if clean_view == "flow"
        else ""
    )
    if clean_view == "flow" and not expected_flow_output_revision:
        raise ReadModelUnavailable("flow snapshot revision is unavailable")
    flow_identity = await run_in_threadpool(
        lambda: scope_status_reader(
            scope_key=scope_key,
            authorized_project_ids=project_ids,
            **({"explicit_project_scope": True} if scope_key == ORG_SCOPE_KEY and not implicit_org_scope
               and callable(getattr(provider, "require_runtime_project_inputs", None)) else {}),
            **(
                {"expected_output_revision": expected_flow_output_revision}
                if clean_view == "flow"
                else {}
            ),
        )
    )
    if clean_view == "flow":
        actual_flow_output_revision = str(
            flow_identity.get("flow_projection_revision")
            if isinstance(flow_identity, Mapping)
            else ""
        ).strip()
        if actual_flow_output_revision != expected_flow_output_revision:
            raise ReadModelUnavailable(
                "flow projection revision changed during scope status read"
            )
        # The output revision proves the database count and page came from the
        # same durable FLOW output. Bind the public summary to the complete
        # runtime revision as well, including any event-sequence suffix.
        flow_identity = dict(flow_identity)
        flow_identity["flow_projection_revision"] = str(
            merged.get("projection_revision") or ""
        ).strip()
    if financial is None:
        from costflow.services.scope_status_summary import build_flow_only_status_summary

        merged["scope_status_summary"] = build_flow_only_status_summary(scope_key=scope_key,
            view_key=clean_view if clean_view in HIDDEN_PROJECT_SOURCE_VIEWS else "",
            authorized_project_ids=project_ids, flow_identity=flow_identity)
    else:
        merged["scope_status_summary"] = build_scope_status_summary(scope_key=scope_key,
            authorized_project_ids=project_ids, flow_identity=flow_identity, financial_contract=financial)
    if preferences is None:
        preference_reader = getattr(provider, "user_column_preferences", None)
        if callable(preference_reader):
            preferences = await run_in_threadpool(
                lambda: preference_reader(
                    user_id=user.user_id,
                    view_key=canonical_view_key(view_key),
                )
            )
        else:
            preferences = {}
    candidate_sources = None
    if clean_view != "flow" or not str(cursor or "").strip():
        candidate_sources = await _runtime_dropdown_candidate_sources(
            provider,
            view_key=clean_view,
            project_ids=project_ids,
        )
    normalized = await run_in_threadpool(lambda: normalize_runtime_snapshot(
        view_key, merged, preferences=preferences, candidate_sources=candidate_sources,
        presentation_contract_version=presentation_contract_version,
        consume_flow_rows=complete_flow))
    if complete_flow:
        from costflow.services.cloud_runtime import canonical_flow_content_hash

        rows = normalized.get("rows") or []
        count = int(merged.get("total_count") or 0)
        if (len(rows) != count or len({row["row_key"] for row in rows}) != count
                or canonical_flow_content_hash(rows) != merged.get("full_content_hash")):
            raise ReadModelUnavailable("complete FLOW transfer count or content hash does not match")
    return normalized

def _compact_runtime_payload(view_key: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Remove wire-only duplication after the full runtime contract is validated."""

    clean_view = canonical_view_key(view_key)
    if clean_view not in {"cost_code", "cost_summary", "payment"}:
        return payload
    compact = dict(payload)
    compact_rows: list[dict[str, Any]] = []
    for raw_row in payload.get("rows") or ():
        row = dict(raw_row)
        editable = {
            str(field or "").strip()
            for field in row.get("editable_fields") or ()
            if str(field or "").strip()
        }
        values = dict(row.get("values") or {})
        if clean_view == "cost_summary":
            values.pop("financial_by_cost_code", None)
            row["values"] = values
            compact_rows.append(row)
            continue
        if clean_view == "cost_code":
            row["values"] = {
                key: value
                for key, value in values.items()
                if (key in COST_CODE_DISPLAY_FIELDS or key in editable or key == "vendor_id")
                and (key in editable or value not in ("", None, [], {}))
            }
            compact_rows.append(row)
            continue
        identity_fields = (
            "row_key",
            "entity_type",
            "entity_id",
            "row_revision",
            "field_revisions",
            "editable_fields",
            "field_mutations",
            "row_actions",
        )
        compact_rows.append(
            {
                **{key: row[key] for key in identity_fields},
                "values": {key: values[key] for key in editable if key in values},
            }
        )
    compact["rows"] = compact_rows
    if clean_view == "cost_summary":
        return compact
    compact["wire_shape"] = (
        "cost_code_sparse_display.v1" if clean_view == "cost_code" else "payment_identity_widget.v1"
    )
    return compact
