from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from production_capacity_fixture import with_capacity

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_admin_service_hardening as admin  # noqa: E402
import production_deploy_gate as deploy_gate  # noqa: E402
import sfh_admin_compose as sfh  # noqa: E402
from phase9_admin_service_hardening import _compose_admin_service_patched  # noqa: E402

CURRENT_IMAGE = "sha256:" + "c" * 64
ROLLBACK_IMAGE = "sha256:" + "d" * 64
BACKUP_TARGET = "9" * 64


@pytest.mark.parametrize("failure", ["none", "health", "unknown", "old137"])
def test_companion_switch_and_restore_share_the_ingress_fence(tmp_path, monkeypatch, failure):
    from image_only_controller import UncertainCommandOutcome
    from single_lock_release import ProductionWriteLock

    owner = ProductionWriteLock()
    monkeypatch.setattr(owner, "assert_owned", lambda: None)
    source_path = "/home/ubuntu/costflow-2429-sfh-test"
    monkeypatch.setattr(sfh, "Path", lambda value: tmp_path / value.removeprefix("/home/ubuntu/").removeprefix("/home/ubuntu")
                        if value.startswith("/home/ubuntu") else Path(value))
    monkeypatch.setattr(sfh, "_receipt", lambda root, name, obj: (root/name).write_text(json.dumps(obj)))
    monkeypatch.setattr(sfh, "sfh_identity_verifier", lambda guard: "f"*64)
    actor = "00000000-0000-4000-8000-000000000001"
    services = {"costflow-admin": "admin_service", "costflow-business-api": "business_api"}
    bindings = {name: {"service": svc,"image": sfh.SFH_API if svc=="business_api" else sfh.SFH_PRIOR_ADMIN,
        "workdir": "/home/ubuntu/supabase/docker","project": "supabase","compose_files": ["/home/ubuntu/original.yml"]}
        for name, svc in services.items()}
    bindings["costflow-projection-job-executor"] = {"image": sfh.SFH_API}
    patches = sfh.sfh_compose_services(actor, "f"*64, api_image=sfh.SFH_API)
    models = {svc: {enabled: {"services":{svc: {"state": str(enabled)}}} for enabled in (True,False)}
              for svc in services.values()}
    monkeypatch.setattr(sfh,"sfh_compose_preview",lambda *_: {
        svc: {"original_model_sha256":sfh._model_digest(v[False]),"candidate_model_sha256":sfh._model_digest(v[True])}
        for svc,v in models.items()})
    active = {}
    events = []
    stopped = {}

    class Gateway:
        gateway = {"Id":"gateway","Image":"gateway_image"}
        parked = False

        def inspect(self, name):
            if name == "costflow-projection-job-executor":
                return {"State":{"Running":True},"Image":sfh.SFH_API,"Id":"stable-worker"}
            for original in services:
                if name in (original+"True", original+"False"):
                    name = original
                    break
            service = services[name]
            current = active.get(service,False)
            patch = patches[service] if current else {}
            files = list(bindings[name]["compose_files"])
            if current:
                files.append(str(tmp_path/"costflow-2429-sfh-test"/(service+".sfh.json")))
            identity = name+str(current)
            return {"Id": identity,"State":{"Running":identity not in stopped,
                    "ExitCode":stopped.get(identity,0),"OOMKilled":False},"Image":patch.get("image",bindings[name]["image"]),
                    "Config":{"Labels":{"com.docker.compose.project.config_files":",".join(files)},
                              "Env":[k+"="+v for k,v in patch.get("environment",{}).items()]},
                    "Mounts":[{"Type":"bind","Destination":sfh.SFH_MOUNT,"Source":sfh.SFH_SECRET,"RW":False}]
                        if patch.get("volumes") else []}

        def stop(self, identity, seconds):
            stopped[identity] = 137 if failure=="old137" and identity=="costflow-business-apiFalse" else 0
            if stopped[identity]==137:
                raise RuntimeError("Graceful drain failed")

        def run(self,args):
            if args[:2] == ["docker","start"]:
                del stopped[args[-1]]
                return b""
            if args[:2] == ["docker","image"]:
                return args[-1].encode()
            if args[:2] == ["docker","exec"]:
                return ("1"*64 + "  /usr/local/kong/nginx-kong.conf\n").encode()
            service = args[-1]
            enabled = any(str(a).endswith(".sfh.json") for a in args)
            if "config" in args:
                return json.dumps(models[service][enabled]).encode()
            events.append(("switch",service,enabled))
            if failure=="unknown" and service=="business_api" and enabled:
                raise UncertainCommandOutcome("fixture")
            active[service] = enabled
            name = next(n for n,s in services.items() if s==service)
            stopped.pop(name+str(enabled),None)

        def kong_proxy_status(self, *_):
            return "503" if self.parked else "200"

        def fence_kong(self):
            events.append("fence")
            self.parked = True
            sfh._receipt(self.root, "kong-drain-intent.json", {
                "container":"gateway", "image":"gateway_image", "restore_override":"",
                "proxy_sha256":"0"*64,"workers":[[123,"original-worker"]],
                "namespace_pids":[12],"reload_at":"2026-11-25T00:00:00Z"})
            return {(123,"original-worker"):True}

        def finish_kong_requests(self, _):
            events.append("drained")

        def restore_kong_proxy(self, _):
            events.append("reopen")
            self.parked = False

    gateway = Gateway()
    def gateway_for_operation(lock, directory, *_):
        gateway.root = directory
        return gateway
    monkeypatch.setattr(sfh,"_controlled_gateway",gateway_for_operation)
    def check(stage):
        return not (failure=="health" and stage=="business_api:enabled")
    kwargs = {"bindings":bindings,"actor_id":actor,"receipt_directory":source_path,
              "deadline":(datetime.now(UTC)+timedelta(minutes=10)).isoformat(),"preflight":lambda:True,"check":check}
    if failure == "none":
        sfh.switch_sfh_companion(owner,**kwargs)
        assert active == {"admin_service":True,"business_api":True}
        sfh.switch_sfh_companion(owner,**{**kwargs,"restore_from":source_path,
                                         "receipt_directory":source_path+"-restore"})
        assert not any(active.values())
        assert events.count("reopen")==2
    else:
        with pytest.raises(RuntimeError):
            sfh.switch_sfh_companion(owner,**kwargs)
        if failure=="unknown":
            assert active=={"admin_service":True} and "reopen" not in events
            assert (tmp_path/"costflow-2429-sfh-test"/"sfh-uncertain.json").exists()
            sfh.switch_sfh_companion(owner, **{**kwargs,"restore_from":source_path,
                                             "receipt_directory":source_path+"-reconciled"})
            assert not any(active.values()) and events.count("fence")==1
            assert events.count("reopen")==1
        else:
            assert not any(active.values()) and events.count("reopen")==1
            if failure == "old137":
                assert ("switch","business_api",True) not in events
                assert not stopped.get("costflow-business-apiFalse")
    assert events[:2] == ["fence","drained"]


def test_sfh_preview_preserves_complete_chains_and_only_changes_scoped_fields(monkeypatch):
    api, secondary = "costflow-business-api", "costflow-admin"
    bindings = {}
    for name, service, count in ((api, "business_api", 69), (secondary, "admin_service", 7)):
        bindings[name] = {"service": service, "image": CURRENT_IMAGE, "workdir": "/home/ubuntu/supabase/docker",
                          "project": "supabase", "compose_files": [f"/home/ubuntu/bound/{i}.yml" for i in range(count)]}
    patches = admin.sfh_compose_services("00000000-0000-4000-8000-000000000001", "e"*64, api_image=CURRENT_IMAGE)
    assert set(patches) == {"business_api", "admin_service"}
    assert patches["admin_service"]["image"] == "sha256:8bba84836fae58adb4a44680742ec263034163fb42ab4acdac1c2e712627e63e"
    drift = None

    def observed(args, *, input, capture_output, timeout, check):
        if args[1] == "inspect":
            binding = bindings[args[-1]]
            key = args[-2]
            value = (",".join(binding["compose_files"]) if "config_files" in key else
                     binding["workdir"] if "working_dir" in key else binding["service"] if "service" in key else
                     binding["project"] if "project" in key else CURRENT_IMAGE + " true")
        elif args[1] == "image":
            value = CURRENT_IMAGE
        else:
            service = args[-1]
            binding = next(row for row in bindings.values() if row["service"] == service)
            files = [args[i+1] for i, item in enumerate(args) if item == "-f"]
            assert files == binding["compose_files"] + (["-"] if input else [])
            entry = {"image": "incumbent", "environment": {"BUSINESS_OTHER": "preserve"},
                     "networks": {"default": None},
                     "volumes": [{"type": "bind", "source": "/old", "target": "/existing", "read_only": True}]}
            if input:
                patch = json.loads(input)["services"][service]
                entry["image"] = patch["image"]
                entry["environment"].update(patch["environment"])
                entry["volumes"].extend(patch.get("volumes", []))
                if drift is not None and service == "business_api":
                    if drift == "network":
                        entry["networks"] = {}
                    else:
                        entry["volumes"][0]["read_only"] = False
            value = json.dumps({"services": {service: entry}})
        return subprocess.CompletedProcess(args, 0, stdout=value.encode(), stderr=b"")

    monkeypatch.setattr(subprocess, "run", observed)
    original = admin.sfh_compose_preview(bindings, {"services": patches})
    assert {s: row["file_count"] for s,row in original.items()} == {"business_api": 69, "admin_service": 7}
    for service, row in original.items():
        assert row["rollback_argv"][-7:] == ["up", "-d", "--no-deps", "--no-build", "--pull", "never", service]
    for field in ("network", "mount"):
        drift = field
        with pytest.raises(ValueError, match="Unexpected resolved"):
            admin.sfh_compose_preview(bindings, {"services": patches})


def test_compose_patch_adds_explicit_phase9a_admin_flags() -> None:
    original = """
services:
  admin_service:
    build: ./admin_service
    environment:
      SUPABASE_URL: "http://kong:8000"
      SERVICE_ROLE_KEY: "${SERVICE_ROLE_KEY}"
      ADMIN_USER_IDS: "${ADMIN_USER_IDS}"
    expose:
      - "8080"
  studio:
    image: supabase/studio:latest
""".lstrip()

    patched = _compose_admin_service_patched(original)

    assert 'ADMIN_API_ENABLE_DOCS: "${ADMIN_API_ENABLE_DOCS:-0}"' in patched
    assert 'ALLOW_PUBLIC_ACCOUNT_REQUESTS: "${ALLOW_PUBLIC_ACCOUNT_REQUESTS:-0}"' in patched
    assert patched.index("      ADMIN_USER_IDS") < patched.index("      ADMIN_API_ENABLE_DOCS")
    assert patched.index("      ALLOW_PUBLIC_ACCOUNT_REQUESTS") < patched.index("    expose:")
    assert "    build:" not in patched
    assert "PHASE9_ADMIN_SERVICE_IMAGE is required" in patched
    assert 'max-size: "10m"' in patched
    assert 'max-file: "3"' in patched


def test_compose_patch_replaces_existing_phase9a_admin_flags() -> None:
    original = """
services:
  admin_service:
    build: ./admin_service
    environment:
      ADMIN_API_ENABLE_DOCS: "1"
      ALLOW_PUBLIC_ACCOUNT_REQUESTS: "1"
    expose:
      - "8080"
""".lstrip()

    patched = _compose_admin_service_patched(original)

    assert 'ADMIN_API_ENABLE_DOCS: "${ADMIN_API_ENABLE_DOCS:-0}"' in patched
    assert 'ALLOW_PUBLIC_ACCOUNT_REQUESTS: "${ALLOW_PUBLIC_ACCOUNT_REQUESTS:-0}"' in patched
    assert 'ADMIN_API_ENABLE_DOCS: "1"' not in patched
    assert 'ALLOW_PUBLIC_ACCOUNT_REQUESTS: "1"' not in patched


def test_compose_patch_adds_environment_section_when_missing() -> None:
    original = """
services:
  admin_service:
    build: ./admin_service
    expose:
      - "8080"
""".lstrip()

    patched = _compose_admin_service_patched(original)

    assert "    environment:\n" in patched
    assert 'ADMIN_API_ENABLE_DOCS: "${ADMIN_API_ENABLE_DOCS:-0}"' in patched
    assert patched.index("    environment:") < patched.index("    expose:")


def test_apply_uses_gate_and_prebuilt_image_without_production_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate_path = tmp_path / "gate.json"
    gate_path.write_text(
        json.dumps(
            with_capacity({
                "schema": deploy_gate.SCHEMA,
                "captured_at": "2026-09-02T07:55:00+00:00",
                "root_total_bytes": 40 * 1024**3,
                "root_free_bytes": 23 * 1024**3,
                "root_usage_percent": 43,
                "projected_deploy_bytes": 2 * 1024**3,
                "projected_post_deploy_free_bytes": 21 * 1024**3,
                "backup_dir_bytes": 200 * 1024**2,
                "backups": {
                    "hourly": {
                        "kind": "export",
                        "target_sha256": BACKUP_TARGET,
                        "completed_at": "2026-09-02T07:00:00+00:00",
                        "reference": "/opt/costflow/backups/hourly/current.dump",
                        "bytes": 123,
                        "sha256": "6" * 64,
                        "readback_verified": True,
                        "complete": True,
                    },
                    "daily_secondary": {
                        "kind": "export",
                        "target_sha256": BACKUP_TARGET,
                        "completed_at": "2026-09-02T01:30:00+00:00",
                        "reference": "onedrive:CostFlow/daily/current.dump",
                        "bytes": 456,
                        "sha256": "7" * 64,
                        "readback_verified": True,
                        "complete": True,
                    },
                },
                "images": {
                    "current": [CURRENT_IMAGE],
                    "rollback": [ROLLBACK_IMAGE],
                    "installed": [CURRENT_IMAGE, ROLLBACK_IMAGE],
                },
                "service_images": {"admin_service": CURRENT_IMAGE},
                "rollback_service_images": {"admin_service": ROLLBACK_IMAGE},
                "ready": True,
            })
        ),
        encoding="utf-8",
    )
    commands: list[str] = []

    def fake_ssh(_values, command: str, *, timeout: int = 60):
        commands.append(command)
        if "image inspect --format" in command:
            stdout = (
                ROLLBACK_IMAGE + "\n" if ROLLBACK_IMAGE in command else CURRENT_IMAGE + "\n"
            )
        elif "config --services" in command:
            stdout = "admin_service\n"
        elif "inspect --format '{{json .}}'" in command:
            stdout = json.dumps(
                {
                    "Image": CURRENT_IMAGE,
                    "State": {"Running": True},
                    "HostConfig": {
                        "LogConfig": {
                            "Type": "json-file",
                            "Config": {"max-size": "10m", "max-file": "3"},
                        }
                    },
                }
            )
        else:
            stdout = ""
        return subprocess.CompletedProcess(["ssh"], 0, stdout=stdout, stderr="")

    monkeypatch.setattr(admin, "_ssh", fake_ssh)
    monkeypatch.setattr(admin, "_copy_remote_file", lambda *_args: None)
    monkeypatch.setattr(admin, "_upload_text", lambda *_args: None)
    monkeypatch.setattr(
        admin,
        "_probe_remote",
        lambda *_args: {
            "/admin-api/docs": "404",
            "/admin-api/openapi.json": "404",
            "/admin-api/account-requests": "404",
            "/admin-api/admin/users": "401",
            "/business-api/version": "426",
        },
    )
    steps = admin.apply_plan(
        {admin.ADMIN_IMAGE_ENV_KEY: CURRENT_IMAGE},
        {
            "server_dir": "/srv/supabase/docker",
            "env_path": "/srv/supabase/docker/.env",
            "compose_path": "/srv/supabase/docker/docker-compose.yml",
            "compose_file": "docker-compose.yml",
            "admin_image_reference": CURRENT_IMAGE,
            "env_changed": True,
            "compose_changed": True,
            "env_new": "PHASE9_ADMIN_SERVICE_IMAGE=" + CURRENT_IMAGE + "\n",
            "compose_new": "services: {}\n",
        },
        production_deploy_gate=gate_path,
        expected_production_deploy_gate_sha256=hashlib.sha256(gate_path.read_bytes()).hexdigest(),
        expected_backup_target_sha256=BACKUP_TARGET,
        expected_current_image_ids={CURRENT_IMAGE},
        expected_rollback_image_ids={ROLLBACK_IMAGE},
        expected_admin_image_id=CURRENT_IMAGE,
        expected_admin_rollback_image_id=ROLLBACK_IMAGE,
        generated_at=datetime(2026, 9, 2, 8, 0, tzinfo=UTC),
    )

    assert any(step.name == "verify:production-deploy-gate" for step in steps)
    assert any("--no-build --pull never admin_service" in command for command in commands)
    assert not any(" up -d --build " in command for command in commands)


def test_apply_rolls_back_restart_even_when_remote_files_were_already_current(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[str] = []

    monkeypatch.setattr(
        admin,
        "load_production_deploy_gate",
        lambda *_args, **_kwargs: {
            "sha256": "8" * 64,
            "images": {"current": [CURRENT_IMAGE], "rollback": [ROLLBACK_IMAGE]},
        },
    )

    def fake_ssh(_values, command: str, *, timeout: int = 60):
        commands.append(command)
        if "image inspect --format" in command:
            stdout = ROLLBACK_IMAGE + "\n" if ROLLBACK_IMAGE in command else CURRENT_IMAGE + "\n"
            return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")
        if "config --services" in command:
            return subprocess.CompletedProcess([], 0, stdout="admin_service\n", stderr="")
        if ".costflow-admin-rollback-" in command:
            return subprocess.CompletedProcess([], 0, stdout="", stderr="")
        if " up -d " in command:
            return subprocess.CompletedProcess([], 23, stdout="", stderr="restart failed")
        return subprocess.CompletedProcess([], 0, stdout="", stderr="")

    monkeypatch.setattr(admin, "_ssh", fake_ssh)
    monkeypatch.setattr(admin, "_upload_text", lambda *_args: None)

    with pytest.raises(RuntimeError, match="approved rollback image started"):
        admin.apply_plan(
            {admin.ADMIN_IMAGE_ENV_KEY: CURRENT_IMAGE},
            {
                "server_dir": "/srv/supabase/docker",
                "env_path": "/srv/supabase/docker/.env",
                "compose_path": "/srv/supabase/docker/docker-compose.yml",
                "compose_file": "docker-compose.yml",
                "admin_image_reference": CURRENT_IMAGE,
                "env_changed": False,
                "compose_changed": False,
                "env_new": "",
                "compose_new": "",
            },
            production_deploy_gate=Path("gate.json"),
            expected_production_deploy_gate_sha256="7" * 64,
            expected_backup_target_sha256=BACKUP_TARGET,
            expected_current_image_ids={CURRENT_IMAGE},
            expected_rollback_image_ids={ROLLBACK_IMAGE},
            expected_admin_image_id=CURRENT_IMAGE,
            expected_admin_rollback_image_id=ROLLBACK_IMAGE,
            generated_at=datetime(2026, 9, 2, 8, 0, tzinfo=UTC),
        )

    assert any(".costflow-admin-rollback-" in command for command in commands)
