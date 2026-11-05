"""Real SQL regression for unassigned contract headers and source project display."""

from __future__ import annotations

import base64
import json

import pytest
from psycopg import Connection
from psycopg.rows import dict_row

from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.read_models import InvalidReadModelCursor
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn
pytestmark = [
    pytest.mark.gate_c,
    pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True),
]


def test_unassigned_contracts_page_once_and_preserve_source_project_names(postgres_dsn):
    rows = [
        ("a-null", None, {"source_record": {"fields": {"PROJECT": "Original A"}}}),
        ("b-empty", "", {"source_project_name": "Original B"}),
        (
            "c-null",
            None,
            {
                "source_project_name": "Explicit C",
                "source_record": {"fields": {"PROJECT": "Raw C"}},
            },
        ),
        ("d-null", None, {"source_record": {"fields": {"PROJECT": ["not a name"]}}}),
        ("e-mapped", "project-a", {"source_project_name": "Old source spelling"}),
        ("f-unmapped", "project-z-missing", {"source_project_name": "Original F"}),
    ]
    with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
        conn.execute(
            "insert into cloud_project_master(org_id,project_id,project_name,revision) "
            "values('local','project-a','Master Project A',1)"
        )
        for contract_id, project_id, raw in rows:
            conn.execute(
                "insert into cloud_contract_ledger"
                "(org_id,id,project_id,contract_name,contract_amount,raw_json,revision) "
                "values('local',%s,%s,%s,NULL,%s,1)",
                (contract_id, project_id, contract_id, json.dumps(raw)),
            )
        conn.execute(
            "insert into cloud_contract_ledger(org_id,id,project_id,is_deleted,revision) "
            "values('local','deleted-null',NULL,1,1)"
        )

        provider = PostgresReadModelProvider(
            postgres_dsn,
            query_runner=lambda query, params: conn.execute(query, params).fetchall(),
            query_runner_trust_jsonb=True,
        )
        contracts = []
        cursor = ""
        seen_cursors = set()
        for _ in range(len(rows) + 1):
            page = provider.contract_ledger(project_ids=(), limit=1, cursor=cursor)
            assert page["schema_version"] == "a8_contract_ledger.v1"
            assert page["lines"] == []
            contracts.extend(page["contracts"])
            if not page["has_more"]:
                assert page["next_cursor"] == ""
                break
            cursor = page["next_cursor"]
            assert cursor and cursor not in seen_cursors
            seen_cursors.add(cursor)
        else:
            pytest.fail("contract keyset did not reach its terminal page")

        assert [row["id"] for row in contracts] == [row[0] for row in rows]
        assert [row["project_id"] for row in contracts] == [row[1] for row in rows]
        assert [row["project_name"] for row in contracts] == [
            "Original A", "Original B", "Explicit C", "", "Master Project A", "Original F"
        ]
        assert [row["source_project_name"] for row in contracts] == [
            "Original A", "Original B", "Explicit C", "", "Old source spelling", "Original F"
        ]
        assert all(row["contract_amount"] is None for row in contracts)
        assert all("_source_project_raw" not in row for row in contracts)
        assert all("allocation_total" not in row for row in contracts)
        assert all("allocation_difference" not in row for row in contracts)
        assert all(row["project_ids"] == [] for row in contracts[:4])
        valid_cursor = next(iter(seen_cursors))
        cursor_data = json.loads(
            base64.urlsafe_b64decode(valid_cursor + "=" * (-len(valid_cursor) % 4))
        )
        cursor_data[-1] = ""
        invalid_cursor = base64.urlsafe_b64encode(json.dumps(cursor_data).encode()).decode()
        with pytest.raises(InvalidReadModelCursor):
            provider.contract_ledger(project_ids=(), limit=1, cursor=invalid_cursor)
        scoped = provider.contract_ledger(project_ids=("project-a",), limit=1)
        assert [row["id"] for row in scoped["contracts"]] == ["e-mapped"]
        assert scoped["contracts"][0]["project_name"] == "Master Project A"
        assert scoped["contracts"][0]["project_ids"] == ["project-a"]
        assert scoped["has_more"] is False
        assert scoped["lines"] == []
