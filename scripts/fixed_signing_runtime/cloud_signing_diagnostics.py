"""Allowlisted, bounded signing failure evidence; no keys, network or qualification."""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import zipfile
from pathlib import Path

JSON_CAP = 16384
ZIP_CAP = 32768
OPERATIONS = {
    "authorization": {"UNEXPECTED_EXCEPTION"},
    "private-handoff": {"PRIVATE_HANDOFF_UNAVAILABLE"}, "pfx-base64": {"PFX_BASE64_REJECTED"},
    "pfx-binding": {"PFX_BINDING_REJECTED"}, "pfx-import": {"PFX_IMPORT_REJECTED"},
    "pfx-collection": {"PFX_LEAF_ONLY_PRIVATE_KEY_REQUIRED"},
    "leaf-extensions": {"LEAF_EXTENSIONS_REJECTED"}, "leaf-identity": {"LEAF_IDENTITY_REJECTED"},
    "leaf-name": {"LEAF_NAME_REJECTED"}, "leaf-constraints": {"LEAF_CONSTRAINTS_REJECTED"},
    "leaf-eku": {"LEAF_EKU_REJECTED"}, "leaf-validity": {"LEAF_VALIDITY_REJECTED"},
    "publisher-chain-build": {"NATIVE_CHAIN_BUILD_REJECTED"},
    "publisher-chain-binding": {"PUBLISHER_CHAIN_BINDING_REJECTED"},
    "timestamp-chain-build": {"NATIVE_CHAIN_BUILD_REJECTED"},
    "rsa-key-access": {"RSA_KEY_ACCESS_REJECTED"}, "rsa-provider": {"RSA_PROVIDER_REJECTED"},
    "rsa-challenge": {"RSA_CHALLENGE_REJECTED"}, "rsa-sign-proof": {"RSA_SIGN_PROOF_REJECTED"},
    "rsa-public-key": {"RSA_PUBLIC_KEY_REJECTED"}, "rsa-verify-proof": {"RSA_VERIFY_PROOF_REJECTED"},
    "private-cleanup": {"PRIVATE_VALIDATION_CLEANUP_REJECTED"},
    "leaf-store-open": {"LEAF_STORE_OPEN_REJECTED"}, "leaf-store-absence": {"PREEXISTING_LEAF_REJECTED"},
    "transient-import": {"TRANSIENT_IMPORT_REJECTED"}, "signing": {"SIGNING_REJECTED"},
    "readback": {"READBACK_REJECTED"},
    "chain-dispose": {"CHAIN_DISPOSE_FAILED"}, "rsa-public-dispose": {"RSA_PUBLIC_DISPOSE_FAILED"},
    "certificate-cleanup": {"CERTIFICATE_CLEANUP_FAILED"}, "key-cleanup": {"KEY_CLEANUP_FAILED"},
    "provider-cleanup": {"PROVIDER_CLEANUP_FAILED"}, "native-cleanup": {"NATIVE_CLEANUP_EXCEPTION"},
    "rsa-dispose": {"OBJECT_DISPOSE_FAILED"}, "leaf-dispose": {"OBJECT_DISPOSE_FAILED"},
    "key-view-dispose": {"OBJECT_DISPOSE_FAILED"}, "store-dispose": {"OBJECT_DISPOSE_FAILED"},
    "pfx-leaf-dispose": {"OBJECT_DISPOSE_FAILED"}, "result-write": {"RESULT_WRITE_FAILED"},
    "key-absence-readback": {"KEY_ABSENCE_READBACK_FAILED"},
    "certificate-absence-readback": {"CERTIFICATE_ABSENCE_READBACK_FAILED"},
    "pfx-buffer-clear": {"PRIVATE_BUFFER_CLEAR_FAILED"}, "native-buffer-clear": {"PRIVATE_BUFFER_CLEAR_FAILED"},
}
EXCEPTIONS = {"CryptographicException", "FormatException", "ArgumentException", "ArgumentNullException",
              "InvalidOperationException", "NotSupportedException", "PlatformNotSupportedException",
              "UnauthorizedAccessException", "IOException", "ObjectDisposedException",
              "OperationCanceledException", "OtherException", "None"}
STAGES = {"authorization", "private-validation", "transient-import", "signing", "readback", "complete"}
ROOT_FLAGS = ("passed", "preexisting", "created", "mutation_known", "introduced_absent",
              "baseline_preserved", "store_closed", "cleanup_confirmed")
KEY_FLAGS = ("certificate_absent", "key_container_absent", "mutation_outcome_known", "key_creation_confirmed",
             "certificate_creation_confirmed", "key_handle_delete_succeeded", "certificate_context_delete_succeeded",
             "ownership_identity_verified", "provider_release_succeeded", "key_finalized",
             "script_private_blob_file_created", "buffer_clear_attempted", "secret_references_released",
             "abrupt_termination_proved")
NATIVE_CODES = ("ProviderOpen", "Create", "NativeCreate", "LoadPrivateBlob", "ExportPolicy", "Finalize",
                "KeyDelete", "KeyFree", "ProviderFree", "CertificateAdd", "CertificateAddError",
                "CertificateDelete", "CertificateDeleteError", "ExceptionOperations")
NATIVE_OPERATIONS = {"create", "load_private_blob", "export_policy", "finalize", "certificate_add",
                     "certificate_delete", "key_delete", "key_free", "provider_free"}


def require(condition: bool) -> None:
    if not condition:
        raise ValueError("PUBLIC_DIAGNOSTIC_INVALID")


def failure(value: dict, *, primary: bool) -> dict:
    fields = {"operation", "reject_code", "exception_type"} | ({"stage"} if primary else set())
    require(type(value) is dict and set(value) == fields)
    operation = value["operation"]
    require(type(operation) is str and operation in OPERATIONS)
    require(type(value["reject_code"]) is str and value["reject_code"] in OPERATIONS[operation])
    require(type(value["exception_type"]) is str and value["exception_type"] in EXCEPTIONS)
    if primary:
        require(type(value["stage"]) is str and value["stage"] in STAGES)
    return {name: value[name] for name in sorted(fields)}


def private_diagnostic(value: dict) -> dict:
    require(type(value) is dict and set(value) == {"schema", "primary_failure", "cleanup_errors", "cleanup_errors_truncated"})
    require(value["schema"] == "costflow.signing_private_diagnostic.v1")
    require(type(value["cleanup_errors"]) is list and len(value["cleanup_errors"]) <= 16)
    require(type(value["cleanup_errors_truncated"]) is bool)
    return {"primary_failure": None if value["primary_failure"] is None else failure(value["primary_failure"], primary=True),
            "cleanup_errors": [failure(row, primary=False) for row in value["cleanup_errors"]],
            "cleanup_errors_truncated": value["cleanup_errors_truncated"]}


def root_partial(value: dict) -> dict:
    require(type(value) is dict and set(value) == set(ROOT_FLAGS) | {"native_codes", "core_exit_code"})
    require(all(type(value[name]) is bool for name in ROOT_FLAGS))
    require(type(value["core_exit_code"]) is int and -(2**31) <= value["core_exit_code"] <= 2**31 - 1)
    codes = value["native_codes"]
    require(type(codes) is dict and set(codes) == {"add", "add_error", "delete", "delete_error"})
    for name in ("add", "delete"):
        require(codes[name] is None or type(codes[name]) is bool)
    for name in ("add_error", "delete_error"):
        require(codes[name] is None or type(codes[name]) is int and -(2**31) <= codes[name] <= 2**32 - 1)
    return {**{name: value[name] for name in ROOT_FLAGS}, "native_codes": dict(codes), "core_exit_code": value["core_exit_code"]}


def root_final(value: dict) -> dict:
    require(type(value) is dict and value.get("schema") == "costflow.current_user_root_result.v1"
            and value.get("scope") == "CurrentUser/Root" and value.get("mode") == "Sign")
    require(value.get("root_sha256") == "5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9")
    return root_partial({name: value[name] for name in (*ROOT_FLAGS, "native_codes", "core_exit_code")})


def root_before_override(value: dict) -> dict | None:
    require(type(value) is dict and value.get("schema") == "costflow.public_root_supervisor_result.v1")
    partial = value.get("native_receipt_before_override")
    return None if partial is None else root_partial(partial)


def native_result(value: dict) -> dict:
    require(type(value) is dict and value.get("schema") in {"costflow.internal_test_signing_result.v1",
                                                         "costflow.prepared_signing_result.v3"})
    require(type(value.get("stage")) is str and value["stage"] in STAGES and type(value.get("succeeded")) is bool)
    flags = value["cleanup"]
    require(type(flags) is dict and set(flags) == set(KEY_FLAGS) and all(type(flags[name]) is bool for name in KEY_FLAGS))
    codes = value["native_codes"]
    require(type(codes) is dict and set(codes) == set(NATIVE_CODES))
    for name in NATIVE_CODES[:-1]:
        item = codes[name]
        if name in {"CertificateAdd", "CertificateDelete"}:
            require(item is None or type(item) is bool)
        else:
            require(item is None or type(item) is str and re.fullmatch(r"0x[0-9A-F]{8}", item) is not None)
    require(type(codes["ExceptionOperations"]) is list and len(codes["ExceptionOperations"]) <= 16
            and all(type(item) is str and item in NATIVE_OPERATIONS for item in codes["ExceptionOperations"]))
    attempts = value["attempts"]
    require(type(attempts) is list and len(attempts) <= 3)
    safe_attempts = []
    for attempt in attempts:
        require(type(attempt) is dict and set(attempt) == {"path", "endpoint", "exit_code"}
                and attempt["path"] == "CostFlow.exe" and attempt["endpoint"] in {
                    "http://timestamp.digicert.com", "http://timestamp.sectigo.com", "http://time.certum.pl"}
                and type(attempt["exit_code"]) is int and -(2**31) <= attempt["exit_code"] <= 2**32 - 1)
        safe_attempts.append({"endpoint": attempt["endpoint"], "exit_code": attempt["exit_code"]})
    return {"stage": value["stage"], "succeeded": value["succeeded"], "cleanup": dict(flags),
            "native_codes": dict(codes), "attempts": safe_attempts}


def read_public(runner_temp: Path, relative: str, cap: int, validator) -> dict:
    try:
        path = runner_temp / relative
        for part in (path, *path.parents):
            info = part.stat(follow_symlinks=False)
            require(not stat.S_ISLNK(info.st_mode)
                    and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        info = path.stat(follow_symlinks=False)
        require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= cap)
        with path.open("rb") as stream:
            raw = stream.read(cap + 1)
        require(len(raw) <= cap)
        value = validator(json.loads(raw.decode("utf-8-sig")))
        return {"status": "available", "value": value}
    except FileNotFoundError:
        return {"status": "missing", "value": None}
    except (ValueError, TypeError, KeyError, OSError, UnicodeError, RecursionError):
        return {"status": "invalid", "value": None}


def build(runner_temp: Path) -> dict:
    return {"schema": "costflow.signing_failure_evidence.v1", "authenticated": False,
            "release_qualified": False, "promotion_allowed": False, "automatic_retry": False,
            "private_validation": read_public(runner_temp, "costflow-prepared-signing/diagnostic.json", 8192, private_diagnostic),
            "native_result": read_public(runner_temp, "costflow-prepared-signing/result.json", 16384, native_result),
            "root_final": read_public(runner_temp, "costflow-root-result.json", 8192, root_final),
            "native_receipt_before_override": read_public(runner_temp, "costflow-root-diagnostics/supervisor.json", 8192,
                                                           root_before_override)}


def write_packet(runner_temp: Path, value: dict) -> tuple[Path, bytes]:
    raw = (json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n").encode()
    require(len(raw) <= JSON_CAP)
    path = runner_temp / "costflow-signing-diagnostic.zip"
    # Never archive a directory, native stderr, screenshots or original input files.
    with path.open("xb") as stream:
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as archive:
            entry = zipfile.ZipInfo("diagnostic.json", date_time=(2026, 10, 4, 0, 0, 0))
            archive.writestr(entry, raw)
    require(path.stat().st_size <= ZIP_CAP)
    with zipfile.ZipFile(path) as archive:
        require(archive.namelist() == ["diagnostic.json"] and archive.testzip() is None
                and archive.read("diagnostic.json") == raw)
    return path, raw


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runner-temp", required=True, type=Path)
    args = parser.parse_args()
    try:
        root = args.runner_temp
        require(root.is_dir() and not root.is_symlink())
        _, raw = write_packet(root, build(root))
        print(raw.decode(), end="")
        # Only fixed readiness marker; no path, credential or inherited value output.
        output = os.environ.get("GITHUB_OUTPUT")
        if output:
            with Path(output).open("a", encoding="utf-8") as stream:
                stream.write("ready=true\n")
        return 0
    except (ValueError, TypeError, KeyError, OSError, UnicodeError, RecursionError, zipfile.BadZipFile):
        print('{"schema":"costflow.signing_failure_evidence_unavailable.v1","reject_code":"PUBLIC_DIAGNOSTIC_WRITE_FAILED","promotion_allowed":false}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
