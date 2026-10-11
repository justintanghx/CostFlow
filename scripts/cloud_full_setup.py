"""Disabled Full Setup assembly and exact public signed-byte import.

Callable only from the live, completed wrapper packing controller. An optional
fixed native owner supplies freshly approved output after unsigned readback.
No certificate import, installer execution, CLI or workflow activation is provided.
The repository's pending Windows tool locks reject execution before output.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from scripts import build_full_setup as builder
from scripts import cloud_wrapper_checkpoint as wrapper
from scripts import read_inno_payload as inno
from scripts import release_signing_preflight as gate

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "costflow.full_setup_import.v2"
COMPILER_LOCK = "scripts/cloud_inno_compiler_lock.json"
EXTRACTOR_LOCK = "scripts/cloud_inno_extract_windows_lock.json"
ISS = "installer/CostFlow-Full-Setup.iss"
INSTALL_SCRIPT = "velopack_poc/InstallCert.ps1"
CODE = ("scripts/cloud_full_setup.py", "scripts/build_full_setup.py",
        "scripts/read_inno_payload.py", "scripts/release_signing_preflight.py", "scripts/cloud_velopack_fixture.py",
        wrapper.MODULE, wrapper.VERIFIER, COMPILER_LOCK, EXTRACTOR_LOCK, ISS, INSTALL_SCRIPT)
FLAGS = {"signing_performed": False, "private_key_used": False,
         "installer_executed": False, "trust_store_changed": False,
         "release_qualified": False, "full_setup_qualified": False, "promotion_allowed": False}


def require(condition, code):
    gate._require(condition, "Full Setup rejected: " + code, "FULL_SETUP_" + code)


def dependency(plan, sealed_pack, policy_sha256):
    """Post-pack identity: fixed policy plus the actual current execution seal."""
    value = {"policy_sha256": policy_sha256, "pack": sealed_pack,
             "unsigned": plan["target"]["unsigned"]}
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def tools(plan):
    compiler = json.loads((ROOT / COMPILER_LOCK).read_text())
    extractor = json.loads((ROOT / EXTRACTOR_LOCK).read_text())
    require(compiler.get("ready") is True and compiler.get("enabled") is True and compiler.get("members")
            and compiler.get("schema") == "costflow.inno_compiler_tool.v1"
            and compiler.get("platform") == "windows-x86_64"
            and compiler.get("version") == "6.4.0"
            and compiler.get("signing_allowed") is False
            and compiler.get("installer_execution_allowed") is False, "COMPILER_PIN_PENDING")
    root = Path(plan["compiler_root"])
    require(root.is_absolute() and ".." not in root.parts and root.is_dir()
            and not any(p.is_symlink() or p.is_junction() for p in (root, *root.parents)),
            "COMPILER_ROOT")
    expected = inno.known_inventory(compiler["members"])
    require({"ISCC.exe", "ISCmplr.dll", "ISPP.dll", "Default.isl"} <= set(expected),
            "COMPILER_DISTRIBUTION")
    require(inno.extracted_inventory(root) == expected, "COMPILER_DRIFT")
    require(extractor.get("ready") is True and extractor.get("enabled") is True and extractor.get("windows_qualified") is True
            and extractor.get("schema") == "costflow.inno_extract_tool.v1"
            and extractor.get("platform") == "windows-x86_64"
            and extractor.get("unknown_versions_refused") is True
            and extractor.get("installer_execution_allowed") is False
            and extractor.get("qualified_setup_data_versions") == ["6.4.0.1 (unicode)"],
            "EXTRACTOR_PIN_PENDING")
    executable = wrapper.bound(plan["extractor"])
    require(wrapper.identity(executable) == extractor["binary"], "EXTRACTOR_DRIFT")
    # A reviewed Windows distribution must pin every adjacent dependency too.
    require(extractor.get("members") and
            inno.extracted_inventory(executable.parent) == inno.known_inventory(extractor["members"]),
            "EXTRACTOR_DISTRIBUTION")
    return root / "ISCC.exe", executable, extractor


def read_plan(path, sha256):
    """Static gate also used before any optional pack/tool/output side effect."""
    plan = gate._json(Path(path), sha256)
    live = "owner_policy" in plan
    require(set(plan) - ({"owner_policy"} if live else set()) == {"schema", "enabled", "assembly_approved", "import_approved",
                          "signing_allowed", "promotion_allowed", "source", "version", "inner_checkpoint",
                          "code", "inputs", "compiler_root", "extractor", "verification_tools", "target"}
            and plan["schema"] == SCHEMA, "PLAN_SCHEMA")
    require(plan["enabled"] is True and plan["assembly_approved"] is True
            and plan["import_approved"] is True, "DISABLED")
    require(plan["signing_allowed"] is False and plan["promotion_allowed"] is False, "AUTHORITY")
    builder.compiler_arguments("not-executed", plan["version"], ROOT, ROOT / ISS)
    code = set(CODE)
    if live:
        from scripts import cloud_wrapper_live_owner as owner

        owner = owner.implementation(plan["owner_policy"])
        owner.policy(plan["owner_policy"])
        code |= owner.CODE
    require(set(plan["code"]) == code, "CODE_PINS")
    for name, digest in plan["code"].items():
        require(gate._hex(digest) and gate._sha256(ROOT / name) == digest, "CODE_DRIFT")
    require(set(plan["inputs"]) == {"ca", "install_script", "installer"}, "INPUT_SCOPE")
    inputs = {name: wrapper.bound(row) for name, row in plan["inputs"].items()}
    require(inputs["installer"] == ROOT / ISS and inputs["install_script"] == ROOT / INSTALL_SCRIPT,
            "INPUT_SOURCE")
    require(plan["inputs"]["ca"]["sha256"] == gate.SIGNER["root_sha256"], "CA_BINDING")
    require(set(plan["verification_tools"]) == {"pwsh", "signtool"}, "VERIFIER_SCOPE")
    for row in plan["verification_tools"].values():
        wrapper.bound(row)
    wrapper.bound(plan["inner_checkpoint"])
    require(isinstance(plan["target"], dict) and set(plan["target"]) == {"unsigned", "signed"},
            "TARGET_SCOPE")
    if live:
        require(plan["target"] == {"unsigned": None, "signed": None}, "LIVE_OUTPUT_PREDECLARED")
    else:
        wrapper.content(plan["target"]["unsigned"])
        wrapper.bound(plan["target"]["signed"])
    tools(plan)
    return plan, inputs


def load_policy(path, sha256, context):
    """Bind preflight inputs before packing; no future invocation data required."""
    plan, inputs = read_plan(path, sha256)
    inner = plan["inner_checkpoint"]
    require(inner["path"] == context["plan"]["path"]
            and inner["sha256"] == context["plan"]["sha256"], "INNER_CHECKPOINT")
    require(gate._same(plan["source"], context["plan_value"]["source"]), "SOURCE")
    require(plan["version"] == context["version"]
            and plan["source"]["release_version"] == context["version"], "VERSION")
    require(plan.get("owner_policy") == context["plan_value"].get("owner_policy"), "OWNER_POLICY")
    require(gate._same(plan["verification_tools"], context["plan_value"]["verification_tools"]),
            "VERIFIER_BINDING")
    return plan, inputs


def load_plan(path, sha256, context, packages, sealed_pack, completion_path, completion_sha256):
    state = wrapper.invocation(context)
    wrapper.budget(state.deadline)
    current = wrapper.finish(context, packages)
    require(gate._same(current, sealed_pack), "STALE_PACK")
    plan, inputs = load_policy(path, sha256, context)
    completion = gate._json(Path(completion_path), completion_sha256)
    live = "owner_policy" in plan
    require(set(completion) == ({"schema", "policy_sha256", "pack", "result"}
                              | ({"target"} if live else set()))
            and completion["schema"] == "costflow.full_setup_completion.v1", "COMPLETION_SCHEMA")
    require(completion["policy_sha256"] == sha256, "COMPLETION_POLICY")
    require(gate._same(completion["pack"], current), "PACK_BINDING")
    wrapper.bound(completion["result"])
    declared = plan["target"]
    if live:
        declared = completion["target"]
        require(isinstance(declared, dict) and set(declared) == {"unsigned", "signed"}, "TARGET_SCOPE")
        wrapper.content(declared["unsigned"])
        wrapper.bound(declared["signed"])
    target = {**declared, "result": completion["result"],
              "dependency": dependency({**plan, "target": declared}, current, sha256)}
    return {**plan, "target": target}, inputs


def command(args, work, log, deadline, diagnostics):
    """Use the retained process-tree owner and shared deadline, never a shell."""
    from scripts.cloud_velopack_fixture import child_environment

    with log.open("xb") as stream:
        code = wrapper.owned_command(args, work, child_environment(os.environ), stream,
                                     wrapper.budget(deadline, 120), diagnostics=diagnostics)
    diagnostics["exit_code"] = code  # Observed owned launcher exit, before later validation.
    require(code == 0, "TOOL_EXIT")
    require(log.stat().st_size <= inno.MAX_LOG, "TOOL_LOG_CAP")
    wrapper.budget(deadline)
    return log.read_text(encoding="utf-8", errors="strict")


def cleanup(work, filename, output, succeeded, *, published_directory="signed"):
    """Delete only this invocation's literal known temporary files, with manifest."""
    require(published_directory in {"signed", "unsigned"}, "CLEANUP_PUBLISHED_SCOPE")
    expected = {"installer/CostFlow-Full-Setup.iss", "dist_full/CostFlow-Setup.exe",
                "dist_full/costflow_ca.cer", "dist_full/InstallCert.ps1", "compiled/" + filename}
    for phase in ("unsigned-readback", "signed-readback", "final-readback"):
        expected.update(phase + "/tmp/" + name for name in
                        ("CostFlow-Setup.exe", "costflow_ca.cer", "InstallCert.ps1"))
    directories = {"installer", "dist_full", "compiled", "unsigned-readback", "unsigned-readback/tmp",
                   "signed-readback", "signed-readback/tmp", "final-readback", "final-readback/tmp"}
    paths = list(work.rglob("*"))
    require(not any(p.is_symlink() or p.is_junction() for p in (work, *paths)), "CLEANUP_LINK")
    require(all(p.relative_to(work).as_posix() in (directories if p.is_dir() else expected)
                for p in paths), "CLEANUP_SCOPE")
    rows = [{"path": str(p), **wrapper.identity(p)} for p in paths if p.is_file()]
    candidate = output / published_directory / filename
    if not succeeded and candidate.exists():
        rows.append({"path": str(candidate), **wrapper.identity(candidate)})
    wrapper.write_json(output / "cleanup-manifest.json", {"files": rows, "owned_root": str(work)})
    for row in rows:
        path = wrapper.bound(row)
        path.unlink()
    for path in sorted((p for p in paths if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        path.rmdir()
    work.rmdir()
    require(not work.exists() and (succeeded or not candidate.exists()), "CLEANUP_INCOMPLETE")


def complete_full_setup(context, packages, sealed_pack, plan_path, plan_sha256,
                        completion_path=None, completion_sha256=None, *, owner=None):
    """Continue a live signed inner pack, build unsigned outer, import exact signed outer.

    There is one target, one fresh output and no restoration from JSON receipts.
    Native signature verification is compulsory before and after publication.
    Tool pins are checked before creating output and again at every readback.
    """
    packages = Path(packages)
    from scripts.cloud_derived_package_owner import DerivedNativeOwner
    from scripts.cloud_wrapper_live_owner import PreparedNativeOwner

    live = type(owner) in (PreparedNativeOwner, DerivedNativeOwner)
    require(owner is None or live, "OWNER_TYPE")
    if live:
        require(owner.context is context and owner.full_policy ==
                {"path": str(plan_path), **wrapper.identity(Path(plan_path))}
                and completion_path is None and completion_sha256 is None, "OWNER_BINDING")
    def reload():
        if live and completion_path is None:
            require(gate._same(wrapper.finish(context, packages), sealed_pack), "STALE_PACK")
            return load_policy(plan_path, plan_sha256, context)
        return load_plan(plan_path, plan_sha256, context, packages, sealed_pack,
                         completion_path, completion_sha256)

    plan, inputs = reload()
    require(("owner_policy" in plan) == live, "OWNER_REQUIRED")
    require(sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_OS") == "Windows"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_RUN_ATTEMPT") == "1", "HOST")
    state = wrapper.invocation(context)
    deadline = state.deadline  # Never renew the completed pack's budget.
    output = Path(state.output) / "full-setup"
    require(not output.exists() and not output.is_symlink(), "REPLAY")
    output.mkdir()
    logs = output / "logs"
    logs.mkdir()
    work = Path(tempfile.mkdtemp(prefix="inno-owned-", dir=output))
    filename = f"CostFlow-Full-Setup-{plan['version']}.exe"
    diagnostics = {"schema": "costflow.full_setup_readback.v1", "succeeded": False,
                   "stage": "inner-signature", "temporary_cleanup_complete": False,
                   "full_setup_signature_import_verified": False,
                   "source": plan["source"], "version": plan["version"],
                   "invocation": state.id, "plan_sha256": plan_sha256,
                   "completion_sha256": completion_sha256, **FLAGS}
    primary_error = None
    try:
        wrapper.verify_signature(packages / wrapper.SETUP, "setup", plan, deadline=deadline,
                                 owned=True, diagnostics=diagnostics)
        staged = builder.stage_public_inputs(work, inputs["installer"], packages / wrapper.SETUP,
                                              inputs["ca"], inputs["install_script"])
        staged_rows = gate.inventory_rows(work)
        require(len(staged_rows) == 4, "STAGING_SCOPE")
        # Recheck source inputs and pack after copying, before the compiler sees them.
        reload()
        for source, target in ((inputs["installer"], staged), (inputs["ca"], work / "dist_full/costflow_ca.cer"),
                               (inputs["install_script"], work / "dist_full/InstallCert.ps1"),
                               (packages / wrapper.SETUP, work / "dist_full/CostFlow-Setup.exe")):
            require(wrapper.identity(source) == wrapper.identity(target), "STAGING_DRIFT")
        compiled = work / "compiled"
        compiled.mkdir()
        diagnostics["stage"] = "compile"
        iscc, extractor, lock = tools(plan)
        command(builder.compiler_arguments(iscc, plan["version"], compiled, staged), work,
                logs / "compile.log", deadline, diagnostics)
        wrapper.invocation(context)
        require({p.name for p in compiled.iterdir()} == {filename}, "COMPILED_SCOPE")
        unsigned = compiled / filename
        actual_unsigned = wrapper.identity(unsigned)
        require(live or actual_unsigned == plan["target"]["unsigned"], "UNSIGNED_BINDING")
        # Signing cannot silently change the staged Setup, root or scripts.
        for row in staged_rows:
            require(wrapper.identity(work / row["path"]) == {key: row[key] for key in ("bytes", "sha256")},
                    "STAGING_DRIFT")
        (output / "unsigned").mkdir()
        shutil.copyfile(unsigned, output / "unsigned" / filename)
        require(wrapper.identity(output / "unsigned" / filename) == actual_unsigned, "UNSIGNED_COPY")
        rows = [{"path": "tmp/" + name, **wrapper.identity(path)} for name, path in
                (("CostFlow-Setup.exe", packages / wrapper.SETUP), ("costflow_ca.cer", inputs["ca"]),
                 ("InstallCert.ps1", inputs["install_script"]))]
        counter = 0

        def extract(installer, phase):
            nonlocal counter
            wrapper.invocation(context)
            _, selected, current_lock = tools(plan)
            require(selected == extractor and gate._same(current_lock, lock), "TOOL_DRIFT")

            def run(tool, args):
                nonlocal counter
                counter += 1
                return command([str(tool), *args], work, logs / f"extract-{counter}.log", deadline, diagnostics)

            destination = work / (phase + "-readback")
            readback = inno.extract_known(extractor, lock, installer,
                {"schema": "costflow.inno_known_input.v1", "installer": wrapper.identity(installer), "files": rows},
                destination, run=run)
            proof = wrapper.full_setup_inputs(context, packages, sealed_pack, destination,
                                              inputs["ca"], inputs["install_script"])
            return {"extraction": readback, "nested": proof}

        diagnostics["stage"] = "unsigned-readback"
        extract(unsigned, "unsigned")
        if live:
            selected = owner.full_target(output / "unsigned" / filename, plan, sealed_pack)
            completion_path, completion_sha256 = wrapper.bound(selected), selected["sha256"]
            diagnostics.update(signing_performed=True, private_key_used=True)
            plan, inputs = reload()
            require(plan["target"]["unsigned"] == actual_unsigned, "UNSIGNED_BINDING")
            diagnostics["completion_sha256"] = completion_sha256
        diagnostics["stage"] = "outer-signature"
        target = plan["target"]
        verification_plan = {**plan, "stages": {"full_setup": target}}
        wrapper.verify_result(verification_plan, "full_setup")
        signed = wrapper.bound(target["signed"])
        wrapper.verify_signed_image(unsigned, signed)
        wrapper.verify_signature(signed, "full_setup", plan, deadline=deadline,
                                 owned=True, diagnostics=diagnostics)
        extract(signed, "signed")
        # The authenticated plan/inputs/results are re-read before public copying.
        reload()
        wrapper.verify_result(verification_plan, "full_setup")
        (output / "signed").mkdir()
        final = output / "signed" / filename
        with final.open("xb") as outgoing, signed.open("rb") as incoming:
            shutil.copyfileobj(incoming, outgoing)
        require(wrapper.identity(final) == {key: target["signed"][key] for key in ("bytes", "sha256")}, "FINAL_DRIFT")
        wrapper.verify_signed_image(unsigned, final)
        wrapper.verify_signature(final, "full_setup", plan, deadline=deadline,
                                 owned=True, diagnostics=diagnostics)
        diagnostics["stage"] = "final-readback"
        proof = extract(final, "final")
        reload()
        require(wrapper.identity(final) == wrapper.identity(signed), "FINAL_DRIFT")
        require(wrapper.identity(output / "unsigned" / filename) == target["unsigned"], "UNSIGNED_DRIFT")
        wrapper.budget(deadline)
        diagnostics.update(unsigned=target["unsigned"], signed=wrapper.identity(final),
                           dependency=target["dependency"], readback=proof, succeeded=True, stage="complete",
                           full_setup_signature_import_verified=True)
    except BaseException as error:
        primary_error = error
        state.cancelled = True
        diagnostics["failure_code"] = getattr(error, "code", "FULL_SETUP_REJECTED")
    finally:
        try:
            cleanup(work, filename, output, diagnostics["succeeded"])
            diagnostics["temporary_cleanup_complete"] = True
        except BaseException as error:
            diagnostics["succeeded"] = False
            state.cancelled = True
            diagnostics["cleanup_failure_code"] = getattr(error, "code", "FULL_SETUP_CLEANUP_REJECTED")
            if primary_error is None:
                primary_error = error
        wrapper.write_json(output / "diagnostics.json", diagnostics)
    if primary_error is not None:
        raise primary_error
    return diagnostics
