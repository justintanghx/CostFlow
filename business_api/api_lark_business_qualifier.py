"""Default live qualifier using shared name and budget business rules.

Master directories do not need project numbers. A budget needs a reviewed
source profile and the shared row-role writer. Contract amounts still require
proven per-record financial grain before they can be published.
"""

from __future__ import annotations

from dataclasses import replace

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.integrations.lark_budget_qualification import (
    QualifiedBudgetProfile,
    budget_candidate_from_grid,
    linked_sfh_budget_profile,
    reviewed_budget_profiles,
)
from costflow.integrations.lark_budget_selection import sfh_sheet_selection
from costflow.integrations.lark_business_mapping import name_key
from costflow.integrations.lark_contract_grain_review import CRESCENT_THREE_CONTRACTS
from costflow.integrations.lark_master_qualification import (
    LarkMasterQualification,
    NameQualification,
)
from costflow.project_map import _name_key
from costflow.services.supplier_identity import (
    confirmed_supplier_owner,
    supplier_financial_name_conflict,
    supplier_resolver,
)


class ApiLarkBusinessQualifier(LarkMasterQualification):
    version = "lark.business.shared-finance.v7-company-usd"

    def __init__(self, *, budget_profiles=None, cost_code_index=None):
        # Profiles must come from a reviewed source-qualification pass. Merely
        # seeing a tab or a numeric footer cannot select a budget version.
        self._provided_budget_profiles = budget_profiles
        self._provided_cost_code_index = cost_code_index
        self.begin_capture()

    def begin_capture(self):
        """Keep master snapshots and conservative grain holds within one capture."""
        super().__init__()
        self.budget_profiles = (reviewed_budget_profiles()
                                if self._provided_budget_profiles is None
                                else self._provided_budget_profiles)
        # A runtime dictionary is read again for the next capture. Explicit
        # caller-supplied indexes remain available for isolated qualification.
        self.cost_code_index = self._provided_cost_code_index
        self._contract_grains = {"sfh_contracts": {}, "adu_contracts": {}}
        self._reviewed_contract_ids = set()
        self._persisted_supplier_resolver = None
        self._confirmed_alias_bindings = {}
        self._alias_proofs = {}

    async def bind_supplier_aliases(self, pool, *, org_id, source_capture_hash):
        """Use only existing active entity bindings to the captured directory.

        The snapshot hash travels with a qualified contract and is checked
        against the sealed vendor receipt before publication. An unbound
        persisted alias is deliberately unavailable to this qualifier.
        """
        if self._vendors is None or not source_capture_hash or org_id != "local":
            raise ValueError("api_vendor_alias_capture_unqualified")
        async with pool.connection() as conn:
            result = await conn.execute(
                """select master.vendor_id,master.vendor_name,master.vendor_number,
                   master.recognition_aliases,master.revision as vendor_revision,
                   binding.provider_identity,binding.revision as binding_revision,
                   binding.source_active,binding.source_values
                   from cloud_vendor_master master
                   left join business_api_entity_bindings binding
                     on binding.org_id=master.org_id
                    and binding.entity_type='vendor_master'
                    and binding.entity_id=master.vendor_id
                   where master.org_id=%s and coalesce(master.is_deleted,0)=0
                   order by master.vendor_id,binding.provider_key""",
                (org_id,),
            )
            rows = [dict(row) for row in await result.fetchall()]
        masters = {str(row["vendor_id"]): row for row in rows}
        self._persisted_supplier_resolver = supplier_resolver(masters.values())
        binding_counts = {}
        for row in rows:
            if row.get("provider_identity") is not None:
                vendor_id = str(row["vendor_id"])
                binding_counts[vendor_id] = binding_counts.get(vendor_id, 0) + 1
        current = {
            self._vendor_sources[row["vendor_id"]]: row["vendor_name"]
            for row in self._vendors
        }
        bindings = {}
        for row in rows:
            vendor_id = str(row["vendor_id"])
            identity = row.get("provider_identity")
            source_values = row.get("source_values")
            if (row.get("source_active") is not True
                    or binding_counts.get(vendor_id) != 1
                    or not isinstance(identity, (list, tuple))
                    or tuple(identity) not in current
                    or not isinstance(source_values, dict)
                    or source_values.get("vendor_name") != current[tuple(identity)]
                    or not isinstance(row.get("vendor_revision"), int)
                    or not isinstance(row.get("binding_revision"), int)):
                continue
            bindings.setdefault(vendor_id, []).append({
                "vendor_id": vendor_id,
                "vendor_revision": row["vendor_revision"],
                "binding_revision": row["binding_revision"],
                "source_identity": list(identity),
                "source_vendor_name": current[tuple(identity)],
                "source_capture_hash": source_capture_hash,
            })
        self._confirmed_alias_bindings = {
            vendor_id: items[0] for vendor_id, items in bindings.items()
            if len(items) == 1
        }

    def vendor(self, name):
        if (self._persisted_supplier_resolver is not None
                and supplier_financial_name_conflict(self._persisted_supplier_resolver, name)):
            return NameQualification("ambiguous", None)
        source = super().vendor(name)
        if source.state != "unmatched" or self._persisted_supplier_resolver is None:
            return source
        owner = confirmed_supplier_owner(self._persisted_supplier_resolver, name)
        if owner is None or owner.method != "alias":
            return source
        proof = self._confirmed_alias_bindings.get(str(owner.vendor_id))
        if proof is None:
            return source
        self._alias_proofs[_name_key(name)] = proof | {"alias": name}
        return NameQualification("confirmed", tuple(proof["source_identity"]))

    async def bind_cost_code_index(self, pool, *, org_id):
        """Read the current shared dictionary once, through the existing runtime pool."""
        if self.cost_code_index is not None:
            return
        if not isinstance(org_id, str) or not org_id:
            raise ValueError("api_cost_code_dictionary_org_invalid")
        async with pool.connection() as conn:
            result = await conn.execute(
                "select code,description,desc_zh,scope_en,scope_zh,level,sort_index "
                "from cloud_cost_code_dict where org_id=%s and coalesce(is_deleted,0)=0 "
                "order by sort_index,code limit 10001", (org_id,)
            )
            rows = await result.fetchall()
        if not rows or len(rows) > 10000:
            raise ValueError("api_cost_code_dictionary_unqualified")
        entries = []
        for row in rows:
            code = str(row["code"] or "").strip()
            if not code:
                raise ValueError("api_cost_code_dictionary_unqualified")
            entries.append(CostCodeEntry(
                code, str(row["description"] or ""), str(row["desc_zh"] or ""),
                str(row["scope_en"] or ""), str(row["scope_zh"] or ""),
                int(row["level"] or 3), int(row["sort_index"] or 0),
            ))
        self.cost_code_index = CostCodeIndex(entries)

    def contract_decisions(self, source_id, observations):
        if source_id not in {"sfh_contracts", "adu_contracts"}:
            raise ValueError("api_contract_source_unqualified")
        decisions = []
        for observation in observations:
            identity = observation.identity
            reviewed = (source_id == CRESCENT_THREE_CONTRACTS.source_id
                        and CRESCENT_THREE_CONTRACTS.contains(identity))
            if reviewed and observation.award_category != "won":
                raise ValueError("api_reviewed_contract_grain_changed")
            if not observation.project_name.strip():
                # A provider row is captured, but a blank name has no shared
                # project identity and cannot become a financial candidate.
                decisions.append({"candidate": None, "disposition":
                                  ("not_awarded" if observation.award_category == "lost"
                                   else "project_unassigned")})
                continue
            if observation.award_category in {"lost", "reviewing"}:
                decisions.append({"candidate": None, "disposition": "not_awarded"})
                continue
            if observation.award_category != "won":
                raise ValueError("api_contract_award_status_unqualified")
            if source_id == "sfh_contracts":
                pair = getattr(observation, "award_pair", None)
                if (pair is None or pair.negotiated.presence != "value"
                        or pair.negotiated.currency != "USD"
                        or not observation.cost_code.strip()):
                    # Disjoint historical amount/bidder groups are not a sale.
                    raise ValueError("api_contract_financial_grain_unqualified")
                bidder = pair.bidder
                amount = pair.negotiated.amount
                amount_field = getattr(observation, "award_amount_field", "") or "Negotiated / Final Amount"
                supplier_field = getattr(observation, "award_supplier_field", "") or "Bidders Request"
                grain_kind = "one_awarded_trade_record"
            else:
                # This ledger's awarded row has one bidder and one Bid Price.
                # It establishes the awarded bid, never an executed signature.
                groups = getattr(observation, "groups", ())
                bid = getattr(observation, "bid", None)
                if (len(groups) != 1 or not groups[0].bidder
                        or not observation.description.strip()
                        or bid is None or bid.presence != "value"
                        or bid.currency != "USD"):
                    raise ValueError("api_contract_financial_grain_unqualified")
                bidder = groups[0].bidder
                amount = bid.amount
                amount_field = "Bid Price"
                supplier_field = "Awarded Bidder"
                grain_kind = "one_awarded_bid_record"
            if reviewed and not CRESCENT_THREE_CONTRACTS.matches_fields(
                project_name=observation.project_name,
                cost_code=observation.cost_code,
                bidder=bidder,
            ):
                raise ValueError("api_reviewed_contract_grain_changed")
            project = self.project(observation.project_name)
            vendor = self.vendor(bidder)
            if (project.state not in {"confirmed", "provisional"}
                    or project.state == "confirmed" and project.source_identity is None
                    or project.state == "provisional" and not project.provisional_key
                    or vendor.state != "confirmed" or vendor.source_identity is None):
                raise ValueError("api_contract_name_identity_unqualified")
            trade_name = observation.cost_code if source_id == "sfh_contracts" else observation.description
            grain = (project.source_identity or project.provisional_key, name_key(trade_name),
                     vendor.source_identity)
            members = self._contract_grains[source_id].setdefault(grain, set())
            if members and (not reviewed or not all(
                CRESCENT_THREE_CONTRACTS.contains(member) for member in members
            )):
                # A second Base record may be a separate contract or a repeated
                # header. Source record IDs alone cannot settle that question.
                raise ValueError("api_contract_financial_grain_duplicate")
            if identity in members:
                raise ValueError("api_business_duplicate_contract_observation")
            members.add(identity)
            if reviewed:
                self._reviewed_contract_ids.add(identity[-1])
            candidate = {
                "identity": list(observation.identity),
                "vendor_identity": list(vendor.source_identity),
                "source_financial_grain": {
                    "kind": grain_kind, "cost_code": observation.cost_code,
                    "amount_field": amount_field, "supplier_field": supplier_field,
                    **({"reviewed_decision": CRESCENT_THREE_CONTRACTS.decision_id}
                       if reviewed else {}),
                },
                "values": {
                    "contract_name": (observation.cost_code + " " + observation.description).strip(),
                    "contract_amount": str(amount),
                    "award_status": "won", "signed_date": "",
                },
            }
            alias_proof = self._alias_proofs.get(_name_key(bidder))
            if alias_proof is not None:
                candidate["vendor_alias_proof"] = alias_proof
            if project.source_identity is None:
                candidate["project_source_name"] = observation.project_name
            else:
                candidate["project_identity"] = list(project.source_identity)
            decisions.append({"disposition": "qualified", "candidate": candidate})
        return tuple(decisions)

    def verify_contract_capture(self, source_id, *, observed_identities=None):
        """Keep complete raw source presence separate from financial approval."""
        observed = self._reviewed_contract_ids
        if observed_identities is not None:
            observed = {identity[-1] for identity in observed_identities
                        if CRESCENT_THREE_CONTRACTS.contains(tuple(identity))}
        if (source_id == CRESCENT_THREE_CONTRACTS.source_id
                and observed != CRESCENT_THREE_CONTRACTS.record_ids):
            raise ValueError("api_reviewed_contract_set_incomplete")

    def budget_decision(self, source_id, token, sheet_id, proof, grid, receipt):
        if source_id not in {"sfh_budget", "budget_directory"}:
            raise ValueError("api_budget_source_unqualified")
        profile = self.budget_profiles.get((source_id, token, sheet_id))
        if (profile is None and source_id == "sfh_budget"
                and isinstance(proof, dict) and proof.get("kind") == "sfh_summary_link"):
            profile = linked_sfh_budget_profile(proof, grid, receipt)
        if not isinstance(profile, QualifiedBudgetProfile) or self.cost_code_index is None:
            raise ValueError("api_budget_financial_profile_unqualified")
        if not profile.project_name:
            if source_id == "budget_directory":
                names = proof.get("linked_project_names") if isinstance(proof, dict) else None
                if not isinstance(names, list) or len(names) != 1:
                    raise ValueError("api_budget_directory_project_link_unqualified")
                profile = replace(profile, project_name=names[0])
            else:
                choice = sfh_sheet_selection().get(sheet_id) or {}
                name = (choice.get("canonical_project_name") or
                        choice.get("source_project_name"))
                if not isinstance(name, str) or not name.strip():
                    raise ValueError("api_sfh_budget_project_name_unqualified")
                profile = replace(profile, project_name=name)
        project = self.project(profile.project_name)
        if (project.state not in {"confirmed", "provisional"}
                or project.state == "confirmed" and project.source_identity is None
                or project.state == "provisional" and not project.provisional_key):
            raise ValueError("api_budget_project_identity_unqualified")
        if source_id == "budget_directory":
            linked_names = proof.get("linked_project_names") if isinstance(proof, dict) else None
            if (not isinstance(linked_names, list) or not linked_names
                    or any(self.project(name) != project for name in linked_names)):
                raise ValueError("api_budget_directory_project_link_unqualified")
        if profile.project_title_cell is not None:
            title_row, title_column = profile.project_title_cell
            if (type(receipt.rows) is not int or type(receipt.columns) is not int
                    or title_row >= receipt.rows or title_column >= receipt.columns):
                raise ValueError("api_budget_source_project_title_unreadable")
            source_title = grid.complete(rows=receipt.rows, columns=receipt.columns)[title_row][title_column]
            if (not isinstance(source_title, str) or not source_title.strip()
                    or len(source_title.encode("utf-8")) > 512):
                raise ValueError("api_budget_source_project_title_unreadable")
            title_project = self.project(source_title.strip())
            if title_project != project:
                # A directory link can point at a different project's actual
                # sheet. Keep both source names; never bind by the address
                # number or by this sheet's stable provider ID.
                raise ValueError("api_budget_source_project_title_conflict")
        candidate = budget_candidate_from_grid(
            source_id, token, sheet_id, proof, grid, receipt, profile=profile,
            project_identity=project.source_identity,
            project_source_name=profile.project_name if project.state == "provisional" else "",
            cost_code_index=self.cost_code_index,
        )
        if profile.project_title_cell is not None:
            candidate["source_project_title_proof"] = {
                "title": source_title.strip(),
                "owner_identity": (list(title_project.source_identity)
                                   if title_project.source_identity is not None else None),
                "provisional_key": title_project.provisional_key,
            }
        return {"candidate": candidate, "disposition": "qualified"}
