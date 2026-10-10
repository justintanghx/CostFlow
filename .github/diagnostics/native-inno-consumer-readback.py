"""Exact-source diagnostic phase; production locks are never enabled or replaced."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts import read_inno_payload as inno  # noqa: E402
from scripts import release_signing_preflight as signing  # noqa: E402

ORIGIN = {"commit": "f6c6ca48d3b56c0ddae87adc27d62d278a13490d",
          "tree": "e189b04804aa9c763a10f2b99e51df153ca9ee13",
          "reader_sha256": "755a801cee5554b099bfbbcb408a9ada4b0f87ebb0e979c1b6c673d140047649",
          "shared_extraction_origin": "cf5017c9d0b76cfb2f8d550754a8b48b346c8e30"}
INPUTS = ".github/diagnostics/inno-consumer-validation.inputs.json"


def source_bytes():
    """Bind every declared imported module and namespace to this control root."""
    inputs = json.loads((ROOT / INPUTS).read_text())
    for row in inputs["modules"]:
        module = sys.modules.get(row["module"])
        path = ROOT / row["path"]
        inno.require(module is not None and Path(module.__file__).absolute() == path,
                     "NATIVE_INNO_CONSUMER_MODULE_ROOT")
        inno.require(not hasattr(module, "ROOT") or module.ROOT == ROOT,
                     "NATIVE_INNO_CONSUMER_MODULE_ROOT")
        signing._ordinary(path)
        inno.require(path.stat().st_size == row["bytes"] and signing._sha256(path) == row["sha256"],
                     "NATIVE_INNO_CONSUMER_SOURCE_BYTES")
    for name in ("scripts", "costflow", "costflow.services"):
        module = sys.modules.get(name)
        inno.require(module is not None and
                     {Path(p).absolute() for p in module.__path__} == {ROOT / name.replace(".", "/")},
                     "NATIVE_INNO_CONSUMER_NAMESPACE_ROOT")
    inno.require(Path(__file__).absolute() == ROOT / ".github/diagnostics/native-inno-consumer-readback.py",
                 "NATIVE_INNO_CONSUMER_MODULE_ROOT")
    return inputs


def readback(tool, lock, installer, expected, output, *, run, label, installer_pin,
             diagnostic_intake_sha256=None):
    """Call the shared actual extraction body after a preapproved installer pin."""
    inputs = source_bytes()
    inno.require(inno.sys.platform == "win32" and callable(run),
                 "NATIVE_INNO_CONSUMER_RUNNER_PENDING")
    inno.require(label == "extract-a", "NATIVE_INNO_CONSUMER_PHASE")
    if diagnostic_intake_sha256 is not None:
        inno.require(installer_pin == inno.DIAGNOSTIC_INSTALLER,
                     "NATIVE_INNO_CONSUMER_APPROVED_INSTALLER_DIFFER")
    signing._ordinary(installer)
    inno.require(installer.stat().st_size == installer_pin["bytes"]
                 and signing._sha256(installer) == installer_pin["sha256"],
                 "NATIVE_INNO_CONSUMER_APPROVED_INSTALLER_DIFFER")
    manifest = {"schema": "costflow.inno_known_input.v1", "installer": installer_pin,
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

    if diagnostic_intake_sha256 is None:
        extraction = inno.extract_known(tool, lock, installer, manifest, output, run=owned_read)
    else:
        extraction = inno.extract_diagnostic_known(tool, installer, manifest, output,
            intake_sha256=diagnostic_intake_sha256, run=owned_read)
    inno.require(commands == ["version", "listing", "crc"], "NATIVE_INNO_CONSUMER_COMMAND_SCOPE")
    source_bytes()
    reader = next(row for row in inputs["modules"] if row["module"] == "scripts.read_inno_payload")
    return {"consumer_origin": ORIGIN, "actual_reader_source": reader,
            "extraction": extraction, "windows_backslash_listing_observed": windows_listing,
            "actual_reader_calls": 1, "command_roles": commands,
            "native_consumer_qualified": False, "signature_verified": False,
            "standalone_cli_qualified": False, "production_lock_admission_qualified": False,
            "full_setup_qualified": False, "release_qualified": False,
            "promotion_allowed": False, "cleanup_verified_by_this_phase": False}
