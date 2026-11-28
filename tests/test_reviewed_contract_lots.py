"""Content-bound server lot supplement and persisted consumer contracts.

Synthetic fixtures only; no real records, disk deployment paths, DB or auth.
"""

import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from costflow.services.contract_source_records import (
    assess_source_contract_packet,
    mapped_contract_packets,
)
from costflow.services.reviewed_contract_lots import (
    ReviewedLotRegistry,
    bind_preview,
    digest,
    require_preview_binding,
)


class LotWiringTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.doc = self.root / "document.pdf"
        self.doc.write_bytes(b"controlled fixture document")
        self.rows = []
        for n in (1, 2):
            raw = {"record_id": f"r{n}", "fields": {"proposal": f"Lot {n}"}}
            self.rows.append(
                {
                    "source_identity": ["p", "a", "t", "v", f"r{n}"],
                    "raw_record": raw,
                    "eligible": True,
                    "awarded": True,
                    "change_order": False,
                    "amount": n * 100,
                    "issues": [],
                    "project_id": "P",
                    "projects": [{"project_id": "P", "project_name": "P"}],
                    "vendor_id": "V",
                    "vendor_name": "Vendor",
                    "codes": ["22-00-0000"],
                    "date_utc": "2026-01-01",
                    "scope": ["Concrete"],
                    "proposals": [{"raw": {"name": f"Lot {n}.pdf"}, "file_token": f"f{n}"}],
                    "details": [
                        {
                            "project_id": "P",
                            "code": "22-00-0000",
                            "amount": n * 100,
                            "basis": "original",
                        }
                    ],
                }
            )
        self.dictionary = frozenset({"22-00-0000"})
        self.original = mapped_contract_packets(self.rows, self.dictionary)
        self.payload = {
            "schema": "costflow.reviewed-drive-lots.v1",
            "document": {
                "provider": "Drive",
                "file_id": "D",
                "sha256": hashlib.sha256(self.doc.read_bytes()).hexdigest(),
                "currency": "USD",
            },
            "source_hash": digest([x["raw_record"] for x in self.rows]),
            "schema_digest": digest([]),
            "total_minor": 30000,
            "items": [],
        }
        for n, p in enumerate(self.original, 1):
            self.payload["items"].append(
                {
                    "source_identity": p["source_identity"],
                    "lot_id": f"lot {n}",
                    "raw_record_sha256": digest(p["raw_record"]),
                    "source_contract_sha256": digest(p["source_contract"]),
                    "supplier_key": "V",
                    "project_id": "P",
                    "code": "22-00-0000",
                    "amount_minor": n * 10000,
                    "proposal_title": f"Lot {n}.pdf",
                    "page": 20,
                }
            )
        self.registry = self.save()

    def save(self):
        path = self.root / "registry.json"
        path.write_text(json.dumps(self.payload), encoding="utf8")
        return ReviewedLotRegistry(
            path,
            hashlib.sha256(path.read_bytes()).hexdigest(),
            self.doc,
            self.payload["document"]["sha256"],
        )

    def run_packets(self, rows=None, registry=None):
        return mapped_contract_packets(
            rows or self.rows,
            self.dictionary,
            reviewed_lots=registry or self.registry,
            current_source_hash=digest([r["raw_record"] for r in (rows or self.rows)]),
        )

    def test_default_unchanged(self):
        self.assertEqual(mapped_contract_packets(self.rows, self.dictionary), self.original)
        self.assertTrue(all(p["duplicate"]["state"] == "independent" for p in self.original))

    def test_evidence_changes_only_duplicate_and_provenance(self):
        result = self.run_packets()
        for old, new in zip(self.original, result, strict=True):
            self.assertEqual(old["raw_record"], new["raw_record"])
            self.assertEqual(old["source_contract"], new["source_contract"])
            self.assertEqual(new["duplicate"]["state"], "independent")
            self.assertEqual(
                new["reviewed_obligation"]["registry_sha256"], self.registry.registry_sha256
            )
            self.assertEqual(
                json.loads(json.dumps({"_source_contract": new}))["_source_contract"][
                    "reviewed_obligation"
                ],
                new["reviewed_obligation"],
            )

    def test_document_drift(self):
        self.doc.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.run_packets()

    def test_registry_drift(self):
        self.registry.registry_path.write_text("{}")
        with self.assertRaises(ValueError):
            self.run_packets()

    def test_vendor_raw_amount_conflict(self):
        for field, value in [("vendor_id", "OTHER"), ("amount", 999)]:
            rows = copy.deepcopy(self.rows)
            rows[0][field] = value
            with self.assertRaises(ValueError):
                self.run_packets(rows)
        rows = copy.deepcopy(self.rows)
        rows[0]["raw_record"]["fields"]["proposal"] = "different"
        with self.assertRaises(ValueError):
            self.run_packets(rows)

    def test_fifth_unreviewed_same_group(self):
        rows = copy.deepcopy(self.rows)
        other = copy.deepcopy(rows[0])
        other["source_identity"][-1] = "r3"
        other["raw_record"]["record_id"] = "r3"
        rows.append(other)
        with self.assertRaises(ValueError):
            self.run_packets(rows)

    def test_partial_group(self):
        self.payload["items"] = self.payload["items"][:1]
        self.payload["total_minor"] = 10000
        with self.assertRaises(ValueError):
            self.run_packets(registry=self.save())

    def test_duplicate_lot(self):
        self.payload["items"][1]["lot_id"] = "lot 1"
        with self.assertRaises(ValueError):
            self.run_packets(registry=self.save())

    def test_preview_recovery_drift_and_no_client_bool(self):
        parsed = SimpleNamespace(
            source_kind="verified_lark_contract_capture",
            rows=[r["raw_record"] for r in self.rows],
            source_metadata={"schema": []},
        )
        repo = SimpleNamespace(_reviewed_contract_lots=self.registry)
        bind_preview(repo, parsed)
        self.assertIs(require_preview_binding(repo, parsed), self.registry)
        with self.assertRaises(ValueError):
            require_preview_binding(SimpleNamespace(), parsed)
        with self.assertRaises(ValueError):
            require_preview_binding(SimpleNamespace(_reviewed_contract_lots=True), parsed)
        parsed.rows[0]["fields"]["proposal"] = "changed"
        with self.assertRaises(ValueError):
            require_preview_binding(repo, parsed)

    def test_unknown_group_unchanged(self):
        other = copy.deepcopy(self.rows[0])
        other["source_identity"][-1] = "other"
        other["raw_record"]["record_id"] = "other"
        other["project_id"] = "Q"
        other["projects"][0]["project_id"] = "Q"
        rows = self.rows + [other]
        before = mapped_contract_packets(rows, self.dictionary)
        after = self.run_packets(rows)
        self.assertEqual(before[-1], after[-1])


class PersistedEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.f = LotWiringTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.packet = json.loads(json.dumps(self.f.run_packets()[0]))

    def assess(self, p):
        return assess_source_contract_packet(
            p, contract_id=p["source_contract"]["contract_id"], dictionary=self.f.dictionary
        )

    def test_stored_roundtrip_original_assessor(self):
        self.assertTrue(self.assess(self.packet).eligible)

    def test_missing_evidence_marker_or_hash(self):
        for field in ("reviewed_obligation", "reviewed_obligation_sha256"):
            p = copy.deepcopy(self.packet)
            del p[field]
            with self.assertRaises(ValueError):
                self.assess(p)
        p = copy.deepcopy(self.packet)
        p["duplicate"]["reason"] = "no_business_duplicate"
        with self.assertRaises(ValueError):
            self.assess(p)

    def test_replaced_evidence_document_supplier_amount(self):
        for target, field, value in [
            ("document", "sha256", "0" * 64),
            ("item", "supplier_key", "OTHER"),
            ("item", "amount_minor", 123),
            ("item", "lot_id", "other lot"),
        ]:
            p = copy.deepcopy(self.packet)
            p["reviewed_obligation"][target][field] = value
            with self.assertRaises(ValueError):
                self.assess(p)

    def test_contract_raw_changed(self):
        for field, value in [("total_minor", 123), ("supplier_key", "OTHER")]:
            p = copy.deepcopy(self.packet)
            p["source_contract"][field] = value
            with self.assertRaises(ValueError):
                self.assess(p)
        p = copy.deepcopy(self.packet)
        p["raw_record"]["fields"]["extra"] = "changed"
        with self.assertRaises(ValueError):
            self.assess(p)

    def test_default_packet_has_no_new_requirement(self):
        p = self.f.original[0]
        self.assertTrue(self.assess(p).eligible)


class CurrentCaptureTests(unittest.TestCase):
    def setUp(self):
        self.f = LotWiringTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)

    def test_unrelated_updated_row_allowed_current_digest_recorded(self):
        other = copy.deepcopy(self.f.rows[0])
        other["source_identity"][-1] = "unrelated"
        other["raw_record"]["record_id"] = "unrelated"
        other["project_id"] = "Q"
        other["projects"][0]["project_id"] = "Q"
        rows = self.f.rows + [other]
        raw = [r["raw_record"] for r in rows]
        self.assertEqual(self.f.registry.bind_source(raw, []), self.f.registry.registry_sha256)
        before = self.f.run_packets(rows)
        oldhash = before[0]["reviewed_obligation"]["source_hash"]
        other["raw_record"]["fields"]["unrelated_update"] = "new"
        raw = [r["raw_record"] for r in rows]
        self.f.registry.bind_source(raw, [])
        after = self.f.run_packets(rows)
        proof = after[0]["reviewed_obligation"]
        self.assertEqual(proof["source_hash"], digest(raw))
        self.assertNotEqual(proof["source_hash"], oldhash)
        self.assertEqual(proof["reviewed_source_hash"], self.f.payload["source_hash"])
        self.assertEqual(after[-1], mapped_contract_packets(rows, self.f.dictionary)[-1])

    def test_selected_record_raw_changed_or_missing_rejected(self):
        raw = [copy.deepcopy(r["raw_record"]) for r in self.f.rows]
        raw[0]["fields"]["proposal"] = "different"
        with self.assertRaises(ValueError):
            self.f.registry.bind_source(raw, [])
        with self.assertRaises(ValueError):
            self.f.registry.bind_source(raw[1:], [])

    def test_duplicate_raw_record_rejected(self):
        raw = [r["raw_record"] for r in self.f.rows]
        with self.assertRaises(ValueError):
            self.f.registry.bind_source(raw + [raw[0]], [])

    def test_schema_drift_rejected(self):
        with self.assertRaises(ValueError):
            self.f.registry.bind_source([r["raw_record"] for r in self.f.rows], [{"new": "field"}])

    def test_missing_current_source_hash_is_not_inferred_from_mapped(self):
        with self.assertRaises(ValueError):
            mapped_contract_packets(self.f.rows, self.f.dictionary, reviewed_lots=self.f.registry)

    def test_stored_v1_remains_readable(self):
        p = copy.deepcopy(self.f.run_packets()[0])
        e = p["reviewed_obligation"]
        e["schema"] = "costflow.reviewed-lot-binding.v1"
        e.pop("reviewed_source_hash")
        p["reviewed_obligation_sha256"] = digest(e)
        self.assertTrue(
            assess_source_contract_packet(
                p, contract_id=p["source_contract"]["contract_id"], dictionary=self.f.dictionary
            ).eligible
        )
