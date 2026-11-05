"""Project scope identity cannot depend on the database's locale ordering."""

import psycopg
import pytest
from psycopg.rows import dict_row

from business_api.project_analysis_outputs import SCHEMA_VERSION
from business_api.project_runtime_outputs import read_project_generations
from business_api.read_models import ReadModelUnavailable
from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


def published(project_id, **overrides):
    return {
        "project_id": project_id,
        "schema_version": SCHEMA_VERSION,
        "payload": {"projection_revision": "302"},
        "content_hash": "a" * 64,
        "pending": False,
        "terminal_blocked": False,
        **overrides,
    }


def test_generation_identity_uses_one_order_across_database_collations():
    # en_US.UTF-8 puts lowercase a before uppercase B; Python does the reverse.
    rows = [published("a1c9fc4f"), published("B001"), published("S0351")]
    result = read_project_generations(lambda *_: rows, org_id="local",
                                      project_ids=("B001", "S0351", "a1c9fc4f"))
    assert [row[0] for row in result] == ["B001", "S0351", "a1c9fc4f"]
    assert result == read_project_generations(lambda *_: list(reversed(rows)),
                                             org_id="local", project_ids=("a1c9fc4f", "S0351", "B001"))


@pytest.mark.parametrize("rows", [
    [published("B001"), published("B001"), published("a1c9fc4f")],
    [published("a1c9fc4f", terminal_blocked=True), published("B001")],
    [published("a1c9fc4f", pending=True), published("B001")],
    [published("a1c9fc4f", payload={}), published("B001")],
])
def test_normalizing_order_preserves_publication_rejections(rows):
    with pytest.raises(ReadModelUnavailable):
        read_project_generations(lambda *_: rows, org_id="local",
                                 project_ids=("a1c9fc4f", "B001"))


def test_generation_scope_roundtrip_with_mixed_case_ids(postgres_dsn):
    with psycopg.connect(postgres_dsn, autocommit=True, row_factory=dict_row) as conn:
        conn.execute("""insert into cloud_project_master(org_id,project_id,project_name)
          values('local','B001','Project B'),('local','a1c9fc4f','Project a'),
                ('local','S0351','Project S')""")
        conn.execute("""insert into business_project_analysis_heads
          (org_id,project_id,revision,schema_version,manifest)
          select org_id,project_id,1,%s,
            jsonb_build_object('facts',jsonb_build_object('content_hash',repeat('a',64)))
          from cloud_project_master""", (SCHEMA_VERSION,))
        conn.execute("""insert into business_project_runtime_snapshots
          (org_id,project_id,revision,view_key,contract_version,payload,manifest,content_hash)
          select org_id,project_id,1,'project_facts',%s,'{}',
            '{"projection_revision":"302"}',repeat('a',64) from cloud_project_master""",
                     (PRESENTATION_CONTRACT_VERSION,))
        result = read_project_generations(lambda q, p: conn.execute(q, p).fetchall(),
                                          org_id="local", project_ids=("a1c9fc4f", "B001", "S0351"))
        assert [row[0] for row in result] == ["B001", "S0351", "a1c9fc4f"]
