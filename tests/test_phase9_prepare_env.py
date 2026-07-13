from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from phase9_prepare_env import (  # noqa: E402
    DEFAULT_PUBLIC_SUPABASE_URL,
    _discover_remote_supabase,
    _discover_signing_material,
    _discover_vm_candidates,
    _fetch_remote_users,
    _parse_key_value_text,
    _parse_ssh_config,
    _pick_test_editor_username,
)


class _JsonResponse:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self) -> bytes:
        return b'{"users": []}'


def test_parse_key_value_text_reads_simple_env_style_content() -> None:
    text = """
    # comment
    bucket = costflow-123
    region=ap-shanghai
    """.strip()

    parsed = _parse_key_value_text(text)

    assert parsed == {"bucket": "costflow-123", "region": "ap-shanghai"}


def test_parse_ssh_config_reads_costflow_prod_block(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.write_text(
        """
Host costflow-prod
  HostName 124.223.205.189
  User ubuntu
  IdentityFile ~/.ssh/costflow_prod_ed25519
""".strip(),
        encoding="utf-8",
    )

    sections = _parse_ssh_config(config)

    assert sections == [
        {
            "host": "costflow-prod",
            "hostname": "124.223.205.189",
            "user": "ubuntu",
            "identityfile": "~/.ssh/costflow_prod_ed25519",
        }
    ]


def test_pick_test_editor_username_prefers_test_like_name() -> None:
    assert _pick_test_editor_username(["miles", "ceshi", "gavin"]) == "ceshi"


def test_pick_test_editor_username_falls_back_to_single_editor() -> None:
    assert _pick_test_editor_username(["editoronly"]) == "editoronly"


def test_discover_signing_material_reads_process_env_password(monkeypatch) -> None:
    monkeypatch.setenv("COSTFLOW_PFX_PASSWORD", "phase9-secret")
    values: dict[str, str] = {}

    _discover_signing_material(values)

    assert values["PHASE9_SIGNING_PFX_PASSWORD"] == "phase9-secret"
    assert os.environ["COSTFLOW_PFX_PASSWORD"] == "phase9-secret"


def test_remote_discovery_uses_filed_public_domain_not_ssh_ip(monkeypatch) -> None:
    values = {
        "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
        "PHASE9_SSH_HOST": "124.223.205.189",
        "PHASE9_SUPABASE_URL": "https://124.223.205.189:8443",
    }
    outputs = {
        "cat /srv/supabase/docker/.env": (
            "KONG_HTTPS_PORT=8443\nANON_KEY=anon\nSERVICE_ROLE_KEY=service"
        ),
        "cat ~/costflow-supabase-info.txt": "URL=http://124.223.205.189:8000",
    }
    monkeypatch.setattr(
        "phase9_prepare_env._run_ssh",
        lambda _values, command: outputs.get(command, ""),
    )

    _discover_remote_supabase(values)

    assert values["PHASE9_SUPABASE_URL"] == DEFAULT_PUBLIC_SUPABASE_URL
    assert values["PHASE9_SUPABASE_ANON_KEY"] == "anon"
    assert values["PHASE9_SERVICE_ROLE_KEY"] == "service"


def test_remote_user_discovery_requires_public_ca_and_hostname(monkeypatch) -> None:
    captured = {}

    def fake_urlopen(request, *, context, timeout):
        captured.update(request=request, context=context, timeout=timeout)
        return _JsonResponse()

    monkeypatch.setattr("phase9_prepare_env.urllib.request.urlopen", fake_urlopen)

    users = _fetch_remote_users(
        {
            "PHASE9_SUPABASE_URL": DEFAULT_PUBLIC_SUPABASE_URL,
            "PHASE9_SERVICE_ROLE_KEY": "service-role",
        }
    )

    assert users == []
    assert captured["context"].check_hostname is True
    assert captured["context"].verify_mode.name == "CERT_REQUIRED"


def test_discover_vm_candidates_reads_virtualbox_machine_folder(
    monkeypatch, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    machine_dir = home / "VirtualBox VMs" / "CleanWin11"
    machine_dir.mkdir(parents=True)
    vm_file = machine_dir / "CleanWin11.vbox"
    vm_file.write_text("<xml />", encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: home)

    candidates = _discover_vm_candidates()

    assert candidates == [str(vm_file)]
