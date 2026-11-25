"""Read complete desktop presentations from one consistent PostgreSQL snapshot."""


def edition_read_model_provider(
    source, org, native_projects, *, indexed_flow=False, reuse_inputs=True
):
    from copy import deepcopy
    from functools import lru_cache
    from threading import Lock

    from psycopg.rows import dict_row

    from business_api.canonical_cost_facts import canonical_flow_cost_facts_cte
    from business_api.empty_flow_coverage import _candidate_query
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.project_grouping import project_directory_sql

    directory = project_directory_sql()
    shared_empty_query, shared_empty_params = _candidate_query(org)
    shared_empty_rows = None
    query_lock = Lock()
    fact_queries = {}
    if indexed_flow:
        for scoped in (False, True):
            for materialized in (False, True):
                original = canonical_flow_cost_facts_cte(
                    project_scoped=scoped, materialized=materialized
                )
                predicate = (
                    "org_id=%s AND project_id=ANY(%s) AND org_id=%s" if scoped else "org_id=%s"
                )
                fact_queries[original] = (
                    "canonical_flow_cost_facts AS (SELECT * FROM pg_temp.costflow_edition_flow "
                    f"WHERE {predicate})"
                )

    def query(statement, params):
        nonlocal shared_empty_rows
        # Candidate lookups use concurrent workers on this one snapshot.
        # A savepoint must remain paired with its own query until release.
        with query_lock, source.transaction(), source.cursor(row_factory=dict_row) as cur:
            shared_empty = statement == shared_empty_query and tuple(params) == tuple(
                shared_empty_params
            )
            if shared_empty and shared_empty_rows is not None:
                return deepcopy(shared_empty_rows)
            # Replace only the full, known canonical subquery. All consumer
            # joins, pagination, aggregates, parameters and row ordering remain
            # those of the original business reader.
            if indexed_flow and directory in statement:
                statement = statement.replace(directory, "pg_temp.costflow_edition_directory")
            for original, cached in fact_queries.items():
                if original in statement:
                    prefix, _, suffix = statement.partition(original)
                    # The project cost-code ancestry query also consumes the
                    # unfiltered leaf CTE for parent candidates. Its rows can
                    # differ from the recognized cost facts in the temp table.
                    if "canonical_flow_cost_facts_project_leaves" not in prefix + suffix:
                        statement = prefix + cached + suffix
                    break
            cur.execute(statement, params)
            rows = cur.fetchall()
            if shared_empty:
                # This unscoped anti-join reads the same original records for
                # every project. Project-specific coverage and proof checks
                # still run on their own inputs in this repeatable-read export.
                shared_empty_rows = deepcopy(rows)
            return rows

    class EditionReadModels(PostgresReadModelProvider):
        _directory_ids = None

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            if not reuse_inputs:
                # One online transfer uses a single scope and view. The exporter's
                # cross-view copies serve no later consumer in this transaction.
                self._analysis_rows_cache = None
                return
            # These inputs are immutable for the life of the PostgreSQL
            # repeatable-read transaction. Keep only the last project's
            # results and return an owned copy to each view assembler.
            for name in (
                "project_info",
                "vendor_master",
                "cost_code_dict",
                "_contract_links",
                "contract_ledger",
                "off_process_costs",
                "source_projection_coverage",
                "project_input_coverage",
                "scope_status_flow_identity",
                "financial_summary",
            ):
                reader = lru_cache(maxsize=2)(getattr(self, name))

                def read(*args, _reader=reader, **kwargs):
                    return deepcopy(_reader(*args, **kwargs))

                setattr(self, name, read)

        def complete_analysis_projection(self, *, view_key, project_ids, limit=1000, cursor=""):
            # The organization cost-code reader builds the complete ordered set
            # before slicing each HTTP page. Here the producer and consumer share
            # one immutable local transaction; a larger batch avoids rebuilding
            # that same set for each thousand rows. Cursors still cover overflow.
            if view_key == "cost_code" and len(project_ids) > 1:
                return self.analysis_projection(
                    view_key=view_key,
                    project_ids=project_ids,
                    limit=65536,
                    max_limit=65536,
                    cursor=cursor,
                )
            if view_key == "payment":
                # Preserve the payment query and aggregation. Small estimated
                # cardinalities otherwise trigger repeated full scans per leaf.
                with source.transaction(force_rollback=True):
                    source.execute("SET LOCAL jit=off")
                    source.execute("SET LOCAL enable_nestloop=off")
                    return super().complete_analysis_projection(
                        view_key=view_key, project_ids=project_ids, limit=limit, cursor=cursor
                    )
            return super().complete_analysis_projection(
                view_key=view_key, project_ids=project_ids, limit=limit, cursor=cursor
            )

        def active_project_ids(self):
            if self._directory_ids is None:
                self._directory_ids = super().active_project_ids()
            return self._directory_ids

        def _flow_scope_generation(
            self, project_ids, global_revision, generated_at, *, allow_unpublished=False
        ):
            if (
                len(project_ids) == 1
                and project_ids[0].startswith("raw:")
                and project_ids[0] not in native_projects
                and project_ids[0] in self.active_project_ids()
            ):
                # The directory's original-name group has no independent facts
                # head. Both its count and its scoped rows come from this same
                # physical FLOW output inside the immutable backup transaction.
                return global_revision, generated_at
            return super()._flow_scope_generation(
                project_ids, global_revision, generated_at, allow_unpublished=allow_unpublished
            )

        def read_complete_flow_projection_at_event(self, **options):
            if options.get("project_ids"):
                return super().read_complete_flow_projection_at_event(**options)
            # Use the production complete-scan settings on the exporter's
            # injected connection. Roll back only these local planner settings.
            with source.transaction(force_rollback=True):
                source.execute("SET LOCAL jit=off")
                source.execute("SET LOCAL enable_nestloop=off")
                return super().read_complete_flow_projection_at_event(**options)

        def analysis_projection(self, **options):
            selected = options.get("project_ids") or ()
            if (
                len(selected) == 1
                and selected[0].startswith("raw:")
                and selected[0] not in native_projects
            ):
                # Original-name groups have financials and source rows but no
                # project-master facts head. Use the normal scoped projection.
                return self._scoped_analysis_projection(**options)
            return super().analysis_projection(**options)

    return EditionReadModels("", org_id=org, query_runner=query, query_runner_trust_jsonb=True)


def verified_view(
    org,
    project,
    view,
    sequence,
    payload,
    *,
    native_flow=False,
    selection=(),
    row_schema="flow_row_buckets.v1",
):

    from costflow.services.cloud_runtime import (
        CloudScope,
        SnapshotEnvelope,
        SnapshotManifest,
        _verify_snapshot,
        canonical_snapshot_content_hash,
    )
    from costflow.services.cloud_view_authority import validate_view_snapshot

    schema = "snapshot_canonical.v1"
    if native_flow:
        from business_api.runtime_snapshot_transfer import (
            bind_flow_bucket_row_hash,
            bind_flow_data_revision,
        )
        from costflow.services.flow_bucket_hash import (
            TEMPLATE_ROW_SCHEMA,
            TEMPLATE_ROWS_SCHEMA,
            FlowBucketIndex,
            bundle_root_context,
        )
        from costflow.services.flow_row_store import FlowRowStore

        payload = bind_flow_data_revision(payload)
        if row_schema == TEMPLATE_ROWS_SCHEMA:
            payload = {**payload, "row_hash_schema": TEMPLATE_ROW_SCHEMA}
        elif row_schema != "flow_row_buckets.v1":
            raise ValueError("unsupported FLOW row checksum negotiation")
        binding = dict(revision=payload["projection_revision"], scope_key=project, view_key=view)
        index = FlowBucketIndex(bundle_root_context(binding, payload), payload["rows"])
        payload = bind_flow_bucket_row_hash(binding, payload, index.manifest())
        rows = FlowRowStore(bundle_root_context(binding, payload), payload["rows"])
        payload = {**payload, "rows": rows}
        schema, digest = rows.bucket_index.schema, rows.bucket_index.root
    else:
        digest = canonical_snapshot_content_hash(payload)
    paging = payload.get("paging") or {}
    state = payload.get("state")
    if (
        state not in {"ready", "verified_empty"}
        or payload.get("complete") is not True
        or paging.get("has_more")
        or paging.get("next_cursor")
        or paging.get("query_hash")
    ):
        raise ValueError(f"complete publication unavailable for {view}")
    scope = CloudScope("desktop-business-export", org, project, view, selection)
    metadata = payload["presentation"]["metadata"]
    manifest = SnapshotManifest(
        scope,
        str(payload.get("projection_revision") or f"{view}:{sequence}:{digest[:16]}"),
        digest,
        sequence,
        content_hash_schema=schema,
        total_count=payload["total_count"],
        full_content_hash=paging.get("full_content_hash", ""),
        logical_hash=paging.get("logical_hash", ""),
        authoritative_footer=metadata.get("authoritative_footer", {}),
        state=state,
        presentation_contract_version=payload["presentation_contract_version"],
    )
    envelope = SnapshotEnvelope(manifest, payload)
    _verify_snapshot(envelope, expected=manifest)
    validate_view_snapshot(envelope, expected_scope=scope)
    return envelope


def desktop_group_revision(provider, user, view):
    from hashlib import sha256

    from psycopg.rows import tuple_row

    from costflow.services.business_collections import directory_bytes

    from .desktop_record_reads import _state

    with provider._connection_pool().connection() as source, source.transaction():
        source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        with source.cursor(row_factory=tuple_row) as cur:
            tables = _state(cur)
        reader = edition_read_model_provider(source, user.org_id, ())
        preferences = reader.user_column_preferences(user_id=user.user_id, view_key=view)
    return sha256(directory_bytes([tables, preferences])).hexdigest()


def desktop_group_snapshot(
    provider,
    user,
    *,
    view,
    scope,
    sequence,
    event_scopes,
    projects,
    source_keys,
    limit,
    contract,
    expected_revision,
    row_schema,
):
    """Read published rows for an original-name group in one database snapshot."""
    import asyncio
    from hashlib import sha256

    from psycopg.rows import tuple_row

    from costflow.services.business_collections import directory_bytes

    from .change_events import _normalized_scope_keys
    from .desktop_record_reads import _state
    from .read_models import ReadModelUnavailable
    from .runtime_snapshot_builder import (
        _compact_runtime_payload,
        _runtime_complete_snapshot_payload,
    )

    with provider._connection_pool().connection() as source, source.transaction():
        source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        with source.cursor(row_factory=tuple_row) as cur:
            tables = _state(cur)
            cur.execute(
                "SELECT coalesce(max(delivery_sequence),0) FROM business_change_events "
                "WHERE scope_key=ANY(%s)",
                (list(_normalized_scope_keys(scope, event_scopes)),),
            )
            if cur.fetchone()[0] != sequence:
                raise ReadModelUnavailable("original group publication changed during the read")
            cur.execute(
                "SELECT project_id FROM cloud_project_master WHERE org_id=%s AND coalesce(is_deleted,0)=0",
                (user.org_id,),
            )
            masters = {project for (project,) in cur}
        reader = edition_read_model_provider(source, user.org_id, masters, reuse_inputs=False)
        active = set(reader.active_project_ids())
        selected = set(projects) if projects else active if scope == "__org__" else {scope}
        if (scope != "__org__" and scope not in active) or not selected <= active:
            raise ReadModelUnavailable("original group unavailable in current project directory")
        # Preserve the normal pending-publication fence for every real master in
        # a combined view. Original-name groups have physical financial rows
        # and FLOW rows, but have no project-master facts head to require.
        native = tuple(sorted(selected & masters))
        if native:
            reader.require_runtime_project_inputs(
                {"view_key": view, "scope_key": "__org__", "project_ids": native}
            )
        preferences = reader.user_column_preferences(user_id=user.user_id, view_key=view)
        if sha256(directory_bytes([tables, preferences])).hexdigest() != expected_revision:
            raise ReadModelUnavailable("scoped publication changed before the read")
        payload = asyncio.run(
            _runtime_complete_snapshot_payload(
                reader,
                view_key=view,
                scope_key=scope,
                user=user,
                limit=limit,
                source_keys=source_keys,
                project_ids=projects,
                preferences=preferences,
                event_sequence=sequence,
                presentation_contract_version=contract,
                complete_flow=view == "flow",
                independent_flow_financial=view == "flow",
            )
        )
        payload = _compact_runtime_payload(view, payload)
        envelope = verified_view(
            user.org_id,
            scope,
            view,
            sequence,
            payload,
            native_flow=view == "flow",
            selection=projects,
            row_schema=row_schema,
        )
        return envelope.payload, envelope.manifest.content_hash, envelope.manifest.revision, ""
