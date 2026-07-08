"""Run the Phase 9 topology-dependent server steps as one evidence chain.

This wrapper exists so the user only needs to choose a topology once. It then
drives the database preparation, remote preflight, and business_api deploy
steps in a fixed order while saving JSON artifacts for each stage. Dry-run is
read-only by default; local secret env writes are opt-in unless `--apply`.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PLAN_DIR = ROOT / ".planning" / "2026-07-07-cloud-deploy-cutover"
SUPPORTED_TOPOLOGIES = ("shared-prod-db", "isolated-prod-db")


@dataclass
class StepResult:
    name: str
    status: str
    detail: str
    artifact: str = ""


def _step(name: str, status: str, detail: str, *, artifact: Path | None = None) -> StepResult:
    return StepResult(
        name=name,
        status=status,
        detail=detail,
        artifact=str(artifact) if artifact else "",
    )


def _artifact_paths(plan_dir: Path, *, topology: str, apply: bool) -> dict[str, Path]:
    suffix = "apply" if apply else "dry_run"
    artifact_dir = plan_dir / "artifacts"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    return {
        "postgres": artifact_dir / f"phase9_postgres_prepare_{topology}_{suffix}.json",
        "remote_preflight": artifact_dir / f"phase9_preflight_remote_after_{topology}_{suffix}.json",
        "deploy": artifact_dir / f"phase9_business_api_deploy_{topology}_{suffix}.json",
        "summary": artifact_dir / f"phase9_after_topology_{topology}_{suffix}.json",
    }


def _run_step(name: str, cmd: list[str], *, artifact: Path) -> StepResult:
    completed = subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip().splitlines()
        message = detail[-1] if detail else f"rc={completed.returncode}"
        return _step(name, "fail", message, artifact=artifact)
    return _step(name, "pass", "completed", artifact=artifact)


def build_commands(
    *,
    topology: str,
    apply: bool,
    write_env: bool,
    plan_dir: Path,
    env_path: Path | None,
) -> tuple[dict[str, Path], list[tuple[str, Path, list[str]]]]:
    artifacts = _artifact_paths(plan_dir, topology=topology, apply=apply)
    base = [sys.executable]
    common_env_args = ["--path", str(env_path)] if env_path else []
    postgres_prepare_args = [
        *base,
        str(ROOT / "scripts" / "phase9_postgres_prepare.py"),
        "--topology",
        topology,
        *common_env_args,
        "--json-out",
        str(artifacts["postgres"]),
        *(["--write-env"] if write_env or apply else []),
        *(["--apply"] if apply else []),
    ]
    commands: list[tuple[str, Path, list[str]]] = [
        (
            "postgres_prepare",
            artifacts["postgres"],
            postgres_prepare_args,
        ),
        (
            "remote_preflight",
            artifacts["remote_preflight"],
            [
                *base,
                str(ROOT / "scripts" / "phase9_remote_preflight.py"),
                *common_env_args,
                "--json-out",
                str(artifacts["remote_preflight"]),
            ],
        ),
        (
            "business_api_deploy",
            artifacts["deploy"],
            [
                *base,
                str(ROOT / "scripts" / "phase9_business_api_deploy.py"),
                "--target",
                "prod",
                *common_env_args,
                "--json-out",
                str(artifacts["deploy"]),
                *(["--apply"] if apply else []),
            ],
        ),
    ]
    return artifacts, commands


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--topology", choices=SUPPORTED_TOPOLOGIES, required=True)
    parser.add_argument("--plan-dir", type=Path, default=DEFAULT_PLAN_DIR)
    parser.add_argument("--path", type=Path, default=None)
    parser.add_argument("--write-env", action="store_true")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)

    artifacts, commands = build_commands(
        topology=args.topology,
        apply=args.apply,
        write_env=args.write_env,
        plan_dir=args.plan_dir,
        env_path=args.path,
    )
    steps: list[StepResult] = []
    exit_code = 0
    for name, artifact, cmd in commands:
        step = _run_step(name, cmd, artifact=artifact)
        steps.append(step)
        if step.status != "pass":
            exit_code = 2
            break
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "apply" if args.apply else "dry-run",
        "topology": args.topology,
        "steps": [asdict(step) for step in steps],
        "artifacts": {key: str(value) for key, value in artifacts.items()},
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    artifacts["summary"].write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
