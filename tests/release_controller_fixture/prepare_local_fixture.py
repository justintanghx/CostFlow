"""Explicitly started isolated fixture, no production or acceptance output.

Creates three synthetic process/HTTP roles in the actual fixed images, plus
one tiny isolated PostgreSQL. Requires existing images/zstd; no pull/build.
Run only after coordinator resource authorization. Never cleans resources.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from artifact_identity import file_sha, inspect_archive
from backup_collector import BackupCollector
from image_only_controller import ARTIFACT_SHA256, CANDIDATE, RECOVERY, RECOVERY_SOURCE, SOURCE
from readiness_probe import build_readiness_program
from release_io import canonical, fingerprint, require

ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT.parents[1] / "scripts"
ARCHIVE_BYTES = {"candidate": 113578496, "recovery": 115509248}


def run(argv, timeout=120):
    p = subprocess.run(argv, capture_output=True, timeout=timeout)
    require(p.returncode == 0, "Local fixture command failed; no retry or cleanup performed")
    return p.stdout


def existing_fixture_network(name):
    """Reuse only an explicitly named, empty network from this fixture family."""
    require(name.startswith("costflow-2426-rehearsal-"), "Not a fixture network")
    value = json.loads(run(["docker", "network", "inspect", name]))[0]
    project = value.get("Labels", {}).get("com.docker.compose.project", "")
    require(
        value.get("Name") == name
        and value.get("Driver") == "bridge"
        and value.get("Scope") == "local"
        and project.startswith("costflow-2426-rehearsal-")
        and name == project + "_default"
        and value.get("Containers") == {},
        "Network must be an empty, locally owned rehearsal bridge",
    )
    return {"default": {"external": True, "name": name}}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--current-image", required=True)
    parser.add_argument("--postgres-image", required=True)
    parser.add_argument("--candidate-archive", required=True)
    parser.add_argument("--recovery-archive", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--existing-fixture-network")
    parser.add_argument("--fail-candidate", action="store_true")
    parser.add_argument("--start-local-fixture", action="store_true")
    args = parser.parse_args()
    require(
        os.name == "posix" and args.start_local_fixture,
        "Explicit isolated Linux fixture start required",
    )
    workspace = Path(args.workspace).resolve()
    require(
        not workspace.exists()
        and workspace.name.startswith("costflow-2426-rehearsal-")
        and str(workspace).startswith("/home/"),
        "Use a new reviewed /home rehearsal directory",
    )
    require(
        1024 < args.port < 65536
        and args.current_image.startswith("sha256:")
        and args.postgres_image.startswith("sha256:"),
        "Use fixed existing IDs and a coordinated loopback port",
    )
    require(shutil.which("zstd") is not None, "Existing zstd required; do not install implicitly")
    for identity in (args.current_image, args.postgres_image):
        value = json.loads(run(["docker", "image", "inspect", identity]))[0]
        require(value["Id"] == identity, "Existing fixture image ID mismatch")
    descriptors = {}
    paths = {"candidate": args.candidate_archive, "recovery": args.recovery_archive}
    for role in ("candidate", "recovery"):
        d = inspect_archive(
            paths[role], ARTIFACT_SHA256[role], ARCHIVE_BYTES[role]
        )
        require(
            d["config_id"] == (CANDIDATE if role == "candidate" else RECOVERY),
            "Fixed image mismatch",
        )
        descriptors[role] = d
        run(["docker", "image", "inspect", d["oci_index"]])
    workspace.mkdir(mode=0o700)

    def save(name, value):
        p = workspace / name
        with p.open("x", encoding="utf-8") as f:
            json.dump(value, f, indent=2)
        return {"path": str(p), "sha256": file_sha(p)}

    (workspace / ".costflow-2426-rehearsal.lock").write_bytes(b"")
    shutil.copyfile(ROOT / "fixture_service.py", workspace / "fixture_service.py")
    (workspace / "init.sql").write_text(
        "CREATE TABLE public.controller_probe (token text PRIMARY KEY);\nINSERT INTO public.controller_probe VALUES ('fixed');\n",
        encoding="utf-8",
    )
    prefix = workspace.name
    names = {s: prefix + "-" + s for s in ("api", "worker", "gateway", "db")}
    services = {}
    for service in ("api", "worker", "gateway"):
        services[service] = {
            "image": args.current_image,
            "pull_policy": "never",
            "container_name": names[service],
            "entrypoint": ["python", "/fixture/service.py"],
            "command": [],
            "environment": {
                "FIXTURE_MODE": service,
                "FIXTURE_FAIL_SOURCE": SOURCE[0] if args.fail_candidate else "<never>",
            },
            "volumes": [str(workspace / "fixture_service.py") + ":/fixture/service.py:ro"],
            "mem_limit": "96m",
            "cpus": 0.25,
            "stop_grace_period": "10s",
        }
    services["gateway"]["ports"] = ["127.0.0.1:" + str(args.port) + ":8080"]
    services["db"] = {
        "image": args.postgres_image,
        "pull_policy": "never",
        "container_name": names["db"],
        "environment": {"POSTGRES_HOST_AUTH_METHOD": "trust"},
        "volumes": [str(workspace / "init.sql") + ":/docker-entrypoint-initdb.d/init.sql:ro"],
        "mem_limit": "256m",
        "cpus": 0.5,
    }
    compose_value = {"services": services}
    if args.existing_fixture_network:
        compose_value["networks"] = existing_fixture_network(args.existing_fixture_network)
    compose = save("compose.json", compose_value)
    base = ["docker", "compose", "-p", prefix, "-f", compose["path"]]
    run(base + ["up", "-d", "--no-build", "--pull", "never"])
    for _attempt in range(30):
        p = subprocess.run(
            ["docker", "exec", names["db"], "pg_isready", "-h", "127.0.0.1", "-U", "postgres"],
            capture_output=True,
        )
        if p.returncode == 0:
            break
        time.sleep(1)
    else:
        raise RuntimeError("Local PostgreSQL fixture not ready; retained for readback")
    dump = workspace / "fixture.dump.zst"
    with dump.open("xb") as out:
        first = subprocess.Popen(
            ["docker", "exec", names["db"], "pg_dump", "-U", "postgres", "-Fc", "postgres"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        second = subprocess.Popen(
            ["zstd", "-q", "-c"], stdin=first.stdout, stdout=out, stderr=subprocess.PIPE
        )
        first.stdout.close()
        _, err = second.communicate(timeout=60)
        first.communicate(timeout=60)
        require(first.returncode == second.returncode == 0, "Fixture dump pipeline incomplete")
    database = {
        "container": names["db"],
        "user": "postgres",
        "database": "postgres",
        "timeout_seconds": 180,
    }
    collector = BackupCollector(database)
    spec = {"controller_probe": ["token"]}
    verified = collector.verify_archive(dump, file_sha(dump), spec)
    live = collector.live_projection(spec)
    require(verified["projection"] == live["projection"], "Actual fixture dump/live mismatch")
    target_rows = []
    containers = {}
    for service in names:
        d = json.loads(run(["docker", "inspect", names[service]]))[0]
        containers[service] = d
        if service == "gateway":
            continue
        target_rows.append(
            {
                "name": names[service],
                "container_id": d["Id"],
                "image": d["Image"],
                "state": "running",
                "mounts": [
                    {"source": m["Source"], "destination": m["Destination"], "rw": m["RW"]}
                    for m in d["Mounts"]
                ],
                "networks": {
                    k: {"aliases": v["Aliases"]}
                    for k, v in d["NetworkSettings"]["Networks"].items()
                },
                "source_labels": {
                    k: v
                    for k, v in d["Config"]["Labels"].items()
                    if k.startswith("com.costflow.source.")
                },
            }
        )
    target = {
        "schema": "costflow.isolated_fixture_target.v1",
        "ssh_alias": "no-remote-target",
        "database": live["database"],
        "containers": target_rows,
    }
    target_sha = canonical(target)
    completion = {
        "target_sha256": target_sha,
        "selected_state_sha256": live["selected_state_sha256"],
        "spec_sha256": canonical(spec),
        "selected_state_contract": {"spec": spec},
        "database_runtime_restore_verified": False,
        "deployment_approved": False,
        "backup": {"path": str(dump), "bytes": dump.stat().st_size, "sha256": file_sha(dump)},
    }
    refs = {
        "target": save("target.json", {"target": target, "target_sha256": target_sha}),
        "completion": save("completion.json", completion),
    }
    refs["scope_review"] = save(
        "fixture-scope.json",
        {
            "result": "isolated_fixture_observed_not_production_evidence",
            "completion_sha256": refs["completion"]["sha256"],
            "production_migration_change_found": False,
            "actual_dump_and_live_equality": {
                "target_sha256": target_sha,
                "state_sha256": live["selected_state_sha256"],
                "spec_sha256": canonical(spec),
                "backup_sha256": file_sha(dump),
            },
        },
    )
    config = {
        "file_sha256": {compose["path"]: compose["sha256"]},
        "runtime_sha256": {},
        "compose_sha256": {},
    }
    for role in ("api", "worker", "gateway"):
        d = containers[role]
        config["runtime_sha256"][names[role]] = fingerprint(
            {"config": d["Config"], "host": d["HostConfig"]}
        )
        if role != "gateway":
            config["compose_sha256"][names[role]] = fingerprint(
                json.loads(run(base + ["config", "--format", "json"]))
            )
    refs["configuration"] = save("configuration.json", config)
    refs["budget_assumptions"] = save(
        "fixture-budget.json",
        {
            "allowances": {
                "docker_metadata_bytes": 32 * 1024**2,
                "runtime_growth_bytes": 96 * 1024**2,
                "recovery_extra_bytes": 0,
                "new_backup_bytes": 0,
            }
        },
    )
    refs["secondary_backup"] = save(
        "fixture-secondary.json",
        {
            "kind": "export",
            "reference": str(dump),
            "bytes": dump.stat().st_size,
            "sha256": file_sha(dump),
            "target_sha256": target_sha,
            "completed_at": datetime.now(UTC).isoformat(),
            "complete": True,
            "readback_verified": True,
        },
    )
    probes = {}
    for role in ("internal", "external", "drained"):
        if role == "drained":
            code = (
                "import json,subprocess\n"
                + f"a=json.loads(subprocess.check_output(['docker','inspect',{names['api']!r}]))[0]\nassert not a['State']['Running']\nprint('PASS')\n"
            )
        elif role == "external":
            code = build_readiness_program(f"http://127.0.0.1:{args.port}/")
        else:
            code = build_readiness_program("http://127.0.0.1:8080/", container_name=names["api"])
        p = workspace / ("probe-" + role + ".py")
        p.write_text(code, encoding="utf-8")
        probes[role] = {"path": str(p), "sha256": file_sha(p)}
    all_images = sorted(
        set(run(["docker", "image", "ls", "--all", "--quiet", "--no-trunc"]).decode().split())
    )
    all_containers = run(["docker", "container", "ls", "--quiet", "--no-trunc"]).decode().split()
    running = {}
    for identity in all_containers:
        d = json.loads(run(["docker", "inspect", identity]))[0]
        running[d["Name"].removeprefix("/")] = d["Image"]
    cfg = {
        "scope": "isolated-rehearsal",
        "engine_mode": "oci",
        "rehearsal_idempotent_load": True,
        "managed_names": [names["api"], names["worker"]],
        "managed_services": ["api", "worker"],
        "gateway_name": names["gateway"],
        "database": database,
        "evidence": refs,
        "daemon_id": json.loads(run(["docker", "info", "--format", "{{json .}}"]))["ID"],
        "paths": {"root": str(workspace), "staging": str(workspace)},
        "stage_directory": str(workspace / "costflow-2426-staged"),
        "lock_path": str(workspace / ".costflow-2426-rehearsal.lock"),
        "load_timeout_seconds": 180,
        "config_dependency_paths": [],
        "config_dependency_sha256": {},
        "artifacts": {},
    }
    for role, d in descriptors.items():
        cfg["artifacts"][role] = {
            "source_path": str(Path(paths[role]).resolve()),
            "bytes": d["archive_bytes"],
            "config_id": d["config_id"],
            "oci_index": d["oci_index"],
            "descriptor": save(role + "-descriptor.json", d),
        }
    config_all = dict(config, dependency_sha256={})
    plan = {
        "target_kind": "isolated-local-rehearsal",
        "auth_scope": "synthetic HTTP/process only; unaffected 5f authentication proof reused separately",
        "source": SOURCE,
        "recovery_source": RECOVERY_SOURCE,
        "artifact_sha256": ARTIFACT_SHA256,
        "candidate_image": descriptors["candidate"]["oci_index"],
        "recovery_image": descriptors["recovery"]["oci_index"],
        "current_image": args.current_image,
        "io": cfg,
        "receipt_directory": str(workspace / "costflow-2426-rehearsal-attempt"),
        "transaction_deadline": (datetime.now(UTC) + timedelta(minutes=45)).isoformat(),
        "backup_target_sha256": target_sha,
        "required_state_sha256": live["selected_state_sha256"],
        "configuration_sha256": fingerprint(config_all),
        "probes": probes,
        **config,
        "protected_inventory": {
            "current": sorted(set(running.values())),
            "rollback": [descriptors["recovery"]["oci_index"]],
            "installed_before": all_images,
            "service_images": running,
            "rollback_service_images": dict.fromkeys(
                cfg["managed_names"], descriptors["recovery"]["oci_index"]
            ),
        },
    }
    ref = save("local-plan.json", plan)
    print(
        json.dumps(
            {
                "scope": "isolated-fixture-only",
                "production_ready": False,
                "plan": ref,
                "next": f"python3 -B {SCRIPTS / 'rehearsal_entry.py'} --plan {ref['path']} --plan-sha256 {ref['sha256']} --execute-isolated-rehearsal",
            }
        )
    )


if __name__ == "__main__":
    main()
