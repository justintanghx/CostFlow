from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from phase9_after_topology import build_commands  # noqa: E402


def test_build_commands_apply_includes_apply_flags_and_artifacts(tmp_path: Path) -> None:
    plan_dir = tmp_path / "plan"
    env_path = tmp_path / "phase9.env"

    artifacts, commands = build_commands(
        topology="shared-prod-db",
        apply=True,
        write_env=False,
        plan_dir=plan_dir,
        env_path=env_path,
    )

    assert artifacts["postgres"].name == "phase9_postgres_prepare_shared-prod-db_apply.json"
    assert (
        artifacts["remote_preflight"].name
        == "phase9_preflight_remote_after_shared-prod-db_apply.json"
    )
    assert artifacts["deploy"].name == "phase9_business_api_deploy_shared-prod-db_apply.json"
    assert len(commands) == 3
    assert "--apply" in commands[0][2]
    assert "--write-env" in commands[0][2]
    assert "--apply" in commands[2][2]
    assert "--apply" not in commands[1][2]
    assert str(env_path) in commands[0][2]


def test_build_commands_dry_run_omits_apply_flags(tmp_path: Path) -> None:
    artifacts, commands = build_commands(
        topology="isolated-prod-db",
        apply=False,
        write_env=False,
        plan_dir=tmp_path / "plan",
        env_path=None,
    )

    assert artifacts["summary"].name == "phase9_after_topology_isolated-prod-db_dry_run.json"
    assert "--apply" not in commands[0][2]
    assert "--write-env" not in commands[0][2]
    assert "--apply" not in commands[2][2]
