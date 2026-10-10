"""Extract hash-selected public Inno bytes with a pinned tool; never run Setup."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from functools import partial
from pathlib import Path
from zipfile import ZipInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from costflow.services.package_content import _safe_member  # noqa: E402
from scripts import cloud_dev  # noqa: E402
from scripts import release_signing_preflight as signing  # noqa: E402

MAX_FILES, MAX_BYTES, MAX_LOG = 256, 1024**3, 262144


class ExtractionError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def require(condition, code):
    if not condition:
        raise ExtractionError(code)


def run_read(tool: Path, arguments: list[str]) -> str:
    # innoextract has no GOG/external-helper option here. Extracted executables
    # and scripts are never placed in this command list or invoked afterward.
    with tempfile.TemporaryFile() as output:
        try:
            result = subprocess.run([str(tool), *arguments], stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT, timeout=120, check=False,
                env={"PATH": os.defpath, "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"})
        except subprocess.TimeoutExpired:
            raise ExtractionError("INNO_TOOL_TIMEOUT") from None
        require(result.returncode == 0, "INNO_TOOL_EXIT_REJECTED")
        output.seek(0)
        raw = output.read(MAX_LOG + 1)
    require(len(raw) <= MAX_LOG, "INNO_TOOL_OUTPUT_CAP")
    return raw.decode("utf-8", errors="strict")


def run_read_windows(tool: Path, arguments: list[str], *, deadline: float) -> str:
    """Reuse the retained Windows Job owner and one shared CLI deadline."""
    from scripts import cloud_wrapper_checkpoint as wrapper
    from scripts.cloud_velopack_fixture import child_environment

    require(sys.platform == "win32", "INNO_PLATFORM_REJECTED")
    diagnostics = {}
    with tempfile.TemporaryFile() as output:
        try:
            code = wrapper.owned_command([str(tool), *arguments], ROOT,
                child_environment(os.environ), output, wrapper.budget(deadline, 120),
                diagnostics=diagnostics)
            require(diagnostics.get("tree_cleanup_complete") is True, "INNO_TREE_CLEANUP_INCOMPLETE")
            require(code == 0, "INNO_TOOL_EXIT_REJECTED")
            wrapper.budget(deadline)
        except subprocess.TimeoutExpired:
            raise ExtractionError("INNO_TOOL_TIMEOUT") from None
        except signing.PreparationError as error:
            raise ExtractionError(error.code) from None
        output.seek(0)
        raw = output.read(MAX_LOG + 1)
    require(len(raw) <= MAX_LOG, "INNO_TOOL_OUTPUT_CAP")
    return raw.decode("utf-8", errors="strict")


def known_inventory(rows: list[dict]) -> dict:
    require(isinstance(rows, list) and 0 < len(rows) <= MAX_FILES, "INNO_FILE_COUNT_REJECTED")
    result = {}
    for row in rows:
        require(isinstance(row, dict) and set(row) == {"path", "bytes", "sha256"}, "INNO_DESCRIPTOR_REJECTED")
        name = row["path"]
        require(isinstance(name, str) and len(name) <= 240 and not name.endswith("/"), "INNO_PATH_REJECTED")
        require(_safe_member(ZipInfo(name)) == name, "INNO_PATH_REJECTED")
        require(Path(name).suffix.lower() not in signing.PRIVATE_SUFFIXES, "INNO_PRIVATE_MATERIAL_REFUSED")
        require(name.casefold() not in {key.casefold() for key in result}, "INNO_PATH_COLLISION")
        require(type(row["bytes"]) is int and 0 <= row["bytes"] <= MAX_BYTES
                and signing._hex(row["sha256"]), "INNO_DESCRIPTOR_REJECTED")
        result[name] = {"bytes": row["bytes"], "sha256": row["sha256"]}
    require(sum(row["bytes"] for row in result.values()) <= MAX_BYTES, "INNO_UNPACKED_CAP")
    for name in result:
        require(not any(parent.as_posix().casefold() in {key.casefold() for key in result}
                        for parent in Path(name).parents if parent.as_posix() != "."), "INNO_PATH_COLLISION")
    return result


def extracted_inventory(destination: Path) -> dict:
    files = {}
    for path in destination.rglob("*"):
        require(not path.is_symlink() and not path.is_junction(), "INNO_OUTPUT_LINK_REJECTED")
        if path.is_dir():
            continue
        signing._ordinary(path)
        files[path.relative_to(destination).as_posix()] = {
            "bytes": path.stat().st_size, "sha256": signing._sha256(path)}
    return files


def listed_inventory(text: str, expected: dict) -> dict:
    require(len(text) <= MAX_LOG and all(char in '\r\n' or 32 <= ord(char) < 127 for char in text)
            and re.search(r'\r(?!\n)', text) is None, "INNO_LIST_REJECTED")
    rows, folded, spellings = {}, set(), {}
    for line in text.splitlines():
        match = re.fullmatch(r"([0-9]+) (.+)", line)
        require(match is not None, "INNO_LIST_REJECTED")
        raw = match[2]
        # Match the reviewed diagnostic: reject unsafe raw components first.
        # Only separators change; never strip, collapse, resolve or lowercase.
        parts = re.split(r'[/\\]', raw)
        require(len(raw) <= 240 and ':' not in raw and not any(char in raw for char in '<>"|?*')
                and all(part not in {'', '.', '..'} for part in parts), "INNO_LIST_PATH_REJECTED")
        name = '/'.join(parts)
        try:
            require(_safe_member(ZipInfo(name)) == name, "INNO_LIST_PATH_REJECTED")
        except ValueError:
            raise ExtractionError("INNO_LIST_PATH_REJECTED") from None
        require(name.casefold() not in folded, "INNO_LIST_COLLISION")
        for index in range(1, len(parts) + 1):
            prefix = '/'.join(parts[:index])
            require(spellings.get(prefix.casefold(), prefix) == prefix, "INNO_LIST_COLLISION")
            spellings[prefix.casefold()] = prefix
        size = int(match[1])
        require(0 <= size <= MAX_BYTES and len(rows) < MAX_FILES, "INNO_LIST_CAP")
        rows[name] = size
        folded.add(name.casefold())
    require(sum(rows.values()) <= MAX_BYTES, "INNO_LIST_CAP")
    require(not any('/'.join(name.split('/')[:index]).casefold() in folded
                    for name in rows for index in range(1, len(name.split('/')))), "INNO_LIST_COLLISION")
    require(rows == {name: row["bytes"] for name, row in expected.items()}, "INNO_LIST_COVERAGE_DIFFER")
    return rows


def extract_known(tool: Path, lock: dict, installer: Path, manifest: dict, output: Path,
                  *, run=None) -> dict:
    windows = sys.platform == "win32"
    lock_name = ('scripts/cloud_inno_extract_windows_lock.json' if windows
                 else 'scripts/cloud_inno_extract_lock.json')
    require(signing._same(lock, json.loads((ROOT / lock_name).read_text())),
            "INNO_TOOL_LOCK_DIFFER")
    require(lock.get("schema") == "costflow.inno_extract_tool.v1" and
            ((sys.platform == "linux" and lock.get("platform") == "linux-x86_64") or
             (windows and lock.get("platform") == "windows-x86_64"
              and lock.get("ready") is True and lock.get("windows_qualified") is True
              and lock.get("enabled") is True and run is not None)), "INNO_PLATFORM_REJECTED")
    run = run_read if run is None else run
    if windows:
        tool_files = known_inventory(lock.get("members"))
        require(tool_files.get(tool.name) == lock["binary"]
                and extracted_inventory(tool.parent) == tool_files, "INNO_TOOL_DISTRIBUTION_DIFFER")
    result = _extract_verified(tool, lock["binary"], lock["qualified_setup_data_versions"],
                               installer, manifest, output, run=run)
    if windows:
        require(extracted_inventory(tool.parent) == tool_files, "INNO_FINAL_TOOL_DISTRIBUTION_CHANGED")
    return result


def _extract_verified(tool, tool_pin, versions, installer, manifest, output, *, run):
    """The cf5017c9 extraction/readback body shared by both explicit intakes."""
    windows = sys.platform == "win32"
    for path, pin in ((tool, tool_pin), (installer, manifest["installer"])):
        signing._ordinary(path)
        require(type(pin["bytes"]) is int and 0 < pin["bytes"] <= MAX_BYTES
                and signing._hex(pin["sha256"]), "INNO_INPUT_DESCRIPTOR_REJECTED")
        require(path.stat().st_size == pin["bytes"] and signing._sha256(path) == pin["sha256"], "INNO_INPUT_BYTES_DIFFER")
    require(manifest.get("schema") == "costflow.inno_known_input.v1", "INNO_MANIFEST_REJECTED")
    require(installer.suffix.lower() == '.exe', "INNO_INSTALLER_TYPE_REJECTED")
    expected = known_inventory(manifest["files"])
    version = run(tool, ["--data-version", str(installer)]).strip()
    require(version in versions, "INNO_VERSION_REJECTED")
    listing = run(tool, ["--silent", "--list", "--list-sizes", "--no-extract-unknown",
                            "--collisions", "error", "--", str(installer)])
    listed_inventory(listing, expected)
    destination = cloud_dev.fresh_output(str(output))
    # The fixed Windows reader needs the explicit close path used by UTC preservation.
    timestamps = "utc" if windows else "none"
    run(tool, ["--silent", "--extract", "--test", "--no-extract-unknown", "--collisions", "error",
                    "--timestamps", timestamps, "--output-dir", str(destination), "--", str(installer)])
    files = extracted_inventory(destination)
    require(files == expected, "INNO_EXTRACTED_BYTES_DIFFER")
    require(signing._sha256(tool) == tool_pin["sha256"]
            and signing._sha256(installer) == manifest["installer"]["sha256"], "INNO_FINAL_INPUT_CHANGED")
    require(extracted_inventory(destination) == expected, "INNO_FINAL_OUTPUT_CHANGED")
    return {"schema": "costflow.inno_extract_readback.v1", "passed": True,
            "tool_sha256": tool_pin["sha256"], "installer_sha256": manifest["installer"]["sha256"],
            "setup_data_version": version, "file_count": len(files),
            "unpacked_bytes": sum(row["bytes"] for row in files.values()),
            "inventory_sha256": hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
            "installer_executed": False, "extracted_files_executed": False,
            "trust_store_changed": False, "real_signing_qualified": False, "full_setup_qualified": False}


DIAGNOSTIC_INTAKE = ".github/diagnostics/inno-consumer-validation.intake.json"
DIAGNOSTIC_INSTALLER = {
    "bytes": 6225328, "sha256": "a360db165cfb1d42d195b020700181e7eaf5db45c1249a24edb51c3c33e9d659"}
DIAGNOSTIC_TOOL = {
    "bytes": 2241051, "sha256": "666bbba852b5428e1d2dc502c48cc9df96cade556271dca349f3fcc6115985d3"}
DIAGNOSTIC_VERSION = "6.4.0.1 (unicode)"


def _diagnostic_inputs(tool, installer, manifest, output, intake_sha256, run):
    """Explicit fixed-public diagnostic intake; never mutate or replace a tool lock."""
    require(sys.platform == "win32" and callable(run)
            and all(os.environ.get(k) == v for k, v in {
                "GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows",
                "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_REPOSITORY": "justintanghx/CostFlow",
                "GITHUB_ACTOR": "justintanghx", "GITHUB_TRIGGERING_ACTOR": "justintanghx",
                "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1",
                "GITHUB_REF": "refs/heads/prep/inno-consumer-combined-20261010",
                "CF_CONFIRM_CONSUMER_CHECK": "true"}.items()), "INNO_DIAGNOSTIC_SCOPE_REJECTED")
    require(signing._hex(os.environ.get("GITHUB_SHA", ""), 40)
            and os.environ.get("GITHUB_SHA") == os.environ.get("CF_WORKFLOW_SHA"),
            "INNO_DIAGNOSTIC_SOURCE_REJECTED")
    for path, relative in ((Path(__file__), "scripts/read_inno_payload.py"),
                           (Path(signing.__file__), "scripts/release_signing_preflight.py"),
                           (Path(cloud_dev.__file__), "scripts/cloud_dev.py"),
                           (Path(_safe_member.__code__.co_filename), "costflow/services/package_content.py")):
        require(path.absolute() == ROOT / relative, "INNO_DIAGNOSTIC_MODULE_ROOT")
        signing._ordinary(path)
    intake = signing._json(ROOT / DIAGNOSTIC_INTAKE, intake_sha256)
    require(intake["schema"] == "costflow.inno_consumer_diagnostic_intake.v1"
            and intake["scope"] == "fixed-public-official-95"
            and all(intake[key] is False for key in
                    ("operational_ready", "signing_allowed", "installer_execution_allowed",
                     "full_setup_qualified", "promotion_allowed")),
            "INNO_DIAGNOSTIC_INTAKE_REJECTED")
    # The original pending operational lock stays byte-bound and disabled.
    lock_path = ROOT / "scripts/cloud_inno_extract_windows_lock.json"
    require(signing._sha256(lock_path) == intake["operational_lock_sha256"],
            "INNO_DIAGNOSTIC_OPERATIONAL_LOCK_DRIFT")
    operational = json.loads(lock_path.read_text())
    require(operational["ready"] is operational["windows_qualified"] is False
            and operational["binary"] is None and operational["qualified_setup_data_versions"] == [],
            "INNO_DIAGNOSTIC_OPERATIONAL_LOCK_DRIFT")
    require(intake["installer"] == DIAGNOSTIC_INSTALLER and intake["tool"]["binary"] == DIAGNOSTIC_TOOL
            and intake["version"] == DIAGNOSTIC_VERSION, "INNO_DIAGNOSTIC_APPROVED_PIN_DIFFER")
    tools_root = Path(os.environ["GITHUB_WORKSPACE"]) / "fixed-tools"
    tool_root = tools_root / ".github/diagnostics/inno-tool-candidate-20261009"
    owned = Path(os.environ["RUNNER_TEMP"]) / "costflow-native-inno-consumer-check/owned"
    require(tool.is_absolute() and tool == tool_root / "innoextract.exe"
            and installer == owned / "official-innosetup-6.4.0.exe"
            and output == owned / "extract-a"
            and all(not p.is_symlink() and not p.is_junction()
                    for path in (tool, installer, output) for p in (path, *path.parents)),
            "INNO_DIAGNOSTIC_PATH_REJECTED")
    require(installer.stat().st_size == DIAGNOSTIC_INSTALLER["bytes"]
            and signing._sha256(installer) == DIAGNOSTIC_INSTALLER["sha256"],
            "INNO_DIAGNOSTIC_APPROVED_INSTALLER_DIFFER")
    require(extracted_inventory(tool_root) == known_inventory(intake["tool"]["members"]),
            "INNO_DIAGNOSTIC_DISTRIBUTION_DIFFER")
    readback_name = ("docs/signing-owner-approval/full-setup-import-20261009/"
                     "tool-byte-locks-20261009/official-compiler-byte-readback.json")
    readback = signing._json(ROOT / readback_name,
                            "1c30fc964f44aa43e972b56d6606f56b3f2fb056cfb0d4bc7025aafdde118b14")
    require(readback["installer"] == DIAGNOSTIC_INSTALLER and len(readback["payload_members"]) == 95
            and manifest == {"schema": "costflow.inno_known_input.v1",
                             "installer": DIAGNOSTIC_INSTALLER, "files": readback["payload_members"]},
            "INNO_DIAGNOSTIC_MANIFEST_DIFFER")
    return intake


def extract_diagnostic_known(tool, installer, manifest, output, *, intake_sha256, run):
    """Read the one approved public fixture through the same extraction body.

    This is separate from the production lock API and has no CLI. Its host/ref,
    source-root, fixed installer, complete tool distribution and on-disk pending
    operational lock gates must pass before any command or output creation.
    """
    intake = _diagnostic_inputs(tool, installer, manifest, output, intake_sha256, run)
    result = _extract_verified(tool, DIAGNOSTIC_TOOL, [DIAGNOSTIC_VERSION],
                               installer, manifest, output, run=run)
    # Recheck the complete intake/distribution/source/operational state at the terminal.
    require(_diagnostic_inputs(tool, installer, manifest, output, intake_sha256, run) == intake,
            "INNO_DIAGNOSTIC_FINAL_INTAKE_CHANGED")
    return {**result, "diagnostic_scope": "fixed-public-official-95",
            "operational_windows_qualified": False, "promotion_allowed": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tool", type=Path, required=True)
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--lock-sha256", required=True)
    parser.add_argument("--installer", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    # Preserve lexical components for no-follow checks, and bind the caller cwd
    # before the Windows owner launches with a different working directory.
    caller = Path.cwd()
    for name in ("tool", "lock", "installer", "manifest", "output"):
        path = getattr(args, name)
        if not path.is_absolute():
            setattr(args, name, caller / path)
        require(getattr(args, name).is_absolute(), "INNO_CLI_PATH_REJECTED")
    deadline = time.monotonic() + 360 if sys.platform == "win32" else None
    run = partial(run_read_windows, deadline=deadline) if deadline is not None else None
    result = extract_known(args.tool, signing._json(args.lock, args.lock_sha256), args.installer,
                           signing._json(args.manifest, args.manifest_sha256), args.output, run=run)
    if deadline is not None:
        from scripts.cloud_wrapper_checkpoint import budget
        try:
            budget(deadline)
        except signing.PreparationError as error:
            raise ExtractionError(error.code) from None
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(json.dumps({"schema": "costflow.inno_extract_readback.v1", "passed": False,
                          "failure_code": error.code if isinstance(error, ExtractionError) else "INNO_READBACK_REJECTED",
                          "installer_executed": False, "trust_store_changed": False}))
        raise SystemExit(1) from None
