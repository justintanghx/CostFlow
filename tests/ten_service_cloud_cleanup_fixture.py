"""Explicit tiny local Docker ancestry fixture; never a native ten-service gate.

Uses metadata-only builds and eight synthetic bytes on the existing vfs daemon.
No registry, running container, install, CI dispatch, production input or prune.
"""
import argparse
import io
import json
import os
import subprocess
import sys
import tarfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import phase9_synthetic_api_rehearsal as rt  # noqa: E402
from scripts import real_auth_recovery as recovery  # noqa: E402
from scripts import real_auth_stack as owners  # noqa: E402
from scripts import ten_service_cloud_ci as cloud  # noqa: E402

FIXTURE_LABEL = "com.costflow.synthetic.cleanup-fixture"
BASELINE = {
    "sha256:4292a4659d2a2f4727a87965f471a91eee916d2613db6cf32b7cb4fb0868e069",
    "sha256:6769dc3a703c719c1d2756bda113659be28ae16cf0da58dd5fd823d6b9a050ea",
    "sha256:9ad4e905a4b6d0906910e362f496e359b69498aa74ff1180b812d2b493dc8111",
    "sha256:cf0d1fdb2f10dac566e4d919f038aadd991711b149534893e33b34c9152dc2fa",
    "sha256:e8df6c74f650ad385efe2e20103eca9b0ad50690fb3c63d49fa00762412bbf55",
    "sha256:f5d14bcd5e0c590ecdb08b07284fb9470d3b94df5ee55da61964c3e88068fd1d",
}


def run_fixture(output):
    cloud.require(output.is_absolute() and output.resolve() == output and output.is_relative_to(Path("/workspace"))
                  and not output.is_relative_to(ROOT) and os.environ.get("GITHUB_ACTIONS") != "true", "local_fixture_scope")
    output.mkdir(mode=0o700)
    token = uuid.uuid4().hex
    prefix = ["/usr/local/bin/docker", "--config", "/workspace/costflow-synthetic-staging-20261005/docker-config",
              "--host", "unix:///var/run/docker.sock"]
    mutations = []
    def docker(*args, data=None):
        done = subprocess.run([*prefix, *args], input=data, capture_output=True, timeout=20,
            env=owners.clean_env() | {"DOCKER_BUILDKIT": "0"})
        cloud.require(done.returncode == 0, "native_fixture_docker_" + args[0] + "_failed")
        if args[0] in {"build", "import"} or args[:2] == ("image", "rm"):
            mutations.append({"operation": " ".join(args[:2]), "no_prune": "--no-prune" in args,
                              "force_image_removal": "--force" in args if args[:2] == ("image", "rm") else False})
        return done.stdout.decode().strip()
    def inventory():
        return {"images": sorted(set(docker("image", "ls", "-aq", "--no-trunc").splitlines())),
            "containers": sorted(docker("container", "ls", "-aq", "--no-trunc").splitlines()),
            "volumes": sorted(docker("volume", "ls", "-q").splitlines()),
            "networks": sorted(docker("network", "ls", "--format", "{{.ID}} {{.Name}}").splitlines())}
    def inspect(identity):
        template = ('{"Id":{{json .Id}},"Parent":{{json .Parent}},"RepoTags":{{json .RepoTags}},'
                    '"RepoDigests":{{json .RepoDigests}},"Labels":{{json .Config.Labels}},"Layers":{{json .RootFS.Layers}}}')
        return json.loads(docker("image", "inspect", "--format", template, identity))
    before = inventory()
    cloud.require(set(before["images"]) == BASELINE and not before["containers"] and not before["volumes"]
                  and docker("info", "--format", "{{.Driver}}") == "vfs", "saved_synthetic_daemon_only")
    original_metadata = {i: inspect(i) for i in before["images"]}
    report = {"schema": "costflow.tiny_cleanup_fixture.v1", "scope": "local_vfs_only_not_CI_or_Lighthouse",
        "recorded_at": datetime.now(UTC).isoformat(), "fixture_label": token, "before": before,
        "wrapper_sha256": cloud.digest(Path(cloud.__file__).read_bytes()),
        "fixture_script_sha256": cloud.digest(Path(__file__).read_bytes()),
        "registry_requests": 0, "new_running_containers": 0, "native_ten_service_qualified": False,
        "production_calls": 0, "cases": []}
    created = set()
    shared = None
    try:
        payload = io.BytesIO()
        with tarfile.open(fileobj=payload, mode="w") as archive:
            member = tarfile.TarInfo("fixture.txt")
            member.size, member.mode, member.uid, member.gid, member.mtime = 8, 0o644, 1000, 1000, 0
            archive.addfile(member, io.BytesIO(b"fixture\n"))
        shared = docker("import", "--change", "LABEL " + FIXTURE_LABEL + "=" + token, "-",
                        "costflow-cleanup-fixture-" + token + ":shared", data=payload.getvalue())
        created.add(shared)
        shared_metadata = inspect(shared)
        for case in ("closed", "shared_foreign_child"):
            private = output / case
            private.mkdir(mode=0o700)
            os.environ["GITHUB_RUN_ID"] = "local-fixture-" + token
            os.environ["CF_TEN_ABSOLUTE_DEADLINE"] = str(time.monotonic() + 120)
            owner = cloud.Acquisition(rt, recovery, owners, ROOT, private, time.monotonic() + 120, {})
            actual_command = owner.command
            def traced_command(argv, *, execute=actual_command, **kw):
                if argv[1:3] == ["image", "rm"]:
                    mutations.append({"operation": "image rm", "no_prune": "--no-prune" in argv,
                                      "force_image_removal": "--force" in argv})
                return execute(argv, **kw)
            owner.command = owner.owner.runner = traced_command
            owner.stage = "explicit_local_tiny_fixture"
            owner.baseline = owner.inventory()
            owner.baseline_images = set(owner.baseline["images"])
            owner.journal()
            context = output / (case + "-context")
            context.mkdir(mode=0o700)
            def build(name, base, labels, *, context=context):
                recipe = context / name
                recipe.write_text("FROM " + base + "\n" + "".join("LABEL " + k + "=" + v + "\n" for k, v in labels.items()))
                identity = docker("build", "--quiet", "--no-cache", "--pull=false", "--rm", "--force-rm",
                    "--network", "none", "--memory", "64m", "--memory-swap", "64m", "--cpu-period", "100000",
                    "--cpu-quota", "25000", "--file", str(recipe), "--tag", name, str(context))
                created.add(identity)
                return identity
            reference = "costflow-cleanup-fixture-" + token + ":" + case + "-acquired"
            base = build(reference, shared, {"com.costflow.synthetic.fixture-acquired": owner.run_id})
            owner.pulls.append({"reference": reference, "image_id": base, "completed": True})
            owner.journal()
            for service in ("business_api", "admin_service"):
                build("costflow-ten-" + owner.run_id + "-" + service + ":synthetic", base,
                    {cloud.LABEL: owner.run_id, "com.costflow.synthetic.fixture-branch": service})
            foreign = None
            if case == "shared_foreign_child":
                foreign = build("costflow-cleanup-fixture-" + token + ":foreign", base,
                    {"com.costflow.synthetic.fixture-foreign": owner.run_id})
            during = inventory()
            ancestry = {i: inspect(i) for i in set(during["images"]) - BASELINE}
            result = owner.cleanup()  # Real shared reader: hidden resource ancestors stay unverified.
            after = inventory()
            case_record = {"case": case, "during": during, "ancestry": ancestry, "after": after,
                "baseline": owner.baseline, "cleanup": result, "baseline_and_shared_layers_preserved": False}
            report["cases"].append(case_record)
            cloud.require(result["images"] is not None and inspect(shared) == shared_metadata, "native_fixture_shared_changed")
            cloud.require(all(inspect(i) == original_metadata[i] for i in BASELINE), "native_fixture_baseline_changed")
            cloud.require(all(set(row["Layers"]) == set(shared_metadata["Layers"]) for row in ancestry.values()),
                          "native_fixture_shared_layers_not_proven")
            if foreign is None:
                cloud.require(after == owner.baseline and result["images"]["protected_shared_count"] == 0,
                              "native_fixture_owned_images_remain")
            else:
                cloud.require(set(after["images"]) == owner.baseline_images | {base, foreign}
                    and result["images"]["protected_shared_count"] == 1 and result["complete"] is False
                    and "owned_images_shared_reference" in result["errors"], "native_fixture_foreign_reference_deleted")
                docker("image", "rm", "--no-prune", foreign)
                docker("image", "rm", "--no-prune", base)
            cloud.require(not owner.cleanup_monitor.thread.is_alive() and result["resource_sampling"]["count"] >= 3,
                          "native_fixture_cleanup_sampling_missing")
            case_record["baseline_and_shared_layers_preserved"] = True
    finally:
        # Literal IDs attested by our unique fixture label, including intermediate build IDs.
        images = {i: inspect(i) for i in inventory()["images"] if i not in BASELINE}
        own = {i: {"Parent": row["Parent"]} for i, row in images.items() if (row["Labels"] or {}).get(FIXTURE_LABEL) == token}
        cloud.require(not set(own) & BASELINE, "native_fixture_baseline_deletion_refused")
        for identity in cloud.image_removal_order(own, BASELINE):
            cloud.require((inspect(identity)["Labels"] or {}).get(FIXTURE_LABEL) == token, "native_fixture_owner_changed")
            docker("image", "rm", "--no-prune", identity)
        report["after_final_teardown"] = inventory()
        report["mutations"] = mutations
        report["original_baseline_restored"] = report["after_final_teardown"] == before
        (output / "native-evidence.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    cloud.require(report["original_baseline_restored"] and len(report["cases"]) == 2, "native_fixture_incomplete")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cloud.require(args.execute, "explicit_local_fixture_execution_required")
    value = run_fixture(args.output.absolute())
    print(json.dumps({"cases_passed": len(value["cases"]), "original_baseline_restored": value["original_baseline_restored"],
        "native_ten_service_qualified": False, "registry_requests": 0, "production_calls": 0}))
