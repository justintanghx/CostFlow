"""加表脚手架生成器 (scripts/scaffold_table.py): 产出全部接线段 + 生成的 DAO 语法有效 + 服务器 SQL 含 RLS。"""

from __future__ import annotations

import importlib.util
import pathlib

_PATH = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "scaffold_table.py"


def _load():
    spec = importlib.util.spec_from_file_location("scaffold_table", _PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_generates_all_sections():
    mod = _load()
    arts = mod.generate_artifacts(mod._DEMO_SPEC)
    assert set(arts) >= {
        "migration",
        "dao",
        "sync",
        "audit",
        "permission",
        "controller",
        "server_sql",
        "checklist",
    }


def test_generated_dao_is_valid_python():
    mod = _load()
    arts = mod.generate_artifacts(mod._DEMO_SPEC)
    # 生成的 DAO 是顶层 class → 必须语法正确(能 compile, 否则贴进去就崩)。
    compile(arts["dao"], "<scaffold-dao>", "exec")
    assert "class EquipmentDAO" in arts["dao"]
    for m in ("def list", "def get", "def upsert", "def soft_delete", "def restore"):
        assert m in arts["dao"]


def test_migration_and_registrations():
    mod = _load()
    arts = mod.generate_artifacts(mod._DEMO_SPEC)
    assert "CREATE TABLE IF NOT EXISTS cloud_equipment" in arts["migration"]
    assert "is_deleted" in arts["migration"] and "revision" in arts["migration"]
    assert '"equipment": _Mirror("cloud_equipment", ("id",))' in arts["sync"]
    assert '"equipment",' in arts["audit"]
    assert 'ACTION_IMPORT_EQUIPMENT = "import_equipment"' in arts["permission"]


def test_server_sql_has_rls_and_trigger():
    mod = _load()
    arts = mod.generate_artifacts(mod._DEMO_SPEC)
    sql = arts["server_sql"]
    assert "create table if not exists public.cloud_equipment" in sql
    assert "enable row level security" in sql
    assert "cf_stamp_server_time" in sql
    assert "id             text primary key" in sql


def test_per_project_adds_project_id():
    mod = _load()
    spec = {
        "name": "site_visit",
        "zh": "工地走访",
        "per_project": True,
        "columns": [{"name": "note", "type": "TEXT", "zh": "备注"}],
    }
    arts = mod.generate_artifacts(spec)
    assert "project_id" in arts["migration"]
    assert "class SiteVisitDAO" in arts["dao"]
    compile(arts["dao"], "<scaffold-dao>", "exec")
