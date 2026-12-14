"""One project ledger transaction over persisted Flow and off-process facts."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC
from decimal import Decimal
from threading import BoundedSemaphore

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.budget_recognition import recognize_split_cost_code
from costflow.services.financial_ledger import (
    EXCLUDED,
    MATCHED,
    MISMATCH,
    NEW_COST_STATUSES,
    PENDING,
    RULE_VERSION,
    PaymentLine,
    compare_ledger,
    group_flow_leaves,
    ledger_group_content_hash,
    merge_ledger_lines,
    normalize_payee,
)
from costflow.services.financial_ledger_import import payment_date
from costflow.services.financial_ledger_limits import check_ledger_fields, check_ledger_rows

from .financial_authority import p1_effective_in_dynamic_sql
from .leaf_cell_overrides import recognized_vendor_caption_sql
from .models import MutationDryRunRequest, UserContext
from .repository import MutationRejected, _entity_key

# Reuse the API's existing worker threads. Never queue multiple large ledger
# contexts or release capacity while a cancelled pure calculation still runs.
_ACCOUNTING_CPU_SLOT = BoundedSemaphore(1)


@contextmanager
def _accounting_capacity():
    if not _ACCOUNTING_CPU_SLOT.acquire(blocking=False):
        raise MutationRejected(
            503, "ledger_accounting_busy",
            "Another ledger calculation is running; retry this request with the same idempotency key",
        )
    try:
        yield
    finally:
        _ACCOUNTING_CPU_SLOT.release()


async def _accounting_cpu(function, *args):
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled():
            task.exception()
        raise


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _hash(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _lines(values):
    if not isinstance(values, list):
        raise ValueError("ledger payment rows must be a list")
    check_ledger_rows(len(values))
    result = []
    for value in values:
        line = PaymentLine(**value)
        uuid.UUID(line.line_id)
        if not 1 <= int(line.row_number) <= 1048576:
            raise ValueError("invalid Excel source row")
        check_ledger_fields(asdict(line))
        if line.issues:
            raise ValueError("resolve invalid source values before accounting")
        _ = line.cost
        if line.payment_date:
            payment_date(line.payment_date)
        result.append(line)
    if len({line.line_id for line in result}) != len(result):
        raise ValueError("duplicate ledger line identity")
    return tuple(result)


async def read_ledger(cur, project_id, *, org_id="local"):
    await cur.execute(
        "select * from business_financial_ledgers where org_id=%s and project_id=%s",
        (org_id, project_id),
    )
    return dict(await cur.fetchone() or {})


async def accounting_mutation_projects(cur, body, user):
    """Resolve actual before/after scope without acquiring child locks."""
    from .postgres_mutations import (
        _canonical_entity_parts,
        _cell_state_identity,
        _descriptor_field_key,
    )

    if body.entity_type in {"project_master", "project_profile"}:
        return {body.entity_id}
    if body.entity_type == "project_budget_version":
        from .postgres_mutations import _canonical_project_id

        projects = {_canonical_project_id(body)}
        if body.operation == "rename" and body.payload.get("new_project_id"):
            projects.add(str(body.payload["new_project_id"]).strip())
        return projects
    if body.entity_type == "custom_cell_value":
        from .postgres_mutations import _custom_cell_project_id

        project_id = _custom_cell_project_id(body)
        return {project_id} if project_id else set()
    if body.entity_type in {"contract_ledger", "contract_ledger_line"}:
        from .contract_edit_history import contract_project_scope

        return await contract_project_scope(cur, body, user)
    if body.entity_type == "contract_row_override":
        await cur.execute("select recognized_project_id as project_id from business_flow_projection_leaf_rows where org_id=%s and row_id=%s "
                          "union select recognized_project_id from split_rows where org_id=%s and row_id=%s",
                          (user.org_id, body.entity_id, user.org_id, body.entity_id))
        return {str(row["project_id"]) for row in await cur.fetchall() if row["project_id"]} | {str(body.payload.get("project_id") or "")}
    if body.entity_type not in {"financial_ledger", "off_process_cost", "off_process_payment",
                                "cell_state", "vendor_resolution_override",
                                "cost_code_override", "project_cost_override", "split_row"}:
        return set()

    async def projects():
        if body.entity_type == "split_row":
            if body.operation in {"delete", "restore"}:
                from .split_structure import split_subtree, split_subtree_projects

                rows = await split_subtree(cur, body.entity_id, org_id=user.org_id)
                return await split_subtree_projects(cur, rows, org_id=user.org_id)
            row_ids = [body.entity_id]
            if body.operation == "insert" and body.payload.get("parent_row_id"):
                row_ids.append(str(body.payload["parent_row_id"]))
            await cur.execute(
                """select recognized_project_id as project_id from split_rows where org_id=%s and row_id=any(%s::text[])
                union select recognized_project_id from business_flow_projection_leaf_rows
                where org_id=%s and row_id=any(%s::text[])""",
                (user.org_id, row_ids, user.org_id, row_ids),
            )
            result = {str(row["project_id"]) for row in await cur.fetchall() if row["project_id"]}
            if body.operation == "insert" and body.payload.get("parent_row_id"):
                from .split_structure import split_subtree, split_subtree_projects

                parent_rows = await split_subtree(cur, str(body.payload["parent_row_id"]), org_id=user.org_id)
                result.update(await split_subtree_projects(cur, parent_rows, org_id=user.org_id))
            if body.operation == "insert" and not body.payload.get("parent_row_id"):
                await cur.execute("""select recognized_project_id as project_id from split_rows where org_id=%s and record_id=%s
                    union select recognized_project_id from business_flow_projection_leaf_rows where org_id=%s and record_id=%s""",
                    (user.org_id, int(body.payload.get("record_id") or -1), user.org_id, int(body.payload.get("record_id") or -1)))
                result.update(str(row["project_id"]) for row in await cur.fetchall() if row["project_id"])
            if body.payload.get("recognized_project_id"):
                result.add(str(body.payload["recognized_project_id"]))
            if _descriptor_field_key(body) == "recognized_project_name":
                await cur.execute(
                    """select project_id from cloud_project_master where org_id=%s
                    and lower(btrim(project_name))=lower(btrim(%s)) and coalesce(is_deleted,0)=0""",
                    (user.org_id, str(body.payload.get("new_value") or "")),
                )
                result.update(str(row["project_id"]) for row in await cur.fetchall())
            return result
        if body.entity_type == "cost_code_override":
            project_id, _, _ = _canonical_entity_parts(
                body, "project_id", "cost_code", "field_key", require_payload_keys=True,
            )
            return {project_id}
        if body.entity_type == "project_cost_override":
            return {_canonical_entity_parts(body, "project_id", "field_key")[0]}
        if body.entity_type == "off_process_cost":
            await cur.execute(
                "select project_id from cloud_off_process_cost where org_id=%s and id=%s",
                (user.org_id, body.entity_id),
            )
            result = {str(row["project_id"]) for row in await cur.fetchall()}
            if body.payload.get("project_id"):
                result.add(str(body.payload["project_id"]))
            if _descriptor_field_key(body) == "project_id" and body.payload.get("new_value"):
                result.add(str(body.payload["new_value"]))
            return result
        if body.entity_type == "off_process_payment":
            if body.operation == "upsert":
                await cur.execute(
                    "select project_id from cloud_off_process_cost where org_id=%s and off_process_cost_id=%s",
                    (user.org_id, body.payload.get("off_process_cost_id")),
                )
            else:
                await cur.execute(
                    """select parent.project_id from cloud_off_process_payments payment
                    join cloud_off_process_cost parent on parent.org_id=payment.org_id
                      and parent.off_process_cost_id=payment.off_process_cost_id
                    where payment.org_id=%s and payment.payment_id=%s""",
                    (user.org_id, body.entity_id),
                )
            return {str(row["project_id"]) for row in await cur.fetchall()}
        if body.entity_type in {"cell_state", "vendor_resolution_override"}:
            record_id = (_cell_state_identity(body)[0] if body.entity_type == "cell_state"
                         else int(body.entity_id))
            await cur.execute(
                """select distinct recognized_project_id as project_id from business_flow_projection_leaf_rows
                where org_id=%s and record_id=%s and is_leaf
                union select recognized_project_id from split_rows where org_id=%s and record_id=%s
                  and coalesce(is_deleted,0)=0""", (user.org_id, record_id, user.org_id, record_id),
            )
            return {str(row["project_id"]) for row in await cur.fetchall() if row["project_id"]}
        return {str(body.payload.get("project_id") or body.entity_id or "")}

    return await projects()


async def lock_accounting_mutation_scope(cur, body, user):
    await lock_accounting_mutation_scopes(cur, (body,), user)


async def lock_accounting_mutation_scopes(cur, bodies, user, *, extra_project_ids=(), allow_deleted_projects=()):
    """Acquire projects, columns/parents, sources and split records in order."""
    from .dependency_scopes import lock_mutation_scope
    from .postgres_mutations import _cell_state_identity, _require_project

    bodies = tuple(bodies)
    await lock_mutation_scope(cur, bodies, user, extra_project_ids=extra_project_ids)

    kinds = {body.entity_type for body in bodies}
    if "vendor_master" in kinds:
        from .supplier_master import lock_supplier_master

        await lock_supplier_master(cur)
    if kinds & {"cost_code_dict", "project_mapping", "project_master"}:
        from .cost_code_projection_jobs import lock_cost_code_dictionary

        await lock_cost_code_dictionary(cur)
    for kind in sorted(kinds & {"vendor_master"}):
        await cur.execute("select pg_advisory_xact_lock(hashtextextended(%s,0))",
                          (f"costflow-master:{user.org_id}:{kind}",))

    scopes = [await accounting_mutation_projects(cur, body, user) for body in bodies]
    master_projects = {body.entity_id: body for body in bodies if body.entity_type == "project_master"}
    for project_id in sorted(set(extra_project_ids).union(*scopes)):
        master = master_projects.get(project_id)
        try:
            await _require_project(cur, project_id, user,
                                   allow_deleted=master is not None or project_id in allow_deleted_projects)
        except MutationRejected as error:
            if not (master and master.operation == "upsert" and error.status_code == 404
                    and (master.expected_revision if master.expected_revision is not None else master.base_revision) == 0):
                raise
    for body, scope in zip(bodies, scopes, strict=True):
        if await accounting_mutation_projects(cur, body, user) != scope:
            raise MutationRejected(409, "project_scope_changed", "project changed; refresh and retry")
    from .custom_column_history import lock_custom_columns

    await lock_custom_columns(cur, bodies, user)
    from .contract_edit_history import lock_contract_parents

    await lock_contract_parents(cur, bodies, user)
    split_ids = [body.entity_id for body in bodies if body.entity_type in {"split_row", "contract_row_override"}]
    split_ids.extend(str(body.payload["parent_row_id"]) for body in bodies
                     if body.entity_type == "split_row" and body.operation == "insert" and body.payload.get("parent_row_id"))
    source_record_ids = [(_cell_state_identity(body)[0] if body.entity_type == "cell_state" else int(body.entity_id))
                         for body in bodies if body.entity_type in {"cell_state", "vendor_resolution_override"}]
    source_record_ids.extend(int(body.payload["record_id"]) for body in bodies
                             if body.entity_type == "split_row" and body.operation == "insert" and body.payload.get("record_id"))
    if split_ids or source_record_ids:
        # Source import locks sources before manual inputs. Acquire this shared
        # source guard before revisions, split/cell rows or record serialization.
        await cur.execute(
            """select source.source_key,source.record_key from source_transactions source
            where source.org_id=%s and (exists(select 1 from business_flow_projection_leaf_rows leaf
              where leaf.org_id=source.org_id and leaf.source_key=source.source_key
                and leaf.record_key=source.record_key
                and (leaf.row_id=any(%s::text[]) or leaf.record_id=any(%s::bigint[])))
              or exists(select 1 from split_rows target join split_rows input
                on input.org_id=target.org_id and input.record_id=target.record_id
                where target.org_id=source.org_id and input.record_key=source.record_key
                  and (target.row_id=any(%s::text[]) or target.record_id=any(%s::bigint[]))))
            order by source.source_key,source.record_key for share""", (user.org_id, split_ids, source_record_ids, split_ids, source_record_ids),
        )
        await cur.fetchall()
    if split_ids or source_record_ids:
        # First edit materializes siblings. Serialize the record before any row
        # lock so edits of two siblings cannot hold opposite tree/row locks.
        await cur.execute(
            """select record_id from split_rows where org_id=%s and row_id=any(%s::text[])
            union select record_id from business_flow_projection_leaf_rows where org_id=%s and row_id=any(%s::text[])""",
            (user.org_id, split_ids, user.org_id, split_ids),
        )
        record_ids = sorted({int(row["record_id"]) for row in await cur.fetchall()})
        record_ids = sorted(set(record_ids) | set(source_record_ids) | {int(body.payload["record_id"]) for body in bodies
                            if body.entity_type == "split_row" and body.payload.get("record_id")})
        # All writers enter here before child locks. Fixed buckets retain the
        # same-record fence without one SQL round trip/PG lock per pasted row.
        buckets = sorted({record_id % 256 for record_id in record_ids})
        await cur.execute("select pg_advisory_xact_lock(hashtextextended(%s || bucket::text,0)) "
                          "from (select unnest(%s::integer[]) bucket order by bucket offset 0) ordered",
                          (f"costflow-split:{user.org_id}:", buckets))
        await cur.fetchall()
        # Parentage can change while waiting for record serialization. Never
        # acquire a newly discovered project lock after taking the record lock.
        for body, scope in zip(bodies, scopes, strict=True):
            if body.entity_type in {"split_row", "contract_row_override", "cell_state", "vendor_resolution_override"} and await accounting_mutation_projects(cur, body, user) != scope:
                raise MutationRejected(409, "project_scope_changed", "split project scope changed; refresh and retry")
    return scopes


async def _context(cur, request, user, *, committing):
    from .dependency_scopes import acquire_scope, mutation_scope
    from .postgres_mutations import _require_project

    project_id = str(request.get("project_id") or "").strip()
    if user.org_id != "local":
        raise MutationRejected(403, "ledger_org_denied", "organization is unavailable")
    if committing:
        # Rare bulk accounting must see one stable source generation, including
        # absence checks. Readers remain unblocked; concurrent source writers
        # retry on the short lock deadline rather than racing phantom flows.
        await cur.execute("set local lock_timeout='2s'")
    body = MutationDryRunRequest(operation="upsert", entity_type="financial_ledger", entity_id=project_id,
                                 client_mutation_id="ledger-input-read", payload=request)
    scope = await mutation_scope(cur, (body,), user)
    guard = await acquire_scope(cur, scope, write=committing)
    await _require_project(cur, project_id, user, lock=committing)
    candidate_validated = False
    candidates = None
    ledger = await read_ledger(cur, project_id, org_id=user.org_id)
    if request.get("payment_edit_protocol") == 1 and request.get("base_ledger_revision", 0) != int(ledger.get("revision") or 0):
        raise MutationRejected(409, "ledger_version_stale", "A newer payment review exists; reopen before editing")
    if (ledger.get("import_context") or {}).get("payment_adjustments") and request.get("payment_edit_protocol") != 1:
        raise MutationRejected(409, "ledger_decisions_not_supported", "This ledger contains protected payment changes")
    if (ledger.get("import_context") or {}).get("decision_protocol") and not request.get("decision_protocol"):
        raise MutationRejected(409, "ledger_decisions_not_supported", "This ledger contains versioned decisions; use a compatible client")
    if request.get("candidate_revision") or request.get("decision_protocol"):
        from .financial_ledger_candidates import build_candidates, read_candidate_inputs

        candidate_request = {**request, "previous_lines": ledger.get("ledger_lines") or []} if request.get("decision_protocol") else request
        if request.get("payment_edit_protocol") == 1:
            from costflow.services.financial_ledger_adjustments import bind_published_review

            candidate_request = bind_published_review(request, ledger)
            candidate_request.pop("adjusted_lines", None)
        candidates = await _accounting_cpu(build_candidates, await read_candidate_inputs(cur, candidate_request, user))
        if not request.get("decision_protocol") and request["candidate_revision"] != candidates["candidate_revision"]:
            raise MutationRejected(409, "ledger_candidates_changed", "ledger candidates changed; reopen and review")
        allowed_candidates = {group["group_id"] for group in candidates["groups"]}
        if any(value != "no_match" and value not in allowed_candidates
               for value in (request.get("decisions") or {}).values()):
            raise MutationRejected(409, "ledger_candidates_changed", "selected candidate is outside the verified scope")
        candidate_validated = True
    if not (await ledger_flow_input_coverage(cur, scope))["complete"]:
        raise MutationRejected(409, "ledger_projection_pending", "source projections are updating")
    rows, vendors = await _load_flow_comparison_inputs(cur, org_id=user.org_id, scope=scope)
    alias_rows = await _load_alias_rows(cur, org_id=user.org_id, ledger_project_ids=scope.project_ids)
    await cur.execute(
        """select link.*,cost.revision as current_cost_revision,cost.is_deleted as cost_deleted,
        cost.off_process_cost_id,cost.amount,cost.cost_code,cost.payee,cost.pay_date,
        cost.cost_item,cost.cost_desc,cost.vendor_id,cost.include_in_dynamic,cost.raw_json,
        payment.revision as current_payment_revision,payment.is_deleted as payment_deleted,
        payment.amount as payment_amount,payment.paid_at,
        exists(select 1 from cloud_off_process_payments extra
          where extra.org_id=cost.org_id and extra.off_process_cost_id=cost.off_process_cost_id
            and extra.payment_id<>link.payment_id and coalesce(extra.is_deleted,0)=0
            and not exists(select 1 from business_financial_ledger_links owned
              where owned.org_id=extra.org_id and owned.project_id=link.project_id
                and owned.payment_id=extra.payment_id and owned.cost_id=link.cost_id and not owned.retired)) as extra_payment
        from business_financial_ledger_links link
        left join cloud_off_process_cost cost on cost.org_id=link.org_id and cost.id=link.cost_id
        left join cloud_off_process_payments payment on payment.org_id=link.org_id and payment.payment_id=link.payment_id
        where link.org_id=%s and link.project_id=%s order by link.line_id"""
        + (" for update of link" if committing else ""), (user.org_id, project_id),
    )
    links = {row["line_id"]: dict(row) for row in await cur.fetchall()}
    await cur.execute(
        """select flag.*,cell.revision as current_revision,cell.is_deleted,cell.value
        from business_financial_ledger_flags flag left join cell_state cell
          on cell.org_id=flag.org_id and cell.record_id=flag.record_id and cell.column='include_in_dynamic'
        where flag.org_id=%s and flag.project_id=%s order by flag.record_id"""
        + (" for update of flag" if committing else ""), (user.org_id, project_id),
    )
    flags = {row["record_id"]: dict(row) for row in await cur.fetchall()}
    await cur.execute(
        "select code,description,desc_zh,scope_en,scope_zh,level,sort_index,revision "
        "from cloud_cost_code_dict where org_id=%s and coalesce(is_deleted,0)=0 order by code",
        (user.org_id,),
    )
    dictionary = [dict(row) for row in await cur.fetchall()]
    extra_context = {}
    if request.get("decision_protocol"):
        from .ledger_decision_accounting import load_decision_inputs

        extra_context = await load_decision_inputs(cur, project_id, candidates, user, request)
    return {"rows": rows, "vendors": vendors, "dictionary": dictionary, **extra_context,
            "candidates": candidates,
            "ledger": ledger, "links": links, "flags": flags, "dependency_guard": guard,
            "alias_rows": alias_rows, "candidate_validated": candidate_validated}


async def load_flow_comparison_context(cur, *, org_id, scope=None, ledger_project_ids=None):
    """One bounded Flow generation shared by accounting and background checks."""
    with _accounting_capacity():
        rows, vendors = await _load_flow_comparison_inputs(cur, org_id=org_id, scope=scope)
        alias_rows = await _load_alias_rows(cur, org_id=org_id, ledger_project_ids=ledger_project_ids)
        return await _accounting_cpu(_flow_comparison_context, rows, vendors, alias_rows)


async def ledger_flow_input_coverage(cur, scope, *, ledger_project_ids=None):
    """Validate exactly the candidate records protected by the caller's scope."""
    from .analysis_projections import _ANALYSIS_INPUT_ROW_LIMIT
    from .postgres_read_models import PostgresReadModelProvider
    from .project_analysis_outputs import _build_with_transaction_reader
    from .read_models import ReadModelUnavailable

    await cur.execute(
        """select source.source_key,source.record_key from source_transactions source
        where source.org_id=%s and (%s or btrim(coalesce(source.request_no,''))=any(%s::text[])
          or (%s and source.source_key='ramp') or exists(
            select 1 from business_flow_projection_leaf_rows leaf where leaf.org_id=source.org_id
              and leaf.source_key=source.source_key and leaf.record_key=source.record_key and leaf.is_leaf
              and leaf.recognized_project_id=any(%s::text[])))
          and (coalesce(source.is_deleted,0)=0 or exists(
            select 1 from business_flow_projection_leaf_rows leaf where leaf.org_id=source.org_id
              and leaf.source_key=source.source_key and leaf.record_key=source.record_key and leaf.is_leaf))
        order by source.source_key,source.record_key limit %s""",
        (scope.org_id, scope.global_write, list(scope.flow_numbers), scope.ramp,
         list(scope.project_ids), _ANALYSIS_INPUT_ROW_LIMIT + 1),
    )
    records = tuple((row["source_key"], row["record_key"]) for row in await cur.fetchall())
    if len(records) > _ANALYSIS_INPUT_ROW_LIMIT:
        raise ReadModelUnavailable("ledger Flow coverage exceeds the bounded analysis input")
    return await _build_with_transaction_reader(cur, lambda fetchall:
        PostgresReadModelProvider("", org_id=scope.org_id, query_runner=fetchall,
                                 query_runner_trust_jsonb=True).project_input_coverage(
                                     project_ids=scope.project_ids, source_records=records,
                                     ledger_project_ids=scope.project_ids if ledger_project_ids is None else tuple(ledger_project_ids)))


async def _load_flow_comparison_inputs(cur, *, org_id, scope=None, candidate_scope=None):
    """Copy query results on the owning event loop; never pass a DB object out."""
    from .analysis_projections import _ANALYSIS_INPUT_ROW_LIMIT
    from .leaf_cell_overrides import leaf_override_sql
    from .read_models import ReadModelUnavailable

    effective = p1_effective_in_dynamic_sql(source_alias="source", cell_alias="cell")
    effective = leaf_override_sql("include_in_dynamic", f"case when {effective} then 'yes' else 'no' end")
    vendor_name = leaf_override_sql("recognized_vendor_name", recognized_vendor_caption_sql())
    vendor_id = leaf_override_sql("recognized_vendor_id", "coalesce(vendor.recognized_vendor_id,'')")
    predicate = """(%s or leaf.recognized_project_id=any(%s::text[])
          or btrim(coalesce(source.request_no,''))=any(%s::text[]) or (%s and source.source_key='ramp'))"""
    params = (scope is None or scope.global_write, list(scope.project_ids) if scope else [],
              list(scope.flow_numbers) if scope else [], scope.ramp if scope else False)
    extra = ""
    if candidate_scope is not None:
        project, visible, numbers, amounts = candidate_scope
        # Only the current project's full leaves and necessary visible foreign
        # candidates cross the DB boundary. SQL may inspect indexes/aggregates;
        # it never constructs an organization FLOW payload.
        predicate = """leaf.recognized_project_id=any(%s::text[]) and (
          leaf.recognized_project_id=%s or (
            btrim(coalesce(source.request_no,''))=any(%s::text[]) and not exists(
              select 1 from business_flow_projection_leaf_rows local_leaf
              join source_transactions local_source on local_source.org_id=local_leaf.org_id
                and local_source.source_key=local_leaf.source_key and local_source.record_key=local_leaf.record_key
              where local_leaf.org_id=leaf.org_id and local_leaf.is_leaf
                and local_leaf.recognized_project_id=%s and coalesce(local_source.is_deleted,0)=0
                and btrim(coalesce(local_source.request_no,''))=btrim(coalesce(source.request_no,''))))
          or (source.source_key='ramp' and (select sum(case
              when abs(ramp_leaf.split_amount*100-trunc(ramp_leaf.split_amount*100))=0.5
                then (trunc(ramp_leaf.split_amount*100)
                  +mod(abs(trunc(ramp_leaf.split_amount*100)),2)*sign(ramp_leaf.split_amount))/100
              else round(ramp_leaf.split_amount::numeric,2) end)
              from business_flow_projection_leaf_rows ramp_leaf
              where ramp_leaf.org_id=leaf.org_id and ramp_leaf.is_leaf
                and ramp_leaf.source_key=leaf.source_key and ramp_leaf.record_key=leaf.record_key
                and ramp_leaf.recognized_project_id=leaf.recognized_project_id)=any(%s::numeric[])))"""
        params = (list(visible), project, list(numbers), project, list(amounts))
        # Expose a protection bit, never identities of unauthorized siblings.
        extra = """,source.amount as source_amount,source.source_batch_id,leaf.recognized_cost_code,
            exists(select 1 from business_flow_projection_leaf_rows sibling
            where sibling.org_id=leaf.org_id and sibling.is_leaf and sibling.source_key=leaf.source_key
              and sibling.record_key=leaf.record_key
              and sibling.recognized_project_id is distinct from leaf.recognized_project_id) as shared_record"""
    await cur.execute(
        f"""select leaf.row_id,leaf.record_id,leaf.record_key,leaf.source_key,
        leaf.recognized_project_id,leaf.recognized_project_name,leaf.split_amount,
        source.request_no,source.payee,
        {vendor_name} as recognized_vendor_name,
        {vendor_id} as recognized_vendor_id,
        {effective} as include_in_dynamic,
        coalesce(manual.revision,0) as manual_revision,
        leaf.output_revision,coalesce(cell.revision,0) as flag_revision,
        coalesce(vendor.flow_output_revision,0) as vendor_revision,
        vendor.raw_payee as vendor_raw_payee,vendor.source_batch_id as vendor_source_batch_id,
        vendor.recognition_schema_version as vendor_schema_version{extra}
        from business_flow_projection_leaf_rows leaf
        join source_transactions source on source.org_id=leaf.org_id
          and source.source_key=leaf.source_key and source.record_key=leaf.record_key
          and coalesce(source.is_deleted,0)=0
        left join business_vendor_resolution_rows vendor on vendor.org_id=leaf.org_id
          and vendor.source_key=leaf.source_key and vendor.record_key=leaf.record_key
        left join cell_state cell on cell.org_id=leaf.org_id and cell.record_id=leaf.record_id
          and cell.column='include_in_dynamic' and coalesce(cell.is_deleted,0)=0
        left join split_rows manual on manual.org_id=leaf.org_id and manual.row_id=leaf.row_id
          and coalesce(manual.is_deleted,0)=0
        where leaf.org_id=%s and leaf.is_leaf and ({predicate})
        order by leaf.source_key,leaf.record_key,leaf.row_id limit %s""",
        (org_id, *params, _ANALYSIS_INPUT_ROW_LIMIT + 1),
    )
    rows = [dict(row) for row in await cur.fetchall()]
    if len(rows) > _ANALYSIS_INPUT_ROW_LIMIT:
        raise ReadModelUnavailable("ledger Flow comparison exceeds the bounded analysis input")
    vendor_filter = " and vendor_id=any(%s::text[])" if candidate_scope is not None else ""
    vendor_params = (sorted({row["recognized_vendor_id"] for row in rows if row["recognized_vendor_id"]}),) if candidate_scope is not None else ()
    await cur.execute(
        "select vendor_id,vendor_name from cloud_vendor_master where org_id=%s and coalesce(is_deleted,0)=0"
        + vendor_filter + " order by vendor_id limit %s", (org_id, *vendor_params, _ANALYSIS_INPUT_ROW_LIMIT + 1),
    )
    vendors = [dict(row) for row in await cur.fetchall()]
    if len(vendors) > _ANALYSIS_INPUT_ROW_LIMIT:
        raise ReadModelUnavailable("ledger recipients exceed the bounded analysis input")
    return rows, vendors


async def _load_alias_rows(cur, *, org_id, ledger_project_ids=None):
    from .analysis_projections import _ANALYSIS_INPUT_ROW_LIMIT
    from .ledger_candidate_dependencies import preserves_vendor_binding, read_candidate_job_state
    from .project_analysis_outputs import _build_with_transaction_reader
    from .read_models import ReadModelUnavailable
    from .vendor_supplier_jobs import VENDOR_RECOGNITION_SCHEMA_VERSION, _text

    # Alias uniqueness is organization-wide. Keep this small identity read
    # independent from the much larger split/financial rows; alias writers use
    # the exclusive master gate, so scoped accounting sees one alias generation.
    await cur.execute(f"""select distinct source.source_key,source.record_key,
        source.payee as source_payee,vendor.raw_payee as payee,
        {recognized_vendor_caption_sql("vendor.raw_payee")} as recognized_vendor_name,
        coalesce(vendor.recognized_vendor_id,'') as recognized_vendor_id,
        vendor.flow_output_revision as vendor_revision,generation.leaf_revision
        from source_transactions source join business_vendor_resolution_rows vendor
          on vendor.org_id=source.org_id and vendor.source_key=source.source_key and vendor.record_key=source.record_key
        join lateral (select max(leaf.output_revision) as leaf_revision
          from business_flow_projection_leaf_rows leaf where leaf.org_id=source.org_id
            and leaf.source_key=source.source_key and leaf.record_key=source.record_key and leaf.is_leaf
          having bool_and(leaf.source_batch_id is not distinct from source.source_batch_id)) generation
          on generation.leaf_revision is not null
        where source.org_id=%s and coalesce(source.is_deleted,0)=0
          and vendor.source_batch_id is not distinct from source.source_batch_id
          and vendor.recognition_schema_version=%s and vendor.effective_match_key is not null limit %s""",
        (org_id, VENDOR_RECOGNITION_SCHEMA_VERSION, _ANALYSIS_INPUT_ROW_LIMIT + 1))
    rows = [dict(row) for row in await cur.fetchall()]
    if len(rows) > _ANALYSIS_INPUT_ROW_LIMIT:
        raise ReadModelUnavailable("ledger alias input exceeds the bounded input capacity")
    deferred = {(row["source_key"], row["record_key"]) for row in rows
                if row["vendor_revision"] != row["leaf_revision"] and row["payee"] == _text(row["source_payee"])}
    states = (await _build_with_transaction_reader(cur, lambda fetchall:
        read_candidate_job_state(fetchall, org_id=org_id, source_records=deferred,
                                 ledger_project_ids=ledger_project_ids))
        if deferred and ledger_project_ids is not None else {})
    aliases = {}
    for row in rows:
        # Match the producer's Python whitespace rules, including Excel tabs,
        # newlines and non-breaking spaces; never normalize the source itself.
        if row["payee"] == _text(row["source_payee"]) and (row["vendor_revision"] == row["leaf_revision"]
            or preserves_vendor_binding(states.get((row["source_key"], row["record_key"])),
                                        vendor_revision=row["vendor_revision"], leaf_revision=row["leaf_revision"])):
            alias = {key: row[key] for key in ("payee", "recognized_vendor_name", "recognized_vendor_id")}
            identity = (alias["payee"], alias["recognized_vendor_name"], alias["recognized_vendor_id"])
            aliases[identity] = alias
    return list(aliases.values())


def _flow_comparison_context(rows, vendors, alias_rows=None):
    groups = group_flow_leaves(rows)
    confirmed_names, source_aliases = defaultdict(set), defaultdict(set)
    for row in rows if alias_rows is None else alias_rows:
        if row["recognized_vendor_id"]:
            for names, name in ((confirmed_names, row["recognized_vendor_name"]), (source_aliases, row["payee"])):
                if normalize_payee(name):
                    names[normalize_payee(name)].add(row["recognized_vendor_id"])
    for row in vendors:
        if normalize_payee(row["vendor_name"]):
            confirmed_names[normalize_payee(row["vendor_name"])].add(row["vendor_id"])
    # A split's raw parent payee is not a renaming of its manually confirmed
    # recipient. Exact confirmed names retain their identity; only other raw
    # names may be inferred as aliases. Duplicate confirmed names stay ambiguous.
    alias_candidates = {**source_aliases, **confirmed_names}
    aliases = {key: next(iter(values)) for key, values in alias_candidates.items() if len(values) == 1}
    return rows, groups, aliases


def _protected(link):
    return bool(link and (
        link.get("extra_payment")
        or link.get("current_cost_revision") != link.get("applied_cost_revision")
        or link.get("current_payment_revision") != link.get("applied_payment_revision")
        or (link.get("cost_deleted") and not link.get("retired"))
        or (link.get("payment_deleted") and not link.get("retired"))
    ))


def accounting_amounts(changes, context, lines):
    """Cost impact counts authoritative parents once, never their payment children."""
    from costflow.services.financial_ledger import money

    zero = Decimal("0.00")
    payments = sum((line.cost for line in lines if line.cost > 0), zero)
    refunds = -sum((line.cost for line in lines if line.cost < 0), zero)
    created = updated = retired = zero
    included_ids = set()
    for change in changes:
        if change["kind"] == "include_flow":
            included_ids.add(change["record_id"])
            continue
        link = context["links"].get(change["line_id"]) or {}
        present = bool(link.get("cost_id") and not link.get("retired") and not link.get("cost_deleted"))
        before = money(link["amount"]) if present else zero
        if change["kind"] == "retire_cost":
            retired += before
        elif present:
            updated += money(change["amount"]) - before
        else:
            created += money(change["amount"])
    leaves = {row["row_id"]: money(row["split_amount"]) for row in context["rows"]
              if int(row["record_id"]) in included_ids}
    included = sum(leaves.values(), zero)
    return {key: f"{value:.2f}" for key, value in {
        "payments": payments, "refunds": refunds, "ledger_net": payments - refunds,
        "created_cost": created, "updated_cost_delta": updated, "retired_cost": retired,
        "included_flow_cost": included, "detail_amount_delta": created + updated - retired + included,
    }.items()}


def _reject_private_decisions(request):
    payment_protocol = request.get("payment_edit_protocol")
    if ((payment_protocol is not None and (type(payment_protocol) is not int or payment_protocol != 1))
            or (request.get("payment_changes") or request.get("private_base")) and payment_protocol != 1):
        raise MutationRejected(409, "ledger_decisions_not_supported", "Unsupported payment change protocol")
    legacy = request.get("decisions") or {}
    protocol = request.get("decision_protocol")
    if (protocol and protocol != "ledger_decisions.v1") or (request.get("match_decisions") and not protocol) or not isinstance(legacy, dict) or any(
            not isinstance(value, str) for value in legacy.values()):
        raise MutationRejected(409, "ledger_decisions_not_supported",
            "This decision protocol is unsupported; retain the draft and review with a compatible server")
    if protocol:
        if legacy:
            raise MutationRejected(409, "ledger_decisions_invalid", "Reconfirm legacy choices as versioned decisions")
        values = request.get("match_decisions")
        if (not isinstance(values, list) or (not values and request.get("payment_edit_protocol") != 1) or any(not isinstance(d, dict)
                or d.get("status") != "confirmed" or not isinstance(d.get("line_ids"), list)
                or not isinstance(d.get("leaf_ids"), list)
                or not isinstance(d.get("decision_id"), str)
                or not isinstance(d.get("allocations"), list)
                or any(not isinstance(a, dict) for a in d["allocations"])
                or not isinstance(d.get("expected_leaf_revisions"), dict)
                or any(not isinstance(v, dict) for v in d["expected_leaf_revisions"].values())
                or any(not isinstance(i, str) for i in (*d["line_ids"], *d["leaf_ids"])) for d in values)):
            raise MutationRejected(400, "ledger_decisions_invalid", "Versioned confirmed decisions are required")


async def prepare_accounting(cur, request, user: UserContext, *, committing=False):
    from .currency import BASE_CURRENCY

    _reject_private_decisions(request)
    if request.get("currency") != BASE_CURRENCY or request.get("currency_confirmed") is not True:
        raise MutationRejected(400, "ledger_currency_required", "Confirm that every ledger amount is USD; other currencies are unsupported")
    if request.get("rule_version") != RULE_VERSION:
        raise MutationRejected(409, "ledger_rules_changed", "ledger comparison rules changed")
    with _accounting_capacity():
        incoming = await _accounting_cpu(_lines, request.get("lines"))
        context = await _context(cur, request, user, committing=committing)
        return await _accounting_cpu(_prepare_accounting, request, context, incoming)


async def prepare_repository_accounting(repository, request, user):
    """Release the read transaction before the bounded pure calculation."""
    from .currency import BASE_CURRENCY

    _reject_private_decisions(request)
    if request.get("currency") != BASE_CURRENCY or request.get("currency_confirmed") is not True:
        raise MutationRejected(400, "ledger_currency_required", "Confirm that every ledger amount is USD; other currencies are unsupported")
    if request.get("rule_version") != RULE_VERSION:
        raise MutationRejected(409, "ledger_rules_changed", "ledger comparison rules changed")
    with _accounting_capacity():
        incoming = await _accounting_cpu(_lines, request.get("lines"))
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                context = await _context(cur, request, user, committing=False)
        return await _accounting_cpu(_prepare_accounting, request, context, incoming)


def _prepare_accounting(request, context, incoming):
    """Calculate solely from copied authoritative inputs, without a connection."""
    from .currency import BASE_CURRENCY

    if request.get("payment_edit_protocol") == 1 or request.get("payment_changes"):
        from costflow.services.financial_ledger_adjustments import (
            bind_published_review,
            review_payments,
        )

        if request.get("base_ledger_revision", 0) != int(context["ledger"].get("revision") or 0):
            raise MutationRejected(409, "ledger_version_stale", "A newer payment review exists; reopen before editing")
        try:
            request = bind_published_review(request, context["ledger"])
            review = review_payments(request)
        except (ValueError, TypeError, KeyError) as error:
            raise MutationRejected(409, "ledger_payment_review_required", "Payment changes are stale or invalid; review again") from error
        if review.conflicts or review.merged.unresolved:
            raise MutationRejected(409, "ledger_payment_review_required", "Resolve each protected payment or missing-row conflict")
        _lines([asdict(line) for line in review.merged.effective])
        context = {**context, "payment_review": review}

    if request.get("decision_protocol"):
        from .ledger_decision_accounting import prepare_decision_accounting

        return prepare_decision_accounting(request, context, incoming)

    rows, groups, aliases = _flow_comparison_context(context["rows"], context["vendors"], context.get("alias_rows"))
    dictionary = context["dictionary"]
    index = CostCodeIndex([CostCodeEntry(**{key: value for key, value in row.items() if key != "revision"})
                           for row in dictionary])
    local_records = {(row["source_key"], row["record_key"]) for row in rows
                     if row["recognized_project_id"] == request["project_id"]}
    # Vendor output_revision is advanced for every record by copy-forward.
    # The rows instead carry the actual published identity and leaf binding;
    # External code-only edits also advance the manual row revision without
    # changing matching. Bind foreign rows to their published matching facts;
    # retain local OCC revisions because accounting may write those records.
    authority_rows = [row if (row["source_key"], row["record_key"]) in local_records else
                      {key: value for key, value in row.items()
                       if key not in {"output_revision", "vendor_revision", "manual_revision"}}
                      for row in rows]
    context = {**context, "groups": groups, "aliases": aliases, "index": index,
               "flow_hash": ledger_group_content_hash(groups),
               "authority_hash": _hash({"rows": authority_rows, "aliases": aliases, "dictionary": dictionary})}
    if any(line.vendor_id and context["aliases"].get(normalize_payee(line.payee)) != line.vendor_id
           for line in incoming):
        raise MutationRejected(400, "ledger_vendor_identity_invalid", "recipient identity is not authoritative")
    previous = _lines(context["ledger"].get("ledger_lines") or [])
    merged = (context["payment_review"].merged if "payment_review" in context else
        merge_ledger_lines(incoming, previous, mode=request.get("mode"), links=request.get("prior_links")))
    effective_lines = merged.effective if not merged.unresolved else incoming
    decisions = dict(request.get("decisions") or {})
    prior_links = request.get("prior_links") or {}
    decisions = {prior_links.get(key, key) if prior_links.get(key) != "new" else key: value
                 for key, value in decisions.items()}
    if decisions and not context.get("candidate_validated") and request.get("flow_content_hash") != context["flow_hash"]:
        # Persisted manual Ramp associations must be reviewed against the exact
        # server candidate generation, never carried through an unseen change.
        decisions = {}
        decision_version_changed = True
    else:
        decision_version_changed = False
    results = compare_ledger(
        effective_lines, context["groups"], project_id=request["project_id"],
        complete=True, aliases=context["aliases"], decisions=decisions,
    )
    groups_by_id = {group.group_id: group for group in context["groups"]}
    source_ids = {(row["source_key"], row["record_key"]): row["record_id"] for row in context["rows"]}
    def previously_excluded(result):
        for group_id in result.group_ids:
            group = groups_by_id[group_id]
            for record_key in group.record_keys:
                flag = context["flags"].get(source_ids[(group.source_key, record_key)])
                if flag and not flag["retired"] and flag["current_revision"] == flag["applied_revision"]:
                    return True
        return False
    results = tuple(replace(result, status=EXCLUDED) if result.status in {MATCHED, MISMATCH}
                    and previously_excluded(result) else result for result in results)
    by_line = {line_id: result for result in results for line_id in result.line_ids}
    changes, warnings, blocked = [], [], []
    if merged.unresolved:
        blocked.append({"reason": "prior_identity_required", "count": len(merged.unresolved)})
    if decision_version_changed:
        blocked.append({"reason": "candidate_version_changed", "count": len(request.get("decisions") or {})})
    pending = sum(result.status == PENDING for result in results)
    if pending:
        blocked.append({"reason": "matching_requires_confirmation", "count": pending})
    for line in effective_lines:
        result = by_line[line.line_id]
        link = context["links"].get(line.line_id)
        if _protected(link):
            warnings.append({"line_id": line.line_id, "reason": "manual_change_preserved"})
            if result.status in {MATCHED, MISMATCH, EXCLUDED} and not link.get("cost_deleted"):
                blocked.append({"line_id": line.line_id, "reason": "manual_cost_would_double_count"})
            continue
        if result.status in NEW_COST_STATUSES:
            if not line.payment_date:
                blocked.append({"line_id": line.line_id, "reason": "payment_date_required"})
                continue
            code, _, state = recognize_split_cost_code(
                line.raw_cost_code, " ".join((line.ledger_type, line.category, line.category2, line.other, line.other2)),
                context["index"],
            )
            if state not in {"confirmed", "suggested"}:
                code = line.raw_cost_code
                warnings.append({"line_id": line.line_id, "reason": "cost_code_unrecognized"})
            changes.append({"kind": "cost", "line_id": line.line_id, "cost_code": code,
                            "amount": str(line.cost), "status": result.status})
        elif link and link.get("cost_id") and not link.get("retired"):
            changes.append({"kind": "retire_cost", "line_id": line.line_id})
    for line_id in merged.retired_line_ids:
        link = context["links"].get(line_id)
        if _protected(link):
            warnings.append({"line_id": line_id, "reason": "manual_change_preserved"})
        elif link and not link.get("retired"):
            changes.append({"kind": "retire_cost", "line_id": line_id})
    by_group = {group.group_id: group for group in context["groups"]}
    by_record = {(row["source_key"], row["record_key"]): row for row in context["rows"]}
    active_record_ids = set()
    for result in results:
        if not result.line_ids or result.status == PENDING:
            continue
        for group_id in result.group_ids:
            group = by_group[group_id]
            if group.project_id != request["project_id"]:
                continue
            for record_key in group.record_keys:
                row = by_record[(group.source_key, record_key)]
                record_id = int(row["record_id"])
                active_record_ids.add(record_id)
                flag = context["flags"].get(record_id)
                if result.status == EXCLUDED and not group.included:
                    if flag and flag["current_revision"] != flag["applied_revision"]:
                        warnings.append({"record_id": record_id, "reason": "manual_dynamic_flag_preserved"})
                    else:
                        changes.append({"kind": "include_flow", "record_id": record_id,
                                        "source_key": group.source_key, "record_key": record_key})
    for record_id, flag in context["flags"].items():
        if not flag["retired"] and record_id not in active_record_ids:
            if flag["current_revision"] != flag["applied_revision"]:
                warnings.append({"record_id": record_id, "reason": "manual_dynamic_flag_preserved"})
            else:
                warnings.append({"record_id": record_id, "reason": "missing_payment_inclusion_preserved"})
    changes = list({_json(change): change for change in changes}.values())
    revision = int(context["ledger"].get("revision") or 0)
    normalized_request = {**request, "base_ledger_revision": revision,
                          "flow_content_hash": context["flow_hash"]}
    normalized_request.pop("preview_hash", None)
    amounts = accounting_amounts(changes, context, effective_lines)
    digest = _hash({"request": normalized_request, "changes": changes, "warnings": warnings,
                    "amounts": amounts,
                    "links": context["links"], "flags": context["flags"],
                    "authority_hash": context["authority_hash"],
                    "comparisons": [asdict(item) for item in results]})
    counts = Counter(change["kind"] for change in changes)
    summary = (
        f"项目 {request['project_id']} · {'完整导入' if request.get('mode') == 'complete' else '部分导入'}\n"
        f"有效流水 {len(effective_lines)} 行\n"
        f"新增或更新无流程成本 {counts['cost']} 行；撤回旧自动成本 {counts['retire_cost']} 行\n"
        f"恢复计入动态 {counts['include_flow']} 条流程\n"
        f"金额不一致 {sum(item.status == MISMATCH for item in results)} 组\n"
        f"保留人工操作或未识别科目提醒 {len(warnings)} 条；待处理 {len(blocked)} 项"
    )
    english = request.get("language") == "en"
    if english:
        summary = (
            f"Project {request['project_id']} · {request.get('mode')} import\n"
            f"Effective ledger rows: {len(effective_lines)}\n"
            f"Create/update off-process costs: {counts['cost']}; retire old automatic costs: {counts['retire_cost']}\n"
            f"Include previously excluded flows: {counts['include_flow']}\n"
            f"Amount differences: {sum(item.status == MISMATCH for item in results)}\n"
            f"Preserved edits/unrecognized codes: {len(warnings)}; review required: {len(blocked)}"
        )
    labels = (
        ("Payments", "Refunds", "Ledger net", "New costs", "Cost update delta", "Retired costs", "Included flow costs", "Cost detail amount delta")
        if english else ("付款", "退款", "流水净额", "新增成本", "更新成本净变化", "撤回旧成本", "恢复计入流程成本", "成本明细金额净变化")
    )
    summary += "\nUSD\n" + "\n".join(f"{label}: {Decimal(amount):,.2f}" for label, amount in zip(labels, amounts.values(), strict=True))
    summary += ("\nSubject totals apply the shared pending-cost and contract rules." if english
                else "\n科目汇总仍按统一的待发生成本与合同规则计算。")
    reasons = {
        "prior_identity_required": ("请确认新流水与上次导入行的对应关系", "Confirm the relationship to previously imported rows"),
        "candidate_version_changed": ("匹配候选已更新，请重新确认", "Candidates changed; confirm matches again"),
        "matching_requires_confirmation": ("匹配不唯一或收款单位不同，请在分析中确认", "Ambiguous match or different recipient; review in the analysis"),
        "payment_date_required": ("缺少支付日期，请补充源文件或修正列映射后重新导入", "Payment date missing; correct the source file or column mapping"),
        "manual_change_preserved": ("保留用户修改或删除，不自动覆盖或恢复", "Preserving the user's edits/deletion"),
        "manual_cost_would_double_count": ("已有人工修改成本与真实流程重复，请先核对并处理无流程成本", "An edited off-process cost overlaps a real flow; resolve that cost first"),
        "cost_code_unrecognized": ("科目代码未识别，保留原文，可在无流程成本中下拉修改", "Cost code unrecognized; raw text retained for correction in off-process costs"),
        "manual_dynamic_flag_preserved": ("保留用户修改的计入动态设置", "Preserving the user's inclusion setting"),
        "missing_payment_inclusion_preserved": ("新台账缺少对应付款，保留之前的计入动态设置，请核对", "Payment absent from the new ledger; keeping the previous inclusion setting for review"),
    }
    source_lines = {line.line_id: line for line in (*previous, *incoming)}
    for issue in [*blocked, *warnings]:
        line = source_lines.get(issue.get("line_id"))
        label = f"{line.sheet} / {line.row_number}: " if line else ""
        message = reasons[issue["reason"]][1 if english else 0]
        if issue.get("count"):
            message += f" ({issue['count']})"
        summary += "\n" + label + message
    public = {
        "revision": revision, "request": normalized_request, "preview_hash": digest,
        "summary": summary, "amounts": amounts, "currency": BASE_CURRENCY,
        "blocked": blocked, "warnings": warnings, "changes": changes,
        "previous_lines": [asdict(line) for line in previous],
        "groups": [{**asdict(group), "amount": str(group.amount)} for group in context["groups"]],
        "aliases": context["aliases"], "comparisons": json.loads(_json([asdict(item) for item in results])),
        "flow_content_hash": context["flow_hash"],
    }
    return public, context, merged, results


async def _sync_revision(cur, body, row, user):
    """Batch-owned child edits keep the ordinary row editor's OCC token current."""
    from psycopg.types.json import Jsonb

    await cur.execute(
        """insert into business_revisions(entity_key,revision,revision_scope,entity_type,entity_id,
        field_key,current_value,modified_by,modified_at,content_hash)
        values(%s,%s,%s,%s,%s,%s,%s,%s,now(),%s)
        on conflict(entity_key) do update set revision=excluded.revision,
          current_value=excluded.current_value,modified_by=excluded.modified_by,
          modified_at=excluded.modified_at,content_hash=excluded.content_hash,updated_at=now()""",
        (_entity_key(body), row["revision"], body.revision_scope, body.entity_type, body.entity_id,
         body.field_key or "", Jsonb(json.loads(_json(row))), user.user_id, _hash(row)),
    )


def _child_body(parent, entity_type, entity_id, payload, *, operation="upsert"):
    return MutationDryRunRequest(
        operation=operation, entity_type=entity_type, entity_id=entity_id,
        revision_scope="row", client_mutation_id=parent.client_mutation_id,
        payload=payload,
    )


async def _apply_cost(cur, parent, user, line, change, link, *, parent_line=None):
    from .postgres_mutations import (
        apply_off_process_cost_mutation,
        apply_off_process_payment_mutation,
    )

    project_id = parent.payload["project_id"]
    cost_id = str((link or {}).get("cost_id") or uuid.uuid5(
        uuid.NAMESPACE_URL, f"costflow:ledger:{user.org_id}:{project_id}:{line.line_id}",
    ))
    cost_line = parent_line or line
    desired = {"project_id": project_id, "cost_code": change["cost_code"],
               "amount": change["amount"], "cost_item": cost_line.ledger_type,
               "cost_desc": " ".join(value for value in (cost_line.category, cost_line.category2, cost_line.other, cost_line.other2) if value),
               "payee": cost_line.payee, "pay_date": cost_line.payment_date, "vendor_id": cost_line.vendor_id,
               "include_in_dynamic": "是", "source_window": "financial_ledger"}
    await cur.execute(
        "select project_name from cloud_project_master where org_id=%s and project_id=%s",
        (user.org_id, project_id),
    )
    desired["project_name"] = (await cur.fetchone())["project_name"]
    cost_body = _child_body(parent, "off_process_cost", cost_id, desired)
    unchanged = bool(link and not link["retired"] and not link["cost_deleted"] and all(
        str(link.get(key) or "") == str(desired[key] or "")
        for key in ("cost_code", "payee", "cost_item", "cost_desc", "vendor_id")
    ) and Decimal(str(link["amount"])) == Decimal(change["amount"])
        and str(link.get("pay_date") or "") == cost_line.payment_date
        and Decimal(str(link["payment_amount"])) == line.cost
        and str(link.get("paid_at") or "") == line.payment_date)
    if not unchanged:
        await apply_off_process_cost_mutation(cur, cost_body, user)
    await cur.execute("select * from cloud_off_process_cost where org_id=%s and id=%s for update",
                      (user.org_id, cost_id))
    cost = dict(await cur.fetchone())
    if not unchanged:
        await _sync_revision(cur, cost_body, cost, user)
    from costflow.services.off_process_cost import payment_id_for

    payment_key = "financial-ledger:" + line.line_id
    payment_id = payment_id_for(cost["off_process_cost_id"], payment_key)
    payment_body = _child_body(parent, "off_process_payment", payment_id, {
        "off_process_cost_id": str(cost["off_process_cost_id"]), "project_id": project_id,
        "idempotency_key": payment_key, "amount": str(line.cost),
        "paid_at": line.payment_date, "payee": line.payee,
        "source_window": "financial_ledger",
    })
    if not unchanged:
        await apply_off_process_payment_mutation(cur, payment_body, user)
    await cur.execute("select * from cloud_off_process_payments where org_id=%s and payment_id=%s",
                      (user.org_id, payment_id))
    payment = dict(await cur.fetchone())
    if not unchanged:
        await _sync_revision(cur, payment_body, payment, user)
    await cur.execute(
        """insert into business_financial_ledger_links(
          org_id,project_id,line_id,cost_id,payment_id,applied_cost_revision,applied_payment_revision)
        values(%s,%s,%s,%s,%s,%s,%s)
        on conflict(org_id,project_id,line_id) do update set
          cost_id=excluded.cost_id,payment_id=excluded.payment_id,
          applied_cost_revision=excluded.applied_cost_revision,
          applied_payment_revision=excluded.applied_payment_revision,
          retired=false,preservation_reason=''""",
        (user.org_id, project_id, line.line_id, cost_id, payment_id, cost["revision"], payment["revision"]),
    )
    return cost_id, not unchanged


async def _retire_cost(cur, parent, user, line_id, link, *, keep_parent=False):
    from .postgres_mutations import (
        apply_off_process_cost_mutation,
        apply_off_process_payment_mutation,
    )

    cost_body = _child_body(parent, "off_process_cost", link["cost_id"],
                            {"project_id": parent.payload["project_id"]}, operation="delete")
    if not keep_parent:
        await apply_off_process_cost_mutation(cur, cost_body, user)
    payment_body = _child_body(parent, "off_process_payment", str(link["payment_id"]),
                               {"project_id": parent.payload["project_id"]}, operation="delete")
    await apply_off_process_payment_mutation(cur, payment_body, user)
    await cur.execute("select * from cloud_off_process_cost where org_id=%s and id=%s",
                      (user.org_id, link["cost_id"]))
    cost = dict(await cur.fetchone())
    await cur.execute("select * from cloud_off_process_payments where org_id=%s and payment_id=%s",
                      (user.org_id, link["payment_id"]))
    payment = dict(await cur.fetchone())
    if not keep_parent:
        await _sync_revision(cur, cost_body, cost, user)
    await _sync_revision(cur, payment_body, payment, user)
    await cur.execute(
        """update business_financial_ledger_links set retired=true,
        applied_cost_revision=%s,applied_payment_revision=%s,preservation_reason=''
        where org_id=%s and project_id=%s and line_id=%s""",
        (cost["revision"], payment["revision"], user.org_id, parent.payload["project_id"], line_id),
    )


async def _apply_flag(cur, parent, user, change, previous):
    from psycopg.types.json import Jsonb

    from .postgres_mutations import apply_cell_state_mutation

    record_id = change["record_id"]
    await cur.execute(
        "select * from cell_state where org_id=%s and record_id=%s and \"column\"='include_in_dynamic' for update",
        (user.org_id, record_id),
    )
    current = dict(await cur.fetchone() or {})
    body = _child_body(parent, "cell_state", f"{record_id}:include_in_dynamic", {
        "record_id": record_id, "column": "include_in_dynamic", "new_value": "yes",
        "project_id": parent.payload["project_id"], "project_ids": [parent.payload["project_id"]],
    })
    before = previous["before_state"] if previous and not previous["retired"] else {
        "exists": bool(current), **{key: current.get(key) for key in ("value", "source", "is_user_modified", "is_deleted")},
    }
    await apply_cell_state_mutation(cur, body, user, provenance="financial_ledger")
    await cur.execute(
        """select revision from cell_state
        where org_id=%s and record_id=%s and "column"='include_in_dynamic'""",
        (user.org_id, record_id),
    )
    revision = (await cur.fetchone())["revision"]
    await cur.execute(
        """insert into business_financial_ledger_flags(
          org_id,project_id,record_id,source_key,record_key,before_state,applied_revision)
        values(%s,%s,%s,%s,%s,%s,%s)
        on conflict(org_id,project_id,record_id) do update set
          before_state=excluded.before_state,applied_revision=excluded.applied_revision,
          retired=false,preservation_reason=''""",
        (user.org_id, parent.payload["project_id"], record_id, change["source_key"],
         change["record_key"], Jsonb(before), revision),
    )
    await cur.execute(
        "select * from cell_state where org_id=%s and record_id=%s and \"column\"='include_in_dynamic'",
        (user.org_id, record_id),
    )
    current = dict(await cur.fetchone())
    await _sync_revision(cur, body, current, user)
    field_body = body.model_copy(update={"revision_scope": "field", "field_key": "include_in_dynamic"})
    await _sync_revision(cur, field_body, current, user)


async def apply_financial_ledger_mutation(cur, body, user, *, prepared=None):
    from psycopg.types.json import Jsonb

    if str(body.entity_id or "") != str(body.payload.get("project_id") or ""):
        raise MutationRejected(400, "ledger_project_mismatch", "ledger project identity mismatch")
    public, context, merged, results = (prepared if prepared is not None
        else await prepare_accounting(cur, body.payload, user, committing=True))
    if prepared is not None and not (await ledger_flow_input_coverage(cur, context["dependency_guard"].scope))["complete"]:
        raise MutationRejected(409, "ledger_projection_pending", "source projections are updating")
    if public["blocked"]:
        raise MutationRejected(409, "ledger_requires_review", "ledger has unresolved accounting decisions")
    if body.payload.get("preview_hash") != public["preview_hash"]:
        raise MutationRejected(409, "ledger_preview_stale", "accounting preview changed; review again")
    if public["revision"] != body.base_revision:
        raise MutationRejected(409, "ledger_version_stale", "another user published a newer ledger")
    project_id = body.payload["project_id"]
    line_map = {line.line_id: line for line in merged.effective}
    costs, financial_changed = {}, False
    leaf_changes = [change for change in public["changes"] if change["kind"] == "leaf"]
    if leaf_changes:
        from .ledger_decision_accounting import apply_decision_leaves

        await apply_decision_leaves(cur, body, user, leaf_changes, context)
        financial_changed = True
    for change in public["changes"]:
        if change["kind"] == "leaf":
            continue
        if change["kind"] == "cost_group":
            from .ledger_decision_accounting import apply_cost_group

            costs.update(await apply_cost_group(cur, body, user, change, line_map, context["links"]))
            financial_changed = True
        elif change["kind"] == "cost":
            line_id = change["line_id"]
            costs[line_id], changed = await _apply_cost(
                cur, body, user, line_map[line_id], change, context["links"].get(line_id),
            )
            financial_changed |= changed
        elif change["kind"] == "retire_cost":
            link = context["links"][change["line_id"]]
            await _retire_cost(cur, body, user, change["line_id"], link,
                               keep_parent=bool(body.payload.get("decision_protocol") and link["cost_id"] in costs.values()))
            financial_changed = True
        else:
            await _apply_flag(cur, body, user, change, context["flags"].get(change["record_id"]))
            financial_changed = True
    for warning in public["warnings"]:
        if warning.get("line_id") in context["links"]:
            await cur.execute(
                "update business_financial_ledger_links set preservation_reason=%s "
                "where org_id=%s and project_id=%s and line_id=%s",
                (warning["reason"], user.org_id, project_id, warning["line_id"]),
            )
    revision = public["revision"] + 1
    comparison_inputs = []
    for result in results:
        line_refs = [{"line_id": line_id, "sheet": line_map[line_id].sheet,
                      "row_number": line_map[line_id].row_number}
                     for line_id in result.line_ids]
        targets = [("flow", row_id) for row_id in result.leaf_ids]
        for line_id in result.line_ids:
            cost_id = costs.get(line_id)
            link = context["links"].get(line_id)
            if not cost_id and _protected(link) and not link.get("cost_deleted"):
                cost_id = link.get("cost_id")
            if cost_id:
                targets.append(("off_process", cost_id))
        # A confirmed payment/refund group owns one parent cost annotation.
        # Keep all payment references, but emit that target once per group.
        for kind, row_id in dict.fromkeys(targets):
            comparison_inputs.append({"row_kind": kind, "row_id": row_id, "status": result.status,
                "ledger_amount": result.ledger_amount, "flow_amount": result.flow_amount,
                "line_refs": line_refs, "project_names": list(result.project_names), "reason": result.reason})
    from .ledger_projection import comparison_content_hash, store_comparisons

    await store_comparisons(cur, org_id=user.org_id, project_id=project_id, revision=revision, rows=comparison_inputs)
    import_context = {key: body.payload.get(key) for key in
                      ("file_name", "file_sha256", "mappings", "mode", "decisions", "prior_links")}
    import_context.update({"financial_changed": financial_changed, "warnings": public["warnings"]})
    if "payment_review" in context:
        from datetime import datetime

        review = context["payment_review"]
        previous_context = context["ledger"].get("import_context") or {}
        import_context.update(original_lines=[asdict(line) for line in review.originals], payment_adjustments=review.adjustments,
            adjustment_log=[*previous_context.get("adjustment_log", []),
                *[{**change, "user_id": user.user_id, "committed_at": datetime.now(UTC).isoformat(),
                   "mutation_id": body.client_mutation_id} for change in [
                       *(body.payload.get("private_base") or {}).get("changes", []), *(body.payload.get("payment_changes") or [])]]])
    if body.payload.get("decision_protocol"):
        from .ledger_decision_accounting import published_decisions

        import_context.update(decision_protocol=body.payload["decision_protocol"],
            match_decisions=await published_decisions(cur, context, merged, leaf_changes, org_id=user.org_id),
            decision_scope=context["candidates"]["scope"], financial_impact=public["financial_impact"],
            leaf_changes=leaf_changes)
    import_context["comparison_candidates_hash"] = ledger_group_content_hash(context["groups"], include_dynamic=False)
    comparison_hash = comparison_content_hash(comparison_inputs)
    previous_context = context["ledger"].get("import_context") or {}
    import_context.update(comparison_hash=comparison_hash,
                          comparison_changed=comparison_hash != previous_context.get("comparison_hash"))
    await cur.execute(
        """insert into business_financial_ledgers(
        org_id,project_id,revision,version_id,rule_version,ledger_lines,import_context,flow_content_hash,updated_by)
        values(%s,%s,%s,%s,%s,%s,%s,%s,%s)
        on conflict(org_id,project_id) do update set revision=excluded.revision,
          version_id=excluded.version_id,rule_version=excluded.rule_version,
          ledger_lines=excluded.ledger_lines,import_context=excluded.import_context,
          flow_content_hash=excluded.flow_content_hash,updated_by=excluded.updated_by,updated_at=now()""",
        (user.org_id, project_id, revision, body.client_mutation_id, RULE_VERSION,
         Jsonb([asdict(line) for line in merged.effective]), Jsonb(import_context),
         context["flow_hash"], user.user_id),
    )
