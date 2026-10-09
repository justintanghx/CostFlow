"""One inert encrypted PG chain; plan by default, reviewed hosted execution only."""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import io
import json
import os
import re
import resource
import secrets
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import cloud_dev  # noqa: E402
from scripts.pytest_file_checkpoint_plugin import write_progress  # noqa: E402

BRANCH = "refs/heads/prep/synthetic-encrypted-pg-restore-20261009"
WORKFLOW = "justintanghx/CostFlow/.github/workflows/native-minimum-diagnostic.yml@" + BRANCH
CONFIRM = "RUN ONE SYNTHETIC ENCRYPTED PG RESTORE"
PG = "registry-1.docker.io/library/postgres@sha256:2c0d947901cfeaee8121e4f2f60fc55a4d1d6835708a21c9c70fec8eaf3f3dcb"
PG_ID = "sha256:f5d14bcd5e0c590ecdb08b07284fb9470d3b94df5ee55da61964c3e88068fd1d"
DEPENDENCIES = ("anyio", "certifi", "h11", "httpcore", "httpx", "idna", "packaging", "psutil", "typing-extensions")
TOOLS = {
    "age": ("https://github.com/FiloSottile/age/releases/download/v1.3.2/age-v1.3.2-linux-amd64.tar.gz",
            "cbe24006683f8eb669266162894b9a522a1af52f2665fbc63a4bb032ed26ac10", {
                "age/age": ("age", "eb7dd1b518f0a307c99cd97782623c5321da049154b04acd2d98d21aa7bc9b2c"),
                "age/age-keygen": ("age-keygen", "0a0009db842259d6717f7eeb30acb6b90d2a2eb924c6acd0a0db0ca1f1537899")}),
    "rclone": ("https://github.com/rclone/rclone/releases/download/v1.60.1/rclone-v1.60.1-linux-amd64.zip",
               "fd6bc19cc7fadb13538cc109128bf92ef47762a83a3eaf2ab699b03bb2a1fe32", {
                   "rclone-v1.60.1-linux-amd64/rclone": ("rclone", "12d24cb3af17f37a5ad2af37e1b3555a71eb745136dbc82e2d5622b3a36478c8")}),
}
ORACLE = {"rows": 3, "amount": "25.00", "records": [[1, "10.25"], [2, "20.50"], [3, "-5.75"]],
          "indexes": ["probe_amount_idx", "probe_ledger_pkey"], "owner": "probe_owner", "reader_select": True, "reader_insert": False}
SQL = """CREATE TABLE public.probe_ledger(id integer PRIMARY KEY, amount numeric(12,2) NOT NULL);
INSERT INTO public.probe_ledger VALUES (1,10.25),(2,20.50),(3,-5.75);
CREATE INDEX probe_amount_idx ON public.probe_ledger(amount);
GRANT SELECT ON public.probe_ledger TO probe_reader;
ALTER TABLE public.probe_ledger OWNER TO probe_owner;"""
READBACK = """SELECT json_build_object('rows',count(*),'amount',sum(amount)::text,
'indexes',(SELECT json_agg(indexname ORDER BY indexname) FROM pg_indexes WHERE schemaname='public' AND tablename='probe_ledger'),
'owner',(SELECT tableowner FROM pg_tables WHERE schemaname='public' AND tablename='probe_ledger'),
'records',json_agg(json_build_array(id,amount::text) ORDER BY id),
'reader_select',has_table_privilege('probe_reader','public.probe_ledger','SELECT'),
'reader_insert',has_table_privilege('probe_reader','public.probe_ledger','INSERT')) FROM public.probe_ledger;"""


def require(ok, code):
    if not ok:
        raise ValueError(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def prepare_lock(output):
    cloud_dev.check_python()
    cloud_dev.check_locks()
    rows = re.findall(r"(?m)^([a-z0-9-]+)==[^\n]*(?:\n[ \t]+[^\n]*)*", cloud_dev.LOCK.read_text())
    require(set(DEPENDENCIES) <= set(rows), "locked-dependencies-missing")
    blocks = [re.search(r"(?m)^" + name + r"==[^\n]*(?:\n[ \t]+[^\n]*)*", cloud_dev.LOCK.read_text())[0] for name in DEPENDENCIES]
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(blocks) + "\n")


def installed_dependencies():
    for name in DEPENDENCIES:
        expected = re.search(r"(?m)^" + name + r"==([^\s\\]+)", cloud_dev.LOCK.read_text())[1]
        require(importlib.metadata.version(name) == expected, "installed-locked-dependency-mismatch")


def source_check(commit, tree):
    require(all(isinstance(x, str) and re.fullmatch(r"[0-9a-f]{40}", x) for x in (commit, tree)), "exact-source-required")
    for argv, expected in ((["rev-parse", "HEAD"], commit), (["rev-parse", "HEAD^{tree}"], tree), (["status", "--porcelain", "--untracked-files=all"], "")):
        r = subprocess.run(["git", "-c", "core.fsmonitor=false", *argv], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5, check=False)
        require(r.returncode == 0 and len(r.stdout) <= 65536 and r.stdout.strip() == expected, "source-binding-rejected")


def identity(commit):
    e = os.environ
    require(sys.platform == "linux" and e.get("GITHUB_ACTIONS") == "true" and e.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and e.get("RUNNER_OS") == "Linux" and e.get("RUNNER_ARCH") == "X64" and e.get("GITHUB_REPOSITORY") == "justintanghx/CostFlow"
            and e.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and e.get("GITHUB_RUN_ATTEMPT") == "1"
            and e.get("GITHUB_REF") == BRANCH and e.get("GITHUB_SHA") == e.get("GITHUB_WORKFLOW_SHA") == commit
            and e.get("GITHUB_WORKFLOW_REF") == WORKFLOW and re.fullmatch(r"[1-9][0-9]{0,19}", e.get("GITHUB_RUN_ID", "")), "reviewed-first-attempt-hosted-only")
    keys = ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_WORKFLOW_REF", "GITHUB_WORKFLOW_SHA", "GITHUB_REF", "GITHUB_SHA", "RUNNER_OS", "RUNNER_ARCH", "RUNNER_ENVIRONMENT")
    return {key.lower().removeprefix("github_"): e[key] for key in keys}


def tools(directory, check):
    directory.mkdir(mode=0o700)
    for kind, (url, digest, members) in TOOLS.items():
        check()
        with urllib.request.urlopen(url, timeout=20) as response:
            raw = response.read(24 * 1024**2 + 1)
        require(len(raw) <= 24 * 1024**2 and sha(raw) == digest, "tool-archive-binding")
        if kind == "age":
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
                for member, (name, expected) in members.items():
                    info = archive.getmember(member)
                    require(info.isfile() and info.size <= 64 * 1024**2, "tool-member-binding")
                    data = archive.extractfile(info).read(64 * 1024**2 + 1)
                    require(sha(data) == expected, "tool-binary-binding")
                    (directory / name).write_bytes(data)
                    (directory / name).chmod(0o700)
        else:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                for member, (name, expected) in members.items():
                    require(archive.getinfo(member).file_size <= 64 * 1024**2, "tool-member-binding")
                    data = archive.read(member)
                    require(sha(data) == expected, "tool-binary-binding")
                    (directory / name).write_bytes(data)
                    (directory / name).chmod(0o700)
        check()


def binary(owner, args, *, source=None, destination=None):
    """Only binary pipe plumbing; child identity/lifetime use retained OwnedStack."""
    from scripts import real_auth_stack as runtime
    def child_limits():
        runtime.clear_child_signals()
        resource.setrlimit(resource.RLIMIT_FSIZE, (1024**2, 1024**2))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    with (os.fdopen(os.dup(source), "rb") if isinstance(source, int) else source.open("rb") if source else open(os.devnull, "rb")) as incoming, \
         (destination.open("wb") if destination else open(os.devnull, "wb")) as outgoing, runtime.deferred_signals():
        process = subprocess.Popen(["docker", "--config", str(owner.synthetic_docker_config), "--host", "unix:///var/run/docker.sock", *args], stdin=incoming, stdout=outgoing,
            stderr=subprocess.DEVNULL, env=runtime.clean_env() | {"COSTFLOW_AUTH_RUN_ID": owner.run_id}, start_new_session=True,
            preexec_fn=child_limits)
        owner.processes.append((process, None))
        try:
            created = runtime.psutil.Process(process.pid).create_time()
        except runtime.psutil.NoSuchProcess:
            created = None
        owner.processes[-1] = (process, created)
    try:
        require(process.wait(timeout=owner.command_timeout(20)) == 0, "binary-transfer-failed")
    finally:
        owner.stop_native(process, created)


def matched(actual):
    require(actual == ORACLE, "synthetic-oracle-mismatch")


def qualified(record, clean, within_budget):
    return record["status"] == "work_passed" and record["source"]["clean_after"] and clean and within_budget


def image_missing(result):
    return result.returncode != 0 and result.stderr.strip() in {
        "Error response from daemon: No such image: " + PG,
        "Error: No such image: " + PG,
        "Error: No such object: " + PG,
    }


def remove_private(private, dump_sha=None):
    """Literal private leaves; unknown entries, symlinks and extra links fail closed."""
    leaves = [private / "tools" / n for n in ("age", "age-keygen", "rclone")]
    leaves += [private / "remote/probe.age", private / "intake/bundle.tar", private / "intake/bundle.tar.age.partial", private / "intake/bundle.tar.partial"]
    leaves += [private / "intake" / n for n in ("download-process.json", "decrypt-process.json", "download-process.pending", "decrypt-process.pending")]
    leaves += [private / n for n in ("process.json", "process.pending")]
    linked = [private / "encrypted" / ("bundle-" + dump_sha + ".tar.age" + suffix) for suffix in ("", ".partial")] if dump_sha else []
    clean = True
    pair = None
    if all(p.exists() and not p.is_symlink() for p in linked) and linked:
        infos = [p.lstat() for p in linked]
        if all(stat.S_ISREG(i.st_mode) and i.st_uid == os.geteuid() and i.st_nlink == 2 for i in infos) and (infos[0].st_dev, infos[0].st_ino) == (infos[1].st_dev, infos[1].st_ino):
            pair = (infos[0].st_dev, infos[0].st_ino)
    for leaf in leaves + linked:
        try:
            info = leaf.lstat()
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                    and (info.st_nlink == 1 or leaf in linked and pair == (info.st_dev, info.st_ino) and info.st_nlink == 2), "private-cleanup-identity-rejected")
            leaf.unlink()
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            clean = False
    for folder in ("tools", "encrypted", "remote", "intake", "docker-config"):
        try:
            (private / folder).rmdir()
        except FileNotFoundError:
            pass
        except OSError:
            clean = False
    try:
        private.rmdir()
    except OSError:
        clean = False
    return clean


def run(args):
    run_identity = identity(args.source_commit)
    require(args.confirm == CONFIRM and args.included_budget_confirmed, "separate-source-budget-execution-approval-required")
    source_check(args.source_commit, args.source_tree)
    cloud_dev.check_python()
    cloud_dev.check_locks()
    installed_dependencies()
    require(not any(os.environ.get(k) for k in ("DOCKER_HOST", "DOCKER_CONTEXT", "PGSERVICE", "PGSERVICEFILE", "PGHOSTADDR", "PGOPTIONS"))
            and not any(k.startswith(("RCLONE_", "AGE_PLUGIN_")) for k in os.environ), "routing-override-rejected")
    from scripts import encrypted_backup_restore as intake
    from scripts import phase9_local_dump_restore as restore
    from scripts import real_auth_recovery as recovery
    from scripts import real_auth_stack as runtime
    output = args.output
    require(output.is_absolute() and ".." not in output.parts and not output.is_relative_to(ROOT)
            and not any(p.is_symlink() for p in (output, *output.parents)), "new-external-report-required")
    output.mkdir(mode=0o700)
    record = {"source": {"commit": args.source_commit, "tree": args.source_tree, "clean_before": True, "clean_after": False},
              "run_identity": run_identity, "status": "running", "stages": [], "cleanup": {"complete": False},
              "synthetic_encrypted_restore_qualified": False, "real_backup_restore_qualified": False, "production_touched": False}
    report = output / "safe-summary.json"
    def publish():
        require(len(json.dumps(record).encode()) <= 16384, "report-cap")
        write_progress(report, record)
        print(json.dumps({"status": record["status"], "stages": record["stages"]}), flush=True)
    def stage(name):
        record["stages"].append({"stage": name, "status": "running"})
        publish()
    def done():
        check()
        record["stages"][-1]["status"] = "passed"
        publish()
    started = time.monotonic()
    deadline = started + recovery.FRESH_WORK_SECONDS
    def check():
        require(time.monotonic() < deadline, "cooperative-work-budget-exceeded")
    owners, private, acquired_image, image_verified = [], None, False, False
    publish()
    try:
        with recovery.fresh_signals(started + recovery.FRESH_TOTAL_SECONDS):
            try:
                stage("original_fresh_headroom")
                admission = recovery.fresh_headroom()  # Never mocked/relaxed by this entry.
                record["admission"] = {key: admission[key] for key in ("available_memory_bytes", "temporary_free_bytes", "open_file_descriptors", "descriptor_soft_limit")}
                record["admission"]["original_gate_passed"] = True
                done()
                check()
                private = Path(tempfile.mkdtemp(prefix="costflow-encrypted-pg-probe-"))
                (private / "docker-config").mkdir(mode=0o700)
                stage("locked_tools_and_image")
                tools(private / "tools", check)
                from scripts.phase7s_pytest_lanes import _run_progress_captured
                def runner(argv, **kwargs):
                    if argv[0] == "docker":
                        argv = ["docker", "--config", str(private / "docker-config"), *argv[1:]]
                        if "--host" not in argv:
                            argv[3:3] = ["--host", "unix:///var/run/docker.sock"]
                    result = _run_progress_captured(argv, ROOT, deadline=min(deadline, time.monotonic() + kwargs.get("timeout", 20)),
                        diagnostics=private / "process.json", env=runtime.clean_env(), capture_limit=64 * 1024)
                    require(result.execution["cleanup_complete"], "managed-child-cleanup-failed")
                    return result
                cached = runner(["docker", "--host", "unix:///var/run/docker.sock", "image", "inspect", "--format", "{{.Id}}", PG], timeout=10)
                if cached.returncode:
                    require(image_missing(cached), "image-presence-unverified")
                    acquired_image = True
                    pulled = runner(["docker", "--host", "unix:///var/run/docker.sock", "pull", "--platform", "linux/amd64", PG], timeout=60)
                    require(pulled.returncode == 0, "official-image-pull-failed")
                identifier, _ = restore._image_provenance(runner=runner, image=PG, timeout=10)
                require(identifier == PG_ID, "locked-image-id-mismatch")
                image_verified = True
                record["image"] = {"reference": PG, "id": identifier, "acquired_once": acquired_image}
                done()
                stage("two_owned_isolated_postgres_clusters")
                for _ in range(2):
                    owner = runtime.OwnedStack({"postgres": PG_ID}, runner=runner)
                    owner.deadline = deadline
                    owner.synthetic_docker_config = private / "docker-config"
                    owners.append(owner)
                    owner.create_network()
                    owner.create("postgres", PG, {"POSTGRES_USER": restore.RESTORE_ROLE, "POSTGRES_PASSWORD": secrets.token_hex(24), "POSTGRES_DB": "postgres"})
                source, target = owners
                source_pg, target_pg = (owner.inspect("container", owner.containers[0][0])["Id"] for owner in owners)
                for _owner, identifier in ((source, source_pg), (target, target_pg)):
                    restore._wait_ready(runner=runner, container_id=identifier, database="postgres", timeout=10, sleeper=time.sleep, log_none=True)
                    restore._verify_restore_role(runner=runner, container_id=identifier, database="postgres", timeout=10)
                    restore._ensure_nologin_owner_roles(runner=runner, container_id=identifier, roles=["probe_owner", "probe_reader"], timeout=10)
                    restore._create_restore_database(runner=runner, container_id=identifier, database="cf_probe", timeout=10)
                def sql(owner, identifier, text):
                    check()
                    return owner.docker("exec", identifier, "psql", "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-U", restore.RESTORE_ROLE, "-d", "cf_probe", "-c", text).strip()
                require(sql(target, target_pg, "SELECT count(*) FROM pg_tables WHERE schemaname='public';") == "0", "target-not-empty")
                require(all(sql(owner, identifier, "SHOW server_version_num;") == "150008" for owner, identifier in ((source, source_pg), (target, target_pg))), "postgres-version-mismatch")
                system_ids = [owner.docker("exec", identifier, "psql", "-XAt", "-U", restore.RESTORE_ROLE, "-d", "postgres", "-c", "SELECT system_identifier FROM pg_control_system();").strip() for owner, identifier in ((source, source_pg), (target, target_pg))]
                require(len(set(system_ids)) == 2 and all(re.fullmatch(r"[0-9]+", x) for x in system_ids), "clusters-not-distinct")
                done()
                stage("fixed_synthetic_rows_and_real_backup")
                sql(source, source_pg, SQL)
                matched(json.loads(sql(source, source_pg, READBACK)))
                dump = source.private_file("source.dump", "")
                binary(source, ["exec", source_pg, "pg_dump", "-U", restore.RESTORE_ROLE, "-d", "cf_probe", "-Fc"], destination=dump)
                require(0 < dump.stat().st_size <= 1024**2 and dump.read_bytes()[:5] == b"PGDMP", "micro-dump-boundary")
                dump_sha, dump_bytes = sha(dump.read_bytes()), dump.stat().st_size
                done()
                stage("existing_encrypted_copy_to_local_remote")
                key = source.private_file("synthetic.agekey", "")
                generated = runner([str(private / "tools/age-keygen")], timeout=10)
                require(generated.returncode == 0 and len(generated.stdout.encode()) <= 4096, "synthetic-keygen-failed")
                key.write_text(generated.stdout, encoding="ascii")
                public = runner([str(private / "tools/age-keygen"), "-y", str(key)], timeout=10)
                require(public.returncode == 0 and re.fullmatch(r"age1[0-9a-z]{58}\n?", public.stdout), "synthetic-recipient-failed")
                recipient = source.private_file("synthetic.recipients", public.stdout)
                config = source.private_file("rclone.conf", "[localprobe]\ntype = local\n")
                for name in ("encrypted", "remote", "intake"):
                    (private / name).mkdir(mode=0o700)
                remote = private / "remote/probe.age"
                env = runtime.clean_env() | {"PATH": str(private / "tools") + ":/usr/bin:/bin"}
                copied = _run_progress_captured(["bash", str(ROOT / "admin_service/backup.sh"), "--encrypted-copy", str(dump), dump_sha, str(recipient), str(config), "localprobe:" + str(remote), str(private / "encrypted")], ROOT, deadline=deadline, diagnostics=private / "process.json", env=env, capture_limit=8192)
                require(copied.execution["cleanup_complete"] and copied.returncode == 0, "encrypted-copy-failed")
                receipt_value = json.loads(copied.stdout)
                receipt = source.private_file("encrypted-copy-receipt.json", json.dumps(receipt_value))
                done()
                stage("existing_verified_download_and_decrypt")
                verified = intake.prepare(object_name="localprobe:" + str(remote), receipt_path=receipt, receipt_sha256=sha(receipt.read_bytes()), plaintext_sha256=dump_sha, plaintext_bytes=dump_bytes, identity_path=key, config_path=config, output_dir=private / "intake", fetch=True, timeout_seconds=max(1, min(60, int(deadline-time.monotonic()))), _tools={"age": str(private / "tools/age"), "rclone": str(private / "tools/rclone")})
                require(verified.get("status") == "verified" and verified.get("cleanup_complete") is True and verified.get("format") == "pg_dump", "verified-intake-required")
                plain = Path(verified["artifact"]["path"])
                require(sha(plain.read_bytes()) == dump_sha and plain.stat().st_size == dump_bytes, "decrypted-dump-binding")
                record["backup"] = {"plaintext_sha256": dump_sha, "plaintext_bytes": dump_bytes, "ciphertext_sha256": receipt_value["ciphertext_sha256"], "ciphertext_bytes": receipt_value["ciphertext_bytes"], "local_readback_verified": True}
                done()
                stage("retained_restore_preserving_owner_acl")
                # The existing fresh-cluster pg_restore flags retain owner and ACL.
                # stdin avoids adding a PG bind mount or changing OwnedStack gates.
                with intake._input(plain, maximum=1024**2) as (_, fd, unchanged):
                    require(sha(os.read(fd, 1024**2 + 1)) == dump_sha, "restore-input-binding")
                    os.lseek(fd, 0, os.SEEK_SET)
                    binary(target, ["exec", "-i", target_pg, "pg_restore", "--username=" + restore.RESTORE_ROLE, "--dbname=cf_probe", "--exit-on-error"], source=fd)
                    unchanged()
                done()
                stage("independent_predefined_oracle")
                matched(json.loads(sql(target, target_pg, READBACK)))
                check()
                record["oracle"] = ORACLE
                done()
                record["status"] = "work_passed"
            except BaseException as error:
                record["status"] = "failed"
                code = str(error) if isinstance(error, (ValueError, runtime.contract.RehearsalBlocked)) else "runtime-or-tool-failed"
                record["failure_code"] = code if re.fullmatch(r"[a-zA-Z0-9_:-]{1,100}", code) else "runtime-or-tool-failed"
                if record["stages"] and record["stages"][-1]["status"] == "running":
                    record["stages"][-1]["status"] = "failed"
    finally:
        with runtime.deferred_signals():
            deadline = started + recovery.FRESH_TOTAL_SECONDS
            clean = True
            for owner in reversed(owners):
                owner.deadline, owner.cleanup_mode = deadline, True
                try:
                    result = owner.cleanup()
                    clean = clean and result["complete"]
                except Exception:
                    clean = False
            if acquired_image:
                clean = image_verified and clean  # Partial pulls cannot certify cache cleanup.
                try:
                    existing = runner(["docker", "image", "inspect", "--format", "{{.Id}}", PG], timeout=10)
                    if not image_missing(existing):
                        require(existing.returncode == 0 and existing.stdout.strip() == PG_ID, "image-cleanup-identity-unverified")
                        removed = runner(["docker", "image", "rm", PG], timeout=10)
                        absent = runner(["docker", "image", "inspect", "--format", "{{.Id}}", PG], timeout=10)
                        clean = clean and removed.returncode == 0 and image_missing(absent)
                except Exception:
                    clean = False
            if private:
                clean = remove_private(private, locals().get("dump_sha")) and clean
            record["cleanup"] = {"complete": clean, "owned_clusters": len(owners), "ephemeral_material_retained": not clean}
            try:
                source_check(args.source_commit, args.source_tree)
                record["source"]["clean_after"] = True
            except Exception:
                record["status"] = "failed"
            passed = qualified(record, clean, time.monotonic() < deadline)
            record.update(status="passed" if passed else "failed", synthetic_encrypted_restore_qualified=passed)
            publish()
    return 0 if record["status"] == "passed" else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--prepare-lock", type=Path)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--source-commit")
    parser.add_argument("--source-tree")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--confirm", default="")
    parser.add_argument("--included-budget-confirmed", action="store_true")
    args = parser.parse_args(argv)
    if args.prepare_lock:
        prepare_lock(args.prepare_lock)
        return 0
    if not args.execute:
        print(json.dumps({"status": "planned", "postgres": PG, "oracle": ORACLE, "work_seconds": 180, "total_seconds": 300, "job_minutes": 10, "max_report_bytes": 16384, "retention_days": 1, "actions_started": False, "original_headroom_gate": True}))
        return 0
    try:
        return run(args)
    except Exception:
        print(json.dumps({"status": "blocked", "synthetic_encrypted_restore_qualified": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
