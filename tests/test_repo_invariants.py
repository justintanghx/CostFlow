"""Executable repository invariants promoted from unstructured prose rules.

Replaces mechanically enforceable claims previously maintained only in
AGENTS.md and docs/DEVELOPMENT.md with deterministic AST, hash, and encoding
guards executed in gate_a / CI.
"""

from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path

from scripts.phase9_encoding_guard import MOJIBAKE_MARKERS

ROOT = Path(__file__).resolve().parents[1]

FROZEN_LEGACY_TRANSFORMER_REL = Path("costflow/integrations/legacy_lark_ramp_transformer.py")
FROZEN_LEGACY_TRANSFORMER_SHA256 = (
    "6375d20e7c8b282211be4d04f431651e343ec6f0afcdbd663bd1ca96573c8202"
)

_FORBIDDEN_LAUNCHER_IMPORTS = frozenset(
    {
        "business_api",
        "costflow.contract_engine",
        "costflow.db",
        "costflow.loader",
        "costflow.split_engine",
        "pandas",
        "sqlite3",
    }
)

_LEGACY_SCRIPT_DIR_JOIN_ALLOWLIST: dict[str, int] = {
    "costflow/project_map.py": 1,
    "costflow/unit_loader.py": 1,
}

_PROTECTED_ENV_KEYS = frozenset(
    {
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "TEMP",
        "TMP",
        "CODEX_HOME",
    }
)

_SCRIPT_DIR_JOIN_RE = re.compile(r"\bos\.path\.join\s*\(\s*script_dir\b")


def _iter_py_files(base: Path) -> list[Path]:
    if not base.exists():
        return []
    return sorted(p for p in base.rglob("*.py") if "__pycache__" not in p.parts)


def _imported_modules(tree: ast.Module) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def test_costflow_package_never_imports_launcher() -> None:
    violations: list[str] = []
    for path in _iter_py_files(ROOT / "costflow"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for mod in _imported_modules(tree):
            if mod == "CostFlow" or mod.startswith("CostFlow."):
                violations.append(f"{path.relative_to(ROOT).as_posix()} imports {mod}")
    assert not violations, f"costflow must never import CostFlow launcher: {violations}"


def test_costflow_root_domain_modules_never_import_pyqt6() -> None:
    violations: list[str] = []
    for path in sorted((ROOT / "costflow").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for mod in _imported_modules(tree):
            if mod == "PyQt6" or mod.startswith("PyQt6."):
                violations.append(f"{path.relative_to(ROOT).as_posix()} imports {mod}")
    assert not violations, f"costflow root domain modules must stay Qt-free: {violations}"


def test_playwright_imports_restricted_to_integrations() -> None:
    violations: list[str] = []
    for area in ("costflow", "business_api", "admin_service", "ai_gateway"):
        for path in _iter_py_files(ROOT / area):
            rel = path.relative_to(ROOT).as_posix()
            if rel.startswith("costflow/integrations/"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for mod in _imported_modules(tree):
                if mod == "playwright" or mod.startswith("playwright."):
                    violations.append(f"{rel} imports {mod}")
    assert not violations, f"playwright must live only under costflow/integrations/: {violations}"


def test_browser_credentials_and_desktop_ui_never_in_server_or_workers() -> None:
    server_forbidden = ("playwright", "chrome_profile", "keyring", "storage_state", "PyQt6")
    worker_forbidden = ("playwright", "chrome_profile", "keyring", "storage_state")
    violations: list[str] = []

    for area in ("business_api", "admin_service", "ai_gateway"):
        for path in _iter_py_files(ROOT / area):
            text = path.read_text(encoding="utf-8")
            rel = path.relative_to(ROOT).as_posix()
            for token in server_forbidden:
                if token in text:
                    violations.append(f"{rel} references forbidden desktop token '{token}'")

    for path in _iter_py_files(ROOT / "costflow" / "workers"):
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(ROOT).as_posix()
        for token in worker_forbidden:
            if token in text:
                violations.append(f"{rel} references forbidden browser credential token '{token}'")

    assert not violations, f"browser/desktop credential boundary violated: {violations}"


def test_legacy_lark_ramp_transformer_is_frozen_byte_for_byte() -> None:
    path = ROOT / FROZEN_LEGACY_TRANSFORMER_REL
    assert path.is_file(), f"frozen transformer missing: {FROZEN_LEGACY_TRANSFORMER_REL}"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert digest == FROZEN_LEGACY_TRANSFORMER_SHA256, (
        f"{FROZEN_LEGACY_TRANSFORMER_REL} is frozen byte-for-byte; "
        f"expected {FROZEN_LEGACY_TRANSFORMER_SHA256}, got {digest}"
    )


def test_launchers_remain_thin_wiring_layers() -> None:
    budgets = {
        ROOT / "CostFlow.py": 220,
        ROOT / "costflow" / "app" / "bootstrap.py": 120,
    }
    for path, max_lines in budgets.items():
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        rel = path.relative_to(ROOT).as_posix()
        assert len(lines) <= max_lines, f"{rel} grew to {len(lines)} lines (budget {max_lines})"
        tree = ast.parse(text, filename=str(path))
        imported = _imported_modules(tree)
        bad = sorted(
            mod
            for mod in imported
            if any(mod == f or mod.startswith(f"{f}.") for f in _FORBIDDEN_LAUNCHER_IMPORTS)
        )
        assert not bad, f"{rel} must remain a thin wiring layer; forbidden imports: {bad}"


def test_path_resolution_uses_paths_module_ratchet() -> None:
    actual: dict[str, int] = {}
    for path in _iter_py_files(ROOT / "costflow"):
        rel = path.relative_to(ROOT).as_posix()
        if rel == "costflow/paths.py":
            continue
        hits = sum(
            1
            for line in path.read_text(encoding="utf-8").splitlines()
            if _SCRIPT_DIR_JOIN_RE.search(line)
        )
        if hits:
            actual[rel] = hits

    unexpected = {
        rel: count
        for rel, count in actual.items()
        if count > _LEGACY_SCRIPT_DIR_JOIN_ALLOWLIST.get(rel, 0)
    }
    assert not unexpected, (
        "New direct os.path.join(script_dir, ...) calls found; use costflow/paths.py instead: "
        f"{unexpected}"
    )


def test_storage_lifecycle_audit_is_strictly_inventory_only() -> None:
    path = ROOT / "scripts" / "storage_lifecycle_audit.py"
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text, filename=str(path))
    destructive_attrs = {"rmtree", "unlink", "rmdir", "removedirs", "remove"}
    call_violations = [
        f"line {node.lineno}: .{node.attr}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr in destructive_attrs
    ]
    assert not call_violations, (
        f"storage_lifecycle_audit.py must remain read-only: {call_violations}"
    )
    flag_violations = [flag for flag in ("--delete", "--prune", "--rm", "--wipe") if flag in text]
    assert not flag_violations, (
        f"storage_lifecycle_audit.py must not add delete/prune CLI modes: {flag_violations}"
    )


def test_repo_automation_forbids_destructive_git_and_home_env_mutation() -> None:
    git_violations: list[str] = []
    env_violations: list[str] = []

    for area in ("costflow", "scripts"):
        for path in _iter_py_files(ROOT / area):
            text = path.read_text(encoding="utf-8")
            rel = path.relative_to(ROOT).as_posix()
            for lineno, line in enumerate(text.splitlines(), start=1):
                if "git clean" in line or "reset --hard" in line:
                    git_violations.append(f"{rel}:{lineno}")
            tree = ast.parse(text, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if (
                            isinstance(target, ast.Subscript)
                            and isinstance(target.value, ast.Attribute)
                            and target.value.attr == "environ"
                            and isinstance(target.slice, ast.Constant)
                            and target.slice.value in _PROTECTED_ENV_KEYS
                        ):
                            env_violations.append(f"{rel}:{node.lineno} ({target.slice.value})")

    assert not git_violations, f"Destructive git command in repo code: {git_violations}"
    assert not env_violations, f"Protected user/temp env mutation in repo code: {env_violations}"


def test_tracked_source_and_docs_utf8_no_mojibake() -> None:
    issues: list[str] = []
    candidates: list[Path] = []
    for name in ("AGENTS.md", "CONTEXT.md"):
        p = ROOT / name
        if p.is_file():
            candidates.append(p)
    for area in ("costflow", "business_api", "scripts"):
        candidates.extend(_iter_py_files(ROOT / area))
    if (ROOT / "docs").exists():
        candidates.extend(sorted((ROOT / "docs").rglob("*.md")))

    for path in candidates:
        raw = path.read_bytes()
        rel = path.relative_to(ROOT).as_posix()
        if b"\x00" in raw[:4096]:
            issues.append(f"{rel}: NUL byte detected")
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            issues.append(f"{rel}: invalid UTF-8 ({exc})")
            continue
        for marker, desc in MOJIBAKE_MARKERS.items():
            if marker in text:
                issues.append(f"{rel}: {desc}")
                break

    assert not issues, f"Encoding/mojibake violations found: {issues}"


def test_agents_md_stays_minimal_and_repo_free_of_scratch_dumps() -> None:
    agents = ROOT / "AGENTS.md"
    assert agents.is_file(), "AGENTS.md missing"
    size = agents.stat().st_size
    assert size <= 1024, (
        f"AGENTS.md grew to {size} bytes (budget 1024); move enforceable rules into tests/lints"
    )

    forbidden_root_files = (
        "progress.md",
        "task_plan.md",
        "findings.md",
        *sorted(p.name for p in ROOT.glob("pytest_out*.txt")),
    )
    existing_junk = [name for name in forbidden_root_files if (ROOT / name).exists()]
    assert not existing_junk, f"Unstructured scratch/stdout dumps at repo root: {existing_junk}"

    cursor_dir = ROOT / ".cursor"
    if cursor_dir.exists():
        local_path_leaks = [
            p.relative_to(ROOT).as_posix()
            for p in cursor_dir.rglob("*")
            if p.is_file()
            and re.search(
                r"[A-Za-z]:\\Users\\|/Users/", p.read_text(encoding="utf-8", errors="ignore")
            )
        ]
        assert not local_path_leaks, f"Machine-local paths in .cursor/: {local_path_leaks}"


def test_effective_leaf_amount_and_contract_id_attribution_contracts() -> None:
    from costflow.cost_rollup import (
        budget_leaf_codes,
        effective_leaf_amount,
        resolve_contract_attribution_id,
    )

    # Recurring eval failure #1: unsplit leaf must honor admin_amount_override over stale split_amount
    assert (
        effective_leaf_amount(1200.0, 1200.0, admin_amount_override=800.0, is_split_child=False)
        == 800.0
    )
    assert (
        effective_leaf_amount(1200.0, 1200.0, admin_amount_override=0.0, is_split_child=False)
        == 0.0
    )
    assert (
        effective_leaf_amount(1000.0, 600.0, admin_amount_override=900.0, is_split_child=True)
        == 600.0
    )

    # Recurring eval failure #2: contract attribution matches strictly by contract_id, never label text
    assert resolve_contract_attribution_id("c1", ["c1", "c2"]) == "c1"
    assert resolve_contract_attribution_id("Concrete Master", ["c1", "c2"]) is None
    assert resolve_contract_attribution_id(None, ["c1"]) is None

    # Recurring eval failure #3: parent subtotals deduplicated when child budgets exist
    leaves = budget_leaf_codes(
        {
            "01-00-0000": 1000.0,
            "01-01-0000": 1000.0,
            "01-01-0001": 600.0,
            "01-01-0002": 400.0,
        }
    )
    assert leaves == {"01-01-0001", "01-01-0002"}
