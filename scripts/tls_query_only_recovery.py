"""Optional fixed query-only recovery; default is a credential/network-free plan."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

REPOSITORY = "https://github.com/justintanghx/CostFlow.git"
SOURCE_COMMIT = "d16aaa8dc247787aca92bbd1a87cdd99fbd91fe7"
SOURCE_TREE = "6c7b80d52d4be4df9b4b064eeb489c351c33def2"
SOURCE_ROOT = Path("/workspace/CostFlow-TLS-Recovery-d16aaa8d")
SDK_ROOT = Path("/workspace/CostFlow-TLS-Query-SDK-d16aaa8d")
QUERY_ACTIVATION = Path("/workspace/.costflow-tls-query-only-v1.activation.json")
TEMPLATE_COMMIT = "e33a1f6b29785859002e9fe454ba92bf622e38ee"
TEMPLATE_PATH = "deployment/server-reference/tls-diagnostic-v1.activation.recovery.template.json"
TEMPLATE_HASH = "4e54663f77e6149e0d0e000b5f4f7c6272f7c8f17fcf446f515dbdc35b4a7de7"
ACCEPTED_HEAD = "88536c99b77081a5ecfc31cf6f044bca1f525766"
OPERATION_HASH = "794292dd8b49611163956d03c8d0f8a419270f4d8ab36ed094c10bd8d2e9d85d"
READ_ACTIONS = frozenset({"DescribeCommands", "DescribeInvocationTasks"})
CODES = frozenset({"QueryOnlyMutationDenied", "RecoveryPathRejected", "SetupOutputRejected",
                   "RecoverySetupFailed", "RecoverySourceRejected", "RecoveryLockRejected",
                   "RecoveryTemplateRejected", "RecoverySDKRejected", "RecoverySDKWorkerFailed",
                   "RecoveryActivationWriteFailed", "RecoveryActivationRejected", "CanonicalBootstrapPythonRequired",
                   "RecoveryOperationRejected", "RecoveryCustodyRewind", "UnknownSubmissionBlocked",
                   "RecoveryCustodyChanged", "ClockUntrusted", "SDKLockRejected", "TLSActivationRejected",
                   "TLSSourceBindingRejected"})
LOCKS = {"tencent-readonly-sdk.txt": "8e1bbb6b092321d87c4905add37a539644af72398a277c6a9f9176d0678b24a9",
         "tencent-tat-readonly-sdk.txt": "70a170d59650e652c3ef971f32ab6da601f46749989ea212e70071525faadac2"}


def blocked(*_args, **_kwargs):
    raise RuntimeError("QueryOnlyMutationDenied")


def checked_path(path):
    if not path.is_absolute() or any(p.is_symlink() for p in (path, *path.parents)):
        raise RuntimeError("RecoveryPathRejected")
    if path.exists() and (path.stat().st_uid != os.geteuid() or path.stat().st_mode & 0o022):
        raise RuntimeError("RecoveryPathRejected")


def setup_environment():
    # Skip secret-valued keys before accessing their values; never log the environment.
    return {key: os.environ[key] for key in os.environ
            if not any(word in key.upper() for word in ("SECRET", "TOKEN", "PASSWORD", "CREDENTIAL"))}


def setup_run(args):
    try:
        result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=setup_environment(), timeout=120, check=True)
        if len(result.stdout) > 1024 * 1024:
            raise RuntimeError("SetupOutputRejected")
        return result.stdout
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("RecoverySetupFailed") from None


def source_git(*args):
    return setup_run(["git", "--no-optional-locks", "--no-replace-objects", "-c", "core.hooksPath=" + os.devnull,
                      "-C", str(SOURCE_ROOT), *args])


def prepare_source():
    checked_path(SOURCE_ROOT)
    created = not SOURCE_ROOT.exists()
    if created:
        SOURCE_ROOT.mkdir(mode=0o700)  # Exclusive directory creation; preserve a racing/partial path.
        setup_run(["git", "-c", "core.hooksPath=" + os.devnull, "init", "--quiet", str(SOURCE_ROOT)])
        source_git("remote", "add", "origin", REPOSITORY)
        source_git("fetch", "--no-tags", "--no-recurse-submodules", "--depth", "1", "--no-write-fetch-head",
                   "origin", SOURCE_COMMIT, TEMPLATE_COMMIT)
        source_git("checkout", "--detach", SOURCE_COMMIT)
    for args, value in ((["rev-parse", "--show-toplevel"], str(SOURCE_ROOT)),
                        (["rev-parse", "HEAD"], SOURCE_COMMIT), (["rev-parse", "HEAD^{tree}"], SOURCE_TREE),
                        (["branch", "--show-current"], ""), (["status", "--porcelain=v1", "--untracked-files=all"], ""),
                        (["remote", "get-url", "origin"], REPOSITORY),
                        (["remote", "get-url", "--push", "origin"], REPOSITORY)):
        if source_git(*args).decode().strip() != value:
            raise RuntimeError("RecoverySourceRejected")
    for name, expected in LOCKS.items():
        if hashlib.sha256((SOURCE_ROOT / "requirements" / name).read_bytes()).hexdigest() != expected:
            raise RuntimeError("RecoveryLockRejected")
    # An existing partial checkout is never fetched/repaired silently.
    raw = source_git("show", TEMPLATE_COMMIT + ":" + TEMPLATE_PATH)
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH:
        raise RuntimeError("RecoveryTemplateRejected")
    return raw, created


def prepare_sdk():
    checked_path(SDK_ROOT)
    created = not SDK_ROOT.exists()
    python = SDK_ROOT / "bin/python"
    if created:
        SDK_ROOT.mkdir(mode=0o700)
        setup_run([sys.executable, "-I", "-B", "-m", "venv", str(SDK_ROOT)])
        setup_run([str(python), "-I", "-B", "-m", "pip", "--isolated", "install", "--require-hashes",
                   "--only-binary=:all:", "--no-cache-dir", "--retries", "0", "-r",
                   str(SOURCE_ROOT / "requirements/tencent-tat-readonly-sdk.txt")])
    probe = ("import importlib.util,sys; from pathlib import Path; "
             "assert sys.version_info[:3]==(3,13,7); "
             "assert Path(sys.prefix)==Path(" + repr(str(SDK_ROOT)) + "); "
             "s=importlib.util.spec_from_file_location('query_sdk_check'," + repr(str(SOURCE_ROOT / "scripts/tls_diagnostic_cli_v1.py")) + "); "
             "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); m.engine.sdk_models(); print('SDKVerified')")
    if setup_run([str(python), "-I", "-B", "-c", probe]).strip() != b"SDKVerified":
        raise RuntimeError("RecoverySDKRejected")
    return created


def load_cli():
    spec = importlib.util.spec_from_file_location("costflow_recovered_query_cli", SOURCE_ROOT / "scripts/tls_diagnostic_cli_v1.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    cli.ACTIVATION = QUERY_ACTIVATION  # Never open/create the accepted live activation.
    return cli


def query_guards(engine):
    class ReadGit(engine.NativeGit):
        def _process(self, args, **kwargs):
            args = tuple(args)
            def sha(value):
                return type(value) is str and re.fullmatch(r"[0-9a-f]{40}", value) is not None
            allowed = args in {("remote", "get-url", "origin"), ("remote", "get-url", "--push", "origin")}
            allowed |= args == ("ls-remote", "--symref", "--refs", "origin", self.ref)
            allowed |= (len(args) == 7 and args[:6] == ("fetch", "--no-tags", "--no-recurse-submodules",
                                                      "--no-write-fetch-head", "--refmap=", "origin") and sha(args[6]))
            allowed |= (len(args) == 3 and args[0] == "cat-file" and args[1] in {"-p", "-s", "blob"} and sha(args[2]))
            allowed |= (len(args) == 3 and args[:2] == ("cat-file", "-e")
                        and re.fullmatch(r"[0-9a-f]{40}(\^\{commit\})?", args[2]) is not None)
            allowed |= (len(args) == 3 and args[:2] == ("ls-tree", "-z") and sha(args[2]))
            allowed |= (len(args) == 4 and args[:3] == ("merge-base", "--is-ancestor", ACCEPTED_HEAD) and sha(args[3]))
            if not allowed or kwargs.get("network") == "push":
                blocked()
            return super()._process(args, **kwargs)

        update_ref = child = blocked

    class ReadCustody(engine.custody.Custody):
        reserve = prepare_invoke = invoke_plan = record_invocation = finish = _write = blocked

    class ReadProtocol(engine.report.Protocol):
        def expect(self, action, payload):
            if action not in READ_ACTIONS:
                blocked()
            return super().expect(action, payload)

        def guard(self, prepared, options):
            if prepared.headers.get("X-TC-Action") not in READ_ACTIONS:
                blocked()
            return super().guard(prepared, options)

    return ReadGit, ReadCustody, ReadProtocol


def query_activation(cli, expected):
    checked_path(QUERY_ACTIVATION)
    created = False
    if not QUERY_ACTIVATION.exists():
        raw = json.dumps(expected, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode() + b"\n"
        fd = os.open(QUERY_ACTIVATION, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            if os.write(fd, raw) != len(raw):
                raise RuntimeError("RecoveryActivationWriteFailed")
            os.fsync(fd)
        finally:
            os.close(fd)
        directory_fd = os.open(QUERY_ACTIVATION.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        created = True
    # Existing owner/mode/link/schema/source/binding mismatches stop without rewriting.
    if cli.activation() != expected:
        raise RuntimeError("RecoveryActivationRejected")
    return created


def recover_query_only():
    if sys.version_info[:3] != (3, 13, 7):
        raise RuntimeError("CanonicalBootstrapPythonRequired")
    raw, source_created = prepare_source()
    sdk_created = prepare_sdk()
    if Path(sys.prefix) != SDK_ROOT:
        # Existing injection stays with the query process, never the setup children.
        result = subprocess.run([str(SDK_ROOT / "bin/python"), "-I", "-B", str(Path(__file__).resolve()),
                                 "--recover-query-only"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=100, check=False)
        if len(result.stdout) > 32768:
            raise RuntimeError("RecoverySDKWorkerFailed")
        value = json.loads(result.stdout)
        value.update(source_created=source_created, sdk_created=sdk_created)
        return value
    cli = load_cli()
    e, c = cli.engine, cli.contract
    if c.OPERATION_SHA256 != OPERATION_HASH:
        raise RuntimeError("RecoveryOperationRejected")
    expected = c.retained.strict_json(raw)
    if expected["enabled"] is not False or expected["source_commit"] != SOURCE_COMMIT or expected["source_tree"] != SOURCE_TREE:
        raise RuntimeError("RecoveryTemplateRejected")
    expected["enabled"] = True
    expected["owner_approval_reference"] += ":explicit_query_only_entry"
    ReadGit, ReadCustody, ReadProtocol = query_guards(e)
    deadline = time.monotonic() + e.report.PROCESS_SECONDS
    with e.report.process_deadline(deadline=deadline):
        store = ReadGit(deadline=deadline, authorized=True, scope=c.SCOPE)
        store.refresh(fetch=True)
        owner = ReadCustody(store, epoch=expected["installation_epoch"], anchor_sha=expected["anchor_sha"], scope=c.SCOPE)
        before = owner.snapshot()
        if store.git("merge-base", "--is-ancestor", ACCEPTED_HEAD, before.sha, check=False) != 0:
            raise RuntimeError("RecoveryCustodyRewind")
        if before.record["invocation_id"] is None:
            raise RuntimeError("UnknownSubmissionBlocked")
        clock = e.KernelClock()
        e.custody.checked_time(clock.sample(), before.record["updated_at"])
        activation_created = query_activation(cli, expected)
        models = e.sdk_models()
        protocol = ReadProtocol(binding=c.REPORT, deadline=deadline)
        secrets = e.credentials()
        client = e.report.make_client(*secrets, protocol)
        client.InvokeCommand = blocked
        try:
            result = e.run_fixed_report(owner, client, models, protocol, clock,
                                        query_only=True, secrets=secrets, package=c.REPORT)
        finally:
            client.request.conn._session.close()
        store.refresh()
        after = owner.snapshot()
        if after != before:
            raise RuntimeError("RecoveryCustodyChanged")
        result.update(entry="query-only-recovery", remote_written=False, invoke_enabled=False,
                      observed_sha=after.sha, query_activation_created=activation_created,
                      source_created=source_created, sdk_created=sdk_created,
                      sdk_counts=dict(protocol.counts), git_network_counts=dict(store.network_counts))
        return result


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args in ([], ["--plan"]):
        value = {"mode": "query-only-recovery-plan", "network_calls": 0, "credentials_read": False,
                 "invoke_enabled": False, "activation_created": False, "source_commit": SOURCE_COMMIT,
                 "source_tree": SOURCE_TREE, "query_activation": str(QUERY_ACTIVATION)}
    elif args == ["--recover-query-only"]:
        try:
            value = recover_query_only()
        except Exception as exc:
            code = exc.args[0] if exc.args and type(exc.args[0]) is str and exc.args[0] in CODES else "QueryOnlyRecoveryBlocked"
            value = {"result": "error", "error": {"code": code}, "invoke_enabled": False}
    else:
        value = {"result": "error", "error": {"code": "InvalidArguments"}, "invoke_enabled": False}
    print(json.dumps(value, separators=(",", ":"), ensure_ascii=True, allow_nan=False))
    return int(value.get("result") == "error")


if __name__ == "__main__":
    raise SystemExit(main())
