"""Run BUSINESS_SEMANTIC_PARITY_GATE from immutable JSON runner evidence."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from business_api.semantic_parity import (
    load_migration_matrix,
    run_business_semantic_parity_gate,
    write_semantic_parity_evidence,
)


class JsonEvidenceRunner:
    def __init__(self, path: Path) -> None:
        self._path = path

    def run(self, scenario: dict[str, Any]) -> dict[str, Any]:
        del scenario
        payload = json.loads(self._path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"runner evidence root must be an object: {self._path}")
        return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True, type=Path)
    parser.add_argument("--legacy-evidence", required=True, type=Path)
    parser.add_argument("--cloud-evidence", required=True, type=Path)
    parser.add_argument("--matrix", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)

    scenario = json.loads(args.scenario.read_text(encoding="utf-8"))
    if not isinstance(scenario, dict):
        raise ValueError("scenario root must be an object")
    result = run_business_semantic_parity_gate(
        matrix=load_migration_matrix(args.matrix),
        scenario=scenario,
        legacy_runner=JsonEvidenceRunner(args.legacy_evidence),
        cloud_runner=JsonEvidenceRunner(args.cloud_evidence),
    )
    written = write_semantic_parity_evidence(args.output, result)
    print(json.dumps(written, ensure_ascii=False, sort_keys=True))
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
