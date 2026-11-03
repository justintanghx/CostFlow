"""Bounded local qualification of one complete API dependency batch.

Uses existing writers, compute handlers and financial heads in one transaction.
No provider/network work may run in publish(). Production activation is separate.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal

from psycopg.types.json import Json, Jsonb

from costflow.integrations.lark_api_registry import registered_sources
from costflow.integrations.lark_budget_qualification import reviewed_budget_profiles
from costflow.integrations.lark_budget_selection import qualify_budget_sheet
from costflow.integrations.lark_business_mapping import (
    BudgetLayout,
    name_key,
    require_dependency_closure,
)
from costflow.project_identity import provisional_project_id
from costflow.services.source_values import money_cell

from .api_entity_bindings import bind_source_entity, seal_effective_entity
from .api_nightly_schedule import ApiNightlySchedule, _authorize
from .api_source_staging import ApiSourceStaging, digest, encoded, require_enabled
from .dependency_scopes import lock_global_scope
from .file_imports import (
    _apply_contract_ledger,
    _apply_project_budget,
    _apply_project_master,
    _apply_vendor_master,
    _queue_jobs,
)
from .impact import ImpactGraph
from .models import ImpactRule
from .postgres_repository import PostgresBusinessRepository
from .source_refresh import PostgresSourceRefresh

BUSINESS_SOURCES = frozenset(
    {
        "project_master",
        "vendor_master",
        "budget_directory",
        "sfh_budget",
        "sfh_contracts",
        "adu_contracts",
    }
)
MAX_BATCH_ROWS = 100
MAX_BATCH_BYTES = 2 * 1024 * 1024
MAX_PUBLISH_SECONDS = 45
MAX_EXISTING_FLOW_ROWS = 500
MAX_EXISTING_PROJECTS = 10


@dataclass(frozen=True)
class BudgetEvidence:
    summary_row_index: int
    semantic_hash: str


def budget_evidence(candidate, *, source):
    """Revalidate the mapper's declared layout before using the legacy writer."""
    scan = candidate["scan"]
    if scan.get("path"):
        raise ValueError("api_budget_filesystem_read_forbidden")
    required_issues = qualify_budget_sheet(source, candidate)
    recorded_issues = candidate.get("qualification_issues") or []
    if (not isinstance(recorded_issues, list) or len(recorded_issues) > 32
            or any(not isinstance(issue, str) or len(issue) > 128 for issue in recorded_issues)
            or not set(required_issues) <= set(recorded_issues)):
        raise ValueError("api_budget_source_issue_not_recorded")
    if (source == "budget_directory"
            and "budget_directory_link_disagrees_with_user_choice" in required_issues):
        raise ValueError("budget_directory_link_disagrees_with_user_choice")
    layout = BudgetLayout(**candidate["layout"])
    rows = scan["grid"]["values"]
    if (scan["sheet_name"] not in layout.formal_sheet_ids
            or layout.tax_basis not in {"inclusive", "exclusive", "source_unspecified"}
            or not isinstance(rows, list) or not rows or len(rows) > 100_000
            or sum(len(row) for row in rows) > 1_000_000):
        raise ValueError("api_budget_source_unqualified")
    if layout.currency != "USD":
        raise ValueError("api_budget_currency_unsupported")
    # Recheck the source-title observation and its shared master ownership at
    # admission. Raw address text can legitimately differ for one standard
    # project; previously staged candidates without the proof remain held.
    profile = reviewed_budget_profiles().get((
        source, candidate.get("source_document_token"), scan["sheet_name"],
    ))
    if profile is not None and profile.project_title_cell is not None:
        title_row, title_column = profile.project_title_cell
        selection = candidate.get("source_selection")
        linked_names = selection.get("linked_project_names") if isinstance(selection, dict) else None
        source_title = (rows[title_row][title_column]
                        if title_row < len(rows) and title_column < len(rows[title_row])
                        else None)
        title_proof = candidate.get("source_project_title_proof")
        if (not isinstance(linked_names, list) or len(linked_names) != 1
                or not isinstance(source_title, str) or not source_title.strip()
                or not isinstance(title_proof, dict)
                or title_proof.get("title") != source_title.strip()):
            raise ValueError("api_budget_source_project_title_conflict")
        project_identity = candidate.get("project_identity")
        if project_identity is not None:
            if (not isinstance(project_identity, list)
                    or title_proof.get("owner_identity") != project_identity
                    or title_proof.get("provisional_key") not in (None, "")):
                raise ValueError("api_budget_source_project_title_conflict")
        else:
            source_name = candidate.get("project_source_name")
            if (not isinstance(source_name, str) or not source_name.strip()
                    or name_key(source_name) != name_key(source_title)
                    or name_key(linked_names[0]) != name_key(source_title)
                    or title_proof.get("owner_identity") is not None
                    or title_proof.get("provisional_key") != provisional_project_id(source_name)):
                raise ValueError("api_budget_source_project_title_conflict")
    labels = scan["column_label_map"]
    header_number = scan["header_row_number"]
    if type(header_number) is not int or not 1 <= header_number <= layout.max_header_rows or header_number > len(rows):
        raise ValueError("api_budget_header_unqualified")
    header = rows[header_number - 1]

    expected = {"budget": {name_key(v) for v in layout.amount_headers}}
    positions = {}
    for kind, aliases in expected.items():
        found = [int(key) for key, value in labels.items() if value == kind]
        if (len(found) != 1 or found[0] < 0 or found[0] >= len(header)
                or name_key(header[found[0]]) not in aliases):
            raise ValueError("api_budget_writer_mapping_mismatch")
        positions[kind] = found[0]
    code_positions = [int(key) for key, value in labels.items() if value == "cost_code"]
    if len(code_positions) != 1 or code_positions[0] < 0 or code_positions[0] >= len(header):
        raise ValueError("api_budget_writer_mapping_mismatch")
    code_column = code_positions[0]
    if layout.code_headers:
        if name_key(header[code_column]) not in {name_key(value) for value in layout.code_headers}:
            raise ValueError("api_budget_writer_mapping_mismatch")
    elif not (candidate.get("source_item_is_canonical_cost_code") is False
              and candidate.get("source_item_column") == code_column
              and header[code_column] in (None, "")):
        # Some reviewed sheets use an unlabeled outline/item column rather
        # than canonical Cost Codes. Do not invent a code from that header.
        raise ValueError("api_budget_writer_mapping_mismatch")
    summary = candidate.get("summary_row_index")
    if summary is None:
        endings = {name_key(value) for value in layout.end_labels}
        matches = [index for index, row in enumerate(rows[header_number:], start=header_number)
                   if any(isinstance(cell, str) and cell.strip()
                          and name_key(cell) in endings for cell in row)]
        if len(matches) != 1:
            raise ValueError("api_budget_summary_unqualified")
        summary = matches[0]
    if type(summary) is not int or not header_number <= summary < len(rows):
        raise ValueError("api_budget_summary_unqualified")
    amount_column = positions["budget"]
    raw_total = rows[summary][amount_column] if amount_column < len(rows[summary]) else None
    total = money_cell({"total": raw_total}, "total", currency=layout.currency)
    if total.presence != "value" or Decimal(str(candidate["validated_total"])) != total.amount:
        raise ValueError("api_budget_evidence_mismatch")
    return BudgetEvidence(summary, digest({"document": candidate.get("source_document_token"),
                                           "sheet": scan["sheet_name"], "grid": scan["grid"],
                                           "labels": labels, "header": header_number,
                                           "summary": summary, "layout": candidate["layout"]}))


def validate_business_receipts(sources, receipts):
    """Trust only an injected collector's explicit complete-capture contract.

    This is offline qualification evidence, not an authenticated provider proof.
    The real connector still must retain raw pages and substantiate these fields.
    """
    if set(receipts) != BUSINESS_SOURCES:
        raise ValueError("api_business_receipts_incomplete")
    for source, rows in sources.items():
        receipt = receipts[source]
        counts = [
            receipt.get(field)
            for field in (
                "pages_expected",
                "pages_received",
                "provider_count",
                "received_count",
                "mapped_count",
            )
        ]
        if (
            any(type(value) is not int or value < 0 for value in counts)
            or counts[0] < 1
            or counts[0] != counts[1]
            or counts[2] != counts[3]
            or counts[4] != len(rows)
            or counts[4] > counts[3]
            or receipt.get("complete") is not True
            or receipt.get("mapped_hash") != digest(rows)
            or not re.fullmatch(r"[0-9a-f]{64}", str(receipt.get("schema_before", "")))
            or receipt.get("schema_before") != receipt.get("schema_after")
            or not re.fullmatch(r"[0-9a-f]{64}", str(receipt.get("capture_hash", "")))
        ):
            raise ValueError("api_business_capture_incomplete_or_changed")


def require_publication_enabled(*, allow_deferred=False):
    require_enabled()
    if os.environ.get("BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED", "0") != "1":
        raise ValueError("api_atomic_publication_disabled")
    from .deferred_project_publication import deferred_publication_enabled

    if deferred_publication_enabled() and not allow_deferred:
        raise ValueError("api_atomic_eager_qualification_required")
    if os.environ.get("BUSINESS_SOURCE_FLOW_DELTAS", "").strip().lower() in {"1", "true", "yes"}:
        raise ValueError("api_atomic_source_flow_mode_unqualified")


class _TransactionPool:
    """Borrow exactly one transaction on its owning task; never commit it here."""

    def __init__(self, connection):
        self.connection_value = connection
        self.owner = asyncio.current_task()

    @asynccontextmanager
    async def connection(self):
        if asyncio.current_task() is not self.owner:
            raise RuntimeError("atomic_transaction_task_changed")
        yield self.connection_value

    async def acquire(self):
        from .postgres_pool import _AcquiredConnection

        context = self.connection()
        connection = await context.__aenter__()
        return _AcquiredConnection(context, connection)


def _dependencies(snapshots):
    masters = frozenset({"project_master", "vendor_master"})
    upstream = masters | {"budget_directory", "sfh_budget", "sfh_contracts", "adu_contracts"}
    edges = {source: frozenset() for source in snapshots}
    edges.update(
        budget_directory=frozenset({"project_master"}),
        sfh_budget=frozenset({"project_master"}),
        sfh_contracts=masters,
        adu_contracts=masters,
    )
    for source in ("speed_1", "speed_2", "speed_3"):
        edges[source] = upstream
    edges["payment"] = upstream | {"speed_1", "speed_2", "speed_3"}
    return edges


class ApiAtomicPublication:
    def __init__(self, repository):
        self.repo = repository
        self.schedule = ApiNightlySchedule(repository._pool)

    async def _source_rows(self, sources, source, user):
        """Iterate either legacy bounded input or a sealed durable candidate set."""
        if "set_id" in sources:
            from .api_business_candidate_pages import ApiBusinessCandidatePages

            store = ApiBusinessCandidatePages(self.repo._pool)
            head = await store.head(sources["set_id"], user=user)
            if head["content_root"] != sources["content_root"]:
                raise ValueError("api_business_candidate_set_changed")
            async for candidate in store.iter_source(sources["set_id"], source, user=user):
                yield candidate
        else:
            for candidate in sources[source]:
                yield candidate

    async def prepare(
        self, *, user, business_sources, business_receipts, flow_runs, mapper_version
    ):
        """Persist normalized candidates plus exact, already-prepared M2 FLOW runs.

        Business source rows come from an explicit versioned mapper. Real API
        capability/schema acceptance is not inferred from this offline boundary.
        """
        _authorize(user)
        require_publication_enabled()
        if set(business_sources) != BUSINESS_SOURCES or set(flow_runs) != {
            "speed_lark",
            "payment_lark",
        }:
            raise ValueError("api_atomic_sources_incomplete")
        if not isinstance(mapper_version, str) or not mapper_version or len(mapper_version) > 100:
            raise ValueError("api_atomic_mapper_version_required")
        if (
            any(not isinstance(rows, list) for rows in business_sources.values())
            or sum(map(len, business_sources.values())) > MAX_BATCH_ROWS
        ):
            raise ValueError("api_atomic_batch_row_bound")
        payload = json.loads(
            encoded(
                {
                    "business": business_sources,
                    "business_receipts": business_receipts,
                    "flows": flow_runs,
                    "mapper": mapper_version,
                }
            )
        )
        validate_business_receipts(payload["business"], payload["business_receipts"])
        for source in ("budget_directory", "sfh_budget"):
            for candidate in payload["business"][source]:
                budget_evidence(candidate, source=source)
        snapshots = {source: digest(rows) for source, rows in payload["business"].items()}
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                incoming_rows = 0
                for source, run in payload["flows"].items():
                    await cur.execute(
                        "select state,definition,manifest,request_hash,prepared_request from business_api_capture_runs where org_id=%s and run_id=%s",
                        (user.org_id, run["run_id"]),
                    )
                    row = await cur.fetchone()
                    if not row or row["state"] != "prepared" or run["source_key"] != source:
                        raise ValueError("api_atomic_flow_not_prepared")
                    if digest(row["prepared_request"]) != row["request_hash"]:
                        raise ValueError("api_atomic_flow_request_changed")
                    incoming_rows += len(row["prepared_request"].get("rows", []))
                    if incoming_rows > MAX_EXISTING_FLOW_ROWS:
                        raise ValueError("api_atomic_incoming_flow_bound")
                    run["request_hash"] = row["request_hash"]
                    for target, receipt in row["manifest"].items():
                        snapshots[target] = receipt["semantic_hash"]
                edges = _dependencies(snapshots)
                payload["snapshots"] = snapshots
                payload["dependency_hash"] = require_dependency_closure(
                    expected_sources=frozenset(item.source_id for item in registered_sources()),
                    snapshots=snapshots,
                    required_dependencies=edges,
                    consumed_dependencies={
                        source: {dep: snapshots[dep] for dep in deps}
                        for source, deps in edges.items()
                    },
                )
                if len(encoded(payload)) > MAX_BATCH_BYTES:
                    raise ValueError("api_atomic_batch_byte_bound")
                batch_id = str(uuid.uuid4())
                await cur.execute(
                    "insert into business_api_atomic_batches(batch_id,org_id,user_id,request_hash,prepared_payload) values(%s,%s,%s,%s,%s)",
                    (batch_id, user.org_id, user.user_id, digest(payload), Json(payload)),
                )
                return batch_id

    async def publish(self, batch_id, *, claim, user):
        _authorize(user)
        # A lost response can be read back after a kill switch; no new write.
        async with self.repo._pool.connection() as conn:
            saved = await (
                await conn.execute(
                    "select state,result from business_api_atomic_batches where batch_id=%s and org_id=%s and user_id=%s",
                    (batch_id, user.org_id, user.user_id),
                )
            ).fetchone()
            if saved and saved["state"] == "published":
                return saved["result"]
        require_publication_enabled()
        async with asyncio.timeout(MAX_PUBLISH_SECONDS):
            async with self.repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    # Read scheduling first; lock it only on final publication
                    # so administrator cancellation can commit during compute.
                    await cur.execute("set local lock_timeout='5s'")
                    await cur.execute("set local statement_timeout='30s'")
                    slot = await self.schedule._active(cur, claim, user, lock=False)
                    if slot["state"] != "running":
                        raise ValueError("api_atomic_slot_finished")
                    await cur.execute(
                        "select publish_enabled from business_api_schedules where org_id=%s",
                        (user.org_id,),
                    )
                    if not (await cur.fetchone())["publish_enabled"]:
                        raise ValueError("api_atomic_schedule_capture_only")
                    await lock_global_scope(cur, org_id=user.org_id)
                    # This eager path is for bounded qualification, never silently
                    # truncate a production source to fit its resource envelope.
                    await cur.execute("select count(*) as n from source_transactions")
                    if (await cur.fetchone())["n"] > MAX_EXISTING_FLOW_ROWS:
                        raise ValueError("api_atomic_existing_flow_bound")
                    await cur.execute("select count(*) as n from cloud_project_master")
                    if (await cur.fetchone())["n"] > MAX_EXISTING_PROJECTS:
                        raise ValueError("api_atomic_existing_project_bound")
                    await cur.execute(
                        "select * from business_api_atomic_batches where batch_id=%s and org_id=%s and user_id=%s for update",
                        (batch_id, user.org_id, user.user_id),
                    )
                    saved = await cur.fetchone()
                    if saved is None:
                        raise ValueError("api_atomic_batch_not_found")
                    if saved["state"] == "published":
                        return saved["result"]
                    payload = saved["prepared_payload"]
                    if digest(payload) != saved["request_hash"]:
                        raise ValueError("api_atomic_batch_changed")
                    validate_business_receipts(payload["business"], payload["business_receipts"])
                    pool = _TransactionPool(conn)
                    bound_repo = PostgresBusinessRepository(self.repo._dsn, connection_pool=pool)
                    bound_repo.source_refresh = PostgresSourceRefresh(pool)
                    changed_types = await self._business(
                        cur, payload["business"], user, payload["business_receipts"]
                    )
                    await cur.execute("select count(*) as n from cloud_project_master")
                    if (await cur.fetchone())["n"] > MAX_EXISTING_PROJECTS:
                        raise ValueError("api_atomic_existing_project_bound")
                    operations = [batch_id]
                    for run in payload["flows"].values():
                        await cur.execute(
                            "select request_hash from business_api_capture_runs where run_id=%s",
                            (run["run_id"],),
                        )
                        if (await cur.fetchone())["request_hash"] != run["request_hash"]:
                            raise ValueError("api_atomic_flow_request_changed")
                        response = await ApiSourceStaging(bound_repo).commit(
                            run, user=user, session_id=run["session_id"]
                        )
                        operations.append(response.operation_id)
                    await cur.execute("select count(*) as n from source_transactions")
                    if (await cur.fetchone())["n"] > MAX_EXISTING_FLOW_ROWS:
                        raise ValueError("api_atomic_existing_flow_bound")
                    # The eager qualification transaction owns the global input
                    # fence, so rebuild its complete bounded dependency closure.
                    await self._queue_business(cur, batch_id, changed_types, user)
                    await self._run_jobs(cur, operations)
                    require_publication_enabled()
                    await self.schedule._active(cur, claim, user)
                    await cur.execute(
                        "select revision from business_projection_revisions where projection_key='project_rollup'"
                    )
                    financial = await cur.fetchone()
                    result = {
                        "batch_id": batch_id,
                        "dependency_hash": payload["dependency_hash"],
                        "financial_revision": int(financial["revision"]) if financial else 0,
                        "changed_types": sorted(changed_types),
                    }
                    await cur.execute(
                        "update business_api_atomic_batches set state='published',result=%s where batch_id=%s",
                        (Jsonb(result), batch_id),
                    )
                    await ApiNightlySchedule(pool).finish(
                        claim, user=user, snapshots=payload["snapshots"]
                    )
                    return result

    async def _verify_vendor_alias_proofs(self, cur, sources, user, receipts):
        """Recheck capture and persisted alias revisions before master writes."""
        proofs = []
        for source in ("sfh_contracts", "adu_contracts"):
            async for candidate in self._source_rows(sources, source, user):
                if "vendor_alias_proof" in candidate:
                    proofs.append((candidate, candidate["vendor_alias_proof"]))
        if not proofs:
            return
        from costflow.services.supplier_identity import confirmed_supplier_owner, supplier_resolver

        captured = {}
        async for candidate in self._source_rows(sources, "vendor_master", user):
            captured[tuple(candidate["identity"])] = candidate["values"]["vendor_name"]
        await cur.execute(
            """select vendor_id,vendor_number,vendor_name,recognition_aliases,revision
            from cloud_vendor_master where org_id=%s and coalesce(is_deleted,0)=0
            order by vendor_id collate "C" for share""", (user.org_id,),
        )
        rows = [dict(row) for row in await cur.fetchall()]
        masters = {str(row["vendor_id"]): row for row in rows}
        resolver = supplier_resolver(rows)
        expected_capture = (receipts or {}).get("vendor_master", {}).get("capture_hash")
        for candidate, proof in proofs:
            if not isinstance(proof, dict) or not isinstance(candidate.get("vendor_identity"), list):
                raise ValueError("api_vendor_alias_proof_invalid")
            identity = tuple(candidate["vendor_identity"])
            alias = proof.get("alias")
            vendor_id = proof.get("vendor_id")
            owner = confirmed_supplier_owner(resolver, alias)
            master = masters.get(vendor_id)
            if (not expected_capture or proof.get("source_capture_hash") != expected_capture
                    or proof.get("source_identity") != candidate["vendor_identity"]
                    or captured.get(identity) != proof.get("source_vendor_name")
                    or owner is None or owner.method != "alias"
                    or str(owner.vendor_id) != vendor_id or master is None
                    or master["revision"] != proof.get("vendor_revision")):
                raise ValueError("api_vendor_alias_proof_stale")
            await cur.execute(
                """select provider_identity,revision,source_active,source_values
                from business_api_entity_bindings
                where org_id=%s and entity_type='vendor_master' and entity_id=%s
                for update""", (user.org_id, vendor_id),
            )
            bindings = [dict(row) for row in await cur.fetchall()]
            if (len(bindings) != 1 or bindings[0]["source_active"] is not True
                    or bindings[0]["revision"] != proof.get("binding_revision")
                    or bindings[0]["provider_identity"] != candidate["vendor_identity"]
                    or not isinstance(bindings[0]["source_values"], dict)
                    or bindings[0]["source_values"].get("vendor_name")
                    != proof["source_vendor_name"]):
                raise ValueError("api_vendor_alias_binding_stale")

    async def _business(self, cur, sources, user, receipts=None):
        await self._verify_vendor_alias_proofs(cur, sources, user, receipts)
        changed = set()
        for kind, writer in (
            ("project_master", _apply_project_master),
            ("vendor_master", _apply_vendor_master),
        ):
            async for candidate in self._source_rows(sources, kind, user):
                entity_id, values, different = await bind_source_entity(
                    cur,
                    kind=kind,
                    identity=candidate["identity"],
                    values=candidate["values"],
                    adoption=candidate.get("adoption"),
                )
                if different:
                    row = dict(values)
                    if kind == "project_master":
                        await cur.execute(
                            "select aliases from business_api_entity_bindings where org_id='local' and entity_type=%s and entity_id=%s",
                            (kind, entity_id),
                        )
                        row["_api_name_aliases"] = (await cur.fetchone())["aliases"]
                    if kind == "vendor_master":
                        row["vendor_id"] = entity_id
                    await writer(cur, [row], bound_ids=(entity_id,))
                    changed.add(kind)
                await seal_effective_entity(cur, kind, entity_id, expected=values)
        for source in ("budget_directory", "sfh_budget"):
            async for candidate in self._source_rows(sources, source, user):
                if await self._budget(cur, candidate, user, source=source):
                    changed.add("project_budget_version")
        seen = {}
        for source in ("sfh_contracts", "adu_contracts"):
            async for candidate in self._source_rows(sources, source, user):
                provider_key = digest(candidate["identity"])
                if provider_key in seen:
                    if digest(candidate) != seen[provider_key]:
                        raise ValueError("api_contract_duplicate_conflict")
                    continue
                seen[provider_key] = digest(candidate)
                values = dict(candidate["values"])
                project_id, project_name = await self._project(cur, candidate, user)
                vendor_id, vendor_name = await self._master(
                    cur, "vendor_master", candidate["vendor_identity"]
                )
                values.update(project_id=project_id, vendor_id=vendor_id, vendor_name=vendor_name)
                entity_id, values, different = await bind_source_entity(
                    cur,
                    kind="contract_ledger",
                    identity=candidate["identity"],
                    values=values,
                    adoption=candidate.get("adoption"),
                )
                if different:
                    await _apply_contract_ledger(
                        cur,
                        [values | {"project_name": project_name}],
                        user=user,
                        bound_ids=(entity_id,),
                    )
                    changed.add("contract_ledger")
                await seal_effective_entity(cur, "contract_ledger", entity_id, expected=values)
        return changed

    async def _master(self, cur, kind, identity):
        from .api_entity_bindings import entity_values

        await cur.execute(
            "select entity_id from business_api_entity_bindings where org_id='local' and entity_type=%s and provider_key=%s",
            (kind, digest(identity)),
        )
        binding = await cur.fetchone()
        if binding is None:
            raise ValueError("api_master_dependency_missing")
        row = await entity_values(cur, kind, binding["entity_id"])
        if not row or row["is_deleted"]:
            raise ValueError("api_master_dependency_deleted")
        return binding["entity_id"], row[
            "project_name" if kind == "project_master" else "vendor_name"
        ]

    async def _project(self, cur, candidate, user):
        """Use the same provisional-name reservation as manual imports."""
        source_name = candidate.get("project_source_name")
        if source_name is None:
            return await self._master(cur, "project_master", candidate["project_identity"])
        from .provisional_projects import reserve_import_project, resolve_import_project

        identity = await resolve_import_project(cur, source_name)
        if identity.state == "ambiguous":
            raise ValueError("api_project_source_name_ambiguous")
        project_id = await reserve_import_project(cur, identity, user)
        return project_id, identity.project_name

    async def _budget(self, cur, candidate, user, *, source):
        if candidate.get("approved_current_source") is not True:
            raise ValueError("api_budget_current_source_unapproved")
        project_id, project_name = await self._project(cur, candidate, user)
        evidence = budget_evidence(candidate, source=source)
        snapshot_hash = evidence.semantic_hash
        key = digest(candidate["identity"])
        await cur.execute(
            "select * from business_api_entity_bindings where org_id='local' and entity_type='project_budget' and provider_key=%s for update",
            (key,),
        )
        previous = await cur.fetchone()
        await cur.execute(
            "select version_id,revision,budget_amount from cloud_project_budget_versions where org_id='local' and project_id=%s and is_current=1 and is_deleted=0 for update",
            (project_id,),
        )
        current = await cur.fetchall()
        if len(current) > 1:
            raise ValueError("api_budget_multiple_current_versions")
        if previous:
            expected = previous["effective_values"]
            if previous["source_active"] and (
                not current
                or current[0]["version_id"] != expected["version_id"]
                or current[0]["revision"] != expected["revision"]
            ):
                raise ValueError("api_budget_manual_revision_changed")
            if previous["source_active"] and previous["source_values"]["snapshot_hash"] == snapshot_hash:
                return False
            if not previous["source_active"] and (current or previous["api_created"] is not True):
                raise ValueError("api_budget_manual_revision_changed")
            await cur.execute("select revision from cloud_project_budget_tabs where org_id='local' and project_id=%s", (project_id,))
            tab = await cur.fetchone()
            if not tab or tab["revision"] != previous["source_values"].get("tab_revision"):
                raise ValueError("api_budget_manual_tab_changed")
        elif current:
            adoption = candidate.get("adoption") or {}
            if (adoption.get("version_id"), adoption.get("revision")) != (
                current[0]["version_id"],
                current[0]["revision"],
            ):
                raise ValueError("api_budget_existing_version_requires_adoption")
        scan = dict(candidate["scan"])
        if scan.get("path"):
            raise ValueError("api_budget_filesystem_read_forbidden")
        # The shared writer takes the qualified terminal row explicitly while
        # retaining the full source grid and formula evidence in its snapshot.
        await _apply_project_budget(
            cur,
            [scan | {"project_hint": project_name}],
            user=user,
            validated_summary_rows=(evidence.summary_row_index,),
        )
        await cur.execute(
            "select version_id,revision,budget_amount from cloud_project_budget_versions where org_id='local' and project_id=%s and is_current=1 and is_deleted=0",
            (project_id,),
        )
        saved = await cur.fetchone()
        if Decimal(str(saved["budget_amount"])) != Decimal(str(candidate["validated_total"])):
            raise ValueError("api_budget_amount_readback_mismatch")
        await cur.execute("select revision from cloud_project_budget_tabs where org_id='local' and project_id=%s", (project_id,))
        tab_revision = (await cur.fetchone())["revision"]
        await cur.execute(
            "insert into business_api_entity_bindings(org_id,entity_type,provider_key,provider_identity,entity_id,source_values,effective_values,api_created) values('local','project_budget',%s,%s,%s,%s,%s,%s) on conflict(org_id,entity_type,provider_key) do update set source_values=excluded.source_values,effective_values=excluded.effective_values,revision=business_api_entity_bindings.revision+1,source_active=true,suspended_by=null",
            (
                key,
                Jsonb(candidate["identity"]),
                project_id,
                Jsonb({"snapshot_hash": snapshot_hash, "tab_revision": tab_revision}),
                Jsonb({"version_id": saved["version_id"], "revision": saved["revision"]}),
                not bool(current),
            ),
        )
        return True

    async def _queue_business(self, cur, batch_id, changed_types, user, *,
                              include_global_dependencies=True,
                              flow_only=False, source_binding=None):
        # Full atomic batches retain their original cross-source impact. A
        # source-scoped master refresh queues only its own impact graph.
        source_types = (changed_types | {"project_master", "vendor_master", "contract_ledger"}
                        if include_global_dependencies else changed_types)
        rules = [
            ImpactGraph().resolve("import", kind)
            for kind in source_types
        ]
        impact = ImpactRule(
            operation="import",
            entity_type="api_dependency_batch",
            direct_tables=sorted({item for rule in rules for item in rule.direct_tables}),
            read_models=sorted({item for rule in rules for item in rule.read_models}),
            compute_jobs=sorted({item for rule in rules for item in rule.compute_jobs}),
            cache_scopes=sorted({item for rule in rules for item in rule.cache_scopes}),
        )
        if flow_only:
            if changed_types != {"source_rows"} or include_global_dependencies:
                raise ValueError("api_flow_only_scope_invalid")
            impact = ImpactRule(
                operation="import", entity_type="api_dependency_batch",
                direct_tables=impact.direct_tables,
                read_models=["flow_projection", "split_rows"],
                compute_jobs=["fingerprint_source_rows", "rebuild_split_rows"],
                cache_scopes=["project", "source"],
            )
        if source_binding is not None:
            if (not isinstance(source_binding, tuple) or len(source_binding) != 2
                    or not all(isinstance(value, str) and value for value in source_binding)):
                raise ValueError("api_source_binding_invalid")
        await cur.execute(
            "insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,entity_key,client_mutation_id,actor_session_id,idempotency_key,operation,entity_type,entity_id,base_revision,revision,guard_revisions,payload,impact) values(%s,%s,%s,%s,%s,%s,'api-worker',%s,'import','api_dependency_batch',%s,0,1,'{}',%s,%s)",
            (
                batch_id,
                batch_id,
                batch_id,
                user.user_id,
                "api_batch:" + batch_id,
                batch_id,
                batch_id,
                batch_id,
                Jsonb({"changed_types": sorted(changed_types)}),
                Jsonb(impact.model_dump()),
            ),
        )
        queued = await _queue_jobs(
            cur,
            impact,
            audit_id=batch_id,
            operation_id=batch_id,
            diagnostics_id=batch_id,
            source_detail="api_dependency_batch",
            rows_imported=0,
            rows_skipped=0,
        )
        if source_binding is not None:
            source_key, source_batch_id = source_binding
            flow_jobs = [job.job_id for job in queued if job.job_type in {
                "fingerprint_source_rows", "rebuild_split_rows"}]
            await cur.execute(
                "update business_compute_jobs set source_key=%s,source_batch_id=%s "
                "where job_id=any(%s::text[]) and status='queued'",
                (source_key, source_batch_id, flow_jobs),
            )
            if cur.rowcount != len(flow_jobs):
                raise ValueError("api_source_binding_changed")

    async def _run_jobs(self, cur, operations, *, leaf_builder=None):
        from .compute_projection_jobs import (
            PERSISTED_OUTPUT_HANDLERS,
            _compute_job_dependency_order_sql,
            _project_publication_inputs_ready,
            complete_compute_job,
        )
        from .dependency_scopes import ScopeGuard, lock_projection_scope, validate_projection_scope
        from .flow_leaf_projection import source_record_scope
        from .flow_projection_jobs import lock_running_flow_job

        allowed = {
            "fingerprint_source_rows",
            "rebuild_split_rows",
            "rebuild_project_resolution",
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_contract_rollups",
            "recalculate_project_rollups",
            "capture_cost_report_snapshot",
            "scan_cost_code_projection_changes",
        }
        await cur.execute(
            "select jobs.* from business_compute_jobs jobs where operation_id=any(%s::text[]) and status='queued' order by "
            + _compute_job_dependency_order_sql("job_type")
            + ",case when operation_id=%s then 0 else 1 end,job_id",
            (operations, operations[0]),
        )
        jobs = await cur.fetchall()
        if len(jobs) > 40:
            raise ValueError("api_atomic_job_bound")
        prepared_flow = None
        for stored in jobs:
            job = dict(stored)
            if job["job_type"] not in allowed or job["job_type"] not in PERSISTED_OUTPUT_HANDLERS:
                raise ValueError("api_atomic_handler_not_allowed")
            job["lease_token"] = str(uuid.uuid4())
            job["status"] = "running"
            await cur.execute(
                "update business_compute_jobs set status='running',lease_token=%s,lease_owner='api-atomic',lease_expires_at=clock_timestamp()+interval '60 seconds',attempts=attempts+1 where job_id=%s and status='queued'",
                (job["lease_token"], job["job_id"]),
            )
            if cur.rowcount != 1:
                raise ValueError("api_atomic_job_claim_changed")
            guard = await lock_projection_scope(cur, job)
            if not await _project_publication_inputs_ready(cur, job):
                raise ValueError("api_atomic_prior_inputs_pending")
            await lock_running_flow_job(cur, job)
            if leaf_builder is not None and job["job_type"] in {"rebuild_split_rows", "rebuild_project_resolution"}:
                from .flow_projection_jobs import rebuild_flow_projection

                # This explicit builder installs one complete sealed dependency
                # batch. Consecutive global FLOW jobs of the same operation
                # consume that identical output; completing each job still
                # validates its lease and persisted manifest. Ordinary/scoped
                # import jobs keep their original independent calculation.
                reusable = (
                    len(operations) == 1
                    and isinstance(guard, ScopeGuard)
                    and guard.scope.global_write
                    and guard.scope.org_id == "local"
                    and not job.get("source_key")
                    and source_record_scope(job) is None
                )
                identity = (job["operation_id"], job.get("source_batch_id"), tuple(job.get("project_ids") or ()))
                if reusable and prepared_flow is not None and prepared_flow[0] == identity:
                    await validate_projection_scope(cur, guard)
                    result = prepared_flow[1]
                    await cur.execute("select revision from business_projection_revisions where projection_key='flow'")
                    if int((await cur.fetchone() or {}).get("revision") or 0) != result.output_revision:
                        raise ValueError("api_prepared_flow_output_changed")
                else:
                    result = await rebuild_flow_projection(cur, job, leaf_builder=leaf_builder)
                prepared_flow = (identity, result) if reusable else None
            else:
                prepared_flow = None
                if (job["job_type"] == "recalculate_project_rollups"
                        and (job.get("request_scope") or {}).get("publication_mode") == "deferred_v1"):
                    from .project_analysis_outputs import prepare_deferred_publication
                    from .project_publication_inputs import lock_project_publication_snapshot

                    # The API dependency batch already holds its global writer
                    # gate and owns these uncommitted inputs. Reuse the retained
                    # financial seals without the standalone worker's rollback
                    # boundaries, which would discard this entire atomic batch.
                    prepared = await prepare_deferred_publication(cur, job)
                    await lock_project_publication_snapshot(cur, job, prepared.snapshot)
                    job["_deferred_prepared"] = prepared
                result = await PERSISTED_OUTPUT_HANDLERS[job["job_type"]](cur, job)
            await complete_compute_job(cur, job, result)
