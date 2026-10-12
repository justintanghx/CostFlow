"""Bind one integrated offline preflight to the actual final assembled seven paths."""

import ast
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).parent
PROJECT = next(p for p in ROOT.parents if (p / "scripts/cloud_qa_verification_trust.py").is_file())


def test_final_source_manifest_and_all_disabled_gates():
    source = json.loads((ROOT / "source-binding.json").read_text())
    for relative, row in source["files"].items():
        raw = (ROOT / "candidate" / relative).read_bytes()
        assert len(raw) == row["bytes"] and hashlib.sha256(raw).hexdigest() == row["sha256"]
    values = {r: {"bytes": v["bytes"], "sha256": v["sha256"]} for r, v in source["files"].items()}
    canonical = json.dumps(values, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(canonical).hexdigest() == source["candidate_content_fingerprint_sha256"]
    for relative, row in source["controller_files"].items():
        assert hashlib.sha256((PROJECT / relative).read_bytes()).hexdigest() == row["sha256"]
    for name in ("owner-delivery-authorization.disabled.json", "issuer-pin.disabled.json"):
        value = json.loads((ROOT / "candidate/scripts/qa/exact-run" / name).read_text())
        for key in ("delivery_approved", "mechanical_binding_allowed", "unattended_allowed", "signing_allowed", "production_allowed"):
            if key in value: assert value[key] is False
    profile = json.loads((ROOT / "candidate/docs/derived-package-owner/profile.disabled.json").read_text())
    assert all(profile[key] is False for key in ("enabled", "signing_allowed", "key_handoff_approved", "temporary_root_approved", "package_assembly_approved"))


def test_materializer_has_one_original_deadline_and_reauthenticates_inside_wait():
    tree = ast.parse((ROOT / "candidate/scripts/qa/exact-run/exact_run_delivery.py").read_text())
    materializer = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "dispatch_materialize")
    deadlines = [n for n in ast.walk(materializer) if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == "deadline" for t in n.targets)]
    assert len(deadlines) == 1
    wait = next(n for n in materializer.body if isinstance(n, ast.While))
    calls = [n.func.id for n in ast.walk(wait) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    assert "authenticate_run" in calls and "limit" in calls and "pause" in calls
    assert "dispatch" not in calls
