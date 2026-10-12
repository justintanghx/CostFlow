"""One frozen signed EXE/Velopack acceptance; preparation is read-only by default."""

from __future__ import annotations

import argparse
import hashlib
import http.server
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

try:
    from scripts import cloud_dev, release_226_canary
except ImportError:
    import cloud_dev
    import release_226_canary

if str(cloud_dev.ROOT) not in sys.path:
    sys.path.insert(0, str(cloud_dev.ROOT))

SCHEMA = "costflow.hosted_windows_freeze.v1"
SIGNER = "91BBE2E6D18AB05DBF80BC02DDE18C358D58E896"
ROLES = {"baseline_setup", "baseline_full", "candidate_setup", "candidate_full", "feed",
         "signed_build", "source_archive", "baseline_updater"}
USERNAME = "synthetic_cloud_acceptance"
SETTINGS = {"cloud.remember": "1", "cloud.user_id": "synthetic-user", "cloud.username": USERNAME,
            "cloud.user_email": "synthetic@example.invalid", "cloud.remember_pw": "0",
            "cloud.password_enc": "", "ui.language": "zh"}
CONFIRMATION = "RUN ONE FROZEN COSTFLOW HOSTED WINDOWS ACCEPTANCE"
STAGED_SCHEMA = "costflow.hosted_windows_staged_freeze.v1"
STAGED_ROLES = ROLES | {"target_delta", "historical_feed"}
STAGED_IDENTITIES = {
    "baseline_setup": (184101920, "d5ab07af7fd3193ec98c085751b8cad99c46efa9a9d796923d27cfec98e4b11a"),
    "baseline_full": (179632019, "64e904f09cdfe28910886f9fe0649b0c58b5bdf811c0d6c3e8066e4e7897f213"),
    "target_delta": (1555570, "cc104445ebf943bd09548ab755328b5b42b52504a3a4100a22f9f9249613a5ae"),
}
HISTORICAL_FEED_SHA256 = "7f7e92c865c5ce823cbed2b2b040b6fae731737fcfadfa442bc4d20e8f47785f"
TARGET_SOURCE = {"commit": "336b9983e44f358c4497cf3879104ee278a688bf",
                 "tree": "4e96e7b2867d015f283a9ebbd4b4a13536eca807"}
PAYLOAD_QA_BINDING_SHA256 = "59128844693cc764d4daa3945034f4b74b61e6b39d0135ce089942a2a42082c8"
PAYLOAD_QA_CONFIRM = "RUN ONE IMMUTABLE COSTFLOW PAYLOAD FUNCTIONAL DIAGNOSTIC"
CURRENT_PAYLOAD_SCHEMA = "costflow.current_source_payload_qa_input.v1"
PAYLOAD_QA_RECEIPTS = {
    "approval.json": (4093, "3700e210f207daa561e392205a60fe7b6f3d7e3fc8ad321b52d531c1928743ea", "costflow.internal_test_signing_approval.v1"),
    "authority.json": (3668, "664332b52fe54bedec435f1ad2b2ece904eae43dbdb1baa324b97cfb123b1827", "costflow.fixed_signing_authority.v1"),
    "context.json": (433, "5a275197b9370e8513de7b6cf22aee8f90b037ee0bf3bb0b3ee26df407b85019", None),
    "normalized-input.json": (446994, "eca736bac998544335a1a7f2f30668f8b5ef3c987e2e0ecc05aa3e01a8e1e222", "costflow.fixed_signing_inventory.v1"),
    "private-diagnostic.json": (127, "f565c9e23dad2f4f72b9c10edc3dffb833bd1a2d244d58e2fade8d4844c13fd6", "costflow.signing_private_diagnostic.v1"),
    "readback.json": (447862, "86fc2e0368326c636fc3724af98122f4ebd8e6ef02aaadea5bd8d11a0c98d795", "costflow.internal_test_signing_readback.v1"),
    "request-policy.json": (1502, "d801e974723f94f690223eb765d56422383706174d4ceeddbb0eca051ecc4982", "costflow.cloud_signing_policy.v1"),
    "request.json": (373, "0b78c174c67c25d79975b10ea209b68f594a3270870265885f8643843e388726", None),
    "result.json": (1614, "95604ed54e35336ae88aa2e9a738da4bd30d7f92ca8e1e587c3efb2d0ae1c1e8", "costflow.internal_test_signing_result.v1"),
    "root-result.json": (601, "501c088206463568caaead8e9a58f63cd77b79f6dd168fd182c1f70abadcf5b4", "costflow.current_user_root_result.v1"),
    "supervisor.json": (758, "54e32fc48d37536f1e3f32538b036241913bf0b5aaef696ac96ce3c698a0d38b", "costflow.public_root_supervisor_result.v1"),
    "synthetic-profile.json": (9352, "9248519a9b6e2959ac0dfc408afd45a9d28b53d84e598270807f46ab61964acd", "costflow.synthetic_private_profile.v1"),
    "unsigned-manifest.json": (448384, "df5e7cf06808fd2c2b7f53f595cccccb7a47aeba4134fb5a9905feadf67137aa", "costflow.internal_test_signing_input.v1"),
}


def digest(path: Path) -> str:
    return release_226_canary._sha256(path)


def bound_file(root: Path, row: dict) -> Path:
    if (not isinstance(row, dict) or set(row) != {"name", "bytes", "sha256"}
            or not isinstance(row["name"], str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", row["name"]) is None
            or ".." in row["name"] or type(row["bytes"]) is not int or row["bytes"] <= 0
            or not isinstance(row["sha256"], str)
            or re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) is None):
        raise RuntimeError("Invalid immutable asset descriptor")
    path = root / row["name"]
    if (path.is_symlink() or not path.is_file() or path.stat().st_size != row["bytes"]
            or digest(path) != row["sha256"]):
        raise RuntimeError("Frozen asset unavailable or changed")
    return path


def validate_freeze(path: Path, expected_sha: str) -> dict:
    """No downloads, execution, trust changes or writes; repeat immediately before apply."""
    if path.is_symlink() or re.fullmatch(r"[0-9a-f]{64}", expected_sha or "") is None:
        raise RuntimeError("Exact frozen manifest SHA-256 required")
    if not path.is_file() or path.stat().st_size > 64 * 1024 or digest(path) != expected_sha:
        raise RuntimeError("Freeze manifest unavailable or changed")
    value = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(value, dict) or value.get("schema") != SCHEMA or value.get("ready") is not True
            or value.get("package_type") != "velopack-exe"
            or value.get("baseline_version") != "2.4.5" or value.get("candidate_version") != "2.4.6"
            or value.get("signer_thumbprint") != SIGNER
            or value.get("trust") != "existing-native-trusted-chain-no-import"
            or value.get("winapp_version") != "v0.7.0"
            or value.get("recovery") != "old-version-reinstall-fresh-root"
            or value.get("network") != "loopback-feed-no-authentication"
            or not isinstance(value.get("assets"), dict) or set(value["assets"]) != ROLES):
        raise RuntimeError("Frozen prerequisites incomplete; no Windows execution permitted")
    source = value.get("source", {})
    if not isinstance(source, dict) or set(source) != {"commit", "tree"} or any(
            not isinstance(source[key], str) or re.fullmatch(r"[0-9a-f]{40}", source[key]) is None for key in source):
        raise RuntimeError("Frozen source commit/tree invalid")
    selectors = value.get("uia", {})
    if not isinstance(selectors, dict) or set(selectors) != {"username", "update"} or any(
            not isinstance(item, str) or not item.strip() or len(item) > 100
            or any(ord(char) < 32 for char in item) for item in selectors.values()):
        raise RuntimeError("Reviewed UIA selectors required")
    files = {role: bound_file(path.parent, row) for role, row in value["assets"].items()}
    if len({file.name for file in files.values()}) != len(files):
        raise RuntimeError("Frozen asset roles overlap")
    for role, expected_size, expected_hash in (
        ("baseline_setup", release_226_canary.BASELINE_SETUP_BYTES, release_226_canary.BASELINE_SETUP_SHA256),
        ("baseline_full", release_226_canary.BASELINE_FULL_BYTES, release_226_canary.BASELINE_FULL_SHA256),
    ):
        row = value["assets"][role]
        if row["bytes"] != expected_size or row["sha256"] != expected_hash:
            raise RuntimeError("Known baseline identity differs")
    if any(files[role].suffix.lower() != ".exe" for role in ("baseline_setup", "candidate_setup")):
        raise RuntimeError("Expected Velopack Setup EXE; MSI/Inno bootstrap unsupported here")
    if any(files[role].suffix.lower() != ".nupkg" for role in ("baseline_full", "candidate_full")):
        raise RuntimeError("Expected frozen full nupkg")
    rows = candidate_binding(value, files)
    images = {role: release_226_canary._package_executable({"path": str(files[role]),
                "sha256": value["assets"][role]["sha256"]}) for role in ("baseline_full", "candidate_full")}
    return {"freeze": value, "files": files, "images": images, "freeze_sha256": expected_sha,
            "local_feed": {"Assets": rows}}



def candidate_binding(value: dict, files: dict) -> list:
    """Shared immutable signed-current-candidate gate, independent of baseline profile."""
    source = value["source"]
    signed = json.loads(files["signed_build"].read_text(encoding="utf-8-sig"))
    if (not isinstance(signed, dict) or not isinstance(signed.get("binding"), dict)
            or not isinstance(signed.get("assets"), list)
            or any(not isinstance(row, dict) for row in signed["assets"])
            or signed.get("schema") != "costflow.product_recovery_signed_build.v1"
            or signed.get("ready") is not True or signed.get("release_version") != "2.4.6"
            or signed.get("signer_thumbprint") != SIGNER or signed.get("remote_writes") is not False
            or signed.get("pfx_used") is not False
            or any(signed.get("binding", {}).get(key) != source[key] for key in source)
            or signed.get("binding", {}).get("source_archive_sha256") != value["assets"]["source_archive"]["sha256"]):
        raise RuntimeError("Signed product source/provenance mismatch")
    for role, label in (("candidate_setup", "setup"), ("candidate_full", "full_nupkg"), ("feed", "feed")):
        rows = [row for row in signed.get("assets", []) if row.get("label") == label]
        if len(rows) != 1 or any(rows[0].get(key) != value["assets"][role][key] for key in ("bytes", "sha256")):
            raise RuntimeError("Signed asset set does not match freeze")
    feed = json.loads(files["feed"].read_text(encoding="utf-8"))
    if not isinstance(feed, dict) or not isinstance(feed.get("Assets"), list):
        raise RuntimeError("Frozen feed metadata invalid")
    rows = [row for row in feed.get("Assets", []) if isinstance(row, dict)
            and row.get("Version") == "2.4.6" and row.get("Type") == "Full"]
    if len(rows) != 1 or any(rows[0].get(key) != expected for key, expected in {
            "PackageId": "CostFlow", "Version": "2.4.6", "Type": "Full",
            "FileName": files["candidate_full"].name, "Size": value["assets"]["candidate_full"]["bytes"],
            "SHA256": value["assets"]["candidate_full"]["sha256"],
    }.items()):
        raise RuntimeError("Frozen feed lacks one exact candidate full package")
    return rows


def validate_staged_freeze(path: Path, expected_sha: str) -> dict:
    """Separate installed-baseline profile; never substitutes for the 2.4.5 Setup gate."""
    from costflow.services.package_content import validated_content_digest

    if (path.is_symlink() or re.fullmatch(r"[0-9a-f]{64}", expected_sha or "") is None
            or not path.is_file() or path.stat().st_size > 64 * 1024 or digest(path) != expected_sha):
        raise RuntimeError("Exact frozen staged manifest required")
    value = json.loads(path.read_text(encoding="utf-8"))
    expected = {"schema": STAGED_SCHEMA, "ready": True, "package_type": "velopack-exe",
                "baseline_version": "2.4.4", "installed_baseline_version": "2.4.5",
                "candidate_version": "2.4.6", "signer_thumbprint": SIGNER,
                "trust": "existing-native-trusted-chain-no-import", "winapp_version": "v0.7.0",
                "network": "loopback-feed-no-authentication", "recovery": "old-version-reinstall-fresh-root",
                "target_source": TARGET_SOURCE}
    if (not isinstance(value, dict) or any(value.get(key) != item for key, item in expected.items())
            or value.get("ready") is not True or not isinstance(value.get("assets"), dict)
            or set(value["assets"]) != STAGED_ROLES):
        raise RuntimeError("Staged prerequisites incomplete")
    source = value.get("source", {})
    if (not isinstance(source, dict) or set(source) != {"commit", "tree"}
            or any(not isinstance(item, str) or re.fullmatch(r"[0-9a-f]{40}", item) is None
                   for item in source.values())):
        raise RuntimeError("Frozen staged source invalid")
    selectors = value.get("uia", {})
    if (not isinstance(selectors, dict) or set(selectors) != {"username", "update"}
            or any(not isinstance(item, str) or not item.strip() or len(item) > 100
                   or any(ord(char) < 32 for char in item) for item in selectors.values())):
        raise RuntimeError("Reviewed UIA selectors required")
    files = {role: bound_file(path.parent, row) for role, row in value["assets"].items()}
    if len({file.name for file in files.values()}) != len(files):
        raise RuntimeError("Frozen asset roles overlap")
    for role, (size, sha) in STAGED_IDENTITIES.items():
        if any(value["assets"][role][key] != item for key, item in {"bytes": size, "sha256": sha}.items()):
            raise RuntimeError("Staged historical binary identity differs")
    if value["assets"]["historical_feed"]["sha256"] != HISTORICAL_FEED_SHA256:
        raise RuntimeError("Independently retained historical feed required; self-declared digest refused")
    if (any(files[role].suffix.lower() != ".exe" for role in ("baseline_setup", "candidate_setup", "baseline_updater"))
            or any(files[role].suffix.lower() != ".nupkg" for role in ("baseline_full", "candidate_full", "target_delta"))):
        raise RuntimeError("Staged package types invalid")
    candidate_rows = candidate_binding(value, files)
    history = json.loads(files["historical_feed"].read_text(encoding="utf-8-sig"))
    if not isinstance(history, dict) or not isinstance(history.get("Assets"), list):
        raise RuntimeError("Historical feed envelope invalid")
    rows = []
    for version, kind, size, sha in (
        ("2.4.4", "Full", *STAGED_IDENTITIES["baseline_full"]),
        ("2.4.5", "Full", release_226_canary.BASELINE_FULL_BYTES, release_226_canary.BASELINE_FULL_SHA256),
        ("2.4.5", "Delta", *STAGED_IDENTITIES["target_delta"]),
    ):
        matches = [row for row in history["Assets"] if isinstance(row, dict)
                   and row.get("Version") == version and row.get("Type") == kind]
        if (len(matches) != 1 or any(matches[0].get(key) != item for key, item in {
                "PackageId": "CostFlow", "Size": size, "SHA256": sha}.items())
                or not isinstance(matches[0].get("FileName"), str)
                or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", matches[0]["FileName"]) is None
                or ".." in matches[0]["FileName"]):
            raise RuntimeError("Historical delta lineage unbound")
        rows.append(dict(matches[0]))
    content = validated_content_digest(rows[1].get("ContentDigest"))
    if content is None:
        raise RuntimeError("Historical all-member target identity unavailable")
    # Only file names are mapped to the locally acquired immutable bytes. Full target
    # metadata remains historical: that original ZIP is intentionally not served.
    rows[0]["FileName"] = files["baseline_full"].name
    rows[2]["FileName"] = files["target_delta"].name
    image = value.get("target_image")
    if image is not None and (not isinstance(image, dict) or set(image) != {"bytes", "sha256"}
            or type(image["bytes"]) is not int or image["bytes"] <= 0
            or not isinstance(image["sha256"], str) or re.fullmatch(r"[0-9a-f]{64}", image["sha256"]) is None):
        raise RuntimeError("Optional retained target executable identity invalid")
    images = {role: release_226_canary._package_executable({"path": str(files[role]),
              "sha256": value["assets"][role]["sha256"]}) for role in ("baseline_full", "candidate_full")}
    return {"freeze": value, "files": files, "images": images, "freeze_sha256": expected_sha,
            "local_feed": {"Assets": rows}, "candidate_feed": {"Assets": candidate_rows},
            "target_content": content, "profile": "staged-244-245"}


def verify_reconstructed_target(context: dict, path: Path) -> dict:
    """A successful patch alone never establishes lineage or original ZIP identity."""
    from costflow.services.package_content import package_content_digest

    if path.is_symlink() or not path.is_file():
        raise RuntimeError("Reconstructed target unavailable")
    package_sha = digest(path)
    if package_content_digest(path) != context["target_content"]:
        raise RuntimeError("Reconstructed target all-member identity differs")
    image = release_226_canary._package_executable({"path": str(path), "sha256": package_sha})
    declared = context["freeze"].get("target_image")
    if declared is not None and any(image[key] != declared[key] for key in ("bytes", "sha256")):
        raise RuntimeError("Retained target executable identity differs")
    return image


def transition_plan(context: dict) -> list[dict]:
    if context.get("profile") == "staged-244-245":
        return [{"step": "shipping_delta_244_to_245", "role": "target_image", "version": "2.4.5",
                 "feed": context["local_feed"], "delta_required": True},
                {"step": "shipping_full_245_to_candidate", "role": "candidate_full", "version": "2.4.6",
                 "feed": context["candidate_feed"], "delta_required": False}]
    return [{"step": "shipping_upgrade", "role": "candidate_full", "version": "2.4.6",
             "feed": context["local_feed"], "delta_required": False}]

def extract_app(package: Path, destination: Path) -> Path:
    """Extract only lib/app with bounded expansion; never follow package paths/symlinks."""
    with zipfile.ZipFile(package) as archive:
        seen = set()
        size = 0
        entries = []
        for entry in archive.infolist():
            if not entry.filename.startswith("lib/app/") or entry.is_dir():
                continue
            name = PurePosixPath(entry.filename.removeprefix("lib/app/"))
            if (entry.orig_filename != entry.filename or name.is_absolute()
                    or ".." in name.parts or "\\" in entry.filename
                    or ":" in entry.filename or not name.parts
                    or (entry.external_attr >> 16) & 0o170000 == 0o120000):
                raise RuntimeError("Unsafe frozen package path")
            key = str(name).casefold()
            if key in seen:
                raise RuntimeError("Ambiguous frozen package path")
            seen.add(key)
            size += entry.file_size
            if size > 1024 * 1024 * 1024:
                raise RuntimeError("Frozen package expansion exceeds 1GiB")
            entries.append((entry, name))
        destination.mkdir(parents=True, exist_ok=False)
        for entry, name in entries:
            target = destination.joinpath(*name.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as stream, target.open("xb") as output:
                while chunk := stream.read(1024 * 1024):
                    output.write(chunk)
    executable = destination / "CostFlow.exe"
    if not executable.is_file():
        raise RuntimeError("Package executable missing")
    return executable


def command(*args: str, timeout: int = 60, env: dict | None = None) -> str:
    result = subprocess.run(args, check=True, capture_output=True, text=True, encoding="utf-8",
                            timeout=timeout, env=env, cwd=cloud_dev.ROOT)
    if len(result.stdout.encode()) > 256 * 1024:
        raise RuntimeError("Command evidence too large")
    return result.stdout


def signature(path: Path, expected_signer: str | None = SIGNER) -> dict:
    # Paths pass as environment data, never interpolated PowerShell code.
    code = "$s=Get-AuthenticodeSignature -LiteralPath $env:COSTFLOW_VERIFY_FILE; @{status=[string]$s.Status; signer=$s.SignerCertificate.Thumbprint}|ConvertTo-Json -Compress"
    result = json.loads(command("pwsh", "-NoProfile", "-Command", code,
                                env={**os.environ, "COSTFLOW_VERIFY_FILE": str(path)}))
    if (not isinstance(result, dict) or result.get("status") != "Valid"
            or not isinstance(result.get("signer"), str)
            or re.fullmatch(r"[0-9A-F]{40}", result["signer"]) is None
            or (expected_signer is not None and result["signer"] != expected_signer)):
        raise RuntimeError("Native Authenticode/chain/signer invalid; no certificate import permitted")
    return result


def _functional_timeout(timeout) -> float:
    value = timeout() if callable(timeout) else timeout
    if type(value) not in (float, int) or not 0 < value <= 1200:
        raise RuntimeError("Functional operation budget exhausted")
    return value


def native_close(process, *, env=None, window=None, before_close=None, timeout=30, uia_executable=None) -> None:
    """Close owned native windows; forced termination belongs to failure cleanup only."""
    import ctypes
    from ctypes import wintypes

    ctypes.windll.user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    ctypes.windll.user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    ctypes.windll.user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    ctypes.windll.user32.PostMessageW.restype = wintypes.BOOL
    options = {} if uia_executable is None else {"executable": uia_executable}
    windows = uia("inspect", process.pid, env=env, window=window, timeout=_functional_timeout(timeout), **options)["windows"]
    closed = 0
    for window in windows:
        hwnd = int(str(window.get("hwnd", 0)), 0)
        owner = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if hwnd and owner.value == process.pid:
            if before_close is not None:
                before_close(hwnd)
            if not ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0):
                raise RuntimeError("Native close failed")
            closed += 1
    if not closed:
        raise RuntimeError("No owned window to close")
    process.wait(timeout=_functional_timeout(timeout))


def profile(root: Path, *, seed: bool = False) -> dict:
    from costflow.services.business_api_read_cache import BusinessApiReadCache, ReadCacheKey

    database = root / "costflow.db"
    cache = BusinessApiReadCache(root / "state/business_api_read_cache.sqlite")
    key = ReadCacheKey(account_id="synthetic-user", org_id="synthetic-org", read_model="synthetic-acceptance")
    envelope = {"revision": "synthetic-revision-1", "rows": [{"id": 1, "value": "preserve"}]}
    if seed:
        from costflow.db import SettingsDAO, open_db

        db = open_db(str(database), device_settings_only=True)
        settings = SettingsDAO(db)
        for name, value in SETTINGS.items():
            settings.set(name, value)
        db.close()
        cache.put(key, envelope, revision="synthetic-revision-1")
    with sqlite3.connect(database) as connection:
        if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise RuntimeError("Synthetic profile SQLite integrity failed")
        actual = {name: connection.execute("SELECT value FROM settings WHERE key=?", (name,)).fetchone()
                  for name in SETTINGS}
    if actual != {name: (value,) for name, value in SETTINGS.items()}:
        raise RuntimeError("Synthetic profile settings changed")
    entry = cache.get(key)
    if entry is None or entry.envelope != envelope or entry.revision != "synthetic-revision-1":
        raise RuntimeError("Synthetic encrypted read cache lost or undecryptable")
    return {"settings_preserved": True, "cache_envelope_preserved": True, "same_user_dpapi": True,
            "sqlite_integrity": "ok", "cache_canonical_hash": entry.canonical_hash}


def functional_environment() -> dict:
    """Keep download credentials and key configuration out of every QA child."""
    from scripts import cloud_velopack_fixture

    return cloud_velopack_fixture.child_environment(os.environ)


def clear_functional_download_credentials() -> None:
    """End the narrowly scoped read phase before packing or any native execution."""
    if any("PFX" in name.upper() or name.upper().startswith("SIGNING_") for name in os.environ):
        raise RuntimeError("Functional QA must not receive signing configuration")
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "COSTFLOW_SOURCE_READ_TOKEN"):
        os.environ.pop(name, None)


def functional_time_remaining(started: float) -> float:
    """One monotonic 20-minute batch; a caller never restarts this clock per phase."""
    elapsed = time.monotonic() - started
    if not 0 <= elapsed < 1200:
        raise RuntimeError("Functional batch time allocation exhausted")
    return 1200 - elapsed


def payload_qa_binding(path: Path, sha256: str) -> dict:
    """The owner supplied exact raw bytes; no API call or execution authority."""
    from scripts import release_signing_preflight as signing

    if sha256 != PAYLOAD_QA_BINDING_SHA256:
        raise RuntimeError("Only the received immutable payload binding is supported")
    value = signing._json(path, sha256)
    if (value["schema"] != "costflow.immutable_signed_directory_payload_qa_binding.v1"
            or value["signed_targets"] != ["CostFlow.exe"] or value["success_receipts_count"] != 13
            or value["promotion_allowed"] is not False or value["release_qualified"] is not False):
        raise RuntimeError("Immutable payload scope differs")
    return value


def payload_canonical_sha256(rows: list[dict]) -> str:
    encoded = json.dumps(sorted(rows, key=lambda row: row["path"]), sort_keys=True,
                         ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def current_source_payload_input(path: Path, sha256: str, controller_source: dict,
                                 application_source: dict) -> dict:
    """Owner-authenticated input bytes; never discover IDs or substitute checkout HEAD.

    The independent SHA must identify an accepted fixed signing output, including
    all receipt hashes. A plan validates metadata only and grants no execution.
    """
    from scripts import release_signing_preflight as signing

    value = signing._json(path, sha256)
    if (set(value) != {"schema", "enabled", "controller_source", "binding", "receipts"}
            or value["schema"] != CURRENT_PAYLOAD_SCHEMA or value["enabled"] is not False
            or value["controller_source"] != controller_source
            or set(controller_source) != {"commit", "tree"}
            or any(not signing._hex(item, 40) for item in controller_source.values())
            or set(application_source) != {"commit", "tree", "release_version"}
            or any(not signing._hex(application_source[key], 40) for key in ("commit", "tree"))
            or not isinstance(application_source["release_version"], str)
            or re.fullmatch(r"\d+\.\d+\.\d+(?:-rc\.[1-9][0-9]*)?", application_source["release_version"]) is None):
        raise RuntimeError("Exact disabled current-source input and independent source pins required")
    binding = value["binding"]
    if (not isinstance(binding, dict)
            or binding.get("schema") != "costflow.immutable_signed_directory_payload_qa_binding.v1"
            or binding.get("repository") != signing.SIGNING_REPOSITORY
            or binding.get("signed_targets") != ["CostFlow.exe"]
            or binding.get("verification_scope") != "internal-disposable-test-v1"
            or binding.get("application_format") != "directory-package"
            or binding.get("application_top_level_entries") != ["CostFlow.exe", "_internal/"]
            or binding.get("product_installer_present") is not False
            or binding.get("promotion_allowed") is not False or binding.get("release_qualified") is not False
            or type(binding.get("run_id")) is not int or binding["run_id"] <= 0
            or type(binding.get("run_attempt")) is not int or binding["run_attempt"] != 1
            or not isinstance(binding.get("signing_tag"), str)
            or re.fullmatch(r"costflow-signing-fixed-v[1-9][0-9]*", binding["signing_tag"]) is None
            or any(not signing._hex(binding.get(key), 40) for key in ("signing_commit", "signing_tree"))
            or any(not signing._hex(binding.get(key)) for key in
                   ("controller_raw_sha256", "workflow_raw_sha256", "native_result_raw_sha256", "readback_raw_sha256"))):
        raise RuntimeError("Accepted fixed signing output required")
    source = binding.get("source")
    if (not isinstance(source, dict) or set(source) !=
            {"commit", "tree", "release_version", "python", "lock_manifest_sha256"}
            or any(source.get(key) != item for key, item in application_source.items())
            or source["python"] != "3.13.7" or not signing._hex(source["lock_manifest_sha256"])):
        raise RuntimeError("Application source differs from explicit expected commit/tree/version")
    index = value["receipts"]
    if (not isinstance(index, dict) or set(index) != set(PAYLOAD_QA_RECEIPTS)
            or any(not isinstance(row, dict) or set(row) != {"bytes", "sha256", "schema"}
                   or type(row["bytes"]) is not int or not 0 < row["bytes"] <= signing.MAX_JSON
                   or not signing._hex(row["sha256"]) or row["schema"] != PAYLOAD_QA_RECEIPTS[name][2]
                   for name, row in index.items())
            or index["result.json"]["sha256"] != binding["native_result_raw_sha256"]
            or index["readback.json"]["sha256"] != binding["readback_raw_sha256"]):
        raise RuntimeError("Complete accepted signing receipt index required")
    request = binding.get("unsigned_build_request")
    if (not isinstance(request, dict) or set(request) != {"artifact_id", "artifact_sha256", "build_run_id",
                                                       "inventory_sha256", "manifest_sha256", "source_commit"}
            or any(not isinstance(request[key], str) or re.fullmatch(r"[1-9][0-9]*", request[key]) is None
                   for key in ("artifact_id", "build_run_id"))
            or any(not signing._hex(request[key]) for key in ("artifact_sha256", "inventory_sha256", "manifest_sha256"))
            or request["source_commit"] != source["commit"]
            or request["manifest_sha256"] != index["normalized-input.json"]["sha256"]):
        raise RuntimeError("Accepted unsigned producer request differs")
    signing._declared_inventory([binding.get("signed_executable")])
    if binding["signed_executable"]["path"] != "CostFlow.exe":
        raise RuntimeError("Sole signed executable required")
    receipt_rows = [{"path": "receipts/success/" + name, "bytes": row["bytes"], "sha256": row["sha256"]}
                    for name, row in index.items()]
    artifact, transport = binding.get("artifact"), binding.get("transport")
    if (not isinstance(artifact, dict) or type(artifact.get("artifact_id")) is not int or artifact["artifact_id"] <= 0
            or not isinstance(artifact.get("artifact_name"), str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", artifact["artifact_name"]) is None
            or type(artifact.get("archive_bytes")) is not int or not 0 < artifact["archive_bytes"] <= 1024**3
            or not signing._hex(artifact.get("verified_download_sha256"))
            or not isinstance(transport, dict)
            or transport.get("format") != "github-outer-zip-with-one-inner-zip"
            or transport.get("outer_exact_members") != ["costflow-fixed-result.zip"]
            or transport.get("inner_payload_directory") != "payload/"
            or transport.get("inner_success_receipt_names") != sorted(index)
            or type(transport.get("inner_archive_bytes")) is not int
            or not 0 < transport["inner_archive_bytes"] <= 1024**3
            or not signing._hex(transport.get("inner_archive_sha256"))
            or type(binding.get("success_receipts_count")) is not int or binding["success_receipts_count"] != 13
            or binding.get("success_receipts_total_bytes") != sum(row["bytes"] for row in receipt_rows)
            or binding.get("success_receipts_canonical_sha256") != payload_canonical_sha256(receipt_rows)
            or type(binding.get("payload_file_count")) is not int or not 1 <= binding["payload_file_count"] <= 10000
            or type(binding.get("payload_total_file_bytes")) is not int
            or not 0 < binding["payload_total_file_bytes"] <= 1024**3
            or not signing._hex(binding.get("payload_files_canonical_sha256"))):
        raise RuntimeError("Current-source transport or receipt binding differs")
    try:
        expiry = datetime.fromisoformat(artifact["expiry_utc"].replace("Z", "+00:00"))
        creation = datetime.fromisoformat(artifact["creation_utc"].replace("Z", "+00:00"))
        now = datetime.now(UTC)
        if (creation.tzinfo is None or expiry.tzinfo is None or not creation <= now < expiry
                or not 0 < (expiry - creation).total_seconds() <= 86400
                or type(artifact.get("retention_days")) is not int or artifact["retention_days"] != 1
                or artifact.get("expired_at_usage_check") is not False):
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError):
        raise RuntimeError("Current signed input missing or expired") from None
    # Keep the authenticated envelope separate from application/signing sources.
    return {"input": value, "sha256": sha256}


def payload_receipt_index(current_input: dict | None = None) -> dict:
    if current_input is None:
        return PAYLOAD_QA_RECEIPTS
    return {name: (row["bytes"], row["sha256"], row["schema"])
            for name, row in current_input["input"]["receipts"].items()}


def payload_input_bindings(binding: dict, current_input: dict | None = None) -> dict:
    return {"owner_binding_sha256": PAYLOAD_QA_BINDING_SHA256 if current_input is None else current_input["sha256"],
            "manifest_sha256": payload_receipt_index(current_input)["unsigned-manifest.json"][1],
            "receipt_aggregate_sha256": binding["success_receipts_canonical_sha256"]}


def completed_package_readback(context, acquired, request, root, started):
    """Read authenticated producer evidence as data; never restore a pack controller."""
    from scripts import release_signing_preflight as gate

    expected = {"source", "version", "payload_dir", "packages_dir", "setup_path", "full_setup_path",
                "package_manifest", "intake_readback"}
    if (not isinstance(acquired, dict) or set(acquired) != expected
            or acquired["source"] != context["binding"]["source"] or acquired["version"] != context["version"]):
        raise RuntimeError("Completed package source substituted")
    destination = root / "completed-package/intake"
    directory = destination / "verified"
    paths = {"payload_dir": directory / "payload", "packages_dir": directory / "packages",
             "setup_path": directory / "packages/CostFlow-win-Setup.exe",
             "full_setup_path": directory / "packages" / f"CostFlow-Full-Setup-{context['version']}.exe",
             "package_manifest": directory / "package-manifest.json",
             "intake_readback": destination / "intake-readback.json"}
    if any(not isinstance(acquired[key], Path) or acquired[key] != path
           or any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)) for key, path in paths.items()):
        raise RuntimeError("Completed package literal paths substituted")
    def bounded_json(path):
        gate._ordinary(path)
        if not 0 < path.stat().st_size <= gate.MAX_JSON:
            raise RuntimeError("Completed package receipt size exceeded")
        return gate._json(path, digest(path))
    manifest = bounded_json(paths["package_manifest"])
    intake = bounded_json(paths["intake_readback"])
    if (manifest.get("schema") != "costflow.derived_package_manifest.v1"
            or manifest.get("source") != acquired["source"] or manifest.get("profile_sha256") != request["policy_sha256"]
            or any(type(manifest.get(k)) is not int or manifest[k] != 1 for k in ("pack_calls", "compile_calls"))
            or manifest.get("roles") != ["stub", "setup", "full_setup"]
            or manifest.get("root", {}).get("root_run_id") != str(context["binding"]["run_id"])
            or manifest.get("root", {}).get("root_artifact_id") != context["binding"]["artifact"]["artifact_id"]
            or manifest.get("root", {}).get("root_artifact_sha256") != context["binding"]["artifact"]["verified_download_sha256"]
            or manifest.get("root", {}).get("stage_run_id") != str(request["owner_run_id"])
            or manifest.get("root", {}).get("request") != context["binding"]["unsigned_build_request"]
            or any(manifest.get(k) is not False for k in
                   ("installer_executed", "product_acceptance_qualified", "release_qualified", "promotion_allowed"))
            or intake.get("schema") != "costflow.signed_package_intake.v1"
            or intake.get("source") != acquired["source"] or intake.get("owner_run_id") != str(request["owner_run_id"])
            or intake.get("artifact_id") != request["artifact_id"] or intake.get("artifact", {}).get("sha256") != request["artifact_sha256"]
            or intake.get("original_api_acquisition") is not True or intake.get("completed_package_verified") is not True
            or type(intake.get("pack_calls")) is not int or intake["pack_calls"] != 0 or intake.get("controller_restored") is not False
            or any(intake.get(k) is not False for k in
                   ("installer_executed", "product_acceptance_qualified", "release_qualified", "promotion_allowed"))
            or intake.get("manifest") != {"bytes": paths["package_manifest"].stat().st_size,
                                          "sha256": digest(paths["package_manifest"])}):
        raise RuntimeError("Completed package acquisition/readback differs")
    trust_path = destination / "qa-trust-readback.json"
    trust_proof = intake.get("qa_trust")
    if (not isinstance(trust_proof, dict) or set(trust_proof) != {"bytes", "sha256"}
            or type(trust_proof["bytes"]) is not int or not 0 < trust_proof["bytes"] <= gate.MAX_JSON
            or not gate._hex(trust_proof["sha256"])):
        raise RuntimeError("Authenticated QA trust readback binding required")
    gate._ordinary(trust_path)
    if trust_path.stat().st_size != trust_proof["bytes"]:
        raise RuntimeError("QA trust readback length differs")
    trust = gate._json(trust_path, trust_proof["sha256"])
    approval_path = Path(os.environ["RUNNER_TEMP"]) / "costflow-derived-qa-approval/approval.json"
    approval_sha = os.environ.get("COSTFLOW_QA_TRUST_APPROVAL_SHA256")
    descriptor = trust.get("approval")
    if (set(trust) != {"confirmed", "baseline_preserved", "introduced_absent", "store_closed", "deleted_contexts",
                      "preexisting", "approval", "binding", "account_sid", "qa_run_id", "verifier_processes"}
            or any(trust[k] is not True for k in ("confirmed", "baseline_preserved", "introduced_absent", "store_closed"))
            or type(trust["deleted_contexts"]) is not int or trust["deleted_contexts"] not in (0, 1)
            or type(trust["preexisting"]) is not bool or trust["deleted_contexts"] != int(not trust["preexisting"])
            or type(trust["verifier_processes"]) is not int or not 0 < trust["verifier_processes"] <= 32
            or not isinstance(trust["account_sid"], str) or not trust["account_sid"].startswith("S-1-")
            or len(trust["account_sid"]) > 184
            or not isinstance(trust["qa_run_id"], str) or re.fullmatch(r"[1-9][0-9]{0,19}", trust["qa_run_id"]) is None
            or trust["qa_run_id"] != os.environ.get("GITHUB_RUN_ID")
            or not approval_path.is_absolute() or ".." in approval_path.parts or not gate._hex(approval_sha)
            or not isinstance(descriptor, dict) or set(descriptor) != {"path", "bytes", "sha256"}
            or descriptor["path"] != str(approval_path) or descriptor["sha256"] != approval_sha
            or type(descriptor["bytes"]) is not int or not 0 < descriptor["bytes"] <= gate.MAX_JSON):
        raise RuntimeError("Successful independent QA trust cleanup required before outer baselining")
    gate._ordinary(approval_path)
    if approval_path.stat().st_size != descriptor["bytes"]:
        raise RuntimeError("QA trust approval length differs")
    # The real intake verifies authority and the native account. This consumer
    # only checks its exact independently pinned evidence; it never grants trust.
    from scripts import cloud_qa_verification_trust as qa_trust

    _, bound_context, proof = qa_trust.bound_approval()
    if (proof["qa"] != descriptor or trust["binding"] != {k: proof[k] for k in ("scope", "receipt", "admission")}
            or bound_context["account_sid"] != trust["account_sid"]
            or bound_context["run_id"] != trust["qa_run_id"]):
        raise RuntimeError("QA trust account/run or immutable approval binding differs")
    rows = gate._declared_inventory(manifest["files"])
    if gate.inventory_rows(paths["payload_dir"]) != context["inventory"]:
        raise RuntimeError("Completed package original signed payload differs")
    functional_time_remaining(started)
    evidence = directory / "evidence/pack-readback.json"
    gate._ordinary(evidence)
    proof = {k: rows["evidence/pack-readback.json"][k] for k in ("bytes", "sha256")}
    if not 0 < proof["bytes"] <= gate.MAX_JSON or evidence.stat().st_size != proof["bytes"] or digest(evidence) != proof["sha256"]:
        raise RuntimeError("Completed producer pack evidence changed")
    packed = gate._json(evidence, proof["sha256"])
    # fixture_files contains only the original application inventory. The
    # completed producer separately retains its signed generated stub.
    stub_name = "evidence/stub/signed/CostFlow_ExecutionStub.exe"
    stub = directory / stub_name
    stub_proof = {k: rows[stub_name][k] for k in ("bytes", "sha256")}
    gate._ordinary(stub)
    if (stub.stat().st_size != stub_proof["bytes"] or digest(stub) != stub_proof["sha256"]
            or stub_proof["sha256"] != packed["readback"]["generated_stub_sha256"]):
        raise RuntimeError("Completed signed stub evidence differs")
    # pack_calls=1 is the producer's original record, not a QA invocation.
    packed["completed_package"] = {**paths, "deadline": started + 1170, "evidence": evidence, "evidence_identity": proof,
        "qa_trust_readback": trust_path, "qa_trust_identity": trust_proof,
        "signed_stub": stub, "signed_stub_identity": stub_proof,
        "qa_approval": approval_path, "qa_approval_identity": {k: descriptor[k] for k in ("bytes", "sha256")},
        "qa_run_id": trust["qa_run_id"],
        "manifest_identity": intake["manifest"],
        "intake_identity": {"bytes": paths["intake_readback"].stat().st_size, "sha256": digest(paths["intake_readback"])},
        "packages": sorted([{"path": name.removeprefix("packages/"), **{k: row[k] for k in ("bytes", "sha256")}}
                            for name, row in rows.items() if name.startswith("packages/")], key=lambda row: row["path"])}
    verify_completed_package(packed)
    return packed


def verify_completed_package(packed):
    """Recheck retained metadata and exact package bytes immediately before use."""
    from scripts import release_signing_preflight as gate

    completed = packed["completed_package"]
    def budget():
        if time.monotonic() >= completed["deadline"]:
            raise RuntimeError("Completed package work deadline exhausted")
    if (os.environ.get("COSTFLOW_QA_TRUST_APPROVAL_SHA256") != completed["qa_approval_identity"]["sha256"]
            or os.environ.get("GITHUB_RUN_ID") != completed["qa_run_id"]):
        raise RuntimeError("QA trust approval/run changed before outer baselining")
    for name, proof in (("package_manifest", "manifest_identity"), ("intake_readback", "intake_identity"),
                        ("evidence", "evidence_identity"), ("qa_trust_readback", "qa_trust_identity"),
                        ("qa_approval", "qa_approval_identity"), ("signed_stub", "signed_stub_identity")):
        budget()
        path = completed[name]
        gate._ordinary(path)
        if path.stat().st_size != completed[proof]["bytes"] or digest(path) != completed[proof]["sha256"]:
            raise RuntimeError("Completed package metadata changed")
    if gate.inventory_rows(completed["packages_dir"]) != completed["packages"]:
        raise RuntimeError("Completed package bytes changed")
    budget()
    rows = {row["path"]: row for row in completed["packages"]}
    if (set(rows) != {f"CostFlow-{packed['version']}-full.nupkg", "CostFlow-win-Portable.zip", "CostFlow-win-Setup.exe",
                     "releases.win.json", completed["full_setup_path"].name}
            or packed.get("pack_calls") != 1 or packed.get("patch_calls") != 0 or packed.get("installer_executed") is not False
            or packed["packages"] != [row for row in completed["packages"] if row["path"] != completed["full_setup_path"].name]
            or packed["full_setup_import"]["signed"] != {k: rows[completed["full_setup_path"].name][k] for k in ("bytes", "sha256")}):
        raise RuntimeError("Completed producer package inventory differs")


def payload_pack_manifest(context: dict, packed: dict, controller_source: dict) -> dict:
    """Public Setup/full/feed/stub identities; application signing never covers wrappers."""
    if "completed_package" in packed:
        verify_completed_package(packed)
    rows = {row["path"]: row for row in packed["packages"]}
    if "completed_package" in packed:
        stub = {"path": "CostFlow_ExecutionStub.exe", **packed["completed_package"]["signed_stub_identity"]}
    else:
        files = {row["path"]: row for row in packed["readback"]["fixture_files"]}
        stub = files["CostFlow_ExecutionStub.exe"]
    if (packed["generated_setup_signing_qualified"] is not False
            or packed["readback"]["generated_stub_signing_qualified"] is not False
            or stub["sha256"] != packed["readback"]["generated_stub_sha256"]):
        raise RuntimeError("Pack-generated wrapper identities or qualification differ")
    imports = {}
    wrapper = packed.get("wrapper_import")
    outer = packed.get("full_setup_import")
    if wrapper is not None:
        if (wrapper.get("schema") != "costflow.wrapper_pack_readback.v1"
                or wrapper.get("signature_import_verified") is not True
                or wrapper.get("release_qualified") is not False
                or wrapper.get("promotion_allowed") is not False
                or any(wrapper.get(key) != {field: rows[name][field] for field in ("bytes", "sha256")}
                       for key, name in (("setup", "CostFlow-win-Setup.exe"),
                                         ("full", f"CostFlow-{context['version']}-full.nupkg"),
                                         ("feed", "releases.win.json")))):
            raise RuntimeError("Live signed wrapper readback differs from pack")
        imports["wrapper"] = {key: wrapper[key] for key in
                              ("invocation", "plan_sha256", "stub_event_sha256", "setup_event_sha256")}
    if outer is not None:
        if (wrapper is None or outer.get("schema") != "costflow.full_setup_readback.v1"
                or outer.get("succeeded") is not True or outer.get("temporary_cleanup_complete") is not True
                or outer.get("full_setup_signature_import_verified") is not True
                or outer.get("invocation") != wrapper["invocation"]
                or outer.get("source") != context["binding"]["source"]
                or outer.get("version") != context["version"]
                or outer.get("readback", {}).get("nested", {}).get("pack_readback") != wrapper
                or any(outer.get(key) is not False for key in
                       ("installer_executed", "trust_store_changed", "release_qualified", "promotion_allowed"))):
            raise RuntimeError("Live FullSetup readback or cleanup differs from signed inner pack")
        imports["full_setup"] = {key: outer[key] for key in
                                 ("invocation", "plan_sha256", "completion_sha256", "signed")}
    return {"schema": "costflow.windows_payload_pack_manifest.v1", "controller_source": controller_source,
            "application_source": context["binding"]["source"], "bindings": context["bindings"],
            "version": context["version"], "assets": {
                "setup": rows["CostFlow-win-Setup.exe"],
                "full": rows[f"CostFlow-{context['version']}-full.nupkg"],
                "feed": rows["releases.win.json"], "stub": stub},
            "wrapper_signed": wrapper is not None, "signature_imports": imports,
            "full_setup_signature_import_verified": outer is not None,
            "full_setup_installer_executed": False, "complete_installer_chain_qualified": False,
            "generated_setup_signing_qualified": False,
            "generated_stub_signing_qualified": False, "release_qualified": False,
            "native_trust_qualified": False, "consumer_qualified": False}


def current_payload_receipts(binding: dict, receipts: dict, index: dict) -> None:
    """Fixed-runtime schema and cross-binding checks, before any extraction.

    Reviewed against V7 runtime bc186d90... and its unchanged native contracts.
    The owner-selected input hash authenticates these receipts; this does not
    authorize signing or relax the producer verifier that emitted them.
    """
    from scripts import cloud_signing_trust as trust
    from scripts import release_signing_preflight as signing

    shapes = {
        "context.json": "repository event actor triggering_actor attempt workflow_sha approved_workflow_sha ref implementation",
        "authority.json": "schema enabled policy_sha256 workflow_sha implementation native_rehearsal_authorization_sha256 approval_template execution_scope authorization_batch",
        "approval.json": "schema repository source policy_sha256 custody signing confirmation qualification promotion_allowed limits enabled implementation internal_manifest_sha256 payload_inventory_sha256 fixed_request",
        "unsigned-manifest.json": "schema scope source recipe_sha256 producer artifact source_archive files sign_targets original_evidence qualification request",
        "normalized-input.json": "schema source files sign_targets transport_metadata",
        "readback.json": "schema source unsigned_manifest_sha256 files signatures verification_policy",
        "private-diagnostic.json": "schema primary_failure cleanup_errors cleanup_errors_truncated",
        "synthetic-profile.json": "schema passed platform powershell dotnet rows public_leaf test_trust_scope production_chain_policy_changed windows_synthetic_qualified real_private_values_used os_store_mutated system_trust_qualified real_key_qualified actual_pfx_iterations_known actual_pfx_provider_attributes_known automatic_retry",
    }
    if any(set(receipts[name]) != set(fields.split()) for name, fields in shapes.items()):
        raise RuntimeError("Current fixed signing receipt field set differs")
    context, authority, approval = (receipts[name] for name in ("context.json", "authority.json", "approval.json"))
    policy, unsigned, normalized = (receipts[name] for name in ("request-policy.json", "unsigned-manifest.json", "normalized-input.json"))
    request = binding["unsigned_build_request"]
    implementation = {"commit": binding["signing_commit"], "tree": binding["signing_tree"]}
    expected_context = {"repository": binding["repository"], "event": "workflow_dispatch",
        "actor": "justintanghx", "triggering_actor": "justintanghx", "attempt": 1,
        "workflow_sha": binding["signing_commit"], "approved_workflow_sha": binding["signing_commit"],
        "ref": "refs/tags/" + binding["signing_tag"], "implementation": implementation}
    signing._require(signing._same(context, expected_context) and authority["enabled"] is True
        and authority["workflow_sha"] == binding["signing_commit"] and authority["implementation"] == implementation
        and authority["authorization_batch"] == binding["authorization_batch"]
        and signing._hex(authority["authorization_batch"]) and signing._hex(authority["policy_sha256"])
        and signing._hex(authority["native_rehearsal_authorization_sha256"]), "Signing controller/context differs")
    scope = authority["execution_scope"]
    signing._require(isinstance(scope, dict) and set(scope) ==
        {"mode", "artifacts", "accepted_receipt_sha256", "accepted_implementation"}
        and (scope["mode"] == "acceptance-only" and scope["artifacts"] == [request["artifact_id"]]
             and scope["accepted_receipt_sha256"] == "" and scope["accepted_implementation"] == {"commit": "", "tree": ""}
             or scope["mode"] == "standing" and scope["artifacts"] == []
             and signing._hex(scope["accepted_receipt_sha256"]) and scope["accepted_implementation"] == implementation),
        "Accepted signing request scope differs")
    signing.check_policy(policy)
    false = {key: False for key in ("product_acceptance_qualified", "release_qualified", "signing_qualified",
        "timestamp_qualified", "cleanup_qualified", "promotion_allowed", "key_operations_performed",
        "input_application_executed", "trust_store_changed")}
    template = authority["approval_template"]
    template_fields = set(shapes["approval.json"].split()) - {"enabled", "implementation", "internal_manifest_sha256",
                                                             "payload_inventory_sha256", "fixed_request"}
    signing._require(isinstance(template, dict) and set(template) == template_fields
        and template["schema"] == index["approval.json"][2] and template["repository"] == binding["repository"]
        and signing._same(template["qualification"], false) and template["promotion_allowed"] is False,
        "Fixed approval template scope differs")
    signing._require(template["custody"].get("approved") is True and template["signing"].get("approved") is True
        and template["confirmation"].get("approved") is True and signing._same(template["limits"], {
            "job_minutes": 12, "max_weighted_minutes": 24, "max_jobs": 1, "max_attempts": 1,
            "transport_bytes": 249561088, "upload_bytes": 251658240, "retention_days": 1,
            "max_incremental_usd": 0, "application_execution_allowed": False,
            "installer_execution_allowed": False, "machine_trust_allowed": False}), "Fixed signing scope differs")
    trust.check_trust_policy(template["signing"]["trust"])
    signing._require(template["signing"]["trust"]["mode"] == trust.INTERNAL_MODE, "Internal signing scope required")
    def canonical(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    expected_approval = {**template, "enabled": True, "source": binding["source"], "policy_sha256": canonical(policy),
        "implementation": implementation, "internal_manifest_sha256": index["unsigned-manifest.json"][1],
        "payload_inventory_sha256": request["inventory_sha256"], "fixed_request": {
            "inputs": request, "fingerprint": canonical(request), "signing_run_id": str(binding["run_id"]),
            "authority_sha256": index["authority.json"][1], "authorization_batch": authority["authorization_batch"],
            "native_rehearsal_authorization_sha256": authority["native_rehearsal_authorization_sha256"]}}
    signing._require(signing._same(approval, expected_approval) and unsigned["request"] == request
        and unsigned["scope"] == "fixed-artifact-request-v1" and unsigned["recipe_sha256"] == policy["recipe_sha256"]
        and signing._same(unsigned["qualification"], false)
        and normalized["source"] == {key: binding["source"][key] for key in ("commit", "tree")},
        "Accepted approval/producer request replay or substitution")
    producer, artifact = unsigned["producer"], unsigned["artifact"]
    signing._require(isinstance(producer, dict) and set(producer) == {"run_id", "workflow_commit", "workflow_path", "branch"}
        and type(producer["run_id"]) is int and producer["run_id"] == int(request["build_run_id"])
        and signing._hex(producer["workflow_commit"], 40)
        and producer["workflow_path"] in {".github/workflows/cloud-unsigned-generic.yml", ".github/workflows/cloud-unsigned-product.yml"}
        and isinstance(producer["branch"], str) and 0 < len(producer["branch"]) <= 160
        and isinstance(artifact, dict) and set(artifact) == {"id", "name", "bytes", "sha256"}
        and type(artifact["id"]) is int and artifact["id"] == int(request["artifact_id"])
        and type(artifact["bytes"]) is int and 0 < artifact["bytes"] <= 249561088
        and artifact["sha256"] == request["artifact_sha256"], "Accepted producer identity differs")
    metadata = signing._declared_inventory(normalized["transport_metadata"])
    signing._require("source.zip" in metadata and unsigned["source_archive"] ==
        {key: metadata["source.zip"][key] for key in ("bytes", "sha256")}
        and unsigned["original_evidence"] == [row for row in normalized["transport_metadata"] if row["path"] != "source.zip"],
        "Original producer evidence differs")
    record = receipts["readback.json"]["signatures"][0]
    signing._require(set(record) == {"path", "sha256", "signer", "code_signing_eku", "authenticode", "native_trust",
                                    "signtool_exit_code", "timestamp", "internal_verification"}
        and record["sha256"] == binding["signed_executable"]["sha256"] and record["code_signing_eku"] is True
        and record["authenticode"] == "Valid" and record["native_trust"] is True
        and type(record["signtool_exit_code"]) is int and record["signtool_exit_code"] == 0,
        "Fixed native signature identity differs")
    trust.check_internal_verification(record["internal_verification"])
    timestamp = record["timestamp"]
    signing._require(set(timestamp) == {"protocol", "digest", "verified", "authority_certificate_sha256", "utc"}
        and timestamp["protocol"] == "RFC3161" and timestamp["digest"] == "sha256"
        and isinstance(timestamp["utc"], str) and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,7})?Z", timestamp["utc"]) is not None,
        "Fixed verified timestamp schema differs")
    datetime.fromisoformat(timestamp["utc"].replace("Z", "+00:00"))
    signing.verify_publication_result(policy, unsigned, index["unsigned-manifest.json"][1], receipts["result.json"],
        index["approval.json"][1], index["readback.json"][1], result_schema=index["result.json"][2])
    trust.check_root_receipt(receipts["root-result.json"], index["approval.json"][1], mode="Sign")
    private = receipts["private-diagnostic.json"]
    signing._require(private["primary_failure"] is None and private["cleanup_errors"] == []
        and private["cleanup_errors_truncated"] is False, "Signing cleanup diagnostic is not clean")
    supervisor, synthetic = receipts["supervisor.json"], receipts["synthetic-profile.json"]
    importer = supervisor.get("importer")
    signing._require(set(supervisor) == set("schema observer_ready observer_stopped importer wrapper_exit_code consent_sent cleanup_qualified release_qualified importer_stopped actual_importer_exit_code observer_exit_code confirmation_count".split())
        and supervisor.get("observer_ready") is True and supervisor.get("observer_stopped") is True
        and supervisor["importer_stopped"] is True and type(supervisor["actual_importer_exit_code"]) is int
        and supervisor["actual_importer_exit_code"] == 0 and type(supervisor["consent_sent"]) is bool
        and type(supervisor["confirmation_count"]) is int and 0 <= supervisor["confirmation_count"] <= 2
        and isinstance(importer, dict) and set(importer) == set("timed_out exit_code stage native_tid child_pid importer_started_ticks owned_cleanup reported_context elapsed_ms stage_updates kill_issued termination_confirmed stage_seconds total_seconds".split())
        and importer["timed_out"] is False and importer["kill_issued"] is False and importer["termination_confirmed"] is True
        and type(importer["exit_code"]) is int and importer["exit_code"] == 0
        and type(importer["child_pid"]) is int and importer["child_pid"] > 0
        and type(importer["importer_started_ticks"]) is int and importer["importer_started_ticks"] > 0
        and type(importer["elapsed_ms"]) is int and 0 <= importer["elapsed_ms"] < 540000
        and type(importer["stage_updates"]) is int and 0 <= importer["stage_updates"] <= 32
        and type(importer["stage_seconds"]) is int and importer["stage_seconds"] == 60
        and type(importer["total_seconds"]) is int and importer["total_seconds"] == 540
        and type(supervisor.get("wrapper_exit_code")) is int and supervisor["wrapper_exit_code"] == 0
        and type(supervisor.get("observer_exit_code")) is int and supervisor["observer_exit_code"] == 0
        and supervisor.get("release_qualified") is False
        and synthetic["test_trust_scope"] == "process-local-CustomRootTrust"
        and synthetic["passed"] is True and synthetic["platform"] == "Windows" and synthetic["windows_synthetic_qualified"] is True
        and all(synthetic[key] is False for key in ("production_chain_policy_changed", "real_private_values_used",
            "os_store_mutated", "system_trust_qualified", "real_key_qualified", "actual_pfx_iterations_known",
            "actual_pfx_provider_attributes_known", "automatic_retry")), "Fixed observer/synthetic profile differs")


def _payload_zip_members(archive: zipfile.ZipFile, expected: set[str], max_bytes: int) -> dict:
    from scripts import release_signing_preflight as signing

    members, folded, total = {}, set(), 0
    for entry in archive.infolist():
        name = entry.filename.removesuffix("/") if entry.is_dir() else entry.filename
        if (signing._inventory_path_reason(name) is not None or name.casefold() in folded
                or entry.flag_bits & 1 or (entry.external_attr >> 16) & 0o170000 not in {0, 0o100000, 0o040000}):
            raise RuntimeError("Unsafe or overlapping immutable ZIP member")
        folded.add(name.casefold())
        if entry.is_dir():
            if not any(item.startswith(name + "/") for item in expected):
                raise RuntimeError("Unapproved immutable ZIP directory")
            continue
        if name not in expected:
            raise RuntimeError("Unapproved immutable ZIP file")
        members[name] = entry
        total += entry.file_size
        if total > max_bytes or len(members) > 10000:
            raise RuntimeError("Immutable ZIP expansion cap exceeded")
    if set(members) != expected:
        raise RuntimeError("Immutable ZIP membership differs")
    return members


def prepare_payload_context(binding: dict, archive_path: Path, destination: Path,
                            baseline_setup: Path, baseline_full: Path, *, started: float,
                            current_input: dict | None = None) -> dict:
    """Read authenticated two-ZIP bytes and all 13 receipts; no packaged code."""
    from scripts import cloud_release_assets as acquisition
    from scripts import release_signing_preflight as signing

    index = payload_receipt_index(current_input)
    if current_input is not None and current_input["input"]["binding"] != binding:
        raise RuntimeError("Current-source binding substituted")
    functional_time_remaining(started)
    if datetime.now(UTC) >= datetime.fromisoformat(binding["artifact"]["expiry_utc"].replace("Z", "+00:00")):
        raise RuntimeError("Signed artifact expired; no rebuild, retention extension or re-signing")
    signing._ordinary(archive_path)
    if (archive_path.stat().st_size != binding["artifact"]["archive_bytes"]
            or digest(archive_path) != binding["artifact"]["verified_download_sha256"]):
        raise RuntimeError("Signed outer ZIP identity differs")
    if destination.exists() or any(p.is_symlink() or p.is_junction() for p in (destination, *destination.parents)):
        raise RuntimeError("Fresh ordinary payload preparation output required")
    receipt_rows = [{"path": "receipts/success/" + name, "bytes": row[0], "sha256": row[1]}
                    for name, row in index.items()]
    if (payload_canonical_sha256(receipt_rows) != binding["success_receipts_canonical_sha256"]
            or sum(row["bytes"] for row in receipt_rows) != binding["success_receipts_total_bytes"]
            or sorted(index) != binding["transport"]["inner_success_receipt_names"]):
        raise RuntimeError("Fixed receipt index differs from owner binding")
    with zipfile.ZipFile(archive_path) as outer:
        members = _payload_zip_members(outer, set(binding["transport"]["outer_exact_members"]),
                                       binding["transport"]["inner_archive_bytes"])
        inner_name = binding["transport"]["outer_exact_members"][0]
        if members[inner_name].file_size != binding["transport"]["inner_archive_bytes"]:
            raise RuntimeError("Signed inner ZIP length differs")
        inner = outer.read(inner_name)
    if hashlib.sha256(inner).hexdigest() != binding["transport"]["inner_archive_sha256"]:
        raise RuntimeError("Signed inner ZIP hash differs")
    receipts = {}
    with zipfile.ZipFile(io.BytesIO(inner)) as archive:
        for name, (size, sha, schema) in index.items():
            entries = [entry for entry in archive.infolist() if entry.filename == name]
            if len(entries) != 1 or entries[0].file_size != size:
                raise RuntimeError("Fixed signing receipt unavailable")
            raw = archive.read(entries[0])
            if hashlib.sha256(raw).hexdigest() != sha:
                raise RuntimeError("Fixed signing receipt hash differs")
            value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=signing._unique_object,
                               parse_constant=signing._nonfinite_json)
            if not isinstance(value, dict) or value.get("schema") != schema:
                raise RuntimeError("Fixed signing receipt schema differs")
            receipts[name] = value
        readback, unsigned = receipts["readback.json"], receipts["unsigned-manifest.json"]
        normalized, result = receipts["normalized-input.json"], receipts["result.json"]
        approval, policy = receipts["approval.json"], receipts["request-policy.json"]
        normalized_source = binding["source"] if current_input is None else {
            key: binding["source"][key] for key in ("commit", "tree")}
        if (readback["source"] != binding["source"] or unsigned["source"] != binding["source"]
                or normalized["source"] != normalized_source or policy["source"] != binding["source"]
                or result["source"] != binding["source"] or receipts["request.json"] != binding["unsigned_build_request"]
                or readback["unsigned_manifest_sha256"] != index["unsigned-manifest.json"][1]
                or result["unsigned_manifest_sha256"] != index["unsigned-manifest.json"][1]
                or approval["internal_manifest_sha256"] != index["unsigned-manifest.json"][1]
                or approval["payload_inventory_sha256"] != binding["unsigned_build_request"]["inventory_sha256"]
                or result["readback_sha256"] != index["readback.json"][1]
                or result["approval_sha256"] != index["approval.json"][1]
                or result["succeeded"] is not True or result["release_qualified"] is not False
                or result["promotion_allowed"] is not False or policy["signer"] != signing.SIGNER
                or unsigned["sign_targets"] != ["CostFlow.exe"] or normalized["sign_targets"] != ["CostFlow.exe"]
                or readback["verification_policy"] != "internal-disposable-test-v1"):
            raise RuntimeError("Signing source/request/cross-hash scope differs")
        declared = signing._declared_inventory(readback["files"])
        unsigned_rows = signing._declared_inventory(unsigned["files"])
        normalized_rows = signing._declared_inventory(normalized["files"])
        if (unsigned_rows != normalized_rows or set(unsigned_rows) != set(declared)
                or any(row != unsigned_rows[name] for name, row in declared.items() if name != "CostFlow.exe")
                or len(declared) != binding["payload_file_count"]
                or sum(row["bytes"] for row in declared.values()) != binding["payload_total_file_bytes"]
                or payload_canonical_sha256(list(declared.values())) != binding["payload_files_canonical_sha256"]
                or payload_canonical_sha256(list(unsigned_rows.values())) != binding["unsigned_build_request"]["inventory_sha256"]
                or declared["CostFlow.exe"] != binding["signed_executable"]):
            raise RuntimeError("Complete signed payload or sole signing target inventory differs")
        if current_input is not None and any(name != "CostFlow.exe" and not name.startswith("_internal/") for name in declared):
            raise RuntimeError("Current signed application layout differs")
        signatures = readback["signatures"]
        if (not isinstance(signatures, list) or len(signatures) != 1
                or signatures[0].get("path") != "CostFlow.exe" or signatures[0].get("signer") != signing.SIGNER
                or not isinstance(signatures[0].get("internal_verification"), dict)
                or signatures[0].get("timestamp", {}).get("verified") is not True
                or (current_input is None and signatures[0]["timestamp"].get("authority_certificate_sha256") !=
                    "2da09da7f4131f9fe72db6c5e6e9c9656755af043f1ea742cc0d2120e141ebfc")
                or (current_input is not None and not signing._hex(signatures[0]["timestamp"].get("authority_certificate_sha256")))
                or receipts["root-result.json"].get("passed") is not True
                or receipts["root-result.json"].get("cleanup_confirmed") is not True
                or receipts["supervisor.json"].get("cleanup_qualified") is not True):
            raise RuntimeError("Authenticated signing/public identity/cleanup receipt differs")
        expected = {"payload/" + name for name in declared} | set(index)
        members = _payload_zip_members(archive, expected, binding["payload_total_file_bytes"]
                                       + binding["success_receipts_total_bytes"])
        if any(members["payload/" + name].file_size != row["bytes"] for name, row in declared.items()):
            raise RuntimeError("Signed payload ZIP member length differs")
        if current_input is not None:
            current_payload_receipts(binding, receipts, index)
        destination.mkdir()
        payload = destination / "payload"
        payload.mkdir()
        for name in declared:
            functional_time_remaining(started)
            path = payload.joinpath(*PurePosixPath(name).parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(members["payload/" + name]) as incoming, path.open("xb") as outgoing:
                while chunk := incoming.read(1024 * 1024):
                    functional_time_remaining(started)
                    outgoing.write(chunk)
        signing._inventory(list(declared.values()), payload)
    baselines = {}
    for role, asset_id, path in (("setup", 598034903, baseline_setup), ("full", 598034912, baseline_full)):
        row = acquisition.KNOWN_ASSETS[asset_id]
        signing._ordinary(path)
        if path.stat().st_size != row["bytes"] or digest(path) != row["sha256"]:
            raise RuntimeError("Original 2.4.6 release asset differs")
        baselines[role] = path
    functional_time_remaining(started)
    return {"binding": binding, "payload": payload, "inventory": sorted(declared.values(), key=lambda row: row["path"]),
            "baseline": baselines, "version": binding["source"]["release_version"],
            "bindings": payload_input_bindings(binding, current_input)}


class UpdaterWindowObserved(RuntimeError):
    """Exact root capture followed by the unchanged block, after other guards."""


def diagnostic_state() -> dict:
    return {"expected_window_observed": False, "other_window_guards_passed": False,
            "owned_cleanup_completed": False, "cleanup_failures": 0, "forced_owned_stops": 0}


def write_functional_summary(path: Path, source: dict, bindings: dict, stages: dict,
                             pe_readbacks: list[dict], *, updater_observations: list | None = None,
                             scope="full", diagnostic=None, functional_passed=False, validate_only=False) -> dict:
    """Only fixed public metadata is eligible for the <=2MiB, one-day report.

    Raw logs, desktop snapshots, API bodies, manifests and binaries remain on the
    ephemeral runner. Retention is a required upload setting, not implemented by
    this local file writer; no upload capability is present here.
    """
    names = {"payload_readback", "pack_readback", "candidate_first_install", "ordinary_setup_upgrade",
             "shipping_update_now", "automatic_restart", "second_cold_gui", "profile_preserved", "cleanup"}
    names |= {"owner_binding", "updater_progress", "login_update_preflight", "baseline_for_setup", "baseline_for_shipping"}
    if (type(validate_only) is not bool or set(source) != {"commit", "tree"} or any(re.fullmatch(r"[0-9a-f]{40}", value or "") is None
            for value in source.values()) or not bindings
            or set(bindings) - {"owner_binding_sha256", "manifest_sha256", "receipt_aggregate_sha256"}
            or any(re.fullmatch(r"[0-9a-f]{64}", value or "") is None for value in bindings.values())
            or set(stages) - names or any(value not in {"passed", "failed", "blocked", "not-executed"}
            for value in stages.values()) or len(pe_readbacks) > 32 or scope not in {"full", "shipping-observation"}):
        raise RuntimeError("Public functional summary fields invalid")
    readings = []
    for row in pe_readbacks:
        native = row["native_os_trust"]
        # A blocked native result is still an observed fact. Report it without
        # allowing it through the execution policy or changing system trust.
        if (not isinstance(native, dict) or re.fullmatch(r"0x[0-9a-f]{8}", native.get("status", "")) is None
                or type(native.get("trusted")) is not bool or type(native.get("state_closed")) is not bool
                or native.get("policy") != "cache-only-no-revocation"
                or native["trusted"] != (native["status"] == "0x00000000")):
            raise RuntimeError("Public native summary fields invalid")
        if (re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) is None or type(row["bytes"]) is not int
                or not 0 < row["bytes"] <= 512 * 1024 * 1024
                or type(row["cms_signature"]) is not bool or type(row["unsigned_pack_generated"]) is not bool
                or row["signer_thumbprint"] is not None and re.fullmatch(r"[0-9A-F]{40}", row["signer_thumbprint"]) is None):
            raise RuntimeError("Public PE summary fields invalid")
        readings.append({key: row[key] for key in ("sha256", "bytes", "cms_signature", "signer_thumbprint",
                                                   "unsigned_pack_generated")})
        assessed = row.get("cms_assessed", row["cms_signature"])
        if type(assessed) is not bool or row["cms_signature"] and not assessed:
            raise RuntimeError("Public CMS assessment fields invalid")
        readings[-1]["cms_assessed"] = assessed
        readings[-1]["native_os_trust"] = {key: row["native_os_trust"][key] for key in
                                           ("status", "trusted", "state_closed", "policy")}
    observations = [] if updater_observations is None else updater_observations
    fields = {"window_identity_sha256", "class_sha256", "control_type_id", "is_dialog", "is_modal", "window_pattern"}
    if (type(observations) is not list or len(observations) > 64 or any(
            type(row) is not dict or set(row) != fields
            or any(re.fullmatch(r"[0-9a-f]{64}", row[key] or "") is None for key in
                   ("window_identity_sha256", "class_sha256"))
            or type(row["control_type_id"]) is not int or not 50000 <= row["control_type_id"] <= 50040
            or any(row[key] is not None and type(row[key]) is not bool for key in
                   ("is_dialog", "is_modal", "window_pattern")) for row in observations)):
        raise RuntimeError("Public updater observation fields invalid")
    diagnostic = diagnostic_state() if diagnostic is None else diagnostic
    if (type(functional_passed) is not bool or scope == "shipping-observation" and functional_passed
            or type(diagnostic) is not dict or set(diagnostic) != set(diagnostic_state())
            or any(type(diagnostic[key]) is not bool for key in
                   ("expected_window_observed", "other_window_guards_passed", "owned_cleanup_completed"))
            or any(type(diagnostic[key]) is not int or not 0 <= diagnostic[key] <= 128
                   for key in ("cleanup_failures", "forced_owned_stops"))):
        raise RuntimeError("Public diagnostic completion fields invalid")
    value = {"schema": "costflow.windows_payload_functional_summary.v1", "scope": scope, "source": source,
             "functional_passed": functional_passed,
             "bindings": bindings, "stages": stages, "pe_readbacks": readings,
             "diagnostic": dict(diagnostic),
             "updater_windows": {"policy": "exact-owned-read-only-capture-before-block", "observations": observations,
                 "content_classification": "unclassified", "unclassified": True, "window_contract_qualified": False,
                 "security_warning_absence_qualified": False, "input_sent": False},
             "release_qualified": False, "formal_trust_acceptance_qualified": False,
             "trust_store_changed": False, "private_key_used": False,
             "required_retention_days": 1, "max_report_bytes": 2097152}
    raw = (json.dumps(value, sort_keys=True, allow_nan=False) + "\n").encode()
    if len(raw) > 2097152 or path.is_symlink() or any(p.is_symlink() or p.is_junction() for p in path.parents):
        raise RuntimeError("Public functional summary output refused")
    if validate_only:
        return value
    with path.open("xb") as output:
        output.write(raw)
    return {"bytes": len(raw), "sha256": digest(path)}


def check_safe_functional_summary(path: Path, expected_sha256: str, source: dict) -> dict:
    """Readonly exact public projection, including truthful failed diagnostics."""
    if (re.fullmatch(r"[0-9a-f]{64}", expected_sha256 or "") is None or not path.is_file()
            or path.is_symlink() or path.is_junction() or path.stat().st_size > 65536
            or any(p.is_symlink() or p.is_junction() for p in path.parents)):
        raise RuntimeError("Bounded generated public summary required")
    cloud_dev.check_source(**source)
    raw = path.read_bytes()
    if len(raw) > 65536 or hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise RuntimeError("Public summary identity differs")
    from scripts import release_signing_preflight as signing

    value = json.loads(raw, object_pairs_hook=signing._unique_object, parse_constant=signing._nonfinite_json)
    if type(value) is not dict or value.get("source") != source:
        raise RuntimeError("Frozen public summary source required")
    projected = write_functional_summary(path, source, value["bindings"], value["stages"], value["pe_readbacks"],
        updater_observations=value["updater_windows"]["observations"], scope=value["scope"],
        diagnostic=value["diagnostic"], functional_passed=value["functional_passed"], validate_only=True)
    if json.dumps(projected, sort_keys=True, allow_nan=False) != json.dumps(value, sort_keys=True, allow_nan=False):
        raise RuntimeError("Unreviewed public summary fields refused")
    cloud_dev.check_source(**source)
    return {"safe_public_summary": True, "qualified": False, "bytes": len(raw), "summary_sha256": expected_sha256}


def check_shipping_observed_summary(path: Path, expected_sha256: str, source: dict, exit_code: int) -> dict:
    """Recognize a completed observation only; every qualification stays false."""
    if (exit_code != 1 or type(exit_code) is not int or re.fullmatch(r"[0-9a-f]{64}", expected_sha256 or "") is None
            or path.is_symlink() or not path.is_file() or path.stat().st_size > 2097152):
        raise RuntimeError("Bounded unqualified diagnostic receipt required")
    cloud_dev.check_source(**source)
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise RuntimeError("Diagnostic receipt identity differs")
    from scripts import release_signing_preflight as signing

    value = json.loads(raw, object_pairs_hook=signing._unique_object, parse_constant=signing._nonfinite_json)
    expected_keys = {"schema", "scope", "source", "functional_passed", "bindings", "stages", "pe_readbacks",
        "diagnostic", "updater_windows", "release_qualified", "formal_trust_acceptance_qualified",
        "trust_store_changed", "private_key_used", "required_retention_days", "max_report_bytes"}
    if (type(value) is not dict or set(value) != expected_keys or value["source"] != source
            or value["schema"] != "costflow.windows_payload_functional_summary.v1"
            or value["scope"] != "shipping-observation" or value["functional_passed"] is not False
            or any(value[key] is not False for key in ("release_qualified", "formal_trust_acceptance_qualified",
                                                      "trust_store_changed", "private_key_used"))
            or value["required_retention_days"] != 1 or value["max_report_bytes"] != 2097152):
        raise RuntimeError("Unqualified shipping observation scope required")
    expected_bindings = {"owner_binding_sha256": PAYLOAD_QA_BINDING_SHA256,
        "manifest_sha256": PAYLOAD_QA_RECEIPTS["unsigned-manifest.json"][1],
        "receipt_aggregate_sha256": "13774dfabf4e6386adf390d61ab008823d1f5f9837255ebd7725896109f08420"}
    stage = value["stages"]
    if (type(stage) is not dict or value["bindings"] != expected_bindings or any(stage.get(key) != "passed" for key in
            ("owner_binding", "payload_readback", "pack_readback", "baseline_for_shipping", "login_update_preflight", "shipping_update_now"))
            or stage.get("updater_progress") != "blocked"
            or any(stage.get(key) != "not-executed" for key in
                   ("candidate_first_install", "baseline_for_setup", "ordinary_setup_upgrade",
                    "automatic_restart", "second_cold_gui", "profile_preserved"))
            or stage.get("cleanup") not in {"failed", "passed"}):
        raise RuntimeError("Exact diagnostic entry and original block required")
    diagnostic, windows = value["diagnostic"], value["updater_windows"]
    if (type(diagnostic) is not dict or type(windows) is not dict or set(diagnostic) != set(diagnostic_state())
            or any(diagnostic[key] is not True for key in
                   ("expected_window_observed", "other_window_guards_passed", "owned_cleanup_completed"))
            or type(diagnostic["cleanup_failures"]) is not int or diagnostic["cleanup_failures"] != 0
            or type(diagnostic["forced_owned_stops"]) is not int or not 0 <= diagnostic["forced_owned_stops"] <= 128
            or (stage["cleanup"] == "failed") != (diagnostic["forced_owned_stops"] > 0)
            or set(windows) != {"policy", "observations", "content_classification", "unclassified",
                               "window_contract_qualified", "security_warning_absence_qualified", "input_sent"}
            or windows["policy"] != "exact-owned-read-only-capture-before-block"
            or windows["content_classification"] != "unclassified" or windows["unclassified"] is not True
            or any(windows[key] is not False for key in
                   ("window_contract_qualified", "security_warning_absence_qualified", "input_sent"))
            or type(windows["observations"]) is not list or not windows["observations"] or len(windows["observations"]) > 64):
        raise RuntimeError("Expected root observation and clean owned stop are unproven")
    window_fields = {"window_identity_sha256", "class_sha256", "control_type_id", "is_dialog", "is_modal", "window_pattern"}
    for row in windows["observations"]:
        if (type(row) is not dict or set(row) != window_fields
                or any(re.fullmatch(r"[0-9a-f]{64}", row[key] or "") is None for key in
                       ("window_identity_sha256", "class_sha256"))
                or type(row["control_type_id"]) is not int or not 50000 <= row["control_type_id"] <= 50040
                or any(row[key] is not None and type(row[key]) is not bool for key in
                       ("is_dialog", "is_modal", "window_pattern"))):
            raise RuntimeError("Fixed updater observation projection required")
    allowed_stages = {"owner_binding", "payload_readback", "pack_readback", "candidate_first_install",
        "baseline_for_setup", "ordinary_setup_upgrade", "baseline_for_shipping", "shipping_update_now",
        "login_update_preflight", "updater_progress", "automatic_restart", "second_cold_gui", "profile_preserved", "cleanup"}
    if (set(stage) != allowed_stages or any(v not in {"passed", "failed", "blocked", "not-executed"} for v in stage.values())
            or type(value["pe_readbacks"]) is not list or not 1 <= len(value["pe_readbacks"]) <= 32
            or any(type(row) is not dict or set(row) != {"sha256", "bytes", "cms_signature", "cms_assessed", "signer_thumbprint",
                               "unsigned_pack_generated", "native_os_trust"} for row in value["pe_readbacks"])):
        raise RuntimeError("Fixed stage and PE diagnostic projection required")
    for row in value["pe_readbacks"]:
        native = row["native_os_trust"]
        if (re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) is None or type(row["bytes"]) is not int
                or not 0 < row["bytes"] <= 512 * 1024 * 1024
                or any(type(row[key]) is not bool for key in ("cms_signature", "cms_assessed", "unsigned_pack_generated"))
                or row["signer_thumbprint"] is not None and re.fullmatch(r"[0-9A-F]{40}", row["signer_thumbprint"]) is None
                or type(native) is not dict or set(native) != {"status", "trusted", "state_closed", "policy"}
                or re.fullmatch(r"0x[0-9a-f]{8}", native["status"]) is None
                or type(native["trusted"]) is not bool or native["state_closed"] is not True
                or native["trusted"] != (native["status"] == "0x00000000")
                or native["policy"] != "cache-only-no-revocation"):
            raise RuntimeError("Fixed native PE facts required")
        functional_native_policy(native, unsigned_generated=row["unsigned_pack_generated"])
    binding = payload_qa_binding(cloud_dev.ROOT / "scripts/cloud_windows_payload_qa_binding.json", PAYLOAD_QA_BINDING_SHA256)
    main = binding["signed_executable"]
    if not any(row["sha256"] == main["sha256"] and row["bytes"] == main["bytes"]
               and row["cms_signature"] is True and row["cms_assessed"] is True
               and row["signer_thumbprint"] == SIGNER
               and row["unsigned_pack_generated"] is False for row in value["pe_readbacks"]):
        raise RuntimeError("Exact signed payload readback required")
    cloud_dev.check_source(**source)
    return {"observed": True, "qualified": False, "functional_passed": False,
            "formal_trust_acceptance_qualified": False, "release_qualified": False,
            "summary_sha256": expected_sha256, "window_count": len(windows["observations"])}


def functional_native_policy(native: dict, *, unsigned_generated: bool = False) -> None:
    """Allow a bounded diagnostic, never relabel a chain failure as trusted.

    Hash-bound signed bytes may encounter the two specific missing-trust-chain
    statuses. Unknown policy errors, revoked/expired signatures and bad digests
    stop. Only pack-generated, separately provenance-bound PEs may be unsigned.
    """
    statuses = {"0x00000000", "0x800b0109", "0x800b010a"}
    if unsigned_generated:
        statuses.add("0x800b0100")
    if (type(unsigned_generated) is not bool or not isinstance(native, dict) or native.get("status") not in statuses
            or native.get("state_closed") is not True
            or native.get("policy") != "cache-only-no-revocation"
            or type(native.get("trusted")) is not bool
            or native["trusted"] != (native["status"] == "0x00000000")):
        raise RuntimeError("Functional native policy blocked; no trust or protection changes permitted")


def observe_functional_pe(path: Path, identity: dict, expected_signer: str | None, *,
                          unsigned_generated: bool = False, bind_owner_certificate: bool = False,
                          readings: list | None = None, timeout=None) -> dict:
    """Read exact byte-bound PE/CMS/native facts; no packaged code execution.

    The signing/archive adapter must independently authenticate PE-image proofs.
    This readback does not turn CMS verification into PE-image qualification.
    """
    from scripts import cloud_windows_signature as signatures

    if expected_signer is not None and re.fullmatch(r"[0-9A-F]{40}", expected_signer) is None:
        raise RuntimeError("Exact public signer required")
    if expected_signer is None and not unsigned_generated:
        raise RuntimeError("Signed product role requires an exact signer")
    if unsigned_generated and expected_signer is not None:
        raise RuntimeError("Generated unsigned role cannot borrow a payload signer")
    if type(bind_owner_certificate) is not bool or bind_owner_certificate and expected_signer != SIGNER:
        raise RuntimeError("Only the exact received public owner certificate is supported")
    signatures._bound_file(path, identity["bytes"], identity["sha256"])
    if timeout is not None and _functional_timeout(timeout) < 35:
        raise RuntimeError("Native/CMS inspection budget unavailable")
    native = signatures._native_trust(path)
    result = {"sha256": identity["sha256"], "bytes": identity["bytes"], "native_os_trust": native,
              "cms_signature": False, "cms_assessed": False, "signer_thumbprint": None,
              "unsigned_pack_generated": unsigned_generated and native["status"] == "0x800b0100",
              "pe_image_binding": "requires-authenticated-byte-bound-signing-record",
              "formal_acceptance_qualified": False, "trust_store_changed": False,
              "private_key_used": False}
    if readings is not None:
        readings.append(result)
    functional_native_policy(native, unsigned_generated=unsigned_generated)
    cms = None
    if native["status"] != "0x800b0100":
        payload = signatures._cms_payload(path)
        if timeout is not None and _functional_timeout(timeout) < 35:
            raise RuntimeError("CMS child budget unavailable")
        cms = signatures._cms_assessment(payload)
        result["cms_assessed"] = True
        result["cms_signature"] = cms.get("cms_signature") is True
        result["signer_thumbprint"] = cms.get("signer_thumbprint")
        if (cms.get("cms_signature") is not True or cms.get("code_signing_eku") is not True
                or expected_signer is not None and cms.get("signer_thumbprint") != expected_signer):
            raise RuntimeError("Functional CMS/signer binding differs")
        if bind_owner_certificate:
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import rsa
            from cryptography.hazmat.primitives.serialization import pkcs7

            certificates = [cert for cert in pkcs7.load_der_pkcs7_certificates(payload)
                            if cert.fingerprint(hashes.SHA1()).hex().upper() == SIGNER]
            if len(certificates) != 1:
                raise RuntimeError("Exact public owner certificate unavailable")
            certificate = certificates[0]
            der = certificate.public_bytes(serialization.Encoding.DER)
            key = certificate.public_key()
            spki = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
            if (len(der) != 1396 or hashlib.sha256(der).hexdigest() != "7b250c5ba84981a81d2077fb3a5392be0d6610903c3e7bf6557e34e426b3e19e"
                    or len(spki) != 550 or hashlib.sha256(spki).hexdigest() != "0dfc38d9cae8e1648b1c3076c5204956a55f9dcf6a4575265fbf501903265c87"
                    or not isinstance(key, rsa.RSAPublicKey) or key.key_size != 4096 or key.public_numbers().e != 65537):
                raise RuntimeError("Public certificate or SPKI identity differs")
    elif not unsigned_generated:
        raise RuntimeError("Signed role cannot be unsigned")
    signatures._bound_file(path, identity["bytes"], identity["sha256"])
    if timeout is not None:
        _functional_timeout(timeout)
    return result


def functional_window_policy(current: dict, baseline: dict, login_windows: dict,
                             image: Path, identity: dict, checks: dict, *, timeout=None,
                             startup_windows: dict | None = None, updater_windows: dict | None = None,
                             updater_observations: list | None = None) -> None:
    """Keep the existing strict warning guard around explicitly bound login HWNDs.

    Normal owned Qt login roots may be modal. The caller refreshes their native
    handle/image binding. Exact shipping updater windows permit capped readonly
    capture immediately before the existing blanket block. Root identity cannot
    establish a warning-free/progress contract. Other visible windows retain the
    silent-install guard, including system protections.
    """
    from scripts import cloud_windows_historical_diagnostic as historical

    if current.get("desktop") != "WinSta0/Default" or current.get("active") is not True:
        raise RuntimeError("Functional diagnostic requires the active default desktop")
    startup_windows = {} if startup_windows is None else startup_windows
    updater_windows = {} if updater_windows is None else updater_windows
    if (set(login_windows) & set(startup_windows) or set(updater_windows) & (set(login_windows) | set(startup_windows))):
        raise RuntimeError("Overlapping functional window roles")
    owners = {**login_windows, **startup_windows}
    remaining = {**current, "windows": dict(current["windows"])}
    pending_updater = set()
    # Updater capture never grants continuation/input. Check other roots before
    # the typed stop so a security/infrastructure failure cannot count as observed.
    for hwnd, owner in {**updater_windows, **owners}.items():
        keys = [key for key, row in remaining["windows"].items() if row.get("hwnd") == hwnd]
        row = remaining["windows"].get(keys[0]) if len(keys) == 1 else None
        process = current["processes"].get(str(owner["pid"]))
        if (row is None or row.get("visible") is not True or row.get("pid") != owner["pid"]
                or process is None or process.get("created") != owner["created"]
                or process.get("path") != owner["path"] or process.get("sha256") != owner["sha256"]
                or process.get("session_id") != current["session_id"]):
            raise RuntimeError("Functional login window identity changed")
        if any(owner["pid"] in pids for pids in current["security"].values()):
            raise RuntimeError("Security process cannot be a functional login target")
        if hwnd in updater_windows:
            proof = {"bytes": 3874440, "sha256": "3efb777551ccb3c9bdfbde6eadee65cfd35e9abaa1cdffd776242f139212ebde"}
            if (owner.get("role") != "shipping-updater" or Path(owner["path"]).name != "Update.exe"
                    or owner["sha256"] != proof["sha256"] or owner.get("proof") != proof or "binding" not in owner
                    or any(w["hwnd"] == hwnd for w in baseline["windows"].values())):
                raise RuntimeError("Exact fresh shipping updater required for readonly capture")
            native = historical.gui_target_native_identity(hwnd, owner["pid"],
                (owner["created"], Path(owner["path"])), proof, owner["binding"], checks)
            metadata = current.get("passive", {}).get("windows", {}).get(str(hwnd), {})
            uia_root = metadata.get("uia", {})
            if ("error" in metadata or "error" in uia_root or uia_root.get("pid") != owner["pid"]
                    or uia_root.get("native_hwnd") != hwnd or type(uia_root.get("control_type_id")) is not int
                    or not 50000 <= uia_root["control_type_id"] <= 50040
                    or any(not historical.passive.canonical_unknown(uia_root, key)
                           for key in uia_root.get("property_errors", {}))
                    or native != (row["tid"], owner["pid"], row["class_sha256"])
                    or native != historical.gui_target_native_identity(hwnd, owner["pid"],
                        (owner["created"], Path(owner["path"])), proof, owner["binding"], checks)):
                raise RuntimeError("Held updater window readback differs")
            if updater_observations is not None:
                observed = {key: uia_root.get(key) for key in ("control_type_id", "is_dialog", "is_modal", "window_pattern")}
                observed.update(class_sha256=row["class_sha256"], window_identity_sha256=hashlib.sha256(
                    json.dumps([hwnd, owner["pid"], owner["created"], native], sort_keys=True).encode()).hexdigest())
                if observed not in updater_observations:
                    if len(updater_observations) >= 64:
                        raise RuntimeError("Owned updater observation cap exceeded")
                    updater_observations.append(observed)
            pending_updater.add(keys[0])
            continue
        if (image.name != "CostFlow.exe" or Path(owner["path"]) != image.resolve()
                or owner["sha256"] != identity["sha256"] or "binding" not in owner):
            raise RuntimeError("Manifest-bound owned CostFlow login target required")
        options = {} if timeout is None else {"deadline": time.monotonic() + _functional_timeout(timeout)}
        if hwnd not in startup_windows:
            historical.bind_gui_target(hwnd, owner["pid"], (owner["created"], image.resolve()),
                                       identity, owner["binding"], checks, **options)
        else:
            # Reuse the authenticated product's Tk splash predicate, passive
            # nonmodal contract and held native identity. This is read-only
            # startup waiting; it never authorizes close or invocation.
            if owner.get("kind") != "shipping-splash" or historical.window_kind(hwnd, checks) != "shipping-splash":
                raise RuntimeError("Unknown startup window kind")
            native = historical.gui_target_native_identity(hwnd, owner["pid"], (owner["created"], image.resolve()),
                                                            identity, owner["binding"], checks)
            metadata = current.get("passive", {}).get("windows", {}).get(str(hwnd), {}).get("uia", {})
            if (not historical.passive.root_nonmodal(metadata) or metadata.get("pid") != owner["pid"]
                    or metadata.get("native_hwnd") != hwnd
                    or native != historical.gui_target_native_identity(hwnd, owner["pid"],
                        (owner["created"], image.resolve()), identity, owner["binding"], checks)):
                raise RuntimeError("Startup splash passive/native identity differs")
        if hwnd in startup_windows:
            if type(owner.get("deadline")) not in (int, float) or not time.monotonic() < owner["deadline"]:
                raise RuntimeError("Read-only native startup wait exhausted")
        del remaining["windows"][keys[0]]
    background = {**baseline, "windows": {
        key: row for key, row in baseline["windows"].items() if row["hwnd"] not in owners}}
    other_roots = {**remaining, "windows": {key: row for key, row in remaining["windows"].items()
                                           if key not in pending_updater}}
    historical.guard_window_scope(other_roots, background, "silent-install", {}, Path("CostFlow.exe"),
                                  "0" * 64, checks)
    if pending_updater:
        raise UpdaterWindowObserved("Updater window content unclassified; original window guard blocks")


def invoke_functional_update(process, image: Path, identity: dict, username: str | None, update: str,
                             warning_guard, *, timeout: float = 60, on_invoked=None, inspect_only=False) -> dict:
    """One reviewed Update Now control; read authorization alone never invokes it.

    The batch supplies its strict global warning guard. No global input, warning
    confirmation, focus change or elevation is performed here.
    """
    from scripts import cloud_windows_historical_diagnostic as historical

    if type(inspect_only) is not bool:
        raise RuntimeError("Explicit readonly update mode required")
    deadline = time.monotonic() + min(20, _functional_timeout(timeout))
    def budget():
        left = deadline - time.monotonic()
        if left <= 0:
            raise RuntimeError("Readonly update readiness deadline exhausted")
        return min(left, _functional_timeout(timeout))
    environment = functional_environment()
    checks = {}
    binding = historical.hold_owned_handle(process.pid, image.resolve())
    try:
        warning_guard()
        tree = uia("inspect", process.pid, env=environment, timeout=budget())
        windows = [int(str(row.get("hwnd", 0)), 0) for row in tree["windows"]]
        if len(windows) != 1 or not windows[0]:
            raise RuntimeError("Exactly one owned native login root required for update")
        hwnd = windows[0]
        owner = (process.create_time(), image.resolve())
        options = {"deadline": time.monotonic() + min(12, budget())}
        before = historical.bind_gui_target(hwnd, process.pid, owner, identity, binding, checks, **options)
        def read(verb, selector):
            value = uia(verb, process.pid, selector, env=environment, window=hwnd, timeout=budget())
            if value.get("elementId") != selector:
                raise RuntimeError("UIA runtime control identity changed")
            return value
        scoped_tree = uia("inspect", process.pid, env=environment, window=hwnd, timeout=budget())
        selected = historical.select_username(scoped_tree, lambda selector, _: read("get-value", selector), checks)
        selector_matches = (username is None or uia("search", process.pid, username, "--type", "Edit", env=environment,
                            window=hwnd, timeout=budget())["matches"][0].get("selector") == selected["selector"])
        user = read("get-property", selected["selector"])["element"]
        if (selected["hwnd"] != hwnd or not selector_matches
                or user.get("isPassword") is not False or not historical.visible_element(user)):
            raise RuntimeError("Visible nonpassword remembered username required")
        while True:
            budget()
            warning_guard()
            if historical.gui_target_native_identity(hwnd, process.pid, owner, identity, binding, checks) != before:
                raise RuntimeError("Native target changed during readonly readiness wait")
            try:
                matches = uia("search", process.pid, update, "--type", "Button", env=environment,
                    window=hwnd, timeout=budget(), allow_zero=True)["matches"]
            except LookupError:
                warning_guard()
                time.sleep(min(0.1, budget()))
                continue
            selector = matches[0].get("selector")
            if (not isinstance(selector, str) or not selector or len(selector) > 256
                    or matches[0].get("name") != update):
                raise RuntimeError("Exact reviewed runtime update selector required")
            button = read("get-property", selector)["element"]
            if (button.get("type") != "Button" or button.get("isInvokable") is not True
                    or type(button.get("isEnabled")) is not bool):
                raise RuntimeError("Reviewed update button contract is unavailable")
            if button["isEnabled"] is False:
                # Only this exact rendered runtime-bound disabled control is retryable.
                if not historical.visible_element({**button, "isEnabled": True}):
                    raise RuntimeError("Reviewed update button is not rendered")
                warning_guard()
                time.sleep(min(0.1, budget()))
                continue
            if not historical.visible_element(button):
                raise RuntimeError("Reviewed visible update button is unavailable")
            break
        refreshed = read("get-property", selector)["element"]
        if refreshed != button or read("get-value", selected["selector"]).get("text") != USERNAME:
            raise RuntimeError("Update control or remembered username changed before invoke")
        warning_guard()
        options = {"deadline": time.monotonic() + min(12, budget())}
        if historical.bind_gui_target(hwnd, process.pid, owner, identity, binding, checks, **options) != before:
            raise RuntimeError("Native target changed before update")
        warning_guard()
        if historical.gui_target_native_identity(hwnd, process.pid, owner, identity, binding, checks) != before:
            raise RuntimeError("Native target changed immediately before update")
        if inspect_only:
            budget()
            return {"invoked": False, "native_window_observed": True, "username_prefill_observed": True,
                    "update_control_observed": True, "global_input_used": False, "formal_acceptance_qualified": False}
        invoked = uia("invoke", process.pid, selector, "--action", "invoke", env=environment, window=hwnd, timeout=budget())
        if (invoked.get("elementId") != selector or invoked.get("hwnd") != hwnd
                or invoked.get("requestedAction") != "invoke" or invoked.get("performedAction") != "invoke"
                or invoked.get("pattern") != "InvokePattern"):
            raise RuntimeError("Exact reviewed InvokePattern action was not observed")
        if on_invoked is not None:
            on_invoked()
        warning_guard()
        return {"invoked": True, "native_window_observed": True,
                "username_prefill_observed": True, "global_input_used": False,
                "formal_acceptance_qualified": False}
    finally:
        historical.close_owned_handle(binding)


def uia(verb: str, target: int, *arguments: str, env: dict | None = None,
        window: int | None = None, timeout: float = 60, allow_zero=False, executable: str | None = None) -> dict:
    if type(allow_zero) is not bool or allow_zero and verb != "search":
        raise RuntimeError("Explicit exact-zero search mode required")
    if executable is not None and (type(executable) is not str or not Path(executable).is_absolute()):
        raise RuntimeError("Explicit absolute UIA executable required")
    scope = ("-a", str(target)) if window is None else ("-w", str(window))
    result = json.loads(command("winapp" if executable is None else executable, "ui", verb, *arguments, *scope, "--json", env=env, timeout=timeout))
    if not isinstance(result, dict):
        raise RuntimeError("Native UIA result envelope invalid")
    if verb == "inspect" and not result.get("windows"):
        raise RuntimeError("No real UIA window")
    if verb == "search":
        if (allow_zero and type(result.get("matchCount")) is int and result["matchCount"] == 0
                and result.get("hasMore") is False and result.get("matches") == []):
            raise LookupError("Reviewed control not visible yet")
        if result.get("matchCount") != 1 or result.get("hasMore") or len(result.get("matches", [])) != 1:
            raise RuntimeError("UIA control missing or ambiguous")
    if verb == "wait-for" and (result.get("found") is not True or result.get("timedOut")):
        raise RuntimeError("UIA terminal not observed")
    if verb == "get-property":
        element = result.get("element", {})
        if (not isinstance(element, dict) or element.get("isOffscreen") is not False
                or not isinstance(element.get("width"), (int, float)) or element["width"] <= 0
                or not isinstance(element.get("height"), (int, float)) or element["height"] <= 0):
            raise RuntimeError("Native UIA control is not visibly rendered")
    return result


def functional_native_flow(context: dict, packed: dict, root: Path, source: dict,
                           started: float, stages: dict, readings: list, *, updater_observations=None,
                           scope="full", diagnostic=None, outer_trust=None, recovery=False) -> None:
    """Three owned installation roots and the real shipping action; no fallback launch."""
    import uuid
    import xml.etree.ElementTree as ET

    import psutil

    from scripts import cloud_windows_historical_diagnostic as historical
    from scripts import release_signing_preflight as signing

    if scope not in {"full", "shipping-observation"}:
        raise RuntimeError("Explicit functional scope required")
    execution_scope = scope
    diagnostic = diagnostic_state() if diagnostic is None else diagnostic
    def budget(cap=30):
        left = functional_time_remaining(started) - 30  # cleanup/report reserve
        if left <= 0:
            raise RuntimeError("Functional work deadline exhausted")
        return min(cap, left)

    completed = packed.get("completed_package")
    packages = completed["packages_dir"] if completed else root / "pack/packages"
    full = packages / f"CostFlow-{context['version']}-full.nupkg"
    setup = packages / "CostFlow-win-Setup.exe"
    if completed:
        verify_completed_package(packed)
    elif (packed.get("pack_calls") != 1 or packed.get("patch_calls") != 0
            or packed.get("installer_executed") is not False
            or signing.inventory_rows(packages) != packed["packages"]):
        raise RuntimeError("Verified pack output changed before native flow")
    package_rows = {row["path"]: row for row in packed["packages"]}
    full_proof, setup_proof = package_rows[full.name], package_rows[setup.name]
    signed_wrapper = packed.get("wrapper_import", {}).get("signature_import_verified") is True
    if type(recovery) is not bool:
        raise RuntimeError("Explicit recovery scope required")
    if outer_trust is not None:
        from scripts.cloud_windows_outer_acceptance import MachinePublicStores

        if scope != "full" or not isinstance(outer_trust, MachinePublicStores):
            raise RuntimeError("Bounded outer trust ownership required")
        manifest = payload_pack_manifest(context, packed, source)
        if manifest["full_setup_signature_import_verified"] is not True:
            raise RuntimeError("Signed outer readback required")
        setup = completed["full_setup_path"] if completed else root / "pack/full-setup/signed" / f"CostFlow-Full-Setup-{context['version']}.exe"
        setup_proof = packed["full_setup_import"]["signed"]
        signing._ordinary(setup)
    templates = {}
    for key, package in (("baseline", context["baseline"]["full"]), ("candidate", full)):
        budget()
        image = extract_app(package, root / (key + "-template"))
        templates[key] = signing.inventory_rows(image.parent)
    baseline_image = next(row for row in templates["baseline"] if row["path"] == "CostFlow.exe")
    baseline_updater = next(row for row in templates["baseline"] if row["path"] == "Squirrel.exe")
    if ((baseline_image["bytes"], baseline_image["sha256"]) !=
            (32194136, "8931a9420e9c20abfade8d635f937377970491a1f43f32232cbc3834c4197b95")
            or (baseline_updater["bytes"], baseline_updater["sha256"]) !=
            (3874440, "3efb777551ccb3c9bdfbde6eadee65cfd35e9abaa1cdffd776242f139212ebde")):
        raise RuntimeError("Historical embedded executable/updater proof differs")
    for path, proof, signer, generated in (
            (context["baseline"]["setup"], {"bytes": 184105920, "sha256": "dce2316f36870ea002a5e7bd7c7b375ca763c6c2d08f88c91df766a58f58a001"}, SIGNER, False),
            (root / "baseline-template/CostFlow.exe", baseline_image, SIGNER, False),
            (root / "baseline-template/Squirrel.exe", baseline_updater, SIGNER, False),
            (setup, setup_proof, SIGNER if signed_wrapper else None, not signed_wrapper),
            *((root / "candidate-template" / name,
               next(row for row in templates["candidate"] if row["path"] == name),
               SIGNER if signed_wrapper and name == "CostFlow_ExecutionStub.exe" else None,
               not (signed_wrapper and name == "CostFlow_ExecutionStub.exe"))
              for name in ("CostFlow_ExecutionStub.exe", "Squirrel.exe"))):
        observe_functional_pe(path, proof, signer, unsigned_generated=generated, readings=readings,
                              bind_owner_certificate=signed_wrapper and path in
                              (setup, root / "candidate-template/CostFlow_ExecutionStub.exe"), timeout=lambda: budget(60))
    if outer_trust is not None:
        stub = next(row for row in templates["candidate"] if row["path"] == "CostFlow_ExecutionStub.exe")
        if any(stub[key] != manifest["assets"]["stub"][key] for key in ("bytes", "sha256")):
            raise RuntimeError("Signed packaged stub differs from live pack readback")

    data = Path(os.environ["APPDATA"]) / "CostFlow"
    if data.exists() or any((p.info["name"] or "").casefold() == "costflow.exe"
                            for p in psutil.process_iter(["name"])):
        raise RuntimeError("Fresh VM and absent synthetic profile required")
    ownership = root / "profile-ownership.json"
    owner = {"source": source, "parent_pid": os.getpid(), "data": str(data),
             "challenge": uuid.uuid4().hex, "python_identity": historical.python_ownership()}
    ownership.write_text(json.dumps(owner), encoding="utf-8")
    ownership_sha = digest(ownership)

    def cold(seed=False):
        timeout = int(budget(35))
        if timeout < 1:
            raise RuntimeError("Owned cold profile probe budget unavailable")
        value = historical.run_json(sys.executable, str(Path(historical.__file__).resolve()),
            "--probe", "seed" if seed else "read", "--data", str(data),
            "--source-commit", source["commit"], "--source-tree", source["tree"],
            "--ownership", str(ownership), "--ownership-sha256", ownership_sha,
            role="probe", timeout=timeout)
        if not historical.valid_probe_receipt(value):
            raise RuntimeError("Owned cold profile/DPAPI receipt failed")
        return value["cache_canonical_hash"]

    profile_sha = cold(True)
    checks, tracked, logins, startups, launches = {}, {}, {}, {}, []
    lock, stop = threading.RLock(), threading.Event()
    watcher_failure = []
    active_install, active_role, old_gui = None, None, None
    phase = "baseline_for_shipping" if execution_scope == "shipping-observation" else "candidate_first_install"
    updater_pid, updater_deadline = None, None
    server = None

    def state(row):
        value = historical.read_owned_handle(row["binding"]["api"], row["binding"]["handle"],
                                             include_image=False, exit_times=True)
        native = row["binding"]["identity"]
        if value["pid"] != native["pid"] or value["creation"] != native["creation"]:
            raise RuntimeError("Held process object identity changed")
        return value

    def track(process, proof, parent_pid, launcher=None):
        binding = None
        try:
            path = Path(process.exe()).resolve()
            binding = historical.hold_owned_handle(process.pid, path, launcher, terminate_owned=True)
            created = process.create_time()
            if parent_pid == os.getpid():
                parent = psutil.Process(parent_pid)
                historical.bind_owned_process(psutil, process, path, proof, parent_pid,
                    (parent.create_time(), Path(parent.exe()).resolve()), checks)
            else:
                parent = tracked[parent_pid]
                parent_state = state(parent)
                birth = binding["identity"]["creation"]
                if (process.ppid() != parent_pid or birth < parent_state["creation"]
                        or parent_state["exited"] and birth > parent_state["exit_filetime"]):
                    raise RuntimeError("Child is outside the held parent process lifetime")
                signing._require(Path(process.exe()).resolve() == path, "Child image changed")
                historical.signatures._bound_file(path, proof["bytes"], proof["sha256"])
                if (process.create_time() != created or process.ppid() != parent_pid
                        or historical.read_owned_handle(binding["api"], binding["handle"]) != binding["identity"]):
                    raise RuntimeError("Child process binding changed")
            if process.pid in tracked or len(tracked) >= 64:
                raise RuntimeError("Duplicate or excessive owned process identity")
            tracked[process.pid] = {"process": process, "path": path, "created": created,
                                    "proof": proof, "binding": binding, "parent": parent_pid, "launcher": launcher}
        except Exception:
            stages["cleanup"] = "failed"  # an unbound descendant cannot be assumed gone
            if binding is not None:
                historical.close_owned_handle(binding)
            raise

    def discover():
        nonlocal updater_pid
        with lock:
            if active_install is None:
                return
            allowed_images = {row["sha256"]: row for role in templates.values() for row in role
                              if row["path"] == "CostFlow.exe"}
            processes = list(psutil.process_iter(["pid", "ppid", "exe", "cmdline"]))
            if len(processes) > 512:
                raise RuntimeError("Process discovery cap exceeded")
            # Parent discovery must not depend on process snapshot order. An
            # outer Inno runtime launches the root stub, then its current GUI.
            ordered = processes
            if outer_trust is not None:
                pending, ordered, known = list(processes), [], set(tracked)
                for _ in range(8):
                    selected = [p for p in pending if p.info["ppid"] in known]
                    if not selected:
                        break
                    ordered.extend(selected)
                    known.update(p.pid for p in selected)
                    pending = [p for p in pending if p not in selected]
            for process in ordered:
                parent_pid = process.info["ppid"]
                if process.pid in tracked or parent_pid not in tracked:
                    continue
                path = Path(process.info["exe"] or "").resolve()
                if path == (active_install / "current/CostFlow.exe").resolve():
                    sha = digest(path)
                    if sha not in allowed_images:
                        raise RuntimeError("Unbound owned GUI descendant")
                    track(process, allowed_images[sha], parent_pid)
                elif path == (active_install / "Update.exe").resolve():
                    if old_gui is None or parent_pid != old_gui.pid:
                        raise RuntimeError("Unexpected owned updater descendant")
                    expected_package = active_install / "packages" / full.name
                    expected = [str(path), "--verbose", "--log", str(data / "velopack.log"),
                                "apply", "--package", str(expected_package), "--waitPid", str(old_gui.pid)]
                    if process.info["cmdline"] != expected:
                        raise RuntimeError("Shipping apply argument contract differs")
                    historical.signatures._bound_file(expected_package, full_proof["bytes"], full_proof["sha256"])
                    track(process, baseline_updater, parent_pid)
                    if updater_pid is not None:
                        raise RuntimeError("Multiple shipping updater children")
                    updater_pid = process.pid
                else:
                    if outer_trust is None:
                        raise RuntimeError("Unknown owned descendant image")
                    proof = outer_trust.child_proof(path, process.info["cmdline"],
                                                  tracked[parent_pid]["path"], active_install)
                    track(process, proof, parent_pid)
            if outer_trust is not None and any(p.pid not in tracked and p.info["ppid"] in tracked for p in pending):
                stages["cleanup"] = "failed"
                raise RuntimeError("Owned installer descendant depth exceeded")

    def watcher():
        while not stop.is_set():
            try:
                budget()
                discover()
            except Exception:
                watcher_failure.append(True)
                return
            stop.wait(0.05)

    def snapshot():
        if budget(15) < 15:
            raise RuntimeError("Fixed source-bound observer budget unavailable")
        return historical.observe_windows(checks, source)

    baseline = snapshot()

    def login(row, hwnd):
        # A hash-bound descendant is not enough to exempt its dialogs. Prove
        # one actual remembered, nonpassword login control on this exact HWND.
        pid = row["process"].pid
        tree = uia("inspect", pid, env=environment, window=hwnd, timeout=budget(15))
        selected = historical.select_username(tree, lambda selector, window:
            uia("get-value", pid, selector, env=environment, window=window, timeout=budget(15)), checks)
        if selected["hwnd"] != hwnd:
            raise RuntimeError("Remembered login HWND differs")
        before = historical.bind_gui_target(hwnd, pid, (row["created"], row["path"]),
            row["proof"], row["binding"], checks, deadline=time.monotonic() + budget(12))
        property_value = uia("get-property", pid, selected["selector"], env=environment,
                            window=hwnd, timeout=budget(15))
        if (property_value.get("elementId") != selected["selector"]
                or property_value["element"].get("isPassword") is not False):
            raise RuntimeError("Remembered nonpassword runtime username differs")
        return {"pid": pid, "created": row["created"], "path": str(row["path"]),
                "sha256": row["proof"]["sha256"], "binding": row["binding"],
                "selected": selected, "native_identity": before}

    def scope(install_root, role):
        nonlocal active_install, active_role
        with lock:
            active_install, active_role = install_root, role

    def guard():
        budget()
        discover()
        if watcher_failure:
            raise RuntimeError("Owned descendant watcher failed")
        with lock:
            rows = dict(tracked)
        for pid, row in rows.items():
            if state(row)["exited"]:
                for hwnd in [hwnd for hwnd, owner_row in logins.items() if owner_row["pid"] == pid]:
                    del logins[hwnd]
                for hwnd in [hwnd for hwnd, owner_row in startups.items() if owner_row["pid"] == pid]:
                    del startups[hwnd]
                continue
            historical.signatures._bound_file(row["path"], row["proof"]["bytes"], row["proof"]["sha256"])
            process = psutil.Process(pid)
            if (process.create_time(), Path(process.exe()).resolve()) != (row["created"], row["path"]):
                raise RuntimeError("Live owned process identity changed")
        # Never hold the discovery lock during the external observer/UIA reads:
        # it must retain the updater/new GUI objects while the old GUI exits.
        current = snapshot()
        discover()
        with lock:
            rows = dict(tracked)
        if (updater_deadline is not None and stages["automatic_restart"] != "passed"
                and time.monotonic() >= updater_deadline):
            stages["updater_progress"] = "blocked"
            raise RuntimeError("Owned updater diagnostic deadline exhausted")
        updater_windows = {}
        for window in current["windows"].values():
            if window["visible"] and window["pid"] == updater_pid:
                row = rows.get(updater_pid)
                if row is None or state(row)["exited"] or updater_deadline is None:
                    raise RuntimeError("Live held shipping updater required")
                updater_windows[window["hwnd"]] = {"pid": updater_pid, "created": row["created"],
                    "path": str(row["path"]), "sha256": row["proof"]["sha256"],
                    "proof": {key: row["proof"][key] for key in ("bytes", "sha256")},
                    "binding": row["binding"], "role": "shipping-updater"}
        for window in current["windows"].values():
            row = rows.get(window["pid"])
            if window["visible"] and row is not None and row["path"].name == "CostFlow.exe":
                if state(row)["exited"]:
                    raise RuntimeError("Observed login exited during guard")
                hwnd = window["hwnd"]
                if hwnd not in logins:
                    kind = historical.window_kind(hwnd, checks)
                    if kind == "login-candidate":
                        try:
                            logins[hwnd] = login(row, hwnd)
                            startups.pop(hwnd, None)
                            continue
                        except LookupError as exc:
                            raise RuntimeError("Remembered native login readiness unproven") from exc
                    elif kind != "shipping-splash":
                        raise RuntimeError("Unknown owned startup window")
                    startups.setdefault(hwnd, {"pid": window["pid"], "created": row["created"],
                        "path": str(row["path"]), "sha256": row["proof"]["sha256"], "binding": row["binding"],
                        "kind": kind, "deadline": time.monotonic() + budget(90)})
        visible_hwnds = {row["hwnd"] for row in current["windows"].values() if row["visible"]}
        for hwnd in set(startups) - visible_hwnds:
            del startups[hwnd]
        if len(logins) > 1:
            raise RuntimeError("Multiple native login roots")
        owners = {**startups, **logins}
        if len({(row["pid"], row["path"], row["sha256"]) for row in owners.values()}) > 1:
            raise RuntimeError("Overlapping native GUI generations")
        if owners:
            owner_row = next(iter(owners.values()))
            image = Path(owner_row["path"])
            proof = rows[owner_row["pid"]]["proof"]
        else:
            image, proof = root / "unused/CostFlow.exe", {"sha256": "0" * 64}
        if server is not None:
            historical.loopback_health(server, checks)
        try:
            functional_window_policy(current, baseline, dict(logins), image, proof, checks,
                timeout=lambda: budget(12), startup_windows=dict(startups), updater_windows=updater_windows,
                updater_observations=updater_observations)
        except Exception:
            if updater_windows:
                stages["updater_progress"] = "blocked"
            raise

    def installed(role):
        inventory = signing.inventory_rows(active_install / "current")
        if inventory != templates[role]:
            raise RuntimeError("Complete installed inventory differs")
        version = "2.4.6" if role == "baseline" else context["version"]
        version_file = active_install / "current/sq.version"
        if version_file.stat().st_size > 65536 or ET.parse(version_file).findtext(".//{*}version") != version:
            raise RuntimeError("Installed sq.version differs")
        return active_install / "current/CostFlow.exe"

    def witness(image, launch):
        if launch:
            child = subprocess.Popen([str(image)], cwd=image.parent, env=environment,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            launches.append(child)  # original Popen handle survives a failed track()
            with lock:
                track(psutil.Process(child.pid), next(row for row in templates[active_role] if row["path"] == "CostFlow.exe"),
                      os.getpid(), child)
        deadline = time.monotonic() + budget(90)
        while time.monotonic() < deadline:
            guard()
            found = []
            with lock:
                for owner_row in logins.values():
                    row = tracked[owner_row["pid"]]
                    if row["path"] == image.resolve() and not state(row)["exited"]:
                        found.append((row["process"], owner_row["selected"], owner_row["native_identity"]))
            if len(found) == 1:
                guard()
                if cold() != profile_sha:
                    raise RuntimeError("Cold synthetic profile changed")
                return found[0]
            if len(found) > 1:
                raise RuntimeError("Multiple native GUI targets")
            time.sleep(0.1)
        raise RuntimeError("Visible owned remembered-login GUI was not observed")

    def close_gui(witness_value):
        process, selected, before = witness_value
        row = tracked[process.pid]
        def before_close(hwnd):
            if hwnd != selected["hwnd"]:
                raise RuntimeError("Unexpected GUI close HWND")
            guard()
            value = uia("get-value", process.pid, selected["selector"], env=environment,
                        window=hwnd, timeout=budget(15))
            if value.get("elementId") != selected["selector"] or value.get("text") != USERNAME:
                raise RuntimeError("Remembered control changed before close")
            if historical.bind_gui_target(hwnd, process.pid, (row["created"], row["path"]), row["proof"],
                    row["binding"], checks, deadline=time.monotonic() + budget(12)) != before:
                raise RuntimeError("Owned GUI target changed before close")
            guard()
            if historical.gui_target_native_identity(hwnd, process.pid, (row["created"], row["path"]),
                    row["proof"], row["binding"], checks) != before:
                raise RuntimeError("Owned GUI target changed immediately before close")
        native_close(process, env=environment, window=selected["hwnd"], before_close=before_close, timeout=lambda: budget(30))
        terminal = state(row)
        if not terminal["exited"] or terminal["exit_code"] != 0:
            raise RuntimeError("Ordinary GUI close exit not observed")
        guard()

    def install(role):
        setup_path = context["baseline"]["setup"] if role == "baseline" else setup
        proof = ({"bytes": 184105920, "sha256": "dce2316f36870ea002a5e7bd7c7b375ca763c6c2d08f88c91df766a58f58a001"}
                 if role == "baseline" else setup_proof)
        historical.signatures._bound_file(setup_path, proof["bytes"], proof["sha256"])
        guard()
        log = root / f"setup-{active_install.name}-{role}.log"
        outer = role == "candidate" and outer_trust is not None
        if outer:
            outer_trust.before_install()
        arguments = ([str(setup_path), "/VERYSILENT", "/NORESTART", f"/DIR={active_install}", f"/LOG={log}"]
                     if outer else [str(setup_path), "--silent", "--installto", str(active_install), "--log", str(log)])
        # VERYSILENT hides Inno progress only. Messages/security guards remain.
        child = subprocess.Popen(arguments, cwd=setup_path.parent,
            env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        launches.append(child)
        if outer:
            outer_trust.install_started()
        with lock:
            track(psutil.Process(child.pid), proof, os.getpid(), child)
        deadline = time.monotonic() + budget(180)
        while child.poll() is None:
            guard()
            if time.monotonic() >= deadline:
                raise RuntimeError("Owned Setup timeout")
            time.sleep(0.1)
        if child.returncode != 0:
            raise RuntimeError("Owned Setup failed")
        if outer:
            outer_trust.after_install()
        image = installed(role)
        guard()
        existing = any(row["path"] == image.resolve() and not state(row)["exited"] for row in tracked.values())
        return witness(image, not existing)

    environment = functional_environment()
    thread = threading.Thread(target=watcher, daemon=True)
    try:
        guard()
        row = json.loads((packages / "releases.win.json").read_text())["Assets"][0]
        payloads = {"/manifest.json": json.dumps({"latest_version": context["version"]}).encode(),
                    "/velopack/releases.win.json": json.dumps({"Assets": [row]}).encode(),
                    "/velopack/" + full.name: full.read_bytes()}
        server = historical.loopback_server(payloads)
        historical.start_loopback(server)
        historical.loopback_selfcheck(server, payloads, checks, timeout=lambda: budget(2))
        environment["COSTFLOW_MANIFEST_URL"] = f"http://127.0.0.1:{server.server_port}/manifest.json"
        thread.start()
        if execution_scope == "full":
            scope(root / "first", "candidate")
            first = install("candidate")
            close_gui(first)
            stages["candidate_first_install"] = "passed"

            phase = "baseline_for_setup"
            scope(root / "ordinary", "baseline")
            close_gui(install("baseline"))
            stages["baseline_for_setup"] = "passed"
            phase = "ordinary_setup_upgrade"
            scope(active_install, "candidate")
            upgraded = install("candidate")
            close_gui(upgraded)
            stages["ordinary_setup_upgrade"] = "passed"

        phase = "baseline_for_shipping"
        scope(root / "shipping", "baseline")
        baseline_gui = install("baseline")
        with lock:
            old_gui = baseline_gui[0]
        stages["baseline_for_shipping"] = "passed"
        image = installed("baseline")
        proof = next(row for row in templates["baseline"] if row["path"] == "CostFlow.exe")
        readiness_deadline = time.monotonic() + budget(20)
        def update_read_budget():
            left = readiness_deadline - time.monotonic()
            if left <= 0:
                raise RuntimeError("Shared login update readiness deadline exhausted")
            return min(left, budget(20))
        phase = "login_update_preflight"
        invoke_functional_update(old_gui, image, proof, None, "立即更新", guard, timeout=update_read_budget, inspect_only=True)
        stages["login_update_preflight"] = "passed"
        phase = "shipping_update_now"
        def invoked():
            nonlocal phase, updater_deadline
            stages["shipping_update_now"] = "passed"
            phase = "updater_progress"
            updater_deadline = time.monotonic() + budget(180)
        invoke_functional_update(old_gui, image, proof, None, "立即更新", guard, timeout=update_read_budget,
            on_invoked=invoked)
        phase = "automatic_restart"
        deadline = time.monotonic() + budget(180)
        while not state(tracked[old_gui.pid])["exited"]:
            guard()
            if time.monotonic() >= deadline:
                raise RuntimeError("Old GUI exit after real Update Now not observed")
            time.sleep(0.1)
        old_terminal = state(tracked[old_gui.pid])
        if old_terminal["exit_code"] != 0:
            raise RuntimeError("Old GUI update exit failed")
        if updater_pid is None:
            raise RuntimeError("Exact shipping apply child not observed")
        scope(active_install, "candidate")
        deadline = time.monotonic() + budget(180)
        while time.monotonic() < deadline:
            try:
                image = installed("candidate")
                break
            except (RuntimeError, OSError):
                guard()
                time.sleep(0.1)
        else:
            raise RuntimeError("Shipping update inventory did not reach candidate")
        restarted = witness(image, False)
        if tracked[restarted[0].pid]["binding"]["identity"]["creation"] < old_terminal["exit_filetime"]:
            raise RuntimeError("Restart preceded the old GUI exit")
        pid = restarted[0].pid
        ancestry = []
        while pid in tracked and len(ancestry) < 8:
            ancestry.append(pid)
            pid = tracked[pid]["parent"]
        if updater_pid not in ancestry:
            raise RuntimeError("Automatic restart held-parent provenance missing")
        deadline = time.monotonic() + budget(30)
        while not state(tracked[updater_pid])["exited"]:
            guard()
            if time.monotonic() >= deadline:
                raise RuntimeError("Owned shipping updater exit not observed")
            time.sleep(0.1)
        if state(tracked[updater_pid])["exit_code"] != 0:
            raise RuntimeError("Owned shipping updater failed")
        stages["automatic_restart"] = "passed"
        close_gui(restarted)
        phase = "second_cold_gui"
        close_gui(witness(image, True))
        stages["second_cold_gui"] = "passed"
        phase = "profile_preserved"
        if cold() != profile_sha:
            raise RuntimeError("Final cold synthetic profile differs")
        guard()
        stages["profile_preserved"] = "passed"
        if recovery:
            phase = "old_version_reinstall"
            scope(root / "recovery", "baseline")
            close_gui(install("baseline"))
            if cold() != profile_sha:
                raise RuntimeError("Recovery cold synthetic profile differs")
            guard()
            stages[phase] = "passed"
    except Exception as exc:
        if type(exc) is UpdaterWindowObserved and execution_scope == "shipping-observation":
            diagnostic["expected_window_observed"] = True
            diagnostic["other_window_guards_passed"] = True
        if stages[phase] != "passed":
            stages[phase] = "blocked"
        raise
    finally:
        # The outer continuation shares this reserve with public-context teardown.
        cleanup_deadline = min(started + (1190 if outer_trust is not None else 1195),
                               time.monotonic() + (20 if outer_trust is not None else 25))
        def cleanup_failure():
            stages["cleanup"] = "failed"
            diagnostic["cleanup_failures"] += 1
        try:
            discover()
        except Exception:
            cleanup_failure()
        if watcher_failure:
            cleanup_failure()
        stop.set()
        if thread.ident is not None:
            thread.join(timeout=2)
            if thread.is_alive():
                cleanup_failure()
        if watcher_failure:
            cleanup_failure()
        if server is not None:
            try:
                historical.stop_loopback(server, checks)
            except Exception:
                cleanup_failure()
        forced_pids = set()
        for row in reversed(list(tracked.values())):
            try:
                initial_state = state(row)
                if initial_state["exited"] and initial_state["exit_code"] != 0:
                    raise RuntimeError("Owned process naturally failed before cleanup")
                if not initial_state["exited"]:
                    process = row["process"]
                    if (process.create_time(), Path(process.exe()).resolve()) != (row["created"], row["path"]):
                        raise RuntimeError("Cleanup process identity changed")
                    left = cleanup_deadline - time.monotonic()
                    if left <= 0:
                        raise RuntimeError("Owned cleanup deadline exhausted")
                    forced = historical.stop_owned_handle(row["binding"], min(5, left))
                    if type(forced) is not bool:
                        raise RuntimeError("Retained owned stop classification unavailable")
                    if forced:
                        stages["cleanup"] = "failed"  # any forced exit prevents successful acceptance
                        diagnostic["forced_owned_stops"] += 1
                        forced_pids.add(row["process"].pid)
                if not state(row)["exited"]:
                    raise RuntimeError("Owned cleanup terminal unproven")
            except Exception:
                cleanup_failure()
            finally:
                try:
                    historical.close_owned_handle(row["binding"])
                except Exception:
                    cleanup_failure()
        for child in launches:
            if tracked.get(child.pid, {}).get("launcher") is not child:
                cleanup_failure()
            try:
                child_exit = child.poll()
                if child_exit is not None and child_exit != 0 and child.pid not in forced_pids:
                    raise RuntimeError("Owned launcher naturally failed before cleanup")
                if child_exit is None:
                    # Windows Popen terminates/waits its original native handle,
                    # never a newly looked-up process with a reused PID.
                    child.terminate()
                    stages["cleanup"] = "failed"
                    diagnostic["forced_owned_stops"] += 1
                    left = cleanup_deadline - time.monotonic()
                    if left <= 0:
                        raise RuntimeError("Launched cleanup deadline exhausted")
                    child.wait(timeout=min(5, left))
            except Exception:
                cleanup_failure()
        diagnostic["owned_cleanup_completed"] = diagnostic["cleanup_failures"] == 0 and not watcher_failure


def payload_checkpoint_options(current_input, binding, scope, wrapper_path, wrapper_sha256,
                               full_path, full_sha256, completion_path, completion_sha256):
    """Forward explicit owner inputs; never create or authenticate signing receipts."""
    pairs = ((wrapper_path, wrapper_sha256), (full_path, full_sha256), (completion_path, completion_sha256))
    if current_input is None:
        if any(value is not None for pair in pairs for value in pair):
            raise RuntimeError("Signed checkpoints require the independently bound current-source route")
        return {}
    live_selector = callable(completion_path)
    if (scope != "full" or any(path is None or re.fullmatch(r"[0-9a-f]{64}", sha or "") is None
                              for path, sha in pairs[:2])
            or (completion_sha256 is not None if live_selector else
                completion_path is None or re.fullmatch(r"[0-9a-f]{64}", completion_sha256 or "") is None)):
        raise RuntimeError("Current-source full QA requires exact wrapper, FullSetup and completion inputs")
    paths = [Path(pair[0]) for pair in (pairs[:2] if live_selector else pairs)]
    if any(not path.is_absolute() or ".." in path.parts
           or any(part.is_symlink() or part.is_junction() for part in (path, *path.parents)) for path in paths):
        raise RuntimeError("Literal checkpoint paths required")
    from scripts import release_signing_preflight as gate

    for path, sha in pairs[:2]:
        plan = gate._json(Path(path), sha)
        if plan.get("source") != binding["source"]:
            raise RuntimeError("Checkpoint application source substituted")

    def select_completion(sealed):
        # The owner must supply this bound input after the actual pack. A prior
        # invocation's completion cannot be reconstructed into a live receipt.
        path = paths[2]
        if not path.is_file() or path.stat().st_size > 65536:
            raise RuntimeError("Bounded live FullSetup completion unavailable")
        completion = gate._json(path, completion_sha256)
        if completion.get("policy_sha256") != full_sha256 or completion.get("pack") != sealed:
            raise RuntimeError("FullSetup completion belongs to a different live pack")
        return {"path": str(path), "bytes": path.stat().st_size, "sha256": completion_sha256}

    return {"wrapper_checkpoint": paths[0], "wrapper_checkpoint_sha256": wrapper_sha256,
            "full_setup_checkpoint": paths[1], "full_setup_checkpoint_sha256": full_sha256,
            "full_setup_completion": completion_path if live_selector else select_completion}


def run_payload_functional(binding: dict, archive: Path, baseline_setup: Path, baseline_full: Path,
                           output: str, source: dict, confirmation: str, batch_started_utc: str, *, scope="full",
                           current_input: dict | None = None,
                           wrapper_checkpoint: Path | None = None, wrapper_checkpoint_sha256: str | None = None,
                           full_setup_checkpoint: Path | None = None, full_setup_checkpoint_sha256: str | None = None,
                           full_setup_completion=None, full_setup_completion_sha256: str | None = None,
                           completed_package: dict | None = None,
                           outer_approval: Path | None = None, outer_approval_sha256: str | None = None,
                           outer_confirmation: str | None = None) -> dict:
    """One explicit fresh Signing QA job; binaries stay on its ephemeral runner."""
    if (scope not in {"full", "shipping-observation"} or confirmation != PAYLOAD_QA_CONFIRM or sys.platform != "win32"
            or os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_OS") != "Windows"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"
            or os.environ.get("GITHUB_REPOSITORY") != "justintanghx/CostFlow-Signing"
            or os.environ.get("QT_QPA_PLATFORM", "").casefold() in {"offscreen", "minimal"}):
        raise RuntimeError("One isolated native hosted Signing QA job required")
    if current_input is not None:
        from scripts import cloud_release_assets as acquisition

        if current_input["input"]["controller_source"] != source:
            raise RuntimeError("Current-source controller substituted")
        if completed_package is not None:
            acquisition.payload_qa_host(source, os.environ, True)
        else:
            acquisition.payload_qa_host(source, os.environ)
    checkpoint_values = (wrapper_checkpoint, wrapper_checkpoint_sha256, full_setup_checkpoint,
                         full_setup_checkpoint_sha256, full_setup_completion, full_setup_completion_sha256)
    if completed_package is not None:
        from scripts import cloud_windows_outer_acceptance as outer

        if (current_input is None or scope != "full" or any(v is not None for v in checkpoint_values)
                or set(completed_package) != {"policy_path", "policy_sha256", "owner_run_id", "artifact_id", "artifact_sha256"}
                or any(type(completed_package[k]) is not int or completed_package[k] <= 0 for k in ("owner_run_id", "artifact_id"))
                or any(re.fullmatch(r"[0-9a-f]{64}", completed_package[k] or "") is None for k in ("policy_sha256", "artifact_sha256"))
                or outer_approval is None or re.fullmatch(r"[0-9a-f]{64}", outer_approval_sha256 or "") is None
                or outer_confirmation != outer.CONFIRMATION):
            raise RuntimeError("Completed-package mode requires separate exact intake and outer approval")
        outer.literal(completed_package["policy_path"])
        outer.literal(outer_approval)
        if any("PFX" in k.upper() or k.upper().startswith(("SIGNING_", "COSTFLOW_SIGNING_")) for k in os.environ):
            raise RuntimeError("Functional QA must not receive signing configuration")
        pack_options = {}
    else:
        if any(v is not None for v in (outer_approval, outer_approval_sha256, outer_confirmation)):
            raise RuntimeError("Outer approval requires explicit completed-package mode")
        pack_options = payload_checkpoint_options(current_input, binding, scope,
            wrapper_checkpoint, wrapper_checkpoint_sha256, full_setup_checkpoint, full_setup_checkpoint_sha256,
            full_setup_completion, full_setup_completion_sha256)
    beginning = datetime.fromisoformat(batch_started_utc.replace("Z", "+00:00"))
    if beginning.tzinfo is None:
        raise RuntimeError("Job beginning UTC required")
    elapsed = (datetime.now(UTC) - beginning).total_seconds()
    if not 0 <= elapsed < 1170:
        raise RuntimeError("Original 20-minute job budget unavailable")
    started = time.monotonic() - elapsed
    if completed_package is not None:
        from scripts import cloud_qa_verification_trust as qa_trust

        started = qa_trust.native_started(batch_started_utc)
    if completed_package is None:
        clear_functional_download_credentials()
    cloud_dev.check_source(**source)
    target = Path(output).absolute()
    scratch = Path(os.environ["RUNNER_TEMP"]).resolve()
    if (".." in target.parts or target == scratch or not target.is_relative_to(scratch)
            or any(p.is_symlink() or p.is_junction() for p in (target, *target.parents))):
        raise RuntimeError("Fresh literal runner-temp output required")
    root = cloud_dev.fresh_output(str(target))
    report_directory = root / "reports"
    report_directory.mkdir()
    stages = dict.fromkeys(("owner_binding", "payload_readback", "pack_readback", "candidate_first_install",
        "baseline_for_setup", "ordinary_setup_upgrade", "baseline_for_shipping", "shipping_update_now",
        "login_update_preflight", "updater_progress", "automatic_restart", "second_cold_gui", "profile_preserved"), "not-executed")
    stages["cleanup"] = "passed"
    readings, updater_observations, active = [], [], "owner_binding"
    diagnostic = diagnostic_state()
    bindings = payload_input_bindings(binding, current_input)
    outer_result = None
    completed_receipt = None
    intake_parent, intake_identity, installer_handoff = None, None, False
    if completed_package is not None:
        completed_receipt = {"schema": "costflow.completed_package_qa_readback.v1", "source": source,
            "application_source": binding["source"], "bindings": bindings, "passed": False,
            "qa_pack_calls": 0, "full_setup_installer_executed": False, "installer_completed_count": 0,
            "outer_terminal_received": False,
            "owned_process_cleanup": diagnostic, "trust_cleanup": {"confirmed": False}, "stages": stages,
            "complete_installer_chain_qualified": False, "release_qualified": False, "consumer_qualified": False,
            "native_trust_qualified": False, "formal_trust_acceptance_qualified": False,
            "product_acceptance_qualified": False, "production_changed": False,
            "binary_upload": False, "retention_days_required": 1}
        receipt_path = report_directory / "summary.json"
        receipt_path.open("xb").close()
        outer.write_receipt(receipt_path, completed_receipt)
    def failed_intake_cleanup():
        """Reuse the literal bounded diagnostic inventory, within our fresh parent."""
        from scripts import cloud_release_assets as acquisition
        from scripts import cloud_unsigned_product as unsigned

        report = {}
        try:
            outer.literal(intake_parent)
            if intake_parent != root / "completed-package":
                raise RuntimeError("Intake cleanup outside owned parent")
            acquisition._check_staging(intake_parent, intake_identity)
            unsigned.diagnostic_cleanup(intake_parent, started + 1190, report)
        except BaseException:
            stages["cleanup"] = "failed"
            diagnostic["cleanup_failures"] += 1
            diagnostic["owned_cleanup_completed"] = False
        completed_receipt["intake_cleanup"] = report.get("cleanup", {"complete": False})
        if completed_receipt["intake_cleanup"]["complete"] is not True:
            stages["cleanup"] = "failed"
        outer.write_receipt(receipt_path, completed_receipt)
    try:
        stages["owner_binding"] = "passed"
        active = "payload_readback"
        acquired = None
        if completed_package is not None:
            # Import the fixed intake only in explicit completed-package mode.
            from scripts import cloud_release_assets as acquisition

            intake_parent = root / "completed-package"
            try:
                _, intake_identity = acquisition._fresh_staging(intake_parent)
                from scripts.cloud_signed_package_intake import consume_signed_package

                acquired = consume_signed_package(**completed_package, destination=intake_parent / "intake", deadline=started + 1170)
            finally:
                clear_functional_download_credentials()
        context = prepare_payload_context(binding, archive, root / "intake", baseline_setup, baseline_full,
                                          started=started, current_input=current_input)
        if functional_time_remaining(started) < 60:
            raise RuntimeError("Signature/readback budget unavailable")
        image = context["payload"] / "CostFlow.exe"
        observe_functional_pe(image, binding["signed_executable"], SIGNER, bind_owner_certificate=True, readings=readings,
                              timeout=lambda: functional_time_remaining(started) - 30)
        stages[active] = "passed"
        active = "pack_readback"
        if completed_package is not None:
            packed = completed_package_readback(context, acquired, completed_package, root, started)
            completed_receipt["package_manifest"] = packed["completed_package"]["manifest_identity"]
            completed_receipt["intake_readback"] = packed["completed_package"]["intake_identity"]
            completed_receipt["qa_trust"] = packed["completed_package"]["qa_trust_identity"]
            completed_receipt["producer_pack_calls"] = packed["pack_calls"]
        else:
            from scripts import cloud_velopack_fixture as packer

            packed = packer.pack_verified_payload(context["payload"], context["version"], root / "pack", context["inventory"],
                                                  deadline=started + 1170, **pack_options)
        if current_input is not None:
            # Only bounded package metadata leaves the runner, never binary bytes.
            manifest = payload_pack_manifest(context, packed, source)
            if (manifest["wrapper_signed"] is not True or manifest["full_setup_signature_import_verified"] is not True
                    or completed_package is None and (
                        manifest["signature_imports"]["wrapper"]["plan_sha256"] != wrapper_checkpoint_sha256
                        or manifest["signature_imports"]["full_setup"]["plan_sha256"] != full_setup_checkpoint_sha256
                        or full_setup_completion_sha256 is not None and
                        manifest["signature_imports"]["full_setup"]["completion_sha256"] != full_setup_completion_sha256)):
                raise RuntimeError("Required signed checkpoint readback unavailable")
            with (report_directory / "package-manifest.json").open("x") as output_file:
                output_file.write(json.dumps(manifest,
                                            sort_keys=True, allow_nan=False) + "\n")
        stages[active] = "passed"
        active = "baseline_for_shipping" if scope == "shipping-observation" else "candidate_first_install"
        if completed_package is not None:
            installer_handoff = True
            # A missing outer terminal cannot establish whether native execution began.
            completed_receipt.update(full_setup_installer_executed=None, installer_completed_count=None)
            outer.write_receipt(receipt_path, completed_receipt)
            outer_result = outer.run_outer_functional(context, packed, root, source, started, outer_approval,
                outer_approval_sha256, current_input, outer_confirmation)
            completed_receipt["outer_terminal_received"] = True
            stages.update(outer_result["stages"])
            diagnostic.update(outer_result["owned_process_cleanup"])
            if outer_result["trust_cleanup"].get("confirmed") is not True:
                stages["cleanup"] = "failed"
        else:
            functional_native_flow(context, packed, root, source, started, stages, readings,
                                   updater_observations=updater_observations, scope=scope, diagnostic=diagnostic)
    except BaseException as error:
        if completed_package is None and not isinstance(error, Exception):
            raise
        if stages[active] != "passed":
            stages[active] = "blocked"
        try:
            if (completed_package is not None and intake_parent is not None and not installer_handoff
                    and "intake_cleanup" not in completed_receipt):
                failed_intake_cleanup()
        finally:
            # Cancellation after acquisition is still termination, never a QA result.
            if not isinstance(error, Exception):
                raise error
    try:
        cloud_dev.check_source(**source)
        functional_time_remaining(started)
    except Exception:
        stages["cleanup"] = "failed"
        diagnostic["cleanup_failures"] += 1
        diagnostic["owned_cleanup_completed"] = False
    passed = scope == "full" and all(stages[name] == "passed" for name in ("payload_readback", "pack_readback", "candidate_first_install",
        "ordinary_setup_upgrade", "login_update_preflight", "shipping_update_now",
        "automatic_restart", "second_cold_gui", "profile_preserved", "cleanup"))
    if completed_receipt is not None:
        passed = passed and outer_result is not None and outer_result["passed"] is True
        if outer_result is not None:
            completed_receipt.update({key: outer_result[key] for key in
                ("full_setup_installer_executed", "installer_completed_count", "owned_process_cleanup", "trust_cleanup")})
        completed_receipt["owned_process_cleanup"] = diagnostic
        completed_receipt["passed"] = passed
        outer.write_receipt(receipt_path, completed_receipt)
        return {**completed_receipt, "scope": scope,
                "summary": {"bytes": receipt_path.stat().st_size, "sha256": digest(receipt_path)}}
    summary = write_functional_summary(report_directory / "summary.json", source, bindings, stages, readings,
        updater_observations=updater_observations, scope=scope, diagnostic=diagnostic, functional_passed=passed)
    return {"passed": passed, "scope": scope, "summary": summary, "stages": stages, "release_qualified": False,
            "formal_trust_acceptance_qualified": False, "native_trust_qualified": False,
            "consumer_qualified": False, "complete_installer_chain_qualified": False,
            "full_setup_installer_executed": False, "binary_upload": False, "retention_days_required": 1}


def execute(context: dict, output: str, confirmation: str) -> dict:
    """One fresh hosted VM; no signing/build, trust imports, external feed or auth."""
    if (confirmation != CONFIRMATION or os.name != "nt" or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_OS") != "Windows" or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"
            or os.environ.get("QT_QPA_PLATFORM", "").lower() in {"offscreen", "minimal"}):
        raise RuntimeError("Exact one-attempt native hosted execution boundary required")
    import psutil

    frozen = context["freeze"]
    cloud_dev.check_source(**frozen["source"])
    if any((process.info["name"] or "").casefold() == "costflow.exe" for process in psutil.process_iter(["name"])):
        raise RuntimeError("Pre-existing CostFlow process; fresh VM required")
    data = Path(os.environ["APPDATA"]) / "CostFlow"
    if data.exists():
        raise RuntimeError("Pre-existing CostFlow profile; no user data may be accessed")
    root = cloud_dev.fresh_output(output)
    evidence = root / "evidence"
    evidence.mkdir()
    result = {"schema": "costflow.hosted_windows_acceptance.v1", "freeze_sha256": context["freeze_sha256"],
              "source": frozen["source"], "passed": False, "steps": {}, "failure": None,
              "scope": "signed-login-UIA-local-shipping-upgrade-synthetic-profile",
              "true_rollback": "unverified", "authenticated_business_gui": "unverified",
              "consumer_windows_uac": "unverified", "release_qualified": False,
              "runner": "windows-2025", "run_attempt": 1, "retention_days": 1}
    staged = context.get("profile") == "staged-244-245"
    baseline_version = "2.4.4" if staged else "2.4.5"
    if staged:
        result.update(profile="staged-244-245", original_245_setup="unverified",
                      original_245_full_zip="unverified", installed_baseline_via="shipping-delta",
                      recovery_version="2.4.4", target_source=frozen["target_source"])
    active_step = "signatures"
    server = None
    tracked = {}

    def track(process) -> None:
        path = Path(process.exe()).resolve()
        if root not in path.parents:
            raise RuntimeError("Process outside task-owned root")
        tracked[process.pid] = {"created": process.create_time(), "path": path}

    def assess(role: str, path: Path, identity: dict) -> None:
        try:
            from scripts import cloud_windows_signature

            diagnostic = cloud_windows_signature.inspect(path, expected_bytes=identity["bytes"],
                                                        expected_sha256=identity["sha256"])
        except (RuntimeError, OSError, ValueError) as exc:
            diagnostic = {"available": False, "type": type(exc).__name__}
        result["steps"].setdefault("signature_assessment", {})[role] = diagnostic

    try:
        files = context["files"]
        candidate = extract_app(files["candidate_full"], root / "portable")
        baseline = root / "baseline-image.exe"
        with zipfile.ZipFile(files["baseline_full"]) as archive:
            baseline.write_bytes(archive.read("lib/app/CostFlow.exe"))
        for role in ("baseline_setup", "candidate_setup", "baseline_updater"):
            assess(role, files[role], frozen["assets"][role])
        assess("baseline_image", baseline, context["images"]["baseline_full"])
        assess("candidate_image", candidate, context["images"]["candidate_full"])
        result["steps"][active_step] = {role: signature(path) for role, path in {
            "baseline_setup": files["baseline_setup"], "candidate_setup": files["candidate_setup"],
            "baseline_image": baseline, "candidate_image": candidate}.items()}
        result["steps"][active_step]["baseline_updater"] = signature(files["baseline_updater"], None)
        if staged:
            active_step = "prepatch_target_identity"
            # Official Velopack patch recompresses ZIP bytes and does not bind the
            # whole baseline or every target member. Retained feed identity does.
            reconstructed = root / "prepatch-2.4.5-full.nupkg"
            command(str(files["baseline_updater"]), "patch", "--old", str(files["baseline_full"]),
                    "--delta", str(files["target_delta"]), "--output", str(reconstructed), timeout=180)
            context["images"]["target_image"] = verify_reconstructed_target(context, reconstructed)
            target = extract_app(reconstructed, root / "target-image")
            expected_target = context["images"]["target_image"]
            if target.stat().st_size != expected_target["bytes"] or digest(target) != expected_target["sha256"]:
                raise RuntimeError("Extracted anchored target executable changed")
            assess("target_image", target, context["images"]["target_image"])
            target_signature = signature(target)
            result["steps"][active_step] = {"content_digest": context["target_content"],
                                           "image": context["images"]["target_image"],
                                           "signature": target_signature,
                                           "original_zip_identity_claimed": False}
        active_step = "native_self_test"
        child_env = {**os.environ, "COSTFLOW_MANIFEST_URL": "http://127.0.0.1:9/manifest.json"}
        child_env.pop("QT_QPA_PLATFORM", None)
        self_test = root / "self-test.txt"
        command(str(candidate), "--self-test", str(self_test), timeout=120, env=child_env)
        lines = self_test.read_text(encoding="utf-8").splitlines()
        if not lines or lines[-1] != "SELFTEST_OK" or "SELFTEST_FAILED" in lines:
            raise RuntimeError("Frozen native self-test failed")
        result["steps"][active_step] = {"passed": True, "sha256": digest(self_test)}
        active_step = "synthetic_profile"
        data.mkdir(exist_ok=False)
        initial = profile(data, seed=True)
        result["steps"][active_step] = initial
        # Only hash-bound packages are served. A staged delta never has an
        # unverified target-full fallback, even though its feed names that full.
        local_feed = json.dumps(context["local_feed"]).encode()
        result["local_feed_sha256"] = hashlib.sha256(local_feed).hexdigest()
        served_roles = {"candidate_full"} if not staged else {"target_delta"}

        class Feed(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                if self.path == "/velopack/releases.win.json":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(local_feed)))
                    self.end_headers()
                    self.wfile.write(local_feed)
                    return
                roles = [role for role in served_roles if self.path == "/velopack/" + files[role].name]
                if len(roles) != 1:
                    self.send_error(404)
                    return
                role = roles[0]
                path = bound_file(files[role].parent, frozen["assets"][role])
                self.send_response(200)
                self.send_header("Content-Length", str(path.stat().st_size))
                self.end_headers()
                with path.open("rb") as stream:
                    while chunk := stream.read(1024 * 1024):
                        self.wfile.write(chunk)

            def log_message(self, *_args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Feed)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        child_env["COSTFLOW_MANIFEST_URL"] = f"http://127.0.0.1:{server.server_port}/manifest.json"

        def installed(install: Path, role: str, version: str) -> Path:
            exe = install / "current/CostFlow.exe"
            expected = context["images"][role]
            if not exe.is_file() or exe.stat().st_size != expected["bytes"] or digest(exe) != expected["sha256"]:
                raise RuntimeError("Installed executable identity mismatch")
            import xml.etree.ElementTree as ET

            if ET.parse(install / "current/sq.version").findtext(".//version") != version:
                raise RuntimeError("Installed Velopack version mismatch")
            signature(exe)
            return exe

        def native_process(exe: Path, *, launch: bool) -> psutil.Process:
            if launch:
                child = subprocess.Popen([str(exe)], env=child_env, cwd=exe.parent)
                track(psutil.Process(child.pid))
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                matches = []
                for process in psutil.process_iter(["name", "exe"]):
                    if ((process.info["name"] or "").casefold() == "costflow.exe" and process.info["exe"]
                            and Path(process.info["exe"]).resolve() == exe.resolve()):
                        matches.append(process)
                native = []
                for match in matches:
                    track(match)
                    try:
                        uia("inspect", match.pid)
                        uia("search", match.pid, frozen["uia"]["username"], "--type", "Edit")
                        native.append(match)
                    except (RuntimeError, subprocess.CalledProcessError, psutil.NoSuchProcess):
                        continue
                if len(native) == 1:
                    return native[0]
                time.sleep(0.25)
            raise RuntimeError("Unique exact installed process did not launch")

        def witness(process: psutil.Process) -> dict:
            uia("wait-for", process.pid, frozen["uia"]["username"], "--value", USERNAME, "--timeout", "30000")
            tree = uia("inspect", process.pid)
            if not any(window.get("hwnd") for window in tree["windows"]):
                raise RuntimeError("Native UIA window handle missing")
            control = uia("get-property", process.pid, frozen["uia"]["username"])["element"]
            if control.get("type") != "Edit":
                raise RuntimeError("Native username control type invalid")
            return {"pid": process.pid, "installed_image_sha256": digest(Path(process.exe())),
                    "native_window_observed": True, "username_prefill_observed": True,
                    "control": {key: control[key] for key in ("type", "isOffscreen", "width", "height")},
                    "profile": profile(data)}

        active_step = "baseline_install"
        install = root / "install"
        command(str(files["baseline_setup"]), "--silent", "--installto", str(install),
                "--log", str(root / "setup.log"), timeout=180, env=child_env)
        exe = installed(install, "baseline_full", baseline_version)
        if digest(install / "Update.exe") != frozen["assets"]["baseline_updater"]["sha256"]:
            raise RuntimeError("Installed updater differs from frozen native updater")
        signature(install / "Update.exe", None)
        if staged:
            packages = list((install / "packages").glob("*-full.nupkg"))
            matches = [path for path in packages if not path.is_symlink()
                       and path.stat().st_size == frozen["assets"]["baseline_full"]["bytes"]
                       and digest(path) == frozen["assets"]["baseline_full"]["sha256"]]
            if len(matches) != 1 or any(path != matches[0] for path in packages):
                raise RuntimeError("Installed delta baseline package unbound or ambiguous")
        process = native_process(exe, launch=True)
        result["steps"][active_step] = witness(process)
        for hop_index, hop in enumerate(transition_plan(context)):
            active_step = hop["step"]
            local_feed = json.dumps(hop["feed"]).encode()
            served_roles = {"target_delta"} if hop["delta_required"] else {"candidate_full"}
            if hop_index:
                process = native_process(exe, launch=True)
                witness(process)
            if digest(install / "Update.exe") != frozen["assets"]["baseline_updater"]["sha256"]:
                raise RuntimeError("Shipping updater identity changed")
            signature(install / "Update.exe", None)
            log_path = data / "update.log"
            log_offset = log_path.stat().st_size if log_path.is_file() else 0
            # The installed signed client owns download/apply/restart; no manual package copy or Update.exe apply.
            uia("wait-for", process.pid, frozen["uia"]["update"], "--timeout", "30000")
            uia("search", process.pid, frozen["uia"]["update"], "--type", "Button")
            button = uia("get-property", process.pid, frozen["uia"]["update"])["element"]
            if button.get("type") != "Button":
                raise RuntimeError("Native update control type invalid")
            uia("invoke", process.pid, frozen["uia"]["update"])
            updater_pid = None
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                for update in psutil.process_iter(["name", "exe", "ppid", "cmdline"]):
                    row = update.info
                    args = row["cmdline"] or []
                    if ((row["name"] or "").casefold() == "update.exe" and row["ppid"] == process.pid
                            and row["exe"] and Path(row["exe"]).resolve() == (install / "Update.exe").resolve()
                            and "apply" in args and "--waitPid" in args
                            and args[args.index("--waitPid") + 1:args.index("--waitPid") + 2] == [str(process.pid)]):
                        updater_pid = update.pid
                        track(update)
                if not process.is_running():
                    break
                time.sleep(0.1)
            process.wait(timeout=1)
            if updater_pid is None:
                raise RuntimeError("Exact shipping updater child process not observed")
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                try:
                    if digest(exe) == context["images"][hop["role"]]["sha256"]:
                        break
                except FileNotFoundError:
                    pass
                time.sleep(0.25)
            exe = installed(install, hop["role"], hop["version"])
            updated = native_process(exe, launch=False)
            candidate_parent = updated.ppid()
            ancestry = [updated.pid]
            parent_pid = candidate_parent
            for _ in range(4):
                ancestry.append(parent_pid)
                if parent_pid == updater_pid:
                    break
                try:
                    parent_pid = psutil.Process(parent_pid).ppid()
                except psutil.NoSuchProcess:
                    break
            if updater_pid not in ancestry:
                raise RuntimeError("Shipping updater restart provenance missing")
            with log_path.open("rb") as stream:
                stream.seek(log_offset)
                update_log = stream.read().decode("utf-8")
            if hop["delta_required"]:
                if ("vp_download DONE (verified delta→full)" not in update_log
                        or "full fallback" in update_log or "delta attempt failed" in update_log):
                    raise RuntimeError("Actual verified shipping delta transition not observed")
                candidates = list((install / "packages").glob("CostFlow-2.4.5-full.nupkg"))
                if len(candidates) != 1 or verify_reconstructed_target(context, candidates[0]) != context["images"]["target_image"]:
                    raise RuntimeError("Shipping reconstructed target identity differs")
            if (f"pid={process.pid}" not in update_log or f"vp_spawn_apply Popen waitPid={process.pid}" not in update_log):
                raise RuntimeError("Shipping update/apply log witness missing")
            result["steps"][active_step] = {**witness(updated), "baseline_pid": process.pid,
                                           "candidate_parent_pid": candidate_parent, "restart_ancestry": ancestry,
                                           "update_log_sha256": digest(data / "update.log")}
            native_close(updated)
            active_step = "second_launch_" + hop["version"] if staged else "second_launch"
            second = native_process(exe, launch=True)
            result["steps"][active_step] = witness(second)
            native_close(second)
        active_step = "old_version_reinstall"
        recovery_root = root / "reinstalled-old"
        command(str(files["baseline_setup"]), "--silent", "--installto", str(recovery_root),
                "--log", str(root / "reinstall.log"), timeout=180, env=child_env)
        recovered_exe = installed(recovery_root, "baseline_full", baseline_version)
        # No claim that in-place updater downgrade or cloud/database rollback was performed.
        recovered = native_process(recovered_exe, launch=True)
        result["steps"][active_step] = {**witness(recovered), "kind": "fresh-root-old-version-reinstall"}
        native_close(recovered)
        result["passed"] = True
    except Exception as exc:
        # Error type/step only: native stderr/tree/logs may contain unreviewed runtime details.
        result["failure"] = {"step": active_step, "type": type(exc).__name__}
    finally:
        if server:
            server.shutdown()
            server.server_close()
        result["cleanup"] = []
        for pid, identity in tracked.items():
            try:
                process = psutil.Process(pid)
                if process.create_time() != identity["created"]:
                    continue
                if Path(process.exe()).resolve() != identity["path"]:
                    raise RuntimeError("Owned process identity changed")
                try:
                    process.wait(timeout=5)
                except psutil.TimeoutExpired:
                    result["passed"] = False
                    if result["failure"] is None:
                        result["failure"] = {"step": "cleanup", "type": "OwnedProcessStillRunning"}
                    process.terminate()
                    process.wait(timeout=10)
                    result["cleanup"].append({"pid": pid, "forced_after_failure": True})
            except psutil.NoSuchProcess:
                pass
            except (psutil.AccessDenied, psutil.TimeoutExpired, RuntimeError):
                result["passed"] = False
                if result["failure"] is None:
                    result["failure"] = {"step": "cleanup", "type": "OwnedProcessCleanupFailed"}
                result["cleanup"].append({"pid": pid, "verified_closed": False})
        try:
            cloud_dev.check_source(**frozen["source"])
        except RuntimeError:
            result["passed"] = False
            result["source_drift"] = True
            if result["failure"] is None:
                result["failure"] = {"step": "source_readback", "type": "SourceDrift"}
        encoded = (json.dumps(result, indent=2) + "\n").encode()
        if len(encoded) > cloud_dev.UNSIGNED_RAW_LIMIT:
            raise RuntimeError("Acceptance evidence exceeds bounded raw limit")
        (evidence / "receipt.json").write_bytes(encoded)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("setup-245", "staged-244-245", "payload-247", "current-source"), default="setup-245")
    parser.add_argument("--freeze", type=Path, required=True)
    parser.add_argument("--freeze-sha256", required=True)
    parser.add_argument("--output")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm", default="")
    parser.add_argument("--signed-archive", type=Path)
    parser.add_argument("--baseline-setup", type=Path)
    parser.add_argument("--baseline-full", type=Path)
    parser.add_argument("--source-commit")
    parser.add_argument("--source-tree")
    parser.add_argument("--expected-application-commit")
    parser.add_argument("--expected-application-tree")
    parser.add_argument("--expected-application-version")
    parser.add_argument("--batch-started-utc")
    parser.add_argument("--wrapper-checkpoint", type=Path)
    parser.add_argument("--wrapper-checkpoint-sha256")
    parser.add_argument("--full-setup-checkpoint", type=Path)
    parser.add_argument("--full-setup-checkpoint-sha256")
    parser.add_argument("--full-setup-completion", type=Path)
    parser.add_argument("--full-setup-completion-sha256")
    parser.add_argument("--completed-package-policy", type=Path)
    parser.add_argument("--completed-package-policy-sha256")
    parser.add_argument("--completed-package-owner-run-id", type=int)
    parser.add_argument("--completed-package-artifact-id", type=int)
    parser.add_argument("--completed-package-artifact-sha256")
    parser.add_argument("--outer-approval", type=Path)
    parser.add_argument("--outer-approval-sha256")
    parser.add_argument("--outer-confirmation")
    parser.add_argument("--payload-scope", choices=("full", "shipping-observation"), default="full")
    parser.add_argument("--check-observed-summary", type=Path)
    parser.add_argument("--check-safe-summary", type=Path)
    parser.add_argument("--summary-sha256")
    parser.add_argument("--diagnostic-exit-code", type=int)
    args = parser.parse_args()
    cloud_dev.check_python()
    cloud_dev.check_locks()
    completed_values = (args.completed_package_policy, args.completed_package_policy_sha256,
        args.completed_package_owner_run_id, args.completed_package_artifact_id, args.completed_package_artifact_sha256)
    outer_values = (args.outer_approval, args.outer_approval_sha256, args.outer_confirmation)
    completed_package = None
    if any(v is not None for v in (*completed_values, *outer_values)):
        if (args.profile != "current-source" or args.payload_scope != "full"
                or any(v is None for v in (*completed_values, *outer_values))
                or args.check_safe_summary or args.check_observed_summary
                or any(v is not None for v in (args.wrapper_checkpoint, args.wrapper_checkpoint_sha256,
                    args.full_setup_checkpoint, args.full_setup_checkpoint_sha256,
                    args.full_setup_completion, args.full_setup_completion_sha256))):
            raise RuntimeError("Completed package inputs require exclusive current-source full mode")
        completed_package = dict(zip(("policy_path", "policy_sha256", "owner_run_id", "artifact_id", "artifact_sha256"), completed_values, strict=True))
    if args.profile in {"payload-247", "current-source"}:
        current_input = None
        if args.profile == "current-source":
            if args.check_safe_summary or args.check_observed_summary:
                raise RuntimeError("Historical summary checks do not accept current-source receipts")
            current_input = current_source_payload_input(args.freeze, args.freeze_sha256,
                {"commit": args.source_commit, "tree": args.source_tree},
                {"commit": args.expected_application_commit, "tree": args.expected_application_tree,
                 "release_version": args.expected_application_version})
            binding = current_input["input"]["binding"]
            cloud_dev.check_source(args.source_commit, args.source_tree)
        else:
            if any(value is not None for value in (args.expected_application_commit, args.expected_application_tree,
                                                  args.expected_application_version)):
                raise RuntimeError("Expected application pins require current-source mode")
            binding = payload_qa_binding(args.freeze, args.freeze_sha256)
        if args.check_safe_summary:
            if args.apply or args.check_observed_summary or args.source_commit is None or args.source_tree is None:
                raise RuntimeError("Readonly public summary check requires exact source")
            print(json.dumps(check_safe_functional_summary(args.check_safe_summary, args.summary_sha256,
                {"commit": args.source_commit, "tree": args.source_tree})))
            return 0
        if args.check_observed_summary:
            if args.apply or args.source_commit is None or args.source_tree is None:
                raise RuntimeError("Readonly diagnostic completion check requires exact source")
            print(json.dumps(check_shipping_observed_summary(args.check_observed_summary, args.summary_sha256,
                {"commit": args.source_commit, "tree": args.source_tree}, args.diagnostic_exit_code)))
            return 0
        if any(value is not None for value in (args.wrapper_checkpoint, args.wrapper_checkpoint_sha256,
                args.full_setup_checkpoint, args.full_setup_checkpoint_sha256,
                args.full_setup_completion, args.full_setup_completion_sha256)):
            payload_checkpoint_options(current_input, binding, args.payload_scope,
                args.wrapper_checkpoint, args.wrapper_checkpoint_sha256,
                args.full_setup_checkpoint, args.full_setup_checkpoint_sha256,
                args.full_setup_completion, args.full_setup_completion_sha256)
        if not args.apply:
            print(json.dumps({"prepared": True, "executed": False, "execution_ready": False,
                              "network_executed": False, "owner_binding_sha256": args.freeze_sha256,
                              "product_source": binding["source"], "signed_target_count": 1,
                              "receipt_count": 13, "scope": args.payload_scope,
                              "current_source_requires_signed_checkpoints": current_input is not None and completed_package is None,
                              "completed_package_mode": completed_package is not None,
                              "qa_pack_calls": 0 if completed_package is not None else None,
                              "complete_installer_chain_qualified": False,
                              "full_setup_installer_executed": False,
                              "native_trust": "unverified", "wrapper_signed": False,
                              "release_qualified": False, "native_trust_qualified": False,
                              "consumer_qualified": False}))
            return 0
        if any(value is None for value in (args.signed_archive, args.baseline_setup, args.baseline_full,
                                          args.output, args.source_commit, args.source_tree, args.batch_started_utc)):
            raise RuntimeError("Exact downloaded inputs, controls source and original job clock required")
        result = run_payload_functional(binding, args.signed_archive, args.baseline_setup, args.baseline_full,
            args.output, {"commit": args.source_commit, "tree": args.source_tree}, args.confirm, args.batch_started_utc,
            scope=args.payload_scope, current_input=current_input,
            wrapper_checkpoint=args.wrapper_checkpoint, wrapper_checkpoint_sha256=args.wrapper_checkpoint_sha256,
            full_setup_checkpoint=args.full_setup_checkpoint, full_setup_checkpoint_sha256=args.full_setup_checkpoint_sha256,
            full_setup_completion=args.full_setup_completion, full_setup_completion_sha256=args.full_setup_completion_sha256,
            completed_package=completed_package, outer_approval=args.outer_approval,
            outer_approval_sha256=args.outer_approval_sha256, outer_confirmation=args.outer_confirmation)
        print(json.dumps(result))
        return 0 if result["passed"] else 1
    if args.payload_scope != "full":
        raise RuntimeError("Shipping observation scope requires payload-247")
    if any(value is not None for value in (args.wrapper_checkpoint, args.wrapper_checkpoint_sha256,
            args.full_setup_checkpoint, args.full_setup_checkpoint_sha256,
            args.full_setup_completion, args.full_setup_completion_sha256)):
        raise RuntimeError("Signed checkpoints require current-source mode")
    validator = validate_staged_freeze if args.profile == "staged-244-245" else validate_freeze
    context = validator(args.freeze, args.freeze_sha256)
    cloud_dev.check_source(**context["freeze"]["source"])
    if not args.apply:
        print(json.dumps({"prepared": True, "executed": False, "freeze_sha256": context["freeze_sha256"],
                          "source": context["freeze"]["source"], "profile": args.profile,
                          "native_trust": "unverified", "true_rollback": "unverified"}))
        return 0
    if not args.output:
        raise RuntimeError("New external task output required")
    result = execute(context, args.output, args.confirm)
    print(json.dumps(result))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"Acceptance blocked: {type(exc).__name__}", file=sys.stderr)
        raise SystemExit(2) from None
