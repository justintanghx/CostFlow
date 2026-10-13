"""Disabled QA input wiring; preserve independently selected owner bytes only.

Prepare both inputs before the original challenge clock. After exact-run approval
delivery, cross-check the profile before acquisition or any native trust mutation.
No network, owner approval construction, tool-path rewriting or alternate IDs.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import os
import re
import stat
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

BRIDGE_BYTES = 69445
BRIDGE_SHA256 = "455ee0f25d9989d9e9d7f975b7056fd801c6e6ac46f5607ef31eb62ce2988f63"
INPUTS = {
    "current": ("CURRENT_INPUT_BASE64", "CURRENT_INPUT_SHA256",
                "costflow-completed-qa-approval/current-input.json"),
    "profile": ("DERIVED_PROFILE_BASE64", "DERIVED_PROFILE_SHA256",
                "costflow-derived-approval/profile.json"),
}
STAGE_PATH = ".github/workflows/cloud-derived-package-owner.disabled.yml"


def scratch(env, bridge, outer, owner):
    root = Path(env.get("RUNNER_TEMP", ""))
    outer.literal(root)
    bridge.require(not root.is_relative_to(owner.ROOT), "INPUT_LOCATION")
    return root


def selected(raw, sha, bridge):
    bridge.require(bridge.hex_value(sha) and bridge.digest(raw) == sha, "INPUT_HASH")
    return bridge.decode(raw)  # Existing 64 KiB cap, duplicate and nonfinite rejection.


def read(path, sha, bridge, outer, owner):
    outer.literal(path)
    owner.gate._ordinary(path)
    bridge.require(0 < path.stat().st_size <= bridge.BODY_CAP, "INPUT_SIZE")
    with path.open("rb") as stream:
        raw = stream.read(bridge.BODY_CAP + 1)
    return raw, selected(raw, sha, bridge)


def bindings(current, profile, env, bridge, owner):
    app = {"commit": env.get("EXPECTED_APPLICATION_COMMIT", ""),
           "tree": env.get("EXPECTED_APPLICATION_TREE", ""),
           "release_version": env.get("EXPECTED_APPLICATION_VERSION", "")}
    bridge.require(
        all(bridge.hex_value(app[k], 40) for k in ("commit", "tree"))
        and re.fullmatch(r"\d+\.\d+\.\d+(?:-rc\.[1-9][0-9]*)?", app["release_version"])
        and current.get("controller_source") == bridge.CONTROLLER
        and env.get("FROZEN_SOURCE_SHA") == bridge.CONTROLLER["commit"]
        and env.get("FROZEN_SOURCE_TREE") == bridge.CONTROLLER["tree"], "INPUT_SOURCE")
    binding = current.get("binding")
    bridge.require(type(binding) is dict and type(binding.get("source")) is dict
                   and all(binding["source"].get(k) == v for k, v in app.items()), "INPUT_SOURCE")
    owner.check_policy(profile)  # Existing authority/source/code/tool checks, never repair.
    bridge.require(profile["source"] == binding["source"]
                   and {k: profile["implementation"][k] for k in ("commit", "tree")}
                   == bridge.CONTROLLER, "PROFILE_SOURCE")
    stage = profile["stage"]
    bridge.require(stage == {
        "repository": bridge.REPOSITORY, "workflow_path": STAGE_PATH,
        "commit": env.get("DERIVED_OWNER_STAGE_SHA", ""),
        "tree": env.get("DERIVED_OWNER_STAGE_TREE", ""),
        "ref": env.get("DERIVED_OWNER_STAGE_REF", ""),
        "workflow_sha256": env.get("DERIVED_OWNER_WORKFLOW_SHA256", ""),
    }, "OWNER_STAGE")
    signing = profile["root_signing"]
    bridge.require(signing["commit"] == binding.get("signing_commit")
                   and signing["tree"] == binding.get("signing_tree")
                   and signing["ref"] == "refs/tags/" + binding.get("signing_tag", "")
                   and signing["workflow_path"] == ".github/workflows/cloud-signing-fixed.yml",
                   "ROOT_SOURCE")
    bridge.require(all(bridge.numeric(env.get(k, "")) for k in
                       ("DERIVED_OWNER_RUN_ID", "DERIVED_ARTIFACT_ID"))
                   and bridge.hex_value(env.get("DERIVED_ARTIFACT_SHA256", ""))
                   and env.get("DERIVED_OWNER_RUN_ID") != env.get("GITHUB_RUN_ID"),
                   "OWNER_ARTIFACT")
    return app


def validate_files(env, bridge, modules, owner):
    _, qa, _, outer = modules
    root = scratch(env, bridge, outer, owner)
    values = {}
    for name, (_, sha_name, relative) in INPUTS.items():
        _, values[name] = read(root / relative, env.get(sha_name, ""), bridge, outer, owner)
    app = bindings(values["current"], values["profile"], env, bridge, owner)
    try:
        qa.current_source_payload_input(root / INPUTS["current"][2],
                                        env["CURRENT_INPUT_SHA256"], bridge.CONTROLLER, app)
    except (RuntimeError, ValueError, OSError):
        raise bridge.Rejected("CURRENT_INPUT_POLICY") from None
    path = root / INPUTS["profile"][2]
    owner.policy({"path": str(path), "bytes": path.stat().st_size,
                  "sha256": env["DERIVED_PROFILE_SHA256"]})
    return values


def prepare(env, bridge, modules, owner):
    outer = modules[3]
    root = scratch(env, bridge, outer, owner)
    bridge.require(not env.get("COSTFLOW_QA_CHALLENGE_STARTED_UTC"), "INPUT_ORDER")
    bodies, values = {}, {}
    # Precheck both destinations and both external selections before the first write.
    for name, (body_name, sha_name, relative) in INPUTS.items():
        path = root / relative
        outer.literal(path)
        bridge.require(not path.exists(), "INPUT_REPLAY")
        body = env.get(body_name, "")
        bridge.require(isinstance(body, str) and 0 < len(body)
                       <= 4 * ((bridge.BODY_CAP + 2) // 3), "INPUT_BASE64_SIZE")
        try:
            raw = base64.b64decode(body, validate=True)
        except (ValueError, UnicodeError):
            raise bridge.Rejected("INPUT_BASE64") from None
        values[name] = selected(raw, env.get(sha_name, ""), bridge)
        bodies[name] = raw
    bindings(values["current"], values["profile"], env, bridge, owner)
    for name, (_, sha_name, relative) in INPUTS.items():
        path = root / relative
        bridge.exclusive(path, bodies[name], outer)
        raw, _ = read(path, env[sha_name], bridge, outer, owner)
        bridge.require(raw == bodies[name], "INPUT_WRITE_HASH")
    validate_files(env, bridge, modules, owner)


def verify(env, bridge, modules, owner):
    # Tighten to the retained clocks; approval delivery never earns a fresh window.
    now = datetime.now(UTC)
    batch = bridge.utc(env.get("BATCH_STARTED_UTC"))
    challenge = bridge.utc(env.get("COSTFLOW_QA_CHALLENGE_STARTED_UTC"))
    remaining = min((challenge + timedelta(seconds=bridge.WINDOW_SECONDS) - now).total_seconds(),
                    (batch + timedelta(seconds=bridge.WORK_SECONDS) - now).total_seconds())
    bridge.require(batch <= challenge <= now and 0 < remaining <= bridge.WINDOW_SECONDS,
                   "INPUT_CLOCK")
    deadline = time.monotonic() + remaining
    values = validate_files(env, bridge, modules, owner)
    http, _, _, outer = modules
    root = scratch(env, bridge, outer, owner)
    _, approval = read(root / "costflow-derived-qa-approval/approval.json",
                       env.get("COSTFLOW_QA_TRUST_APPROVAL_SHA256", ""), bridge, outer, owner)
    bridge.require(approval.get("profile_sha256") == env["DERIVED_PROFILE_SHA256"]
                   and approval.get("source") == values["profile"]["source"]
                   and approval.get("implementation") == values["profile"]["implementation"],
                   "QA_PROFILE")
    # Existing exact QA run/account and scope check is read-only, before native trust.
    http.payload_qa_host(bridge.CONTROLLER, env, True)
    bridge.limit(deadline, time.monotonic)


def load_bridge(path):
    # Size/hash are independently pinned source constants, never caller values.
    if (not path.is_absolute() or ".." in path.parts
            or any(p.is_symlink() or p.is_junction() for p in (path, *path.parents))):
        raise ValueError
    def identity(value):
        # Windows path ctime is creation time; handle ctime is metadata change time.
        stamp = value.st_birthtime_ns if os.name == 'nt' else value.st_ctime_ns
        return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, stamp)
    def snapshot(value):
        return identity(value) + (value.st_ctime_ns,)
    before = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode) or before.st_size != BRIDGE_BYTES:
        raise ValueError
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or identity(opened) != identity(before):
            raise ValueError
        raw = stream.read(BRIDGE_BYTES + 1)
        if snapshot(os.fstat(stream.fileno())) != snapshot(opened):
            raise ValueError
    after = path.stat(follow_symlinks=False)
    if (any(p.is_symlink() or p.is_junction() for p in (path, *path.parents))
            or snapshot(after) != snapshot(before) or identity(after) != identity(opened)
            or len(raw) != BRIDGE_BYTES or hashlib.sha256(raw).hexdigest() != BRIDGE_SHA256):
        raise ValueError
    spec = importlib.util.spec_from_file_location("accepted_qa_bridge", path)
    bridge = importlib.util.module_from_spec(spec)
    # Execute only the bounded bytes just verified, never reopen source for import.
    exec(compile(raw, str(path), "exec"), bridge.__dict__)
    return bridge


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("prepare", "verify"))
    parser.add_argument("--controller-root", type=Path, required=True)
    parser.add_argument("--bridge", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    options = parser.parse_args(argv)
    if not options.apply:
        print("QA input delivery disabled", file=sys.stderr)
        return 2
    stage = "bridge"
    bridge = None
    try:
        bridge = load_bridge(options.bridge)
        stage = "controller"
        modules = bridge.load_modules(options.controller_root)
        from scripts import cloud_derived_package_owner as owner

        stage = options.mode
        (prepare if options.mode == "prepare" else verify)(os.environ, bridge, modules, owner)
        print('{"input_delivery_completed":true,"native_acceptance":false}')
        return 0
    except Exception as error:
        code = (str(error) if bridge is not None and isinstance(error, bridge.Rejected)
                else getattr(error, "code", "REJECTED"))
        if not isinstance(code, str) or re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code) is None:
            code = "REJECTED"
        # Only fixed codes; never external bytes, tool paths, identities or env values.
        print(f"QA input delivery rejected: stage={stage} code={code}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
