"""Apply verified native instances under the ordinary source transaction fence."""

import asyncio
from dataclasses import dataclass
from uuid import UUID, uuid4

from costflow.integrations.native_approval_source import CHANNELS, native_source_values

from .api_source_staging import digest, encoded
from .impact import ImpactGraph
from .models import SourceDeltaCommitRequest, SourceInventoryRequest
from .source_import_changes import (
    FLOW_TRANSACTION_COLUMNS,
    SourceImportChanges,
    source_content_hash,
)


@dataclass(frozen=True)
class NativeSchedulePage:
    schedule: object
    claim: object
    template: str
    tenant_key: str
    codes: tuple[str, ...]

    @property
    def binding(self):
        return {
            "protocol": "native-approval-page.v1",
            "run_id": self.claim.run_id,
            "claim_id": self.claim.claim_id,
            "generation": self.claim.generation,
            "template": self.template,
            "tenant_key": self.tenant_key,
            "codes": list(self.codes),
        }

    async def require_authorized(self, store, *, user, session_id, source_key, cursor, lease=None, admission=False):
        from .api_source_nightly_schedule import ApiSourceNightlySchedule, SourceClaim
        from .postgres_repository import PostgresBusinessRepository

        if (
            type(self.schedule) is not ApiSourceNightlySchedule
            or type(self.claim) is not SourceClaim
            or not isinstance(self.schedule.repository, PostgresBusinessRepository)
            or self.schedule.repository.source_refresh is not store
            or self.schedule.pool is not store.pool
            or session_id != ""
            or CHANNELS.get(self.template) != source_key
            or self.claim.source_id != ("payment" if source_key == "payment_lark" else "speed_lark")
            or user.role not in {"admin", "super_admin"}
            or user.force_password_change
            or not self.codes
            or len(self.codes) > 100
            or lease
            and lease.scheduled_authorization != self.binding
        ):
            raise ValueError("native_approval_schedule_denied")
        await self.schedule.require_backend_import_authorization(
            self.claim.source_id, user=user, claim=self.claim, cursor=cursor, native_page_admission=admission
        )


@dataclass(frozen=True)
class NativeBatch:
    tenant_key: str
    template: str
    codes: tuple[str, ...]
    run_id: str
    schedule_page: NativeSchedulePage | None = None
    schedules: dict | None = None

    @property
    def artifact(self):
        return {
            "tenant": self.tenant_key,
            "template": self.template,
            "codes": self.codes,
            "run": self.run_id,
            **({"schedules": digest(self.schedules)} if self.schedules else {}),
        }


async def linked_payment_vendor(cur, instance, batch, org_id):
    from costflow.integrations.payment_original_source import verified_payment_contract_supplier

    from .native_approval_instances import payment_vendor_links
    from .original_form_approval import _controls

    refs = payment_vendor_links(instance)
    if not refs:
        return ""
    await cur.execute(
        """select instance from business_native_approval_instances
        where org_id=%s and tenant_key=%s and instance_code=%s""",
        (org_id, batch.tenant_key, refs[0]),
    )
    row = await cur.fetchone()
    if not row:
        return ""
    linked = row["instance"]
    request, code = instance["serial_number"], instance["instance_code"]
    controls = _controls(instance["form"])
    proof = {
        "kind": "supplier_evidence",
        "provider": "lark_approval",
        "request_no": request,
        "payment_instance_code": code,
        "serial_verified": True,
        "serial_number": request,
        "direct_controls": [c for c in controls if "value" in c],
        "connect_controls": [c for c in controls if "instance_codes" in c],
        "associated": [
            {
                "instance_code": refs[0],
                "instance_verified": True,
                "approval_code": linked.get("approval_code"),
                "approval_name": linked.get("approval_name"),
                "vendor_controls": [c for c in _controls(linked["form"]) if "value" in c],
            }
        ],
        "status": "verified",
    }
    try:
        return verified_payment_contract_supplier(
            proof, {"kind": "index", "request_no": request, "instance_codes": [code]}, request
        )
    except ValueError:
        # Preserve the payment without a supplier when the link is ambiguous.
        return ""


async def _approval_revision(cur, doc, org_id, batch, number):
    """Resolve only amendments or withdrawals explicitly linked by the provider."""
    await cur.execute(
        """select instance_code,approval_code,applied_record_key,
                  instance->>'modified_instance_code' as amended,
                  instance->>'reverted_instance_code' as withdrawn,
                  instance->>'status' as status,instance->'reverted' as reverted
           from business_native_approval_instances
           where org_id=%s and tenant_key=%s and approval_code=any(%s::uuid[]) and serial_number=%s""",
        (org_id, batch.tenant_key, list(CHANNELS), number),
    )
    versions = {str(r["instance_code"]): r for r in await cur.fetchall()}
    roots = []
    children = {}
    owners = []
    for code, version in versions.items():
        if str(version["approval_code"]) != batch.template:
            raise ValueError("native_approval_serial_ambiguous")
        if version["applied_record_key"]:
            owners.append(code)
        links = [str(UUID(ref)) for ref in (version["amended"], version["withdrawn"]) if ref]
        if not links:
            roots.append(code)
        elif len(links) != 1 or links[0] not in versions:
            raise ValueError("native_approval_serial_ambiguous")
        else:
            children.setdefault(links[0], []).append(code)
    if len(roots) != 1 or len(owners) > 1:
        raise ValueError("native_approval_serial_ambiguous")
    root = effective = current = roots[0]
    seen = {root}
    recalled = versions[root]["reverted"] is True
    while current in children:
        following = children[current]
        if len(following) > 1:
            # A declined or cancelled proposal with no descendants never amended the parent.
            inactive = {
                code for code in following
                if code not in children and versions[code]["status"] in {"CANCELED", "REJECTED"}
                and versions[code]["reverted"] is not True
            }
            seen.update(inactive)
            following = [code for code in following if code not in inactive]
            if not following:
                break
            if len(following) != 1:
                raise ValueError("native_approval_serial_ambiguous")
        current = following[0]
        if current in seen:
            raise ValueError("native_approval_serial_ambiguous")
        seen.add(current)
        version = versions[current]
        if version["status"] == "APPROVED":
            if version["withdrawn"]:
                recalled = True
            else:
                effective = current
                recalled = recalled or version["reverted"] is True
    if seen != versions.keys():
        raise ValueError("native_approval_serial_ambiguous")
    instance = doc["instance"]
    if effective != str(doc["instance_code"]):
        await cur.execute(
            """select instance from business_native_approval_instances
               where org_id=%s and tenant_key=%s and approval_code=%s and instance_code=%s""",
            (org_id, batch.tenant_key, batch.template, effective),
        )
        instance = (await cur.fetchone())["instance"]
    if recalled:
        instance = {**instance, "status": "REVERTED"}
    return instance, owners[0] if owners else root, seen


async def _verified_legacy_parent(cur, parents, *, org_id, source, number):
    """Follow the original ledger import's recorded survivor for retired source versions."""
    if len(parents) <= 1:
        return parents
    live = [row for row in parents if not row["is_deleted"]]
    if len(live) != 1 or any(
        row["source_key"] != source or row["request_no"].strip() != number for row in parents
    ):
        return parents

    from psycopg.types.json import Jsonb

    evidence = {
        "reason": "same_lark_parent_source_versions",
        "request_no": number.casefold(),
        "retained_key": live[0]["record_key"],
        "retired_keys": [row["record_key"] for row in parents if row["is_deleted"]],
    }
    await cur.execute(
        """select 1 from business_mutations audit
           join source_import_batches batch on batch.source_batch_id=audit.payload->>'source_batch_id'
             and batch.org_id=%s and batch.source_key=audit.entity_id
           where audit.operation='import' and audit.entity_type='source_rows' and audit.entity_id=%s
             and audit.payload->'source_identity_mappings' @> %s limit 1""",
        (org_id, source, Jsonb([evidence])),
    )
    return live if await cur.fetchone() else parents


async def apply_archived_batch(cur, batch, body, changes, *, user):
    if (
        type(batch) is not NativeBatch
        or not batch.codes
        or len(batch.codes) > 100
        or user.role not in {"admin", "super_admin"}
        or user.force_password_change
        or body.rows
        or changes.business_changed
        or body.import_mode != "incremental"
        or not body.capture
        or batch.run_id != body.capture.run_id
        or body.capture.artifact_sha256 != digest(batch.artifact)
        or CHANNELS[batch.template] != body.source_key
    ):
        raise ValueError("native_approval_import_binding_invalid")
    if batch.schedule_page is not None and (
        batch.codes != batch.schedule_page.codes
        or batch.tenant_key != batch.schedule_page.tenant_key
        or batch.template != batch.schedule_page.template
    ):
        raise ValueError("native_approval_schedule_binding_invalid")
    await cur.execute(
        """select instance_code,instance,applied_record_key,usd_confirmation from business_native_approval_instances
        where org_id=%s and tenant_key=%s and approval_code=%s and instance_code=any(%s::uuid[])
        order by instance_code for update""",
        (user.org_id, batch.tenant_key, UUID(batch.template), list(batch.codes)),
    )
    documents = await cur.fetchall()
    if len(documents) != len(batch.codes):
        raise ValueError("native_approval_archive_missing")
    changed, added, failures, owned = [], 0, {}, set()
    for doc in documents:
        instance = doc["instance"]
        code = str(doc["instance_code"])
        number = str(instance.get("serial_number") or "").strip()
        # Both Lark channels share request numbers. Only an unambiguous
        # same-channel parent may be updated, keeping its physical edit identity.
        await cur.execute(
            f"""select {", ".join(FLOW_TRANSACTION_COLUMNS)},is_deleted from source_transactions
            where org_id=%s and source_key in ('payment_lark','speed_lark') and
              (lower(btrim(request_no))=lower(%s) or record_key=%s or record_key=%s)
            order by record_key for update""",
            (
                user.org_id,
                number,
                doc["applied_record_key"],
                f"{body.source_key}:request:{number.casefold()}",
            ),
        )
        parents = await _verified_legacy_parent(
            cur, await cur.fetchall(), org_id=user.org_id, source=body.source_key, number=number
        )
        try:
            if (
                not number
                or len(parents) > 1
                or parents
                and (
                    parents[0]["source_key"] != body.source_key
                    or parents[0]["is_deleted"]
                    or (
                        parents[0]["request_no"].strip() != number
                        and parents[0]["record_key"] != doc["applied_record_key"]
                    )
                )
                or doc["applied_record_key"]
                and not parents
            ):
                raise ValueError("native_approval_legacy_identity_conflict")
            instance, key_owner, revisions = await _approval_revision(cur, doc, user.org_id, batch, number)
            old = dict(parents[0]) if parents else None
            schedule = (batch.schedules or {}).get(str(UUID(instance["instance_code"])))
            row = native_source_values(instance, batch.tenant_key, old, related_instances=revisions,
                usd_confirmation=doc["usd_confirmation"],
                site_schedule=schedule["schedule"] if schedule and schedule["digest"] == digest(instance) else None)
            packet = row["raw_json"]["_original_form"]
            if body.source_key == "payment_lark" and not packet["contract_supplier"]:
                packet["contract_supplier"] = await linked_payment_vendor(
                    cur, instance, batch, user.org_id
                )
                if packet["contract_supplier"] and not str(row.get("payee") or "").strip():
                    row["payee"] = packet["payment_controls"]["payee"] = packet["contract_supplier"]
            if body.source_key in {"speed_lark", "payment_lark"}:
                from .linked_supplier import enrich_sources

                observation = {**row, "original_form": packet}
                await enrich_sources(cur, user.org_id, [observation])
                if observation.get("linked_supplier_name"):
                    # A later change to the linked form must go through the
                    # normal source delta even when the payment itself is unchanged.
                    packet["linked_onboarding_supplier"] = observation["linked_supplier_name"]
        except (KeyError, TypeError, ValueError) as exc:
            reason = str(exc)
            if not reason.startswith("native_approval_") or not reason.replace("_", "").isalnum():
                reason = "native_approval_form_requires_review"
            failures[code] = reason
            await cur.execute(
                """update business_native_approval_instances set processing_error=%s,applied=false
                where org_id=%s and tenant_key=%s and instance_code=%s""",
                (reason, user.org_id, batch.tenant_key, code),
            )
            continue
        if number not in owned and (
            not old or source_content_hash(row, body.source_key) != source_content_hash(old, body.source_key)
        ):
            changed.append(row)
            added += int(old is None)
        owned.add(number)
        await cur.execute(
            """update business_native_approval_instances
            set applied=true, applied_record_key=%s,processing_error=null
            where org_id=%s and tenant_key=%s and instance_code=%s""",
            (row["record_key"] if code == key_owner else None, user.org_id, batch.tenant_key, code),
        )
    return SourceImportChanges(
        changed, [], len(owned), added_count=added, content_changed_count=len(changed) - added
    ), failures


_PAGE_RENEW_SECONDS = 25


async def import_archived_page(
    repo, user, session_id, tenant_key, template, codes, check_actor, *, schedule_page=None, schedules=None
):
    source = CHANNELS[template]
    await check_actor()
    options = {"scheduled_original_forms": schedule_page} if schedule_page is not None else {}
    run = await repo.source_refresh.begin(
        user=user,
        session_id=session_id,
        source_key=source,
        begin_key="native-page-" + uuid4().hex,
        **options,
    )
    batch = NativeBatch(tenant_key, template, tuple(sorted(codes)), run["run_id"], schedule_page, schedules)

    async def renew_page():
        from psycopg.errors import LockNotAvailable

        # A schedule heartbeat does not extend the separate source generation.
        # Keep the same owner, generation, page binding and hard deadline while
        # the ordinary import waits for an overlapping financial projection.
        while True:
            await asyncio.sleep(_PAGE_RENEW_SECONDS)
            try:
                await repo.source_refresh.operate(
                    user=user, session_id=session_id, source_key=source,
                    run_id=run["run_id"], action="renew", **options,
                )
            except LockNotAvailable:
                # Never compete with an admitted commit for the schedule row.
                # If still waiting next tick, repeat the full owner validation.
                continue

    renewal = asyncio.create_task(renew_page())
    try:
        capture = {key: run[key] for key in ("run_id", "generation", "export_scope_id")}
        capture.update(
            artifact_sha256=digest(batch.artifact), artifact_bytes=len(encoded(batch.artifact))
        )
        inventory = SourceInventoryRequest(
            protocol="source.delta.lark.v2",
            source_key=source,
            base_revision=run["base_revision"],
            import_mode="incremental",
            items=[],
            capture=capture,
        )
        compared = await repo.compare_source_inventory(
            inventory, user=user, actor_session_id=session_id, **options
        )
        body = SourceDeltaCommitRequest(
            source_kind="source_rows",
            source_key=source,
            base_revision=run["base_revision"],
            actor_session_id=session_id,
            idempotency_key=run["commit_idempotency_key"],
            client_import_id=run["commit_idempotency_key"],
            capture=capture,
            inventory=inventory,
            inventory_hash=compared.inventory_hash,
            preview_only=True,
        )
        preview = await repo.preview_source_delta(body, user=user, **options)
        if preview.source_conflicts:
            raise ValueError("native_approval_source_conflict")
        await check_actor()
        if renewal.done():
            renewal.result()
        return await repo.import_source(
            body.model_copy(update={"preview_only": False, "preview_hash": preview.preview_hash}),
            user=user,
            impact=ImpactGraph().resolve("import", "source_rows"),
            operation_id=run["run_id"],
            diagnostics_id=run["run_id"],
            native_batch=batch,
        )
    except BaseException:
        await repo.source_refresh.operate(
            user=user,
            session_id=session_id,
            source_key=source,
            run_id=run["run_id"],
            action="failed",
            **options,
        )
        raise
    finally:
        # A renewal queued on the head row can observe an already committed
        # generation. Only the fenced import transaction owns the final result.
        renewal.cancel()
        await asyncio.gather(renewal, return_exceptions=True)
