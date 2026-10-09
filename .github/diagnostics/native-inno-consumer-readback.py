"""Prepared diagnostic phase: call the integrated reader through an owned runner.

No CLI, host authorization, lock override, process launcher or workflow activation.
The existing native diagnostic owns those concerns and its cleanup terminal.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts import read_inno_payload as inno  # noqa: E402
from scripts import release_signing_preflight as signing  # noqa: E402

CONSUMER_COMMIT = "cf5017c9d0b76cfb2f8d550754a8b48b346c8e30"
CONSUMER_TREE = "b6c3fffe89732113db1eac5d7ad4cc7d7f8a2bd4"
SOURCE_PINS = {
    "scripts/read_inno_payload.py": (
        9699, "528543441f59ef10c94cbdfd838a77692be91559748a3df2eda02d2d1325d0c0"),
    "scripts/release_signing_preflight.py": (
        82008, "f352e4f4f63dda613600e2e42083a03267c42c5a258543ca26cbe453f5762c31"),
}
OUTER_NAMES = {"tmp/CostFlow-Setup.exe", "tmp/costflow_ca.cer", "tmp/InstallCert.ps1"}


def source_bytes():
    for name, module in (("scripts/read_inno_payload.py", inno),
                         ("scripts/release_signing_preflight.py", signing)):
        path = Path(module.__file__)
        signing._ordinary(path)
        size, sha256 = SOURCE_PINS[name]
        inno.require(path.stat().st_size == size and signing._sha256(path) == sha256,
                     "NATIVE_INNO_CONSUMER_SOURCE_BYTES")


def readback(tool, lock, installer, expected, output, *, run, label, inner_package=None):
    """One real reader call; caller supplies the existing labelled owned command.

    Pending committed locks remain rejected. Only offline tests project synthetic
    fixture locks; this module never changes ROOT, lock flags or source bytes.
    Optional nested proof checks content only and does not authenticate a CA.
    """
    source_bytes()
    inno.require(inno.sys.platform == "win32", "NATIVE_INNO_CONSUMER_PLATFORM")
    inno.require(callable(run), "NATIVE_INNO_CONSUMER_RUNNER_PENDING")
    inno.require(label in {"extract-a", "extract-b", "probe-readback", "outer-readback"},
                 "NATIVE_INNO_CONSUMER_PHASE")
    if inner_package is not None:
        inno.require(label == "outer-readback" and set(expected) == OUTER_NAMES,
                     "NATIVE_INNO_CONSUMER_OUTER_SCOPE")
    manifest = {"schema": "costflow.inno_known_input.v1",
                "installer": {"bytes": installer.stat().st_size, "sha256": signing._sha256(installer)},
                "files": [{"path": name, **row} for name, row in expected.items()]}
    commands, windows_listing = [], False

    def owned_read(executable, arguments):
        nonlocal windows_listing
        role = next((name for flag, name in (("--data-version", "version"),
                                            ("--list", "listing"), ("--extract", "crc"))
                     if flag in arguments), None)
        inno.require(role is not None, "NATIVE_INNO_CONSUMER_COMMAND_SCOPE")
        text = run(label + "-" + role, [str(executable), *arguments])
        inno.require(isinstance(text, str) and len(text) <= inno.MAX_LOG, "INNO_TOOL_OUTPUT_CAP")
        if role == "listing":
            windows_listing = "\\" in text
            inno.require(windows_listing, "NATIVE_INNO_CONSUMER_WINDOWS_LISTING")
        commands.append(role)
        return text

    extraction = inno.extract_known(tool, lock, installer, manifest, output, run=owned_read)
    inno.require(commands == ["version", "listing", "crc"], "NATIVE_INNO_CONSUMER_COMMAND_SCOPE")
    result = {"consumer_byte_source": {"commit": CONSUMER_COMMIT, "tree": CONSUMER_TREE,
                                       "sha256": SOURCE_PINS["scripts/read_inno_payload.py"][1]},
              "extraction": extraction, "windows_backslash_listing_observed": windows_listing,
              "actual_reader_calls": 1, "command_roles": commands,
              "native_consumer_qualified": False, "signature_verified": False,
              "full_setup_qualified": False, "release_qualified": False,
              "promotion_allowed": False, "cleanup_verified_by_this_phase": False}
    if inner_package is not None:
        result["nested_content"] = signing.verify_velopack_setup_bound(
            output / "tmp/CostFlow-Setup.exe", inner_package)
        # Keep the complete three-file terminal after the additional nested read.
        inno.require(inno.extracted_inventory(output) == expected, "INNO_FINAL_OUTPUT_CHANGED")
        inno.require(signing._sha256(tool) == lock["binary"]["sha256"]
                     and signing._sha256(installer) == manifest["installer"]["sha256"],
                     "INNO_FINAL_INPUT_CHANGED")
    source_bytes()
    return result
