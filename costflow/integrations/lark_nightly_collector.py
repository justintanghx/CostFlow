"""Read all registered Lark roles into a bounded, caller-owned candidate sink.

Default sink discards raw bodies and returns capture-only receipts. A qualified
mapper may consume the same streamed pages to build candidate inputs, without
another API transport or a second set of source-selection rules. This module
does not install a timer, enable a scheduler or publish business data.
"""

from __future__ import annotations

import hashlib
import json

from costflow.integrations.lark_api_capture import CaptureError
from costflow.integrations.lark_api_registry import SourceRegistration, registered_sources
from costflow.integrations.lark_live_capture import LarkLiveCapture
from costflow.integrations.lark_master_candidates import MasterCandidateMapper
from costflow.integrations.lark_read_transport import LarkReadTransport


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


class _CaptureOnlySink:
    async def base_schema(self, _source_id, _schema):
        pass

    async def base_page(self, _source_id, _page, _cursor, _envelope, _receipt):
        pass

    async def sheet_page(self, _source_id, _token, _sheet_id, _proof,
                         _region, _values, _formulas):
        pass


class LarkNightlyCollector:
    """Callable by ApiNightlyWorker; incomplete business mapping cannot publish."""

    def __init__(self, *, transport_factory=LarkReadTransport, sink=None,
                 capture_unit="all", stable_project_identity: bool = False,
                 project_hierarchy: bool = False):
        business_roles = {"sfh_budget", "budget_directory",
                          "sfh_contracts", "adu_contracts"}
        if capture_unit not in ({"all", "business", "flow", "master:project_master",
                                 "master:vendor_master"}
                                | {f"business:{source}" for source in business_roles}
                                | {f"flow:{source}" for source in
                                   ("speed_1", "speed_2", "speed_3", "payment")}):
            raise ValueError("lark_capture_unit_invalid")
        self.transport_factory = transport_factory
        self.sink = sink or _CaptureOnlySink()
        self.capture_unit = capture_unit
        self.stable_project_identity = stable_project_identity
        self.project_hierarchy = project_hierarchy

    async def __call__(self, _claim):
        snapshots = {}
        sources = {source.source_id: source for source in registered_sources()}
        selected_business = (self.capture_unit.split(":", 1)[1]
                             if self.capture_unit.startswith("business:") else None)
        async with self.transport_factory() as transport:
            reader = LarkLiveCapture(transport)

            async def mark_source(source_id, token="", sheet_id=""):
                progress = getattr(self.sink, "capture_progress", None)
                if callable(progress):
                    await progress(source_id, token, sheet_id)

            async def capture_original_form(source: SourceRegistration):
                # Explicit evidence-only capability. This registered reader path
                # does not depend on optional business candidate modules.
                from pathlib import Path

                from costflow.integrations.original_form_projection import (
                    make_original_form_projector,
                )

                if not all(callable(getattr(self.sink, name, None)) for name in
                    ("original_form_schema", "original_form_page", "original_form_complete")):
                    raise ValueError("original_form_sink_incomplete")
                spec = json.loads(Path(__file__).with_name("original_form_whitelist.json").read_text(encoding="utf8"))[source.source_id]
                projector = None

                async def on_schema(schema):
                    nonlocal projector
                    projector = make_original_form_projector(spec, source, schema)
                    ids = {field["field_id"] for field in spec["fields"]}
                    await self.sink.original_form_schema(source.source_id,
                        [field for field in schema if field["field_id"] in ids])

                async def on_page(page, cursor, envelope, receipt):
                    await self.sink.original_form_page(source.source_id, page, cursor, envelope, receipt)

                await mark_source(source.source_id, source.document_token)
                _, _, result, schema_hash = await reader.base(source, on_page,
                    schema_observer=on_schema, projector=lambda envelope: projector(envelope))
                await self.sink.original_form_complete(source.source_id, result, schema_hash)
                snapshots[source.source_id] = _digest([result.semantic_hash, schema_hash,
                    result.unique_count, result.provider_total])

            async def capture_base(source: SourceRegistration):
                if (source.source_id in {"payment", "speed_1", "speed_2", "speed_3"}
                        and callable(getattr(self.sink, "original_form_page", None))):
                    await capture_original_form(source)
                    return
                from costflow.integrations.lark_candidate_projection import bind_candidate_fields, contract_amount_currency, project_candidate_page
                from costflow.integrations.lark_contract_observations import contract_observation
                from costflow.integrations.lark_source_observations import contract_source_observation
                await mark_source(source.source_id, source.document_token)
                bound = None
                currency = None
                contract_sink = (source.source_id in {"sfh_contracts", "adu_contracts"}
                                 and hasattr(self.sink, "contract_observations"))
                resolved = await reader.resolve(source) if contract_sink else source
                async def on_schema(schema):
                    nonlocal bound, currency
                    bound = bind_candidate_fields(source.source_id, schema)
                    if contract_sink:
                        currency = contract_amount_currency(source.source_id, schema, bound)
                        policy = getattr(self.sink, "contract_currency", None)
                        if callable(policy) and policy(source.source_id) != currency:
                            raise CaptureError("lark_contract_currency_policy_mismatch")
                    selected = {name for name, _ in bound.values()}
                    await self.sink.base_schema(source.source_id, [
                        field for field in schema if field["field_name"] in selected])

                async def on_page(page, cursor, envelope, receipt):
                    raw_page = getattr(self.sink, "raw_base_page", None)
                    if callable(raw_page):
                        await raw_page(source.source_id, page, cursor, envelope,
                                       receipt, resolved.bitable_target())
                    projected = (envelope if getattr(self.sink, "persists_projected_flow",
                                                  lambda _source_id: False)(source.source_id)
                                 else project_candidate_page(envelope, bound,
                                                             source_id=source.source_id))
                    await self.sink.base_page(source.source_id, page, cursor, projected, receipt)
                    if contract_sink:
                        if currency is None:
                            raise CaptureError("lark_contract_currency_unqualified")
                        observations, issues, placeholders = [], [], 0
                        source_rows = []
                        raw_by_id = {item["record_id"]: item["fields"]
                                     for item in envelope["data"]["items"]}
                        selected_names = {name for name, _ in bound.values()}
                        for record in projected["data"]["items"]:
                            raw_fields = raw_by_id[record["record_id"]]
                            unselected_count = sum(
                                name not in selected_names and value not in (None, "", [], {})
                                for name, value in raw_fields.items())
                            try:
                                observation = contract_observation(
                                    source.source_id, resolved.bitable_target(), record,
                                    currency=currency)
                            except ValueError as exc:
                                reason = str(exc)
                                issues.append({"record_id": record["record_id"], "reason": reason})
                                source_rows.append((record["record_id"], contract_source_observation(
                                    source.source_id, record, outcome="issue", reason=reason,
                                    unselected_present_count=unselected_count)))
                                continue
                            if observation is None:
                                placeholders += 1
                                outcome = "known_fields_empty"
                            else:
                                observations.append(observation)
                                outcome = "parsed"
                            source_rows.append((record["record_id"], contract_source_observation(
                                source.source_id, record, outcome=outcome,
                                reason=("contract_project_unassigned"
                                        if observation is not None
                                        and not observation.project_name
                                        and observation.award_category != "lost" else None),
                                unselected_present_count=unselected_count)))
                        observe_page = getattr(self.sink, "source_observation_page", None)
                        if callable(observe_page):
                            await observe_page(source.source_id, page, source_rows)
                        await self.sink.contract_observations(
                            source.source_id, page, cursor, tuple(observations),
                            tuple(issues), placeholders)

                options = {}
                if getattr(self.sink, "persists_projected_flow",
                           lambda _source_id: False)(source.source_id):
                    options["projector"] = lambda envelope: project_candidate_page(
                        envelope, bound, source_id=source.source_id)
                _resolved, _schema, result, schema_hash = await reader.base(
                    resolved, on_page, schema_observer=on_schema, **options,
                )
                if hasattr(self.sink, "base_complete"):
                    await self.sink.base_complete(source.source_id, result, schema_hash)
                snapshots[source.source_id] = _digest([result.semantic_hash, schema_hash,
                                                       result.unique_count, result.provider_total])

            async def capture_master(name):
                await mark_source(name, sources[name].document_token,
                                  sources[name].sheet_id)
                source = await reader.resolve(sources[name])
                if source.sheet_id not in await reader.sheets(source.document_token):
                    raise CaptureError("lark_master_sheet_missing")
                master = MasterCandidateMapper(name, document_token=source.document_token,
                                               sheet_id=source.sheet_id, tenant=source.tenant,
                                               stable_project_identity=self.stable_project_identity,
                                                project_hierarchy=self.project_hierarchy)

                async def on_master(region, values, formulas):
                    mapped = values
                    for _, letter, header in master.approved_columns:
                        if region.startswith(f"{source.sheet_id}!{letter}1:"):
                            first = values[0][0] if values and values[0] else None
                            # Only the registered six-column project directory has a
                            # known missing heading. Never edit raw evidence or accept
                            # a formula, a renamed column, or the four-column layout.
                            if (name == "project_master" and master.project_hierarchy
                                    and source.sheet_id == sources[name].sheet_id
                                    and source.tenant == sources[name].tenant
                                    and letter == "B" and header == "Name"
                                    and values and values[0] in ([None], [""])
                                    and formulas and formulas[0] in ([None], [""])):
                                mapped = [[header], *values[1:]]
                            elif first != header:
                                raise CaptureError("lark_master_header_changed")
                    await self.sink.sheet_page(name, source.document_token, source.sheet_id,
                                               {"kind": "registered_master_sheet"},
                                               region, values, formulas)
                    master.add_page(region, mapped, formulas)

                result = await reader.sheet(source.document_token, source.sheet_id, on_master,
                                            columns=tuple(item[0] for item in master.approved_columns))
                lookup = getattr(self.sink, "previous_project_ids", None)
                if (master.project_hierarchy and callable(lookup)
                        and any(i > 1 and master.observed["B"].get(i) not in (None, "")
                                and (value is None or isinstance(value, str) and not value.strip())
                                for i, value in master.observed["A"].items())):
                    previous = await lookup(source.tenant, source.document_token, source.sheet_id)
                    candidates = master.candidates(previous_project_ids=previous)
                else:
                    candidates = master.candidates()
                if hasattr(self.sink, "master_candidates"):
                    await self.sink.master_candidates(name, candidates)
                if hasattr(self.sink, "master_complete"):
                    await self.sink.master_complete(name, result)
                snapshots[name] = _digest([source.document_token, source.sheet_id,
                                           result.semantic_hash, result.revision,
                                           _digest(candidates)])

            # Shared project/vendor ownership must be available before a
            # contract or budget is allowed to bind a source name.
            master_names = ((self.capture_unit.split(":", 1)[1],)
                            if self.capture_unit in {"master:project_master", "master:vendor_master"}
                            else ("project_master",)
                            if selected_business in {"sfh_budget", "budget_directory"}
                            else ("project_master", "vendor_master"))
            evidence_only = (self.capture_unit == "flow" or self.capture_unit.startswith("flow:")) and callable(getattr(self.sink, "original_form_page", None))
            for name in (() if evidence_only else master_names):
                await capture_master(name)

            if self.capture_unit in {"master:project_master", "master:vendor_master"}:
                return {"snapshots": snapshots, "capture_only": True,
                        "capture_unit": self.capture_unit}

            if self.capture_unit == "flow" or self.capture_unit.startswith("flow:"):
                if hasattr(self.sink, "start"):
                    await self.sink.start(reader)
                flow_names = ((self.capture_unit.split(":", 1)[1],)
                              if self.capture_unit.startswith("flow:") else
                              ("speed_1", "speed_2", "speed_3", "payment"))
                for name in flow_names:
                    await capture_base(sources[name])
                return {"snapshots": snapshots, "capture_only": True,
                        "capture_unit": self.capture_unit}

            contract_names = ((selected_business,) if selected_business in
                              {"sfh_contracts", "adu_contracts"} else
                              () if selected_business else
                              ("sfh_contracts", "adu_contracts"))
            for name in contract_names:
                await capture_base(sources[name])

            if selected_business in {"sfh_contracts", "adu_contracts"}:
                return {"snapshots": snapshots, "capture_only": True,
                        "capture_unit": self.capture_unit}

            from costflow.integrations.lark_budget_grid import LarkBudgetGrid
            from costflow.integrations.lark_budget_selection import budget_version_choice, paused_sfh_sheet_ids
            from costflow.integrations.lark_candidate_projection import bind_candidate_fields, project_candidate_page

            if selected_business != "budget_directory":
                sfh = sources["sfh_budget"]
                sfh_parts = []
                try:
                    await mark_source("sfh_budget", sfh.document_token)
                    sfh_plan = await reader.sfh_source_plan()
                    sfh_inventory = (await reader.sheets(sfh.document_token)
                                     if selected_business == "sfh_budget" else None)
                    if sfh_inventory is not None and not set(sfh_plan) <= set(sfh_inventory):
                        raise CaptureError("sfh_source_inventory_changed")
                    observe_plan = getattr(self.sink, "source_plan", None)
                    if callable(observe_plan):
                        await observe_plan("sfh_budget", sfh_plan if sfh_inventory is None
                                           else {"selected": sfh_plan,
                                                 "inventory": sfh_inventory})
                    for sheet_id, proof in sorted(sfh_plan.items()):
                        await mark_source("sfh_budget", sfh.document_token, sheet_id)
                        grid = LarkBudgetGrid(sheet_id) if hasattr(self.sink, "budget_grid") else None
                        async def on_sfh(region, values, formulas, *, sheet_id=sheet_id, proof=proof,
                                         grid=grid):
                            await self.sink.sheet_page("sfh_budget", sfh.document_token, sheet_id,
                                                       proof, region, values, formulas)
                            if grid is not None:
                                grid.add_page(region, values, formulas)

                        part = await reader.sheet(
                            sfh.document_token, sheet_id, on_sfh,
                            require_paired_revision=True,
                        )
                        if grid is not None:
                            grid.complete(rows=part.rows, columns=part.columns)
                            await self.sink.budget_grid("sfh_budget", sfh.document_token,
                                                        sheet_id, proof, grid, part)
                        sfh_parts.append([sheet_id, proof, part.semantic_hash, part.revision])
                    if sfh_inventory is not None:
                        for sheet_id in sorted(set(sfh_inventory) - set(sfh_plan)):
                            await mark_source("sfh_budget", sfh.document_token, sheet_id)
                            proof = {"kind": "unselected_sheet",
                                     "inventory": sfh_inventory[sheet_id]}
                            if sheet_id in paused_sfh_sheet_ids():
                                observe_unselected = getattr(
                                    self.sink, "budget_unselected", None)
                                if callable(observe_unselected):
                                    await observe_unselected(
                                        "sfh_budget", sfh.document_token, sheet_id,
                                        proof, None)
                                sfh_parts.append([sheet_id, proof,
                                                  _digest(sfh_inventory[sheet_id]), None])
                                continue
                            async def on_unselected(region, values, formulas, *,
                                                    sheet_id=sheet_id, proof=proof):
                                await self.sink.sheet_page(
                                    "sfh_budget", sfh.document_token, sheet_id,
                                    proof, region, values, formulas)
                            part = await reader.sheet(
                                sfh.document_token, sheet_id, on_unselected,
                                require_paired_revision=True)
                            observe_unselected = getattr(
                                self.sink, "budget_unselected", None)
                            if callable(observe_unselected):
                                await observe_unselected(
                                    "sfh_budget", sfh.document_token, sheet_id,
                                    proof, part)
                            sfh_parts.append([sheet_id, proof, part.semantic_hash,
                                              part.revision])
                except CaptureError:
                    hold = getattr(self.sink, "hold_source_role", None)
                    if not callable(hold):
                        raise
                    await hold("sfh_budget")
                snapshots["sfh_budget"] = _digest(sfh_parts)

            if selected_business == "sfh_budget":
                return {"snapshots": snapshots, "capture_only": True,
                        "capture_unit": self.capture_unit}

            directory_bound = None
            directory_schema_hash = None

            async def on_directory(page, cursor, envelope, receipt):
                raw_page = getattr(self.sink, "raw_base_page", None)
                if callable(raw_page):
                    await raw_page("budget_directory", page, cursor, envelope,
                                   receipt, None)
                await self.sink.base_page("budget_directory", page, cursor,
                                          project_candidate_page(envelope, directory_bound), receipt)

            async def on_directory_schema(schema):
                nonlocal directory_bound, directory_schema_hash
                directory_schema_hash = _digest(schema)
                directory_bound = bind_candidate_fields("budget_directory", schema)
                selected = {name for name, _ in directory_bound.values()}
                await self.sink.base_schema("budget_directory", [
                    field for field in schema if field["field_name"] in selected])

            await mark_source("budget_directory", sources["budget_directory"].document_token)
            links, directory_capture = await reader.budget_links(on_directory, on_directory_schema)
            if hasattr(self.sink, "base_complete"):
                await self.sink.base_complete("budget_directory", directory_capture,
                                              directory_schema_hash)
            observe_plan = getattr(self.sink, "source_plan", None)
            if callable(observe_plan):
                await observe_plan("budget_directory", [
                    {"record_id": row.project_identity,
                     "state": row.state, "project_name": row.project_name,
                     "link": (None if row.link is None else
                              {"kind": row.link.kind, "token": row.link.token,
                               "sheet_id": row.link.sheet_id})}
                    for row in links])
            documents = {}
            for observation in links:
                if observation.state != "ready":
                    continue  # Missing/anomalous link is never a business deletion.
                link = observation.link
                key = (link.kind, link.token)
                documents.setdefault(key, []).append((link, observation.project_name))
            if len(documents) > 400:
                raise CaptureError("lark_budget_document_bound")
            directory_parts = []
            for (kind, token), named_edges in sorted(documents.items()):
                edges = [edge for edge, _ in named_edges]
                source = SourceRegistration("budget_child", "budget_directory", kind, token)
                await mark_source("budget_directory", token)
                resolved = await reader.resolve(source)
                explicit = {edge.sheet_id for edge in edges if edge.sheet_id}
                # A link with no sheet identifies a workbook, not its first tab.
                choice = budget_version_choice(resolved.document_token)
                if choice is not None:
                    sheet_ids = {choice["selected_sheet_id"]}
                    metadata = await reader.sheets(
                        resolved.document_token, selected_sheet_ids=frozenset(sheet_ids))
                    if not sheet_ids <= set(metadata):
                        raise CaptureError("lark_user_selected_budget_sheet_missing")
                else:
                    selected = (frozenset(explicit) if all(edge.sheet_id for edge in edges)
                                else None)
                    metadata = await reader.sheets(
                        resolved.document_token, selected_sheet_ids=selected)
                    if not explicit <= set(metadata):
                        raise CaptureError("lark_budget_link_sheet_missing")
                    sheet_ids = set(metadata) if any(not edge.sheet_id for edge in edges) else explicit
                for sheet_id in sorted(sheet_ids):
                    await mark_source("budget_directory", resolved.document_token, sheet_id)
                    proof = {"kind": "budget_link", "source_kind": kind, "source_token": token,
                             "linked_projects": sorted(edge.project_identity for edge in edges
                                                       if choice or edge.sheet_id in ("", sheet_id)),
                             "linked_project_names": sorted({name for edge, name in named_edges
                                                             if choice or edge.sheet_id in ("", sheet_id)}),
                             "user_selected_sheet": bool(choice),
                             "observed_link_sheet_ids": sorted(explicit),
                             "link_disagreement": bool(choice and explicit and explicit != {sheet_id})}

                    grid = LarkBudgetGrid(sheet_id) if hasattr(self.sink, "budget_grid") else None
                    async def on_child(region, values, formulas, *, sheet_id=sheet_id,
                                       proof=proof, document_token=resolved.document_token,
                                       grid=grid):
                        await self.sink.sheet_page("budget_directory", document_token,
                                                   sheet_id, proof, region, values, formulas)
                        if grid is not None:
                            grid.add_page(region, values, formulas)

                    part = await reader.sheet(
                        resolved.document_token, sheet_id, on_child,
                        require_paired_revision=True,
                    )
                    if grid is not None:
                        grid.complete(rows=part.rows, columns=part.columns)
                        await self.sink.budget_grid("budget_directory", resolved.document_token,
                                                    sheet_id, proof, grid, part)
                    directory_parts.append([resolved.document_token, sheet_id,
                                            part.semantic_hash, part.revision, proof])
                    if len(directory_parts) > 1000:
                        raise CaptureError("lark_budget_sheet_bound")
            snapshots["budget_directory"] = _digest(
                [directory_capture.semantic_hash, directory_capture.unique_count,
                 len([row for row in links if row.state != "ready"]), directory_parts]
            )

            if selected_business == "budget_directory":
                return {"snapshots": snapshots, "capture_only": True,
                        "capture_unit": self.capture_unit}

            if self.capture_unit == "business":
                return {"snapshots": snapshots, "capture_only": True,
                        "capture_unit": "business"}

            # Source-refresh leases have a 30-minute hard deadline. Start the
            # durable FLOW runs only after the potentially long budget/workbook
            # discovery; no partial FLOW run is needed for an invalid budget.
            if hasattr(self.sink, "start"):
                await self.sink.start(reader)
            for name in ("speed_1", "speed_2", "speed_3", "payment"):
                await capture_base(sources[name])

        if set(snapshots) != set(sources):
            raise CaptureError("lark_role_capture_incomplete")
        if not hasattr(self.sink, "finish"):
            return {"snapshots": snapshots, "capture_only": True}
        prepared = await self.sink.finish(snapshots)
        if not isinstance(prepared, dict) or prepared.get("snapshots") != snapshots:
            raise CaptureError("lark_candidate_sink_incomplete")
        return prepared
