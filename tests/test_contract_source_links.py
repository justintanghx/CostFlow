from copy import deepcopy

import pytest

from costflow.integrations.lark_api_registry import registered_sources
from costflow.services.contract_source_links import contract_source_record_url
from costflow.services.contract_source_records import SOURCE_CONTRACT_SCHEMA, source_contract_id
from costflow.services.link_opening import contract_link_candidates, dispatch_authoritative_links


def evidence():
    s = next(s for s in registered_sources() if s.source_id == "sfh_contracts")
    identity = [s.tenant, "international", s.document_token, s.table_id, "recuQpJFsAHyGG"]
    cid = source_contract_id(identity)
    return cid, {"_source_contract": {"schema": SOURCE_CONTRACT_SCHEMA,
        "source_identity": identity, "raw_record": {"record_id": identity[4]},
        "source_contract": {"contract_id": cid, "source_table": "|".join(identity[:4]),
                            "source_record_id": identity[4]}}}


def test_source_navigation_is_distinct_and_repeatable():
    cid, raw = evidence()
    url = contract_source_record_url(raw, cid)
    assert url.endswith("table=tblFzApsj6DGcpo0&record=recuQpJFsAHyGG")
    row = dict(id=cid, contract_name="Contract", raw_json=raw, has_source_proposals=True,
               preview_url="https://example.com/preview", download_url="https://example.com/download")
    candidate, = contract_link_candidates("Contract", [row], "source_record_url")
    assert candidate.url == url and not candidate.requires_resolution
    opened = []
    for _ in range(2):
        assert dispatch_authoritative_links([candidate.url], opener=lambda u: opened.append(u) or True).ok
    assert opened == [url, url]
    assert contract_link_candidates("Contract", [row], "download_url")[0].url.endswith("/download")
    assert contract_link_candidates("Contract", [row], "preview_url")[0].url.endswith("/preview")


@pytest.mark.parametrize("position", range(5))
def test_identity_mismatch(position):
    cid, raw = evidence()
    raw["_source_contract"]["source_identity"][position] += "wrong"
    assert not contract_source_record_url(raw, cid)


@pytest.mark.parametrize("record", ["rec/x", "rec%2Fx", "rec?x=y", "rec#evil", "rec\\evil", "rec中", "rec\n"])
def test_dangerous_record_rejected(record):
    cid, raw = evidence()
    raw["_source_contract"]["source_identity"][4] = record
    assert not contract_source_record_url(raw, cid)


def test_missing_and_mismatched_evidence():
    cid, raw = evidence()
    assert not contract_source_record_url(None, cid)
    assert not contract_source_record_url(raw, "wrong")
    for key in ("schema", "raw_record", "source_contract"):
        altered = deepcopy(raw)
        altered["_source_contract"].pop(key)
        assert not contract_source_record_url(altered, cid)
    raw["_source_contract"]["raw_record"]["record_id"] = "recother"
    assert not contract_source_record_url(raw, cid)


def test_default_preview_fallback_and_legacy_compatibility():
    cid, raw = evidence()
    url = contract_source_record_url(raw, cid)
    row = dict(id=cid, contract_name="A", raw_json=raw, has_source_proposals=True)
    for preview in ("", "javascript:alert(1)", "https://evil.larksuite.com/base/arbitrary"):
        row["preview_url"] = preview
        candidate, = contract_link_candidates("A", [row], "preview_url")
        assert candidate.url == url and not candidate.requires_resolution
    row["preview_url"] = "https://example.test/file.pdf"
    assert contract_link_candidates("A", [row], "preview_url")[0].url == row["preview_url"]
    row.pop("raw_json")
    row["preview_url"] = ""
    assert not contract_link_candidates("A", [row], "preview_url")
    row["source_record_url"] = url
    assert contract_link_candidates("A", [row], "preview_url")[0].url == url
    row["source_record_url"] = "https://evil.example/redirect"
    assert not contract_link_candidates("A", [row], "preview_url")


def test_projection_url_requires_exact_identity():
    from costflow.services.contract_source_links import validated_source_record_url
    cid, raw = evidence()
    url = contract_source_record_url(raw, cid)
    assert validated_source_record_url(url, cid) == url
    for changed in (url + "&evil=yes", url.replace("recuQpJFsAHyGG", "recother"),
                    url.replace("https://", "http://"), url + "#redirect",
                    url.replace("recu", "%72ecu")):
        assert not validated_source_record_url(changed, cid)
    assert not validated_source_record_url(url, "wrong")
