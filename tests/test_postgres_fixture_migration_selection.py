"""Pure fixture migration selection; no PostgreSQL connection or migration run."""

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_business_api_postgres_roundtrip import _fixture_projection_migrations


def _migrations(*versions):
    from business_api.source_contract_schema import migration_contracts
    from scripts.phase9_shadow_gate import Migration
    fixed = {item["version"]: Migration(version=item["version"], filename=item["filename"],
             sha256=item["ledger_sha256"], sql=item["sql"])
             for item in migration_contracts(Path(__file__).resolve().parents[1])}
    return tuple(fixed.get(version) or SimpleNamespace(version=version, sql=f"migration {version}")
                 for version in versions)


@pytest.mark.parametrize(("ceiling", "expected"), [
    ("055", ("019", "025", "031", "055")),
    ("056", ("019", "025", "031", "055", "056")),
    ("057", ("019", "025", "031", "055", "056", "057", "090")),
    ("077", ("019", "025", "031", "055", "056", "057", "077", "090")),
    ("086", ("019", "025", "031", "055", "056", "057", "077", "086", "090")),
    ("090", ("019", "025", "031", "055", "056", "057", "077", "086", "089", "090")),
    ("091", ("019", "025", "031", "055", "056", "057", "077", "086", "089", "090", "091")),
])
def test_fixture_preserves_ceiling_and_applies_input_counter_once(ceiling, expected):
    available = _migrations("001", "019", "020", "025", "030", "031", "055", "056",
                            "057", "077", "086", "089", "090", "091")
    selected = _fixture_projection_migrations(available, ceiling)

    assert tuple(migration.version for migration in selected) == tuple(sorted(set(expected) | {"091"}))
    assert sum(migration.version == "090" for migration in selected) == int(ceiling >= "057")
    assert all(any(migration is original for original in available) for migration in selected)


def test_fixture_rejects_duplicate_input_migration():
    with pytest.raises(ValueError, match="exactly one.*090"):
        _fixture_projection_migrations(_migrations("057", "090", "090"), "090")


@pytest.mark.parametrize("ceiling", ["077", "090"])
def test_restricted_catalog_loads_actual_input_migration_once(ceiling):
    from scripts.phase9_shadow_gate import Migration, discover_migrations

    root = Path(__file__).resolve().parents[1]
    current_catalog = discover_migrations(root)
    assert tuple(migration.version for migration in current_catalog) == (
        *(f"{number:03d}" for number in range(13, 87)), "090")
    # Keep exercising the archived 013-086 fallback and the now-explicit 090.
    catalog = tuple(migration for migration in current_catalog if migration.version <= "086")
    selected = _fixture_projection_migrations(catalog, ceiling)
    explicit = _fixture_projection_migrations(current_catalog, ceiling)
    assert [migration.version for migration in explicit].count("090") == 1
    recovery = [migration for migration in selected if migration.version == "090"]
    assert len(recovery) == 1 and isinstance(recovery[0], Migration)
    expected_sql = (root / "business_api/sql/090_recovery_input_revisions.sql").read_text(encoding="utf-8")
    expected_sql = expected_sql.replace("\r\n", "\n").replace("\r", "\n")
    assert recovery[0].sql == expected_sql
    assert recovery[0].sha256 == hashlib.sha256(expected_sql.encode("utf-8")).hexdigest()
    assert all(migration.version <= ceiling or migration.version in {"090", "091"} for migration in selected)
    assert [migration.version for migration in selected].index("057") < len(selected) - 1

    # If discovery gains 090 later, use that exact object once, with no second
    # synthetic migration entry or duplicate SQL application.
    future = _fixture_projection_migrations((*catalog, recovery[0]), "090")
    assert [migration for migration in future if migration.version == "090"] == recovery
    assert next(migration for migration in future if migration.version == "090") is recovery[0]


def test_fixture_requires_dependency_table_before_input_counter():
    with pytest.raises(ValueError, match="requires migration 057"):
        _fixture_projection_migrations(_migrations("056", "090"), "077")


def test_fixture_rejects_duplicate_source_evidence_migration():
    with pytest.raises(ValueError, match="exactly one.*091"):
        _fixture_projection_migrations(_migrations("057", "090", "091", "091"), "091")


def test_dedicated_092_lane_adds_exact_fixed_pair_without_catalog_expansion():
    from business_api.source_contract_schema import MIGRATIONS
    from scripts.phase9_shadow_gate import discover_migrations
    catalog = discover_migrations(Path(__file__).resolve().parents[1])
    assert len(catalog) == 75
    result = _fixture_projection_migrations(catalog, "092")
    for version, filename, checksum in MIGRATIONS:
        matches = [m for m in result if m.version == version]
        assert len(matches) == 1
        assert (matches[0].filename, matches[0].sha256) == (filename, checksum)
    assert len(discover_migrations(Path(__file__).resolve().parents[1])) == 75


@pytest.mark.parametrize("ceiling", ["093", "094", "999", "092_extra"])
def test_fixture_rejects_unapproved_ceiling(ceiling):
    with pytest.raises(ValueError, match="ceiling"):
        _fixture_projection_migrations(_migrations("057", "090"), ceiling)


def test_fixture_rejects_future_catalog_even_with_old_ceiling():
    with pytest.raises(ValueError, match="unapproved migration"):
        _fixture_projection_migrations(_migrations("057", "090", "093"), "092")


def test_fixture_rejects_modified_fixed_journal_sql():
    from dataclasses import replace
    journal = _migrations("092")[0]
    with pytest.raises(ValueError, match="identity differs"):
        _fixture_projection_migrations((*_migrations("057", "090"), replace(journal, sql=journal.sql+'-- drift')), "092")


def test_fixture_rejects_duplicate_journal():
    with pytest.raises(ValueError, match="exactly one.*092"):
        _fixture_projection_migrations(_migrations("057", "090", "092", "092"), "092")


@pytest.mark.parametrize("mask", range(8))
def test_092_fixture_only_omits_absent_role_revokes(mask):
    from tests.test_business_api_postgres_roundtrip import _fixture_092_existing_role_revoke

    selected = _fixture_projection_migrations(_migrations("057", "090"), "092")
    original = next(m.sql for m in selected if m.version == "092")
    names = ("anon", "authenticated", "service_role")
    roles = [name for bit, name in enumerate(names) if mask & (1 << bit)]
    statement = "revoke all on public.business_source_contract_rebuilds from anon, authenticated, service_role;"
    expected = ("revoke all on public.business_source_contract_rebuilds from " + ", ".join(roles) + ";"
                if roles else "")
    transformed = _fixture_092_existing_role_revoke(original, set(roles))
    assert transformed == original.replace(statement, expected)
    assert original.count(statement) == 1
    for invalid in (original.replace(statement, ""), original + statement):
        with pytest.raises(ValueError, match="exactly one canonical"):
            _fixture_092_existing_role_revoke(invalid, set(roles))


def test_schedule_candidate_profile_adds_only_hash_bound_093():
    from business_api.source_contract_schema import MIGRATIONS
    from scripts.phase9_shadow_gate import discover_migrations
    from tests.test_business_api_postgres_roundtrip import (
        _SOURCE_SCHEDULE_FILENAME,
        _SOURCE_SCHEDULE_PROFILE,
        _SOURCE_SCHEDULE_SHA256,
    )

    root = Path(__file__).resolve().parents[1]
    catalog = discover_migrations(root)
    baseline = _fixture_projection_migrations(catalog, "092")
    selected = _fixture_projection_migrations(catalog, _SOURCE_SCHEDULE_PROFILE)
    assert selected[:-1] == baseline
    migration = selected[-1]
    assert (migration.version, migration.filename, migration.sha256) == (
        "093", _SOURCE_SCHEDULE_FILENAME, _SOURCE_SCHEDULE_SHA256)
    assert hashlib.sha256(migration.sql.encode()).hexdigest() == _SOURCE_SCHEDULE_SHA256
    assert _fixture_projection_migrations((*catalog, migration), _SOURCE_SCHEDULE_PROFILE)[-1] is migration
    assert discover_migrations(root) == catalog
    assert [item[0] for item in MIGRATIONS] == ["091", "092"]


@pytest.mark.parametrize("change", ["filename", "sha256", "sql"])
def test_schedule_candidate_profile_rejects_modified_identity(change):
    from dataclasses import replace

    from tests.test_business_api_postgres_roundtrip import _SOURCE_SCHEDULE_PROFILE

    available = _migrations("057", "090")
    migration = _fixture_projection_migrations(available, _SOURCE_SCHEDULE_PROFILE)[-1]
    changed = replace(migration, **{change: getattr(migration, change) + "drift"})
    with pytest.raises(ValueError, match="schedule migration identity differs"):
        _fixture_projection_migrations((*available, changed), _SOURCE_SCHEDULE_PROFILE)


def test_schedule_candidate_profile_rejects_duplicates_and_future_catalog():
    from tests.test_business_api_postgres_roundtrip import _SOURCE_SCHEDULE_PROFILE

    available = _migrations("057", "090")
    migration = _fixture_projection_migrations(available, _SOURCE_SCHEDULE_PROFILE)[-1]
    with pytest.raises(ValueError, match="exactly one.*093"):
        _fixture_projection_migrations((*available, migration, migration), _SOURCE_SCHEDULE_PROFILE)
    with pytest.raises(ValueError, match="unapproved migration"):
        _fixture_projection_migrations(_migrations("057", "090", "094"), _SOURCE_SCHEDULE_PROFILE)


def test_schedule_candidate_profile_rejects_local_sql_drift(monkeypatch):
    from tests.test_business_api_postgres_roundtrip import _SOURCE_SCHEDULE_PROFILE

    original_read = Path.read_bytes

    def changed(path):
        result = original_read(path)
        return result + b"-- drift" if path.name == "093_source_schedule_persistence.sql" else result

    monkeypatch.setattr(Path, "read_bytes", changed)
    with pytest.raises(ValueError, match="schedule migration identity differs"):
        _fixture_projection_migrations(_migrations("057", "090"), _SOURCE_SCHEDULE_PROFILE)


@pytest.mark.parametrize("mask", range(8))
def test_093_fixture_only_omits_absent_platform_roles(mask):
    from tests.test_business_api_postgres_roundtrip import (
        _SOURCE_SCHEDULE_PROFILE,
        _fixture_093_existing_role_revoke,
    )

    original = _fixture_projection_migrations(_migrations("057", "090"), _SOURCE_SCHEDULE_PROFILE)[-1].sql
    roles = [role for bit, role in enumerate(("anon", "authenticated", "service_role"))
             if mask & (1 << bit)]
    prefix = ("revoke all on public.business_api_source_schedule_configs,\n"
              "  public.business_api_source_schedule_heads,public.business_api_source_schedule_slots\n"
              "  from ")
    statement = prefix + "anon,authenticated,service_role;"
    expected = prefix + ",".join(roles) + ";" if roles else ""
    assert _fixture_093_existing_role_revoke(original, set(roles)) == original.replace(statement, expected)
    assert "from public,costflow_business;" in original
    for invalid in (original.replace(statement, ""), original + statement):
        with pytest.raises(ValueError, match="exactly one canonical"):
            _fixture_093_existing_role_revoke(invalid, set(roles))
