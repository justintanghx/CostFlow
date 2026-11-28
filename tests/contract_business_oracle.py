"""Independent captured source amount oracle; no projection/engine imports."""

from collections import defaultdict
from decimal import Decimal, InvalidOperation


def minor(value):
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("source amount unavailable") from exc
    if not amount.is_finite() or amount * 100 != (amount * 100).to_integral_value():
        raise ValueError("source amount not exact cents")
    return int(amount * 100)


def assert_source_conservation(sources, manual_rows, leaves):
    expected = {}
    for row in sources:
        key = (row["source_key"], row["record_key"])
        if key in expected:
            raise ValueError("duplicate source identity")
        expected[key] = minor(row["amount"])
    # Preserved manual topology is independent historical input, not new output.
    parents = {r["parent_row_id"] for r in manual_rows if r.get("parent_row_id")}
    manual = defaultdict(list)
    for row in manual_rows:
        if row["row_id"] not in parents and not row.get("is_deleted"):
            manual[row["record_key"]].append(row)
    exceptions = []
    for key in expected:
        rows = manual.get(key[1], [])
        if rows:
            total = sum(minor(r["split_amount"]) for r in rows)
            if total != expected[key]:
                exceptions.append(
                    {
                        "source_key": key[0],
                        "record_key": key[1],
                        "source_minor": expected[key],
                        "protected_manual_minor": total,
                    }
                )
                expected[key] = total
    actual = defaultdict(int)
    seen = set()
    row_ids = set()
    for row in leaves:
        key = (row["source_key"], row["record_key"])
        if key not in expected:
            raise AssertionError("unexpected projected source")
        identity = (*key, row["row_id"])
        if identity in row_ids:
            raise AssertionError("duplicate projected leaf")
        row_ids.add(identity)
        seen.add(key)
        actual[key] += minor(row["split_amount"])
    if seen != set(expected):
        raise AssertionError("missing projected source")
    if dict(actual) != expected:
        raise AssertionError("source amount conservation mismatch")
    return {
        "source_count": len(expected),
        "independent_expected_minor": sum(expected.values()),
        "source_minor_before_protected_exceptions": sum(minor(r["amount"]) for r in sources),
        "protected_manual_amount_exceptions": exceptions,
        "checked_every_source": True,
    }


def allocation_reference(details, contracts):
    """Small independent integer reference. Never calls the production allocator.

    Inputs are parsed original details and previously qualified source contracts;
    source parsing/identity qualification is reported separately, not duplicated.
    """
    import re

    output = {}

    used = defaultdict(int)

    for detail in details:
        candidates = []
        for assessed in contracts:
            c = assessed.contract
            if not assessed.eligible or not detail.project_id or not detail.supplier_key:
                continue
            if c.supplier_key != detail.supplier_key:
                continue
            candidates.extend(
                (c, line) for line in c.details if line.project_id == detail.project_id
            )
        exact = [pair for pair in candidates if detail.code and pair[1].code == detail.code]
        division = [
            pair
            for pair in candidates
            if detail.code and pair[1].code.split("-")[0] == detail.code.split("-")[0]
        ]
        candidates = exact or division or candidates
        if detail.source_contract_reference is not None:
            candidates = [
                pair
                for pair in candidates
                if (pair[0].source_table, pair[0].source_record_id)
                == detail.source_contract_reference
            ]
        work = " ".join(detail.work_description.casefold().split())
        if work and not re.search(r"\b(?:not|without|except|exclud\w*)\b", work):
            matches = []
            for pair in candidates:
                for text in (pair[0].scope, pair[1].description):
                    words = re.findall(r"\w+", text.casefold())
                    if (
                        words
                        and any(any(ch.isalpha() for ch in w) for w in words)
                        and re.search(
                            r"(?<!\w)" + r"\W+".join(map(re.escape, words)) + r"(?!\w)", work
                        )
                    ):
                        matches.append(pair)
                        break
            candidates = matches or candidates
        grouped = defaultdict(set)
        for contract, line in candidates:
            grouped[contract.contract_id].add(line.code)
        if not grouped:
            output[(detail.source_item_id, detail.project_id, detail.code, "")] = (
                detail.amount_minor
            )
            continue
        capacity = defaultdict(int)
        for contract, line in candidates:
            capacity[contract.contract_id, line.code] += line.amount_minor
        remaining = detail.amount_minor
        for index, (cid, code) in enumerate(sorted(capacity)):
            available = max(0, capacity[cid, code] - used[detail.project_id, cid, code])
            if index == len(capacity) - 1:
                amount = remaining
            elif remaining < 0:
                amount = -min(-remaining, max(0, used[detail.project_id, cid, code]))
            else:
                amount = min(remaining, available)
            if amount or detail.amount_minor == 0:
                key = (detail.source_item_id, detail.project_id, code, cid)
                if key in output:
                    raise AssertionError("duplicate source detail")
                output[key] = amount
                used[detail.project_id, cid, code] += amount
            remaining -= amount
            if remaining == 0:
                break
    return output


def assert_project_contract_allocations(source_amount, details, contracts, actual):
    if sum(d.amount_minor for d in details) != minor(source_amount):
        raise AssertionError("original detail total differs from source")
    expected = allocation_reference(details, contracts)
    observed = {}
    for row in actual:
        key = (row["source_item_id"], row["project_id"], row["code"], row.get("contract_id", ""))
        if key in observed:
            raise AssertionError("duplicate allocated detail")
        observed[key] = row["amount_minor"]
    if observed != expected:
        raise AssertionError("project or contract allocation differs from independent reference")
    project = defaultdict(int)
    for d in details:
        project[d.project_id] += d.amount_minor
    multi = sum(
        len({k[3] for k in expected if k[0] == d.source_item_id and k[3]}) > 1 for d in details
    )
    return {
        "project_expected_minor": dict(project),
        "allocation_count": len(expected),
        "multi_contract_details": multi,
    }


def assert_native_financial_views(scope, views):
    """Independent view/aggregation oracle over qualified financial input facts.

    This checks the display consumer, not how financial input facts were computed.
    Source allocation qualification remains a separate mandatory assertion.
    """
    financial = scope["project_financial_rows"]
    assert financial, "financial authority missing"
    expected_summary = {str(r["project_id"]): r["values"] for r in financial}
    summary = views["cost_summary"]["rows"]
    assert len(summary) == len(expected_summary)
    assert {r["row_key"]: r["values"] for r in summary} == expected_summary
    detail = views["cost_summary_detail"]["rows"]
    assert detail, "summary detail missing"
    # The view must include residual/unclassified amounts rather than lose them.
    totals = financial[0]["values"]
    assert sum(minor(r["values"]["csd_budget"]) for r in detail) == minor(
        totals["summary_budget_amount"]
    )
    assert sum(minor(r["values"]["csd_cost"]) for r in detail) == minor(
        totals["summary_dynamic_cost"]
    )
    expected_codes = {code for code, e in scope["entries"].items() if int(e.get("level") or 0) == 1}
    observed_codes = [r["values"]["csd_code"] for r in detail if r["values"]["csd_code"]]
    assert len(observed_codes) == len(set(observed_codes)) and set(observed_codes) == expected_codes
    for row in detail:
        v = row["values"]
        code = v["csd_code"]
        assert minor(v["csd_difference"]) == minor(v["csd_cost"]) - minor(v["csd_budget"])
        if code:
            fact = scope["facts"].get(code, {})
            assert minor(v["csd_budget"]) == minor(fact.get("budget_amount", 0))
            assert minor(v["csd_cost"]) == minor(fact.get("dynamic_amount", 0))
    headers = [
        r["values"] for r in views["cost_code"]["rows"] if r["values"].get("row_kind") == "header"
    ]
    assert headers, "cost-code hierarchy missing"
    from costflow.constants import UNCATEGORIZED_COST_CODE_BUCKET_ID

    expected_headers = {
        UNCATEGORIZED_COST_CODE_BUCKET_ID if code == "(unrecognized)" else code
        for code in scope["facts"]
    }
    actual_headers = [row["scope_cost_code_key"] for row in headers]
    assert (
        len(actual_headers) == len(expected_headers) and set(actual_headers) == expected_headers
    ), "cost-code header membership mismatch"
    seen = set()
    field_map = {
        "bg_amount": "own_budget_amount",
        "subject_incurred_dynamic_cost": "footer_incurred_amount",
        "subject_unincurred_dynamic_cost": "footer_pending_amount",
        "subject_dynamic_cost": "footer_dynamic_amount",
        "subject_budget_overrun": "footer_budget_overrun",
        "subject_budget_surplus": "footer_budget_surplus",
        "subject_contract_amount": "own_contract_amount",
    }
    for row in headers:
        code = row["scope_cost_code_key"]
        assert code not in seen, "duplicate cost-code footer authority"
        seen.add(code)
        fact = scope["facts"].get(
            "(unrecognized)" if code == UNCATEGORIZED_COST_CODE_BUCKET_ID else code, {}
        )
        assert {key: minor(row["footer_own"][key]) for key in field_map} == {
            key: minor(fact.get(value, 0)) for key, value in field_map.items()
        }
    return {
        "summary_rows": len(summary),
        "detail_codes": len(expected_codes),
        "footer_codes": len(seen),
        "scope": "native consumer against qualified financial facts, not source financial recomputation",
    }
