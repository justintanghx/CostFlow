from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from phase9_prepare_env import (  # noqa: E402
    _discover_signing_material,
    _discover_vm_candidates,
    _parse_key_value_text,
    _parse_ssh_config,
    _pick_test_editor_username,
)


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
