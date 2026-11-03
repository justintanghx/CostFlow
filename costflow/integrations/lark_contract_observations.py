"""Read only pinned Base contract facts before shared project/vendor resolution.

These observations are not ledger rows: a bid, awarded bidder or dropdown named
Signed Date does not prove an executed contract. Repeated header bid amounts are
kept once per record and never summed with negotiated line groups.
"""

from __future__ import annotations

from dataclasses import dataclass

from costflow.services.contract_ledger_import import resolve_award_category
from costflow.services.source_values import MoneyCell, money_cell

from .lark_api_registry import BitableTarget
from .lark_business_mapping import lark_text_value, name_key


@dataclass(frozen=True)
class ContractAmountGroup:
    bidder: str
    negotiated: MoneyCell
    per_house: MoneyCell


@dataclass(frozen=True)
class ContractObservation:
    identity: tuple[str, ...]
    project_name: str
    description: str
    bid: MoneyCell
    groups: tuple[ContractAmountGroup, ...]
    award_category: str
    signed: bool | None = None  # No verified signing fact in these source fields.
    requested_bidder: str = ""  # Visible bidder on this record; Awarded supplies its status.
    award_pair: ContractAmountGroup | None = None
    cost_code: str = ""  # Source trade/line evidence, never a project identity.
    award_amount_field: str = ""
    award_supplier_field: str = ""


def _text(fields: dict, key: str) -> str:
    raw = fields.get(key)
    return "" if raw is None else lark_text_value(raw).strip()


def contract_observation(source_id: str, target: BitableTarget, record: dict,
                         *, currency: str) -> ContractObservation | None:
    """Keep each provider record and its groups intact; never infer signature.

    ``currency`` is a separately qualified source policy, not inferred from a
    symbol or this table's missing currency column. Until it is qualified the
    caller must not turn this observation into a financial ledger candidate.
    """
    if source_id not in {"sfh_contracts", "adu_contracts"}:
        raise ValueError("contract_source_unregistered")
    fields = record["fields"]
    if not isinstance(fields, dict):
        raise ValueError("contract_fields_unreadable")
    project_key = "PROJECT" if source_id == "sfh_contracts" else "Project"
    project = _text(fields, project_key)
    awarded = fields.get("Awarded")
    if awarded is False and not project:
        # A lost bid is not a financial contract even when its project cell is
        # blank. Retain its source scope for provenance without promoting it
        # into an awarded financial contract.
        description = _text(fields, "Description" if source_id == "sfh_contracts"
                            else "Trade/Materials Needed")
        return ContractObservation(
            target.record_identity(record["record_id"]), "", description,
            MoneyCell("not_returned", None, None, currency), (), "lost",
        )
    if not project:
        if all(value in (None, "", [], {}) for value in fields.values()):
            return None  # Counted placeholder in the complete capture receipt.
        # Keep this provider row and its source cells as an observation. A
        # missing project prevents financial qualification downstream, but
        # must not make the whole source capture incomplete.
    else:
        name_key(project)
    description = _text(fields, "Description" if source_id == "sfh_contracts"
                        else "Trade/Materials Needed")
    bid_key = "Bid Amount" if source_id == "sfh_contracts" else "Bid Price"
    bid = money_cell(fields, bid_key, currency=currency)
    if bid.presence == "unreadable" and project:
        raise ValueError("contract_bid_unreadable")
    pairs = (("Awarded Bidder", "Negotiated / Final Amount", "Total Amount per House"),
             ("Awarded Bidder (1)", "Negotiated / Final Amount (1)",
              "Total Amount per House (1)")) if source_id == "sfh_contracts" else (
                  ("Awarded Bidder", "", ""),)
    groups = []
    for bidder_key, amount_key, per_house_key in pairs:
        bidder = _text(fields, bidder_key)
        negotiated = money_cell(fields, amount_key, currency=currency) if amount_key else MoneyCell(
            "not_returned", None, None, currency)
        per_house = money_cell(fields, per_house_key, currency=currency) if per_house_key else MoneyCell(
            "not_returned", None, None, currency)
        if "unreadable" in {negotiated.presence, per_house.presence} and project:
            raise ValueError("contract_amount_unreadable")
        if bidder or negotiated.presence == "value" or per_house.presence == "value":
            groups.append(ContractAmountGroup(bidder, negotiated, per_house))
    if awarded is not None and type(awarded) is not bool and project:
        raise ValueError("contract_awarded_flag_unreadable")
    requested_bidder = _text(fields, "Bidders Request") if source_id == "sfh_contracts" else ""
    award_pair = None
    award_amount_field = ""
    award_supplier_field = ""
    if source_id == "sfh_contracts" and awarded is True:
        first_bidder = _text(fields, "Awarded Bidder")
        second_bidder = _text(fields, "Awarded Bidder (1)")
        first_amount = money_cell(fields, "Negotiated / Final Amount", currency=currency)
        second_amount = money_cell(fields, "Negotiated / Final Amount (1)", currency=currency)
        first_house = money_cell(fields, "Total Amount per House", currency=currency)
        second_house = money_cell(fields, "Total Amount per House (1)", currency=currency)
        # In the actual Crescent project view, the checked row displays this
        # bidder and primary final amount together. Its old (1) bidder field
        # repeats the same name without another amount. Preserve that one-row
        # relationship without inventing a second award or summing groups.
        if (requested_bidder and first_amount.presence == "value"
                and second_amount.presence != "value"
                and second_house.presence != "value"
                and first_bidder in {"", requested_bidder}
                and second_bidder in {"", requested_bidder}):
            award_pair = ContractAmountGroup(requested_bidder, first_amount, first_house)
            award_amount_field = "Negotiated / Final Amount"
            award_supplier_field = "Awarded Bidder" if first_bidder else "Bidders Request"
        else:
            # A Bidders Request name is the requester, not necessarily the
            # awarded supplier. Accept only an explicit Awarded Bidder that
            # shares the *same* amount group, with no second populated amount
            # or distinct awarded bidder. Never join disjoint historical cells.
            choices = (
                (first_bidder, first_amount, first_house, second_bidder,
                 second_amount, second_house, "Awarded Bidder",
                 "Negotiated / Final Amount"),
                (second_bidder, second_amount, second_house, first_bidder,
                 first_amount, first_house, "Awarded Bidder (1)",
                 "Negotiated / Final Amount (1)"),
            )
            qualified = [row for row in choices if (
                row[0] and row[1].presence == "value"
                and row[4].presence != "value" and row[5].presence != "value"
                and (not row[3] or name_key(row[3]) == name_key(row[0]))
            )]
            if len(qualified) == 1:
                winner, final, house, _, _, _, bidder_field, amount_field = qualified[0]
                award_pair = ContractAmountGroup(winner, final, house)
                award_amount_field = amount_field
                award_supplier_field = bidder_field
    award_category = resolve_award_category(
        {"awarded_flag": awarded,
         "awarded_bidder": (requested_bidder if requested_bidder else
                            next((group.bidder for group in groups if group.bidder), ""))},
        "apex_home",
    )
    # Signed Date is a dropdown whose live options include trade labels and
    # cost codes. Neither it, Awarded, nor an attachment proves a signature.
    # Unknown signing is distinct from an explicit unsigned business fact.
    return ContractObservation(target.record_identity(record["record_id"]), project,
                               description, bid, tuple(groups), award_category,
                               requested_bidder=requested_bidder, award_pair=award_pair,
                               cost_code=_text(fields, "Cost Code"),
                               award_amount_field=award_amount_field,
                               award_supplier_field=award_supplier_field)
