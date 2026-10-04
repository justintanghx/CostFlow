"""Create a deterministic, disabled installation package from a clean Git snapshot.

Offline only: this tool has no credential, activation, Git write or API operation.
The package is a reviewable source carrier; it cannot install or authorize itself.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

WORKFLOW = ".github/workflows/cloud-signing-fixed.yml"
DISABLED_WORKFLOW_SHA256 = "be2465ded7c2bc9aaceaab7e0b5795d5a0411c52952671f336406358b741ede3"
FILES = (
    ".gitattributes",
    ".github/workflows/.gitattributes",
    WORKFLOW,
    "scripts/.gitattributes",
    "scripts/Get-CostFlowFixedSigningMetadata.ps1",
    "scripts/cloud_fixed_signing.py",
    "scripts/cloud_fixed_signing_runtime.py",
    "scripts/cloud_fixed_signing_policy.json",
    "scripts/cloud_fixed_signing_authority.json",
    "scripts/cloud_fixed_signing_core_readiness.json",
    "scripts/release_signing_preflight.py",
    "scripts/cloud_signing_trust.py",
    "scripts/cloud_windows_signature.py",
    "scripts/CostFlowCurrentUserRoot.cs",
    "scripts/CostFlowPublicRootObserver.cs",
    "scripts/CostFlowPublicRootConfirmation.cs",
    "scripts/public/costflow_ca.cer",
    "costflow/__init__.py",
    "costflow/services/__init__.py",
    "costflow/services/package_content.py",
    "scripts/fixed_signing_runtime/Test-PrivateLeafProfile.ps1",
    "scripts/fixed_signing_runtime/cloud_internal_signing.py",
    "scripts/fixed_signing_runtime/Invoke-PreparedSigning.ps1",
    "scripts/fixed_signing_runtime/cloud_signing_policy.json",
    "scripts/fixed_signing_runtime/cloud_signing_diagnostics.py",
    "scripts/fixed_signing_runtime/PublicRootConfirmation.ps1",
    "scripts/fixed_signing_runtime/release_signing_preflight.py",
    "scripts/fixed_signing_runtime/Observe-PublicRootDialog.ps1",
    "scripts/fixed_signing_runtime/source-map.json",
    "scripts/fixed_signing_runtime/source_contract.py",
    "scripts/fixed_signing_runtime/intake_contract.py",
    "scripts/fixed_signing_runtime/Invoke-CostFlowCurrentUserRoot.ps1",
    "scripts/fixed_signing_runtime/Invoke-BoundedPublicRootRehearsal.ps1",
    "scripts/fixed_signing_runtime/synthetic/provenance.json",
    "scripts/fixed_signing_runtime/synthetic/owner-format.ps1",
    "scripts/fixed_signing_runtime/synthetic/costflow_signer_leaf.public.cer",
    "scripts/fixed_signing_runtime/synthetic/legacy-leaf-check.ps1",
)
DOCUMENTS = {
    "CLOUD_FIXED_SIGNING_INSTALLATION.md": "docs/CLOUD_FIXED_SIGNING_INSTALLATION.md",
    "CLOUD_FIXED_SIGNING_SOURCE_DEFAULTS.md": "docs/CLOUD_FIXED_SIGNING_SOURCE_DEFAULTS.md",
}
AUTHORIZATIONS = {
    "workflow_installation",
    "controller_pat_custody",
    "source_read_pat_custody",
    "persistent_pfx_custody",
    "standing_signing_scope",
    "native_standing_adapter",
    "history_integrity_boundary",
    "resource_budget",
}


class PackageError(Exception):
    """Fixed public failure code; never include subprocess/exception contents."""


def require(condition: bool, code: str) -> None:
    if not condition:
        raise PackageError(code)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encoded(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _unique_object(pairs: list[tuple]) -> dict:
    result = {}
    for name, value in pairs:
        require(name not in result, "INSTALLATION_JSON_DUPLICATE")
        result[name] = value
    return result


def _nonfinite(value: str) -> None:
    raise PackageError("INSTALLATION_JSON_NONFINITE")


def _json(data: bytes) -> dict:
    value = json.loads(data, object_pairs_hook=_unique_object, parse_constant=_nonfinite)
    require(isinstance(value, dict), "INSTALLATION_JSON_OBJECT")
    return value


def _git(repo: Path, *arguments: str) -> bytes:
    result = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(repo), *arguments],
        capture_output=True,
        check=False,
        timeout=30,
    )
    require(result.returncode == 0, "INSTALLATION_GIT_READ_FAILED")
    return result.stdout


def _ordinary_path(path: Path) -> None:
    require(path.is_absolute() and ".." not in path.parts, "INSTALLATION_LITERAL_PATH")
    require(
        not any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)),
        "INSTALLATION_SYMLINK_OR_JUNCTION",
    )


def _blob(repo: Path, commit: str, name: str) -> bytes:
    entry = _git(repo, "ls-tree", "-z", commit, "--", name)
    require(
        re.fullmatch(rb"100644 blob [0-9a-f]{40}\t" + re.escape(name.encode()) + rb"\x00", entry)
        is not None,
        "INSTALLATION_FILE_MODE_OR_MISSING",
    )
    # Read only the listed Git blob, never ignored/untracked workspace files.
    data = _git(repo, "cat-file", "blob", f"{commit}:{name}")
    require(len(data) <= 1024 * 1024, "INSTALLATION_FILE_TOO_LARGE")
    return data


def _disabled(files: dict[str, bytes]) -> tuple[dict, dict]:
    require(sha256(files[WORKFLOW]) == DISABLED_WORKFLOW_SHA256, "INSTALLATION_WORKFLOW_CHANGED")
    policy = _json(files["scripts/cloud_fixed_signing_policy.json"])
    require(
        policy["schema"] == "costflow.fixed_signing_preparation.v1"
        and policy["execution_enabled"] is False
        and policy["source_repository"] == "justintanghx/CostFlow"
        and policy["signing_repository"] == "justintanghx/CostFlow-Signing"
        and policy["workflow"] == "cloud-signing-fixed.yml"
        and policy["ref"] == "costflow-signing-fixed-v1"
        and set(policy["authorizations"]) == AUTHORIZATIONS
        and all(value is False for value in policy["authorizations"].values()),
        "INSTALLATION_POLICY_ENABLED_OR_SCOPE",
    )
    authority = _json(files["scripts/cloud_fixed_signing_authority.json"])
    template = authority["approval_template"]
    require(
        authority["enabled"] is False
        and authority["policy_sha256"] == ""
        and authority["workflow_sha"] == ""
        and authority["implementation"] == {"commit": "", "tree": ""}
        and authority["authorization_batch"] == ""
        and authority["native_rehearsal_authorization_sha256"] == ""
        and authority["execution_scope"]
        == {
            "mode": "acceptance-only",
            "artifacts": [],
            "accepted_receipt_sha256": "",
            "accepted_implementation": {"commit": "", "tree": ""},
        }
        and template["custody"]["approved"] is False
        and template["signing"]["approved"] is False
        and template["confirmation"]["approved"] is False
        and template["promotion_allowed"] is False
        and all(value is False for value in template["qualification"].values()),
        "INSTALLATION_AUTHORITY_ENABLED_OR_BOUND",
    )
    core = _json(files["scripts/cloud_fixed_signing_core_readiness.json"])
    require(
        core["status"] == "native-pending"
        and core["private_validation_native_passed"] is False
        and core["signing_readback_native_passed"] is False
        and core["owned_cleanup_native_passed"] is False
        and core["native_receipt_sha256"] == "",
        "INSTALLATION_NATIVE_CLAIM",
    )
    return policy, authority


def build_package(repo: Path, commit: str, tree: str, output: Path) -> dict:
    """Package listed files only; refuse stale/dirty sources and existing outputs."""
    require(
        re.fullmatch(r"[0-9a-f]{40}", commit) is not None
        and re.fullmatch(r"[0-9a-f]{40}", tree) is not None,
        "INSTALLATION_EXACT_GIT_ID",
    )
    _ordinary_path(repo)
    _ordinary_path(output)
    require(repo.is_dir() and output.parent.is_dir(), "INSTALLATION_PARENT_MISSING")
    require(not output.exists(), "INSTALLATION_OUTPUT_EXISTS")
    repo = repo.resolve(strict=True)
    require(not output.is_relative_to(repo), "INSTALLATION_OUTPUT_INSIDE_CHECKOUT")
    require(
        Path(_git(repo, "rev-parse", "--show-toplevel").decode().strip()).resolve() == repo,
        "INSTALLATION_REPOSITORY_ROOT",
    )
    require(_git(repo, "rev-parse", "HEAD").decode().strip() == commit, "INSTALLATION_HEAD_CHANGED")
    require(
        _git(repo, "rev-parse", "--verify", f"{commit}^{{tree}}").decode().strip() == tree,
        "INSTALLATION_TREE_CHANGED",
    )
    require(
        _git(repo, "status", "--porcelain=v1", "--untracked-files=all") == b"",
        "INSTALLATION_DIRTY_CHECKOUT",
    )
    files = {name: _blob(repo, commit, name) for name in sorted(FILES)}
    documents = {dest: _blob(repo, commit, name) for dest, name in DOCUMENTS.items()}
    policy, authority = _disabled(files)
    manifest = {
        "schema": "costflow.disabled_signing_installation.v1",
        "source_repository": "justintanghx/CostFlow",
        "source": {"commit": commit, "tree": tree},
        "destination_repository": "justintanghx/CostFlow-Signing",
        "execution_enabled": False,
        "native_qualified": False,
        "workflow_sha256": sha256(files[WORKFLOW]),
        "policy_sha256": sha256(files["scripts/cloud_fixed_signing_policy.json"]),
        "files": [
            {"path": name, "bytes": len(data), "sha256": sha256(data), "mode": "100644"}
            for name, data in files.items()
        ],
        "documents": [
            {"path": dest, "source_path": DOCUMENTS[dest], "sha256": sha256(data)}
            for dest, data in documents.items()
        ],
    }
    owner_draft = {
        "schema": "costflow.disabled_signing_owner_setup.v1",
        "approval_status": "approved-owner-manual-setup-pending",
        "execution_enabled": False,
        "source": manifest["source"],
        "initial_acceptance_artifact_proposal": "11285802911",
        "artifact_must_be_read_back_unexpired_before_use": True,
        "authority_draft": authority,
        "public_variable_names": [
            "COSTFLOW_FIXED_WORKFLOW_SHA",
            "COSTFLOW_FIXED_AUTHORITY_JSON",
            "COSTFLOW_FIXED_AUTHORITY_SHA256",
            "COSTFLOW_FIXED_AUTHORIZATION_BATCH",
        ],
        "manual_owner_secret_settings": [
            {
                "name": "COSTFLOW_FIXED_SIGNING_ACTIONS_TOKEN",
                "destination": "Recovery Network secret",
                "allowed_host": "api.github.com",
                "repository": "justintanghx/CostFlow-Signing",
                "permissions": {"actions": "write", "metadata": "read"},
                "expiration": "none",
                "revocable_by_owner": True,
            },
            {
                "name": "COSTFLOW_FIXED_SOURCE_READ_TOKEN",
                "destination": "Signing repository Actions secret",
                "repository": "justintanghx/CostFlow",
                "permissions": {"contents": "read", "actions": "read", "metadata": "read"},
                "expiration": "none",
                "revocable_by_owner": True,
            },
            {
                "name": "COSTFLOW_SIGNING_LEAF_PFX_B64",
                "destination": "Signing repository Actions secret",
                "custody": "approved persistent custody until owner revocation or replacement",
            },
            {
                "name": "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD",
                "destination": "Signing repository Actions secret",
                "custody": "approved persistent custody until owner revocation or replacement",
            },
        ],
        "producer_policy_recommendation": policy["producer_policy"],
        "required_ci_recommendation": policy["required_ci"],
        "code_write_boundary": "existing owner-only trusted clients; no paid plan required",
        "acceptance_plan": {
            "total_standard_windows_minutes": 35,
            "signing_job_minutes": 30,
            "duplicate_probe_max_minutes": 5,
            "max_incremental_usd": 0,
            "upload_bytes": 251658240,
            "retention_days": 1,
            "aggregate_deadline_enforced_by_this_offline_tool": False,
            "controller_deadline_and_native_cleanup_qualification_pending": True,
        },
    }
    # All checks precede writes. Output is a new literal child; no deletion mode.
    output.mkdir(mode=0o700)
    archive = output / "costflow-fixed-signing-disabled.zip"
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_STORED) as z:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            z.writestr(info, data)
    archive.chmod(0o600)
    package = {
        "path": archive.name,
        "bytes": archive.stat().st_size,
        "sha256": sha256(archive.read_bytes()),
    }
    for name, data in {
        "installation-manifest.json": encoded(manifest),
        "owner-setup-draft.json": encoded(owner_draft),
        "package-receipt.json": encoded({**manifest, "package": package}),
        **documents,
    }.items():
        target = output / name
        with target.open("xb") as stream:
            stream.write(data)
        target.chmod(0o600)
    return {"source": manifest["source"], "package": package, "execution_enabled": False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--source-tree", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = build_package(args.repo, args.source_commit, args.source_tree, args.output)
    except PackageError as exc:
        print(encoded({"reject_code": str(exc), "execution_enabled": False}).decode(), end="")
        return 2
    except Exception:
        print('{"reject_code":"INSTALLATION_UNAVAILABLE","execution_enabled":false}')
        return 2
    print(encoded(result).decode(), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
