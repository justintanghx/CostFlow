"""Narrow, source-backed contract-grain decisions approved by the business owner.

This evidence identifies contracts; it does not assert signature or fix amounts.
Every other repeated trade/vendor tuple still requires review.
"""

from __future__ import annotations

from dataclasses import dataclass

from .lark_api_registry import registered_sources
from .lark_business_mapping import name_key


@dataclass(frozen=True)
class ReviewedContractGroup:
    source_id: str
    record_ids: frozenset[str]
    project_name: str
    cost_code: str
    bidder: str
    decision_id: str

    @property
    def source_prefix(self) -> tuple[str, ...]:
        source = next(item for item in registered_sources() if item.source_id == self.source_id)
        target = source.bitable_target()
        return target.tenant, target.region, target.app_token, target.table_id

    def contains(self, identity: tuple[str, ...]) -> bool:
        return (len(identity) == 5 and identity[:-1] == self.source_prefix
                and identity[-1] in self.record_ids)

    def matches_fields(self, *, project_name: str, cost_code: str, bidder: str) -> bool:
        return (name_key(project_name) == name_key(self.project_name)
                and cost_code.strip() == self.cost_code
                and name_key(bidder) == name_key(self.bidder))


CRESCENT_THREE_CONTRACTS = ReviewedContractGroup(
    source_id="sfh_contracts",
    record_ids=frozenset({"recvhDBuCCHw8P", "recvhDBuNHFlwq", "recvhDBv2FVvb6"}),
    project_name="148 & 156 Crescent Ave.",
    cost_code="12-30-0000",
    bidder="Cabinets 2000",
    decision_id="owner-crescent-three-independent-contracts-2026-10-23",
)
