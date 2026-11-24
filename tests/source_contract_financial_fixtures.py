"""Retained source-contract fixtures: cross-project physical rows and included changes."""

from dataclasses import asdict

from costflow.services.contract_source_allocation import ContractDetail, SourceContract
from costflow.services.contract_source_records import source_contract_id


def _persisted_source(source):
    # The production packet builder keeps supplier observations at packet level.
    evidence = asdict(source)
    for field in ("source_supplier_name", "source_supplier_match_review", "source_supplier_display_name"):
        evidence.pop(field)
    return evidence


def cross_project_contract_rows():
    identity = ['tenant', 'international', 'base', 'table', 'two-projects']
    cid = source_contract_id(identity)
    source = SourceContract(cid, '|'.join(identity[:-1]), identity[-1], 'V1', 10000, True,
        ('P1', 'P2'), ('06-11-0030',),
        (ContractDetail('line-1', 'P1', '06-11-0030', 3000, 'source'),
         ContractDetail('line-2', 'P2', '06-11-0030', 7000, 'source')), True)
    packet = {'schema': 'costflow.source-contract.v1', 'source_identity': identity,
              'source_contract': _persisted_source(source), 'pending_reasons': []}
    physical = [dict(contract_id=cid, project_id='', contract_project_id='',
        contract_amount=100, vendor_id='V1', vendor_name='Supplier', contract_name='Shared contract',
        contract_raw_json={'_source_contract': packet}, line_id=d.line_id,
        line_project_id=d.project_id, scope_cost_code=d.code, split_amount=d.amount_minor / 100)
        for d in source.details]
    return [{**row, 'physical_lines': physical} for row in physical]



def _physical(source):
    return {"amount": source.total_minor / 100, "project_id": source.projects[0],
        "vendor_id": source.supplier_key,
        "physical_lines": [{"line_id": d.line_id, "line_project_id": d.project_id,
            "scope_cost_code": d.code, "split_amount": d.amount_minor / 100} for d in source.details]}



def included_change_contract(*, same_code=False):
    from costflow.services.contract_matching import LedgerContract

    identity = ["tenant", "international", "base", "table", "included-change"]
    cid = source_contract_id(identity)
    change_code = "06-11-0030" if same_code else "08-50-0030"
    source = SourceContract(cid, "|".join(identity[:-1]), identity[-1], "V1", 11000, True,
        ("P1",), ("06-11-0030", change_code),
        (ContractDetail("base", "P1", "06-11-0030", 10000, "source.base", "Base frame installation"),
         ContractDetail("change", "P1", change_code, 1000, "source.change", "Extra window")), True, scope="Framing")
    packet = {"schema": "costflow.source-contract.v1", "source_identity": identity,
              "source_contract": _persisted_source(source), "pending_reasons": []}
    return source, LedgerContract(cid, source_packet=packet, **_physical(source))
