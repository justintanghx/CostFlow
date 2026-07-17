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


def _load_json_object(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as stream:
        payload = json.load(stream)
    if not isinstance(payload, dict):
        raise ValueError(f"JSON root must be an object: {path}")
    return payload


class JsonEvidenceRunner:
    def __init__(self, path: Path) -> None:
        self._path = path

    def run(self, scenario: dict[str, Any]) -> dict[str, Any]:
        del scenario
        return _load_json_object(self._path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True, type=Path)
    parser.add_argument("--legacy-evidence", required=True, type=Path)
    parser.add_argument("--cloud-evidence", required=True, type=Path)
    parser.add_argument("--matrix", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)

    scenario = _load_json_object(args.scenario)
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
