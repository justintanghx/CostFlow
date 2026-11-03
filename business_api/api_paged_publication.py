"""Paged FLOW preparation and complete dependency publication, default disabled.

SplitEngine work is durable before publication. Existing financial handlers run
in one private repeatable-read snapshot. A short fenced installation exposes the
complete version; deferred display packets remain generated on demand. This does
not provide a provider-side atomic snapshot across Lark sheets.
"""

import asyncio
import json
import uuid

from psycopg import sql
from psycopg.errors import LockNotAvailable, QueryCanceled
from psycopg.types.json import Json, Jsonb

from costflow.integrations.lark_api_registry import registered_sources
from costflow.integrations.lark_business_mapping import require_dependency_closure

from .api_atomic_publication import (
    BUSINESS_SOURCES,
    MAX_BATCH_BYTES,
    ApiAtomicPublication,
    _dependencies,
    _TransactionPool,
    budget_evidence,
    require_publication_enabled,
    validate_business_receipts,
)
from .api_business_source_sets import (
    load_business_set,
    member_snapshot,
    record_origins,
    validate_budget_identities,
)
from .api_leaf_preparation import (
    authority_hash,
    authority_rows,
    candidate_digest,
    identity_digest,
    input_fence,
    prepare_leaves,
)
from .api_nightly_schedule import ApiNightlySchedule, _authorize
from .api_paged_preparation import verify_mapped
from .api_paged_sources import install_source
from .api_source_staging import ApiSourceStaging, digest, encoded
from .dependency_scopes import lock_global_scope
from .hot_read_snapshot import require_hot_promotion

PUBLISH_SECONDS = 110


class ApiInteractiveInputsBusy(ValueError):
    """The background batch must yield to an existing business writer."""


async def _admit_inputs(cur, *, org_id):
    # A queued exclusive advisory lock also queues later shared user writers.
    # Background work must not create that convoy behind an active user edit.
    # The real installer retains this fence through its short commit. Probes
    # release it immediately; private calculation grants no live input locks.
    await cur.execute(
        "select pg_try_advisory_xact_lock(hashtextextended(%s,0)) as acquired",
        (f"costflow-dependency:{org_id}:gate",),
    )
    if not (await cur.fetchone())["acquired"]:
        raise ApiInteractiveInputsBusy("api_interactive_inputs_busy")


class ApiPagedPublication(ApiAtomicPublication):
    async def _business_identity_keys(self, sources, user):
        """Only hashes of active source identities are needed for compensation."""
        from .api_business_source_sets import ROLES

        wanted = {kind: set() for kind in ROLES.values()}
        for source, kind in ROLES.items():
            async for candidate in self._source_rows(sources, source, user):
                wanted[kind].add(digest(candidate["identity"]))
        return wanted

    async def prepare_compensation(self, original_batch_id, *, user, mappers, progress=None):
        """Replay a published source set into a NEW batch over current manual state.

        Caller publishes the returned batch through publish() and a fresh slot;
        old live source rows, edit history and financial heads are never restored.
        """
        from .api_compensation import prepare_compensation

        _authorize(user)
        require_publication_enabled(allow_deferred=True)
        require_hot_promotion()
        async with self.repo._pool.connection() as conn:
            original = await (
                await conn.execute(
                    "select prepared_payload,request_hash from business_api_atomic_batches "
                    "where batch_id=%s and org_id=%s and state='published'",
                    (original_batch_id, user.org_id),
                )
            ).fetchone()
        if not original or digest(original["prepared_payload"]) != original["request_hash"]:
            raise ValueError("api_compensation_requires_published_batch")
        payload = original["prepared_payload"]
        if payload.get("protocol") != "api.paged.publication.v1" or set(mappers) != set(
            payload["flows"]
        ):
            raise ValueError("api_compensation_protocol_or_mapper_missing")
        if "business_set" in payload:
            from .api_business_source_sets import stage_retained_business_set

            new_set_id, member_hash = await stage_retained_business_set(
                self.repo._pool, original_batch_id, user=user)
            business, receipts = None, None
        else:
            async with self.repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    business, receipts, member_hash = await load_business_set(cur, original_batch_id)
            new_set_id = None
        flows = {}
        stage = ApiSourceStaging(self.repo)

        async def renew_previous():
            if progress is not None:
                await progress()
            async with stage.pool.connection() as conn:
                async with conn.cursor() as cur:
                    for opened in flows.values():
                        await stage._load(
                            cur, opened, user=user, session_id=opened["session_id"], active=True
                        )

        for source, old_run in payload["flows"].items():
            result = await prepare_compensation(
                ApiSourceStaging(self.repo),
                original_run_id=old_run["run_id"],
                source_key=source,
                begin_key=str(uuid.uuid4()),
                mapper=mappers[source],
                mapper_version=old_run["mapping_version"],
                user=user,
                session_id="api-compensation",
                prepare_projection=False,
                progress=renew_previous,
                source_set=old_run["candidate"].get("source_set"),
                source_set_revision=old_run["candidate"]["candidate_revision"],
                retained_sources=old_run["candidate"]["retained_sources"],
            )
            flows[source] = result["run"] | {"session_id": "api-compensation"}
        return await self.prepare(
            user=user,
            business_sources=business,
            business_receipts=receipts,
            business_set_id=new_set_id,
            flow_runs=flows,
            mapper_version=payload["mapper"],
            progress=progress,
            compensation_batch_id=str(original_batch_id),
            compensation_member_hash=member_hash,
        )

    async def prepare(
        self, *, user, flow_runs, mapper_version, business_sources=None, business_receipts=None,
        business_set_id=None, progress=None, compensation_batch_id=None,
        compensation_member_hash=None,
    ):
        _authorize(user)
        require_publication_enabled(allow_deferred=True)
        require_hot_promotion()
        if set(flow_runs) != {
            "speed_lark",
            "payment_lark",
        }:
            raise ValueError("api_atomic_sources_incomplete")
        if not isinstance(mapper_version, str) or not 1 <= len(mapper_version) <= 100:
            raise ValueError("api_atomic_mapper_version_required")
        if business_set_id is not None:
            from .api_business_candidate_pages import ApiBusinessCandidatePages

            if business_sources is not None:
                raise ValueError("api_business_candidate_sources_conflict")
            sealed = await ApiBusinessCandidatePages(self.repo._pool).head(business_set_id, user=user)
            receipts = {source: part["receipt"] for source, part in sealed["manifest"].items()}
            from .api_held_business_role import prove_held_receipts

            await prove_held_receipts(self.repo._pool, org_id=user.org_id, receipts=receipts)
            if business_receipts is not None and business_receipts != receipts:
                raise ValueError("api_business_candidate_receipt_changed")
            business_input = {"set_id": business_set_id, "content_root": sealed["content_root"]}
            business_payload = {"business_set": business_input}
            snapshots = {source: part["mapped_hash"]
                         for source, part in sealed["manifest"].items()}
        else:
            if not isinstance(business_sources, dict) or set(business_sources) != BUSINESS_SOURCES:
                raise ValueError("api_atomic_sources_incomplete")
            business_input = business_sources
            receipts = business_receipts
            business_payload = {"business": business_sources}
            snapshots = {source: digest(rows) for source, rows in business_sources.items()}
        payload = json.loads(encoded({**business_payload, "business_receipts": receipts,
                                      "flows": flow_runs, "mapper": mapper_version,
                                      "protocol": "api.paged.publication.v1"}))
        if len(encoded(payload)) > MAX_BATCH_BYTES:
            raise ValueError("api_atomic_batch_byte_bound")
        if business_set_id is None:
            validate_business_receipts(payload["business"], payload["business_receipts"])
            validate_budget_identities(payload["business"])
            for rows in payload["business"].values():
                identities = [digest(row["identity"]) for row in rows]
                if len(identities) != len(set(identities)):
                    raise ValueError("api_business_duplicate_source_identity")
            for source in ("budget_directory", "sfh_budget"):
                for value in payload["business"][source]:
                    budget_evidence(value, source=source)
        stage = ApiSourceStaging(self.repo)
        if compensation_batch_id is not None:
            async with stage.pool.connection() as conn:
                original = await (await conn.execute(
                    "select prepared_payload,request_hash,result from business_api_atomic_batches "
                    "where batch_id=%s and org_id=%s and state='published'",
                    (compensation_batch_id, user.org_id),
                )).fetchone()
                if (not original or digest(original["prepared_payload"]) != original["request_hash"]
                        or original["prepared_payload"]["mapper"] != payload["mapper"]):
                    raise ValueError("api_compensation_target_changed")
                if business_set_id is None:
                    async with conn.cursor() as cur:
                        business, receipts, business_set_hash = await load_business_set(
                            cur, compensation_batch_id)
                    if (business != payload.get("business")
                            or receipts != payload["business_receipts"]):
                        raise ValueError("api_compensation_target_changed")
                else:
                    from .api_business_source_sets import verify_retained_business_set

                    members = original["result"].get("business_members")
                    receipt = await (await conn.execute(
                        "select member_count,member_hash from business_api_business_set_receipts "
                        "where org_id=%s and batch_id=%s",
                        (user.org_id, compensation_batch_id),
                    )).fetchone()
                    if (members is None or not receipt or receipt["member_count"] != len(members)
                            or receipt["member_hash"] != digest(members)
                            or receipt["member_hash"] != compensation_member_hash):
                        raise ValueError("api_compensation_target_changed")
                    sealed = await ApiBusinessCandidatePages(stage.pool).head(
                        business_set_id, user=user)
                    if sealed["owner_claim"] != f"compensate:{compensation_batch_id}":
                        raise ValueError("api_compensation_target_changed")
                    await verify_retained_business_set(stage.pool, business_set_id, members, user=user)
                    business_set_hash = receipt["member_hash"]
                for source, run in payload["flows"].items():
                    origin = await (await conn.execute(
                        "select replay_origin from business_api_capture_runs where run_id=%s",
                        (run["run_id"],),
                    )).fetchone()
                    if (not origin or not origin["replay_origin"] or origin["replay_origin"].get("run_id") !=
                        original["prepared_payload"]["flows"][source]["run_id"]):
                        raise ValueError("api_compensation_target_changed")
            payload["compensation"] = {"batch_id": compensation_batch_id, "hash": original["request_hash"],
                                       "business_set_hash": business_set_hash}

        async def renew():
            if progress is not None:
                await progress()
            async with stage.pool.connection() as conn:
                async with conn.cursor() as cur:
                    for run in payload["flows"].values():
                        await stage._load(
                            cur, run, user=user, session_id=run["session_id"], active=True
                        )

        await renew()
        async with stage.pool.connection() as conn:
            conflict = await (
                await conn.execute(
                    """select 1 from business_api_mapped_rows
                where run_id=any(%s::uuid[]) and business_number is not null
                group by business_number having count(distinct run_id)>1 limit 1""",
                    ([run["run_id"] for run in payload["flows"].values()],),
                )
            ).fetchone()
            if conflict:
                raise ValueError("api_cross_source_parent_requires_mapping")
        # A brief admission probe grants no authority to the long preparation.
        async with stage.pool.connection() as conn:
            async with conn.cursor() as cur:
                await _admit_inputs(cur, org_id=user.org_id)
                fence = await input_fence(cur)
        from .api_calculation_workspace import calculation_workspace

        preview_tables = frozenset(
            {
                "business_api_entity_bindings",
                "cloud_project_master",
                "cloud_provisional_project_names",
                "cloud_vendor_master",
                "cloud_contract_ledger",
                "cloud_project_budget_versions",
                "cloud_project_budget_tabs",
                "business_revisions",
                "business_dependency_revisions",
                "business_projection_revisions",
            }
        )
        async with calculation_workspace(
            self.repo,
            batch_id=None,
            payload={**payload, "input_fence": fence},
            claim=None,
            tables=preview_tables,
        ) as preview:
            async with preview["connection"].cursor() as cur:
                # Retain the calculator's covering logical scope across both
                # contract/budget projects. This changes only TEMP revisions;
                # the private cursor suppresses live advisory locks.
                await lock_global_scope(cur, org_id=user.org_id)
                await self._business(cur, business_input, user,
                                     payload["business_receipts"])
                if payload.get("compensation"):
                    from .api_source_sets import withdraw_business_set

                    if business_set_id is not None:
                        wanted = await self._business_identity_keys(business_input, user)
                        await withdraw_business_set(cur, None, wanted_keys=wanted)
                    else:
                        await withdraw_business_set(cur, business_input)
                authority = await authority_rows(cur)
                await cur.execute(
                    "select distinct source_key from source_transactions where coalesce(is_deleted,0)=0"
                )
                extra_sources = {row["source_key"] for row in await cur.fetchall()} - set(flow_runs)
        for source, run in payload["flows"].items():
            if run["source_key"] != source:
                raise ValueError("api_flow_source_mismatch")
            retained = {source} | (extra_sources if source == "payment_lark" else set())
            run["candidate"] = await prepare_leaves(
                stage,
                run,
                user=user,
                session_id=run["session_id"],
                authority=authority,
                retained_source_keys=retained,
                progress=renew,
            )
            if run["candidate"]["input_fence"] != fence:
                raise ValueError("api_projection_inputs_changed")
            async with stage.pool.connection() as conn:
                row = await (
                    await conn.execute(
                        "select manifest,definition from business_api_capture_runs where run_id=%s",
                        (run["run_id"],),
                    )
                ).fetchone()
                snapshots.update(
                    {key: value["semantic_hash"] for key, value in row["manifest"].items()}
                )
                run["mapping_version"] = row["definition"]["mapper_version"]
        edges = _dependencies(snapshots)
        payload.update(
            input_fence=fence,
            authority_hash=authority_hash(authority),
            snapshots=snapshots,
            dependency_hash=require_dependency_closure(
                expected_sources=frozenset(item.source_id for item in registered_sources()),
                snapshots=snapshots,
                required_dependencies=edges,
                consumed_dependencies={
                    source: {dep: snapshots[dep] for dep in deps} for source, deps in edges.items()
                },
            ),
        )
        if len(encoded(payload)) > MAX_BATCH_BYTES:
            raise ValueError("api_atomic_batch_byte_bound")
        batch_id = str(uuid.uuid4())
        async with stage.pool.connection() as conn:
            async with conn.cursor() as cur:
                if await input_fence(cur) != fence:
                    raise ValueError("api_projection_inputs_changed")
                await cur.execute(
                    "insert into business_api_atomic_batches(batch_id,org_id,user_id,request_hash,prepared_payload) "
                    "values(%s,%s,%s,%s,%s)",
                    (batch_id, user.org_id, user.user_id, digest(payload), Json(payload)),
                )
        return batch_id

    async def _verify(self, cur, payload, user):
        stage = ApiSourceStaging(self.repo)
        for run in payload["flows"].values():
            row, _ = await stage._load(
                cur, run, user=user, session_id=run["session_id"], active=True
            )
            if row["state"] != "captured":
                raise ValueError("api_paged_capture_state_changed")
            candidate = run["candidate"]
            await verify_mapped(cur, run["run_id"], row["normalized_manifest"])
            if (
                candidate["mapped_hash"] != digest(row["normalized_manifest"])
                or row["normalized_manifest"]["capture_hash"]
                != digest({"definition": row["definition"], "manifest": row["manifest"]})
                or row["normalized_manifest"].get("replay_origin") != row["replay_origin"]
            ):
                raise ValueError("api_mapped_capture_changed")
            await cur.execute(
                "select * from business_api_projection_preparations where candidate_revision=%s for update",
                (candidate["candidate_revision"],),
            )
            stored = await cur.fetchone()
            if (
                not stored
                or stored["state"] != "prepared"
                or stored["manifest"] != candidate
                or str(stored["run_id"]) != run["run_id"]
                or stored["input_fence"] != payload["input_fence"]
                or candidate["authority_hash"] != payload["authority_hash"]
            ):
                raise ValueError("api_projection_receipt_changed")
            if await candidate_digest(cur, candidate["candidate_revision"]) != (
                candidate["rows"],
                candidate["content_hash"],
            ):
                raise ValueError("api_projection_candidate_changed")
            if await identity_digest(cur, candidate["candidate_revision"]) != (
                candidate["sources"],
                candidate["identity_hash"],
            ):
                raise ValueError("api_projection_identity_changed")
            if candidate.get("source_set") is not None:
                from .api_source_set_replay import member_digest

                if await member_digest(cur, candidate["candidate_revision"]) != candidate["source_set"]:
                    raise ValueError("api_projection_source_set_changed")

    async def publish(self, batch_id, *, claim, user):
        from .api_candidate_install import ApiCandidateStale, install_candidate
        from .api_publication_candidate import prepare_publication_candidate

        _authorize(user)
        async with self.repo._pool.connection() as conn:
            saved = await (
                await conn.execute(
                    "select state,result,prepared_payload from business_api_atomic_batches "
                    "where batch_id=%s and org_id=%s and user_id=%s",
                    (batch_id, user.org_id, user.user_id),
                )
            ).fetchone()
        if not saved:
            raise ValueError("api_atomic_batch_not_found")
        if saved["state"] == "published":
            return saved["result"]
        require_publication_enabled(allow_deferred=True)
        require_hot_promotion()
        # A brief admission probe avoids spending a calculation behind an
        # already active editor. It grants no later publication authority.
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await _admit_inputs(cur, org_id=user.org_id)

        async def renew():
            await self.schedule.heartbeat(claim, user=user)
            stage = ApiSourceStaging(self.repo)
            async with self.repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    for run in saved["prepared_payload"]["flows"].values():
                        await stage._load(
                            cur, run, user=user, session_id=run["session_id"], active=True
                        )
                    await cur.execute(
                        "select candidate_id::text from business_api_publication_candidates "
                        "where batch_id=%s and owner_claim_id=%s and state in ('creating','prepared')",
                        (batch_id, claim.claim_id),
                    )
                    active_candidates = await cur.fetchall()
            from .api_storage_admission import check_storage

            for item in active_candidates:
                await check_storage(self.repo._pool, kind="candidate", owner_id=item["candidate_id"])

        async def heartbeat():
            while True:
                await asyncio.sleep(20)
                await renew()

        candidate_id = None

        async def work():
            nonlocal candidate_id
            async with prepare_publication_candidate(
                self, batch_id, claim=claim, user=user, progress=renew
            ) as plan:
                candidate_id = plan["candidate_id"]
                try:
                    return await install_candidate(self, plan, claim=claim, user=user)
                except (TimeoutError, LockNotAvailable, QueryCanceled) as exc:
                    raise ApiCandidateStale("api_short_commit_deadline") from exc

        await renew()
        calculation, renewal = asyncio.create_task(work()), asyncio.create_task(heartbeat())
        try:
            done, _ = await asyncio.wait(
                {calculation, renewal}, return_when=asyncio.FIRST_COMPLETED
            )
            if calculation in done:
                return calculation.result()
            if renewal in done:
                async with self.repo._pool.connection() as conn:
                    committed = await (
                        await conn.execute(
                            "select state,result from business_api_atomic_batches "
                            "where batch_id=%s and org_id=%s and user_id=%s",
                            (batch_id, user.org_id, user.user_id),
                        )
                    ).fetchone()
                if committed and committed["state"] == "published":
                    return committed["result"]
                renewal.result()
                raise ApiCandidateStale("api_candidate_renewal_stopped")
            return calculation.result()
        except BaseException as exc:
            calculation.cancel()
            renewal.cancel()
            await asyncio.gather(calculation, renewal, return_exceptions=True)
            # A response/connection can fail after COMMIT. Resolve the receipt
            # before reporting failure or trying a compensation/reapplication.
            if isinstance(exc, Exception):
                async with self.repo._pool.connection() as conn:
                    committed = await (
                        await conn.execute(
                            "select state,result from business_api_atomic_batches "
                            "where batch_id=%s and org_id=%s and user_id=%s",
                            (batch_id, user.org_id, user.user_id),
                        )
                    ).fetchone()
                if committed and committed["state"] == "published":
                    return committed["result"]
            if candidate_id is not None:
                async with self.repo._pool.connection() as conn:
                    await conn.execute(
                        "update business_api_publication_candidates set state='superseded' "
                        "where candidate_id=%s and state='prepared'",
                        (candidate_id,),
                    )
            raise
        finally:
            calculation.cancel()
            renewal.cancel()
            await asyncio.gather(calculation, renewal, return_exceptions=True)

    async def _calculate_transaction(self, batch_id, *, claim, user):
        _authorize(user)
        async with self.repo._pool.connection() as conn:
            if not getattr(conn, "_api_private_calculation", False):
                raise ValueError("api_calculation_requires_private_readonly")
            readonly = await (await conn.execute("show transaction_read_only")).fetchone()
            if readonly["transaction_read_only"] != "on":
                raise ValueError("api_calculation_requires_private_readonly")
            saved = await (
                await conn.execute(
                    "select state,result from business_api_atomic_batches "
                    "where batch_id=%s and org_id=%s and user_id=%s",
                    (batch_id, user.org_id, user.user_id),
                )
            ).fetchone()
            if saved and saved["state"] == "published":
                return saved["result"]
        require_publication_enabled(allow_deferred=True)
        async with asyncio.timeout(PUBLISH_SECONDS):
            async with self.repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("set local lock_timeout='5s'")
                    await cur.execute("set local statement_timeout='60s'")
                    # Configuration/cancellation must be able to commit while
                    # financial work is in flight. Lock and revalidate the slot
                    # only at the final publication fence below.
                    slot = await self.schedule._active(cur, claim, user, lock=False)
                    if slot["state"] != "running":
                        raise ValueError("api_atomic_slot_finished")
                    await cur.execute(
                        "select publish_enabled from business_api_schedules where org_id=%s",
                        (user.org_id,),
                    )
                    if not (await cur.fetchone())["publish_enabled"]:
                        raise ValueError("api_atomic_schedule_capture_only")
                    # Acquire without advancing the input version, compare, then
                    # enter the retained writer gate exactly once for this batch.
                    await _admit_inputs(cur, org_id=user.org_id)
                    await cur.execute(
                        "select * from business_api_atomic_batches where batch_id=%s and org_id=%s "
                        "and user_id=%s for update",
                        (batch_id, user.org_id, user.user_id),
                    )
                    saved = await cur.fetchone()
                    if not saved:
                        raise ValueError("api_atomic_batch_not_found")
                    if saved["state"] == "published":
                        return saved["result"]
                    payload = saved["prepared_payload"]
                    if (
                        payload.get("protocol") != "api.paged.publication.v1"
                        or digest(payload) != saved["request_hash"]
                    ):
                        raise ValueError("api_atomic_batch_changed")
                    if await input_fence(cur) != payload["input_fence"]:
                        raise ValueError("api_projection_inputs_changed")
                    business_input = payload.get("business_set", payload.get("business"))
                    if "business_set" in payload:
                        from .api_business_candidate_pages import ApiBusinessCandidatePages

                        sealed = await ApiBusinessCandidatePages(self.repo._pool).head(
                            business_input["set_id"], user=user)
                        if (sealed["content_root"] != business_input["content_root"]
                                or {source: part["receipt"] for source, part in
                                    sealed["manifest"].items()} != payload["business_receipts"]):
                            raise ValueError("api_business_candidate_set_changed")
                    else:
                        validate_business_receipts(business_input, payload["business_receipts"])
                    await self._verify(cur, payload, user)
                    await lock_global_scope(cur, org_id=user.org_id)
                    from .api_business_source_capture import require_no_unresolved_capture

                    await require_no_unresolved_capture(
                        cur, payload["business_receipts"], org_id=user.org_id)
                    from .api_held_business_role import HOLD_MODE, prove_held_role

                    for source, info in payload["business_receipts"].items():
                        if info.get("mode") == HOLD_MODE:
                            await prove_held_role(
                                cur, org_id=user.org_id, source=source,
                                expected={key: info[key] for key in (
                                    "mode", "held_from_batch", "held_member_count",
                                    "held_member_hash", "held_schema_hash",
                                )},
                            )
                    changed = await self._business(cur, business_input, user,
                                                   payload["business_receipts"])
                    if "business_set" in payload:
                        await record_origins(
                            cur, business_input, batch_id,
                            iter_rows=lambda source: self._source_rows(business_input, source, user),
                        )
                    else:
                        await record_origins(cur, business_input, batch_id)
                    withdrawn = {}
                    if payload.get("compensation"):
                        from .api_source_sets import withdraw_business_set

                        if "business_set" in payload:
                            wanted = await self._business_identity_keys(business_input, user)
                            withdrawn = await withdraw_business_set(
                                cur, None, batch_id=batch_id, wanted_keys=wanted)
                        else:
                            withdrawn = await withdraw_business_set(
                                cur, business_input, batch_id=batch_id)
                        changed.update(kind if kind != "project_budget" else "project_budget_version"
                                       for kind, count in withdrawn.items() if count)
                    if authority_hash(await authority_rows(cur)) != payload["authority_hash"]:
                        raise ValueError("api_projection_authority_changed")
                    stage = ApiSourceStaging(self.repo)
                    completions = []
                    for run in payload["flows"].values():
                        completed = await install_source(
                            cur, stage, run, run["candidate"], user=user
                        )
                        completions.append(completed)
                        if completed[3]:
                            changed.add("source_rows")
                    revisions = [
                        run["candidate"]["candidate_revision"] for run in payload["flows"].values()
                    ]
                    expected_sources = sum(
                        run["candidate"]["sources"] + run["candidate"]["retained_sources"]
                        for run in payload["flows"].values()
                    )
                    await cur.execute(
                        "select count(*) as n from source_transactions where coalesce(is_deleted,0)=0"
                    )
                    if (await cur.fetchone())["n"] != expected_sources:
                        raise ValueError("api_projection_source_coverage_changed")

                    async def install_leaves(cursor, *, source_key, output_revision, job):
                        from .flow_leaf_projection import source_record_scope

                        if source_key or source_record_scope(job) is not None:
                            raise ValueError("api_projection_requires_complete_scope")
                        await cursor.execute(
                            "select column_name from information_schema.columns where table_schema=current_schema() "
                            "and table_name='business_flow_projection_leaf_rows' and is_generated='NEVER' order by ordinal_position"
                        )
                        columns = [row["column_name"] for row in await cursor.fetchall()]
                        selection = [
                            sql.Literal(output_revision)
                            if name == "output_revision"
                            else sql.Identifier("source", name)
                            if name == "source_batch_id"
                            else sql.Identifier("candidate", name)
                            for name in columns
                        ]
                        await cursor.execute("delete from business_flow_projection_leaf_rows")
                        await cursor.execute(
                            sql.SQL(
                                "insert into business_flow_projection_leaf_rows ({}) select {} "
                                "from business_api_leaf_candidates candidate join source_transactions source "
                                "on source.source_key=candidate.source_key and source.record_key=candidate.record_key "
                                "where candidate.output_revision=any(%s)"
                            ).format(
                                sql.SQL(",").join(map(sql.Identifier, columns)),
                                sql.SQL(",").join(selection),
                            ),
                            (revisions,),
                        )
                        return cursor.rowcount

                    await self._queue_business(cur, batch_id, changed, user)
                    await self._run_jobs(cur, [batch_id], leaf_builder=install_leaves)
                    require_publication_enabled(allow_deferred=True)
                    await self.schedule._active(cur, claim, user)
                    for context, audit_id, source_batch_id, _ in completions:
                        await stage.refresh.finish(
                            cur,
                            context,
                            user=user,
                            session_id=context.lease.session_id,
                            audit_id=audit_id,
                            source_batch_id=source_batch_id,
                        )
                    await cur.execute(
                        "select revision from business_projection_revisions where projection_key='project_rollup'"
                    )
                    financial = await cur.fetchone()
                    if not financial:
                        raise ValueError("api_financial_publication_missing")
                    # A later full capture may omit still-live rows. Retain the
                    # actual source dependencies of this publication for rollback
                    # and safe archive planning, not merely its two new run IDs.
                    await cur.execute(
                        """with refs as (select distinct source_batch_id::text as id
                        from source_transactions where coalesce(is_deleted,0)=0 and source_batch_id is not null),
                        body as (select coalesce(jsonb_agg(id order by id),'[]'::jsonb) as ids from refs)
                        select case when octet_length(ids::text)<=%s then ids end as ids from body""",
                        (MAX_BATCH_BYTES,),
                    )
                    dependencies = (await cur.fetchone())["ids"]
                    if dependencies is None:
                        raise ValueError("api_publication_dependency_byte_bound")
                    result = {
                        "batch_id": batch_id,
                        "dependency_hash": payload["dependency_hash"],
                        "financial_revision": financial["revision"],
                        "sources": expected_sources,
                        "changed_types": sorted(changed),
                        "source_dependencies": dependencies,
                        "compensation": payload.get("compensation"),
                        "business_withdrawals": withdrawn,
                        "business_members": await member_snapshot(cur),
                    }
                    await cur.execute(
                        "update business_api_atomic_batches set state='published',result=%s where batch_id=%s",
                        (Jsonb(result), batch_id),
                    )
                    await ApiNightlySchedule(_TransactionPool(conn)).finish(
                        claim, user=user, snapshots=payload["snapshots"]
                    )
                    return result
