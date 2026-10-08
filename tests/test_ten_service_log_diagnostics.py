"""Synthetic logging configuration and bounded causal diagnostic contracts."""
import json
import subprocess
from pathlib import Path

import pytest
from test_phase9_synthetic_api_rehearsal import ten_model as shared_ten_model
from test_phase9_synthetic_api_rehearsal import ten_plan

from scripts import phase9_synthetic_api_rehearsal as runtime
from scripts import real_auth_stack as stack
from scripts import ten_service_cloud_ci as controller

ROOT = Path(__file__).resolve().parents[1]
ten_model = shared_ten_model
LOG_ERROR = ("Error response from daemon: failed to create task for container: "
    "failed to initialize logging driver: compression cannot be enabled when max file count is 1")


@pytest.mark.parametrize("absolute", [False, True])
def test_public_missing_seed_path_survives_repeated_receipt_reduction(absolute):
    name = "admin_service/schema.sql"
    error = FileNotFoundError(2, "private error text", str(ROOT / name) if absolute else name)
    value = runtime._ten_failure(error, "db_seed_schema")
    assert value["source_path"] == name and value["errno"] == 2
    for _ in range(3):
        value = controller.runtime_failure_metadata(ROOT, value)
        assert value["source_path"] == name
    assert "private error text" not in json.dumps(value)


@pytest.mark.parametrize("name", ["/srv/private/schema.sql", "../admin_service/schema.sql",
    "admin_service/../admin_service/schema.sql", "admin_service/private.sql", "requirements.txt",
    "business_api/sql/999_private.sql", "admin_service/schema.sql?token=private", ["private"]])
def test_source_path_diagnostic_rejects_private_untracked_or_escaped_paths(name):
    value = controller.runtime_failure_metadata(ROOT, {"stage": "db_seed_schema",
        "exception_type": "FileNotFoundError", "source_path": name})
    assert "source_path" not in value


@pytest.mark.parametrize("service", sorted(runtime.TEN_LIMITS))
def test_every_service_creation_preserves_single_file_bound_and_disables_compression(ten_model, tmp_path, service):
    owner = runtime.TenServiceStack(ten_plan(ten_model))
    owner.private = tmp_path / service
    owner.private.mkdir(mode=0o700)
    created, argv = "a" * 64, []
    info = {"Image": owner.image_ids[service], "Config": {"Labels": {runtime.TEN_LABEL: owner.run_id}}}
    owner.inspect = lambda kind, identity, **kw: None if identity.endswith("-" + service) else info
    owner.require_container = lambda *a: None
    def docker(*args, **kwargs):
        argv.append(args)
        return created
    owner.docker = docker
    assert owner.create_service(service, {"SYNTHETIC_TOKEN": "owned-fixture-token"}) == created
    args = argv[0]
    options = [args[i + 1] for i, value in enumerate(args) if value == "--log-opt"]
    assert args[args.index("--log-driver") + 1] == "local"
    assert options == ["max-size=16k", "max-file=1", "compress=false"]
    assert "--pull=never" in args and "--publish" not in args
    assert "owned-fixture-token" in owner.error_redactions and "owned-fixture-token" not in args


@pytest.mark.parametrize("private_text,forbidden", [
    ("arbitrary owned-fixture-secret", "owned-fixture-secret"),
    ("postgresql://actor:dsn-pass@private.example:5432/db?password=more", "private.example"),
    ("host=private.example dbname=private_db user=private_user password='space secret'", "space secret"),
    (r"host=private.example password=space\ secret", "secret"),
    (r"password='quote\' private-secret'", "private-secret"),
    ('{"access_token":"short-private-token","JWT_SECRET":"private-jwt-secret"}', "short-private-token"),
    ("Authorization: Bearer short-private-token", "short-private-token"),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJwcml2YXRlIn0.private_signature", "private_signature"),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJwcml2YXRlIn0.p", "eyJzdWIi"),
    ('exec: "/srv/private path/binary": permission denied', "private path"),
    (r"exec C:\Users\private\secret.exe: denied", "Users"),
    (r"exec \\private-server\share\secret: denied", "private-server"),
    ("/run/containerd/private/shim: denied", "containerd"),
    ("opaque " + "a" * 48, "a" * 48),
    ("known 密码合成值", "密码合成值"),
])
def test_docker_error_redacts_known_secrets_dsn_jwt_tokens_and_all_host_paths(private_text, forbidden):
    result = stack.docker_error_diagnostic(None, LOG_ERROR + "\n" + private_text,
        redactions=("owned-fixture-secret", "密码合成值"))
    structure = result["error_structure"]
    assert forbidden not in json.dumps(structure, ensure_ascii=False)
    assert "failed to initialize logging driver" in structure["text"]
    assert "compression cannot be enabled when max file count is 1" in structure["text"]
    assert {"logging_driver_initialization_failed", "logging_compression_single_file_conflict"} <= set(result["codes"])
    assert controller.reduced_docker_error(structure) == structure


def test_redaction_precedes_1024_character_cap_and_removes_partial_known_secret():
    secret = "owned-secret-crossing-capture-boundary"
    result = controller.redacted_docker_error("x " * 500 + secret + "y " * 500, redactions=(secret,))
    assert len(result["text"]) == 1024 and result["truncated"] is True
    assert secret[:10] not in result["text"]
    partial = stack.docker_error_diagnostic(None, "x " * ((16384 - 12) // 2) + secret, redactions=(secret,))
    assert partial["classification_truncated"] is True
    assert secret[:12] not in json.dumps(partial)
    assert len(partial["error_structure"]["text"]) <= 1024


def test_original_failed_return_has_one_capture_and_keeps_specific_reason(ten_model):
    result = subprocess.CompletedProcess([], 1, LOG_ERROR, LOG_ERROR)
    result.costflow_combined_output = True
    owner = runtime.TenServiceStack(ten_plan(ten_model), runner=lambda *a, **kw: result)
    with pytest.raises(stack.contract.RehearsalBlocked) as caught:
        owner.docker("start", "a" * 64)
    first = runtime._ten_failure(caught.value, "db_start", owner)
    assert first["command"]["captured_bytes"] == len(LOG_ERROR.encode())
    assert first["command"]["classified_bytes"] == len(LOG_ERROR.encode())
    assert first["command"]["error_structure"]["text"] == LOG_ERROR
    record = {"failure_diagnostic": first, "container_diagnostics": [{"service": "db",
        "scope": "owned_synthetic_only", "exit_code": 128, "state_status": "created", "state_pid": 0,
        "state_error": first["command"]["error_structure"]}]}
    for _ in range(3):
        record = controller.runtime_evidence_diagnostics(ROOT, record)
    assert record["failure_diagnostic"] == first
    assert record["container_diagnostics"][0]["state_error"] == first["command"]["error_structure"]
    assert record["container_diagnostics"][0]["state_status"] == "created"
    assert record["container_diagnostics"][0]["state_pid"] == 0


@pytest.mark.parametrize("field,value", [("scope", "production"), ("text", "x" * 1025),
    ("text", ["private-token"]), ("truncated", "private-token"), ("limit_characters", True)])
def test_reduction_drops_unbounded_untyped_or_foreign_error_structure(field, value):
    structure = controller.redacted_docker_error(LOG_ERROR)
    structure[field] = value
    assert controller.reduced_docker_error(structure) is None


def test_reducer_rechecks_patterns_in_structure_instead_of_trusting_scope_marker():
    structure = controller.redacted_docker_error("")
    structure["text"] = "password=private-secret Bearer private-token /srv/private-data"
    result = controller.reduced_docker_error(structure)
    assert all(value not in json.dumps(result) for value in ("private-secret", "private-token", "private-data"))
    rows = controller.runtime_container_metadata(ROOT, [{"service": "db", "scope": "owned_synthetic_only",
        "state_error": structure, "state_status": ["private-token"], "state_pid": True}])
    assert "state_status" not in rows[0] and "state_pid" not in rows[0]
