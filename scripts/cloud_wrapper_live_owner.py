"""Disabled live orchestration of the existing approved native wrapper owner.

The selector supplies already approved, authenticated preparation inputs, never
an asserted success receipt. Fresh request bytes must be in the original approved
transport. No credentials are read here and no arbitrary command/target is admitted.
The checked-in native policy rejects construction before selection or execution.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from scripts import cloud_wrapper_checkpoint as wrapper
from scripts import cloud_wrapper_signing as native
from scripts import release_signing_preflight as gate

MODULE = "scripts/cloud_wrapper_live_owner.py"
BOOTSTRAP = "scripts/Invoke-LivePreparedOwner.ps1"
CODE = {MODULE, native.MODULE, native.ENGINE, BOOTSTRAP}
ROLES = ("stub", "setup", "full_setup")


def require(condition, code):
    wrapper.require(condition, "LIVE_OWNER_" + code)


def policy(descriptor):
    path = wrapper.bound(descriptor)
    require(path == wrapper.ROOT / native.POLICY, "POLICY_PATH")
    value = gate._json(path, descriptor["sha256"])
    native.check_policy(value)  # Existing signing/key-handoff authority, still false.
    return value


def implementation(descriptor):
    """Closed profile locations only; no caller-supplied checker or signing target."""
    from scripts import cloud_derived_package_owner as derived

    path = Path(descriptor.get("path", ""))
    if path == wrapper.ROOT / derived.POLICY:
        return derived
    temporary = os.environ.get("RUNNER_TEMP")
    if temporary and path == Path(temporary) / "costflow-derived-approval/profile.json":
        require(path == derived.activation_profile_path(), "PROFILE_LOCATION")
        return derived
    return sys.modules[__name__]


class PreparedNativeOwner:
    """One invocation, three closed roles, one immutable approval per role.

    select(request_descriptor) -> {intake, approval, context, artifact}.
    All descriptors and artifact bytes are checked by the existing approval
    adapter; selection does not authenticate GitHub snapshots or grant authority.
    """
    def __init__(self, owner_policy, full_policy, select):
        self.policy_descriptor = json.loads(json.dumps(owner_policy))
        self.policy = policy(self.policy_descriptor)
        self.full_policy = json.loads(json.dumps(full_policy))
        wrapper.bound(self.full_policy)
        require(callable(select), "SELECTOR")
        self.select = select
        self.context = None
        self.used = set()
        self.readback = None
        self.completion = None

    def bind(self, context):
        from scripts import cloud_full_setup as full

        require(self.context is None and not self.used, "REPLAY")
        state = wrapper.invocation(context)
        require(not state.started and not state.accepted and not state.completed, "PHASE")
        require(context["plan_value"].get("owner_policy") == self.policy_descriptor, "POLICY")
        require({key: context["plan_value"]["source"][key] for key in self.policy["source"]}
                == self.policy["source"], "SOURCE")
        full.load_policy(self.full_policy["path"], self.full_policy["sha256"], context)
        self.context = context

    def check(self):
        from scripts import cloud_full_setup as full

        require(self.context is not None, "UNBOUND")
        state = wrapper.invocation(self.context)
        require(gate._same(policy(self.policy_descriptor), self.policy), "POLICY_DRIFT")
        current = wrapper.load_plan(self.context["plan"]["path"], self.context["plan"]["sha256"],
            Path(self.context["payload"]), self.context["version"], self.context["inventory"])
        require(gate._same(current, self.context["plan_value"]), "PLAN_DRIFT")
        full.load_policy(self.full_policy["path"], self.full_policy["sha256"], self.context)
        return state

    def wrapper_target(self, role, target):
        state = self.check()
        require(role in ("stub", "setup") and role in state.started
                and role not in state.accepted and not state.completed, "PHASE")
        info = wrapper.stage_input(self.context, target, role)
        return self._run(role, target, info["dependency"], {
            "parent": self.context["plan_value"]["parent_handoff"],
            "predecessor_event_sha256": info["dependency_sha256"],
        })

    def full_target(self, target, plan, sealed):
        from scripts import cloud_full_setup as full

        state = self.check()
        require(state.completed and set(state.accepted) == {"stub", "setup"}, "PHASE")
        packages = Path(state.output) / "packages"
        require(gate._same(wrapper.finish(self.context, packages), sealed), "STALE_PACK")
        require(plan.get("owner_policy") == self.policy_descriptor
                and gate._same(plan["source"], self.context["plan_value"]["source"]), "FULL_POLICY")
        expected = Path(state.output) / "full-setup" / "unsigned" / native.target(self.policy, "full_setup")
        require(target == expected, "TARGET_SCOPE")
        target_plan = {**plan, "target": {**plan["target"], "unsigned": wrapper.identity(target)}}
        dependency = full.dependency(target_plan, sealed, self.full_policy["sha256"])
        stage = self._run("full_setup", target, dependency, {
            "full_policy_sha256": self.full_policy["sha256"], "pack": sealed,
        })
        directory = Path(stage["result"]["path"]).parent
        path = directory / "staged-completion.json"
        wrapper.write_json(path, {"schema": "costflow.full_setup_completion.v1",
            "policy_sha256": self.full_policy["sha256"], "pack": sealed,
            "target": {"unsigned": stage["unsigned"], "signed": stage["signed"]},
            "result": stage["result"]})
        return {"path": str(path), **wrapper.identity(path)}

    def __call__(self, sealed):
        from scripts import cloud_full_setup as full

        state = self.check()
        require(self.completion is None and "full_setup" not in self.used, "REPLAY")
        packages = Path(state.output) / "packages"
        require(gate._same(wrapper.finish(self.context, packages), sealed), "STALE_PACK")
        try:
            readback = full.complete_full_setup(self.context, packages, sealed,
                self.full_policy["path"], self.full_policy["sha256"], owner=self)
            require(readback["succeeded"] is True
                    and readback["temporary_cleanup_complete"] is True
                    and readback["full_setup_signature_import_verified"] is True, "FULL_CLEANUP")
            # This final descriptor is published only after the actual assembly
            # controller's signature/readback and literal temporary cleanup.
            staged = Path(state.output) / "owner-results/full_setup/staged-completion.json"
            value = gate._json(staged, readback["completion_sha256"])
            full.load_plan(self.full_policy["path"], self.full_policy["sha256"],
                self.context, packages, sealed, staged, readback["completion_sha256"])
            final = Path(state.output) / "owner-results/completion.json"
            wrapper.write_json(final, value)
            self.readback = readback
            self.completion = {"path": str(final), **wrapper.identity(final)}
            return json.loads(json.dumps(self.completion))
        except BaseException:
            state.cancelled = True
            raise

    def _selection(self, descriptor, role, target):
        selected = self.select(json.loads(json.dumps(descriptor)))
        require(isinstance(selected, dict)
                and set(selected) == {"intake", "approval", "context", "artifact"}, "SELECTION")
        root = Path(selected["intake"])
        native.directory(root)
        approval_path = wrapper.bound(selected["approval"])
        approval = gate._json(approval_path, selected["approval"]["sha256"])
        context_path = wrapper.bound(selected["context"])
        context = gate._json(context_path, selected["context"]["sha256"])
        manifest = gate._json(root / "unsigned.json", approval["manifest_sha256"])
        native.verify_approval(self.policy, manifest, approval, selected["approval"]["sha256"],
                               root, context, claim=None)
        require(manifest["role"] == role and manifest["sign_targets"] == [target.name], "ROLE")
        require(wrapper.identity(root / "payload" / target.name) == wrapper.identity(target)
                == {key: manifest["files"][0][key] for key in ("bytes", "sha256")}, "UNSIGNED")
        # Equality of dependency bytes (not a recomposed lookalike) binds this
        # invocation/event/pack into the existing immutable approval/transport.
        request = wrapper.bound(descriptor)
        require(wrapper.identity(root / "dependency") == wrapper.identity(request)
                and (root / "dependency").read_bytes() == request.read_bytes(), "REQUEST")
        artifact = gate._json(root / "evidence/artifact.json", approval["metadata_sha256"]["artifact.json"])
        require(gate._same(selected["artifact"], artifact), "ARTIFACT")
        require(gate._same({k: approval["verification_tools"][k] for k in ("pwsh", "signtool")},
                          self.context["plan_value"]["verification_tools"]), "TOOLS")
        return selected, root, approval, context, manifest

    def _invoke(self, selected, root, approval, manifest, output, diagnostics):
        require(sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS") == "true"
                and os.environ.get("RUNNER_OS") == "Windows"
                and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
                and os.environ.get("GITHUB_RUN_ATTEMPT") == "1", "HOST")
        # Never inspect/copy credentials. Only the existing PS owner's process
        # inherits its separately authorized environment. Public children inside
        # that owner retain their existing strict environment whitelist.
        marker = "FROZEN_UNSIGNED_MANIFEST_SHA256"
        previous = os.environ.get(marker)
        os.environ[marker] = approval["manifest_sha256"]
        try:
            args = [str(wrapper.bound(approval["verification_tools"]["pwsh"])),
                "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(wrapper.ROOT / BOOTSTRAP),
                "-StartToken", self.check().id, "-Version", self.policy["source"]["release_version"],
                "-Approval", selected["approval"]["path"],
                "-ApprovalSha256", selected["approval"]["sha256"],
                "-PolicySha256", self.policy_descriptor["sha256"], "-InputRoot", str(root),
                "-OutputRoot", str(output)]
            self._process(args, self.check().id, diagnostics)
        finally:
            if previous is None:
                os.environ.pop(marker, None)
            else:
                os.environ[marker] = previous

    def _process(self, args, token, diagnostics):
        # Launch only the pinned PS barrier/owner. No Python launcher inherits
        # the owner environment. The native process cannot enter the signing
        # script until its retained Job handle owns it and every child.
        deadline = min(self.check().deadline, time.monotonic() + 180)
        job = wrapper.WindowsJob()
        process = None
        diagnostics["tree_cleanup_complete"] = False
        try:
            process = subprocess.Popen(args, cwd=wrapper.ROOT, stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            job.assign(process)
            process.stdin.write((token + "\n").encode("ascii"))
            process.stdin.close()
            while process.poll() is None:
                wrapper.budget(deadline)
                time.sleep(0.01)
            require(process.returncode == 0, "OWNER_EXIT")
            wrapper.budget(deadline)
        finally:
            try:
                job.close()
            finally:
                if process is not None:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=3)
            diagnostics["tree_cleanup_complete"] = True

    def _observed(self, selected, root, approval, context, manifest, output):
        native.verify_approval(self.policy, manifest, approval, selected["approval"]["sha256"],
                               root, context, claim=False)
        native.directory(output)
        name = manifest["sign_targets"][0]
        expected = {"context.json", "payload", "readback.json", "result.json", "wrapper-result.json"}
        require({p.name for p in output.iterdir()} == expected, "OUTPUT_SCOPE")
        native.directory(output / "payload")
        require({p.name for p in (output / "payload").iterdir()} == {name}, "OUTPUT_TARGET")
        rows = {p: wrapper.identity(output / p) for p in
                ("context.json", "readback.json", "result.json", "wrapper-result.json", "payload/" + name)}
        require(gate._same(gate._json(output / "context.json", rows["context.json"]["sha256"]), context),
                "CONTEXT")
        readback = gate._json(output / "readback.json", rows["readback.json"]["sha256"])
        result = gate._json(output / "result.json", rows["result.json"]["sha256"])
        native.verify_readback(self.policy, readback, output / "payload", manifest, approval["manifest_sha256"])
        gate.verify_publication_result(self.policy, manifest, approval["manifest_sha256"], result,
            selected["approval"]["sha256"], rows["readback.json"]["sha256"])
        exported = gate._json(output / "wrapper-result.json", rows["wrapper-result.json"]["sha256"])
        require(gate._same(exported, {"schema": "costflow.wrapper_signed_result.v1", "source": self.policy["source"],
            "role": manifest["role"], "unsigned": wrapper.identity(root / "payload" / name),
            "signed": rows["payload/" + name], "dependency": manifest["dependency"],
            "cleanup": result["cleanup"], "native_codes": result["native_codes"],
            "succeeded": True, "release_qualified": False, "promotion_allowed": False}), "EXPORT")
        terminal = Path(approval["replay_root"]) / f"wrapper-{manifest['build']['artifact_id']}-{manifest['role']}.export"
        gate._ordinary(terminal)
        require(terminal.read_bytes() == selected["approval"]["sha256"].encode("ascii"), "EXPORT_CLAIM")
        return rows, exported

    def _run(self, role, target, dependency, predecessor):
        state = self.check()
        require(role in ROLES and role not in self.used, "REPLAY")
        self.used.add(role)  # Failure consumes this role; no repair/retry path.
        try:
            target = Path(target)
            require(target.name == native.target(self.policy, role), "TARGET_SCOPE")
            before = wrapper.identity(target)
            scratch = Path(os.environ.get("RUNNER_TEMP", ""))
            native.directory(scratch)
            output = scratch / "costflow-prepared-signing"
            require(not output.exists() and not output.is_symlink(), "OUTPUT_EXISTS")
            native.directory(Path(state.output))
            parent = Path(state.output) / "owner-results"
            if parent.exists() or parent.is_symlink():
                native.directory(parent)
            directory = parent / role
            directory.mkdir(parents=True)
            native.directory(directory)
            request = directory / "request.json"
            wrapper.write_json(request, {"schema": "costflow.live_wrapper_request.v1", "invocation": state.id,
                "role": role, "source": self.context["plan_value"]["source"],
                "policy_sha256": self.context["plan"]["sha256"],
                "owner_policy_sha256": self.policy_descriptor["sha256"], "unsigned": before,
                "dependency": dependency, "predecessor": predecessor, "deadline": state.deadline})
            descriptor = {"path": str(request), **wrapper.identity(request)}
            selected, root, approval, context, manifest = self._selection(descriptor, role, target)
            diagnostics = {}
            self._invoke(selected, root, approval, manifest, output, diagnostics)
            require(diagnostics.get("tree_cleanup_complete") is True, "OWNER_CLEANUP")
            rows, exported = self._observed(selected, root, approval, context, manifest, output)
            signed = output / "payload" / target.name
            wrapper.verify_signed_image(target, signed)
            wrapper.verify_signature(signed, role, self.context["plan_value"], deadline=state.deadline,
                                     owned=True, diagnostics=diagnostics)
            require(diagnostics.get("tree_cleanup_complete") is True, "VERIFIER_CLEANUP")
            # Revalidate approved inputs, actual outputs, source and request after verification.
            require(self._observed(selected, root, approval, context, manifest, output)[0] == rows, "OUTPUT_DRIFT")
            self.check()
            require(wrapper.identity(target) == before and wrapper.identity(request) ==
                    {key: descriptor[key] for key in ("bytes", "sha256")}, "INPUT_DRIFT")
            archive = directory / "native"
            archive.mkdir()
            (archive / "payload").mkdir()
            for name, identity in rows.items():
                destination = archive / name
                with destination.open("xb") as outgoing, (output / name).open("rb") as incoming:
                    shutil.copyfileobj(incoming, outgoing)
                require(wrapper.identity(destination) == identity, "ARCHIVE_DRIFT")
            # Keep original native receipts unchanged. The consumer receipt binds
            # the verified first-stage source (including Python/lock fields) and
            # original stage dependency; fresh request approval was proved above.
            result = directory / "result.json"
            wrapper.write_json(result, {**exported, "source": self.context["plan_value"]["source"],
                                         "dependency": dependency})
            stage = {"unsigned": before, "signed": {"path": str(archive / "payload" / target.name),
                        **exported["signed"]}, "result": {"path": str(result), **wrapper.identity(result)},
                     "dependency": dependency}
            wrapper.verify_result({"source": self.context["plan_value"]["source"], "stages": {role: stage}}, role)
            # Fixed native output slot may be reused for the next closed role only
            # after observed owner/verifier cleanup, exact readback and archival.
            require(self._observed(selected, root, approval, context, manifest, output)[0] == rows, "OUTPUT_DRIFT")
            for name, identity in rows.items():
                require(wrapper.identity(output / name) == identity, "CLEANUP_DRIFT")
            for name in rows:
                (output / name).unlink()
            (output / "payload").rmdir()
            output.rmdir()
            require(not output.exists(), "OUTPUT_CLEANUP")
            self.check()
            return stage
        except BaseException:
            state.cancelled = True
            raise
