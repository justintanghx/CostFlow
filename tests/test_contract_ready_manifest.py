"""Version-independent candidate wiring; no database connection or release."""
import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import release_promotion_manifest as manifest  # noqa: E402

from business_api import app  # noqa: E402
from business_api import source_contract_schema as schema  # noqa: E402


class Runtime:
    def __init__(self, checks):
        body = schema.migration_contracts(ROOT)[1]['sql'].split('language plpgsql as $$', 1)[1].split('$$;', 1)[0]
        self.rows = iter([{'legacy_ready': True}, checks, {'prosrc': body}])
        self.commands = []

    def connection(self):
        return self

    def cursor(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, query):
        self.commands.append(query)

    async def fetchone(self):
        return next(self.rows)


def test_candidate_ready_requires_fixed_schema_on_same_runtime_cursor():
    pool = Runtime(dict.fromkeys(schema.schema_checks(), True))
    asyncio.run(app._require_postgres_ready(pool))
    assert pool.commands[1] == schema.schema_readback_sql()
    assert all('set role' not in query.lower() for query in pool.commands)


def test_legacy_ready_does_not_hide_missing_contract_protection():
    values = dict.fromkeys(schema.schema_checks(), True)
    values['journal_runtime_rls_active'] = False
    with pytest.raises(ValueError, match='not ready'):
        asyncio.run(app._require_postgres_ready(Runtime(values)))


def test_manifest_uses_pinned_092_not_highest_filename(monkeypatch):
    def forbidden_glob(*args):
        raise AssertionError('migration identity must not scan highest filename')
    monkeypatch.setattr(Path, 'glob', forbidden_glob)
    assert manifest._database_migration_identity() == {
        'version': '092', 'filename': '092_source_contract_rebuilds.sql'}


def test_contract_profile_is_separate_from_historical_server_evidence(monkeypatch):
    def historical_not_requested():
        raise AssertionError('new contract profile must not use 042/043 expectations')
    monkeypatch.setattr(manifest, '_tracked_deploy_migration_expectations', historical_not_requested)
    result = manifest._contract_server_migration_expectations()
    assert result['profile'] == schema.PROFILE
    assert result['ordered_ledger'][-2:] == [
        dict(version=v, filename=n, sha256=h) for v, n, h in schema.MIGRATIONS]
    assert result['migration_ceiling'] == '092'
    assert result['scheduler_093_included'] is False
    assert result['production_qualified'] is False


def test_package_import_needs_no_scripts_path_in_subprocess():
    import subprocess

    code = ('import sys; from pathlib import Path; '
            'sys.path=[p for p in sys.path if Path(p).name != "scripts"]; '
            'import scripts.release_promotion_manifest as m; '
            'assert m._contract_server_migration_expectations()["migration_ceiling"] == "092"')
    result = subprocess.run([sys.executable, '-B', '-c', code], cwd=ROOT,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('protected,expected',[(True,200),(False,503)])
def test_actual_ready_route_uses_runtime_schema_guard(monkeypatch,protected,expected):
    import httpx

    from business_api.config import Settings
    from tests.test_source_contract_recovery_entry import app_with_repository
    application=app_with_repository()
    checks=dict.fromkeys(schema.schema_checks(),True)
    checks['journal_runtime_rls_active']=protected
    pool=Runtime(checks)
    application.state.async_postgres_pool=pool
    monkeypatch.setattr(Settings,'is_production',property(lambda self:True))
    async def get():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application),base_url='http://test') as client:
            return await client.get('/ready')
    result=asyncio.run(get())
    assert result.status_code==expected
    assert pool.commands[1]==schema.schema_readback_sql()
    if not protected:
        assert result.json()['code']=='production_database_not_ready'
