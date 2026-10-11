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
    return _extract_known_public_bytes(tool, lock, installer, manifest, output, run=run)


def _extract_known_public_bytes(tool, lock, installer, manifest, output, *, run=None):
    """Shared byte reader; operational admission remains in extract_known.

    The closed unsigned construction adapter uses the exact unchanged pending
    Windows lock as data. It never fabricates ready/enabled/qualified fields.
    """
    windows = sys.platform == "win32"
    lock_name = ('scripts/cloud_inno_extract_windows_lock.json' if windows
                 else 'scripts/cloud_inno_extract_lock.json')
    require(signing._same(lock, json.loads((ROOT / lock_name).read_text())), "INNO_TOOL_LOCK_DIFFER")
    require(lock.get("schema") == "costflow.inno_extract_tool.v1" and
            ((sys.platform == "linux" and lock.get("platform") == "linux-x86_64") or
             (windows and lock.get("platform") == "windows-x86_64" and run is not None)),
            "INNO_PLATFORM_REJECTED")
    run = run_read if run is None else run
    for path, pin in ((tool, lock["binary"]), (installer, manifest["installer"])):
        signing._ordinary(path)
        require(type(pin["bytes"]) is int and 0 < pin["bytes"] <= MAX_BYTES
                and signing._hex(pin["sha256"]), "INNO_INPUT_DESCRIPTOR_REJECTED")
        require(path.stat().st_size == pin["bytes"] and signing._sha256(path) == pin["sha256"], "INNO_INPUT_BYTES_DIFFER")
    require(manifest.get("schema") == "costflow.inno_known_input.v1", "INNO_MANIFEST_REJECTED")
    require(installer.suffix.lower() == '.exe', "INNO_INSTALLER_TYPE_REJECTED")
    expected = known_inventory(manifest["files"])
    if windows:
        tool_files = known_inventory(lock.get("members"))
        require(tool_files.get(tool.name) == lock["binary"]
                and extracted_inventory(tool.parent) == tool_files, "INNO_TOOL_DISTRIBUTION_DIFFER")
    version = run(tool, ["--data-version", str(installer)]).strip()
    require(version in lock["qualified_setup_data_versions"], "INNO_VERSION_REJECTED")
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
    require(signing._sha256(tool) == lock["binary"]["sha256"]
            and signing._sha256(installer) == manifest["installer"]["sha256"], "INNO_FINAL_INPUT_CHANGED")
    require(extracted_inventory(destination) == expected, "INNO_FINAL_OUTPUT_CHANGED")
    if windows:
        require(extracted_inventory(tool.parent) == tool_files, "INNO_FINAL_TOOL_DISTRIBUTION_CHANGED")
    return {"schema": "costflow.inno_extract_readback.v1", "passed": True,
            "tool_sha256": lock["binary"]["sha256"], "installer_sha256": manifest["installer"]["sha256"],
            "setup_data_version": version, "file_count": len(files),
            "unpacked_bytes": sum(row["bytes"] for row in files.values()),
            "inventory_sha256": hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
            "installer_executed": False, "extracted_files_executed": False,
            "trust_store_changed": False, "real_signing_qualified": False, "full_setup_qualified": False}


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
