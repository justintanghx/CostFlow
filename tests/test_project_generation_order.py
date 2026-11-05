"""Project scope identity cannot depend on the database's locale ordering."""

import pytest

from business_api.project_analysis_outputs import SCHEMA_VERSION
from business_api.project_runtime_outputs import read_project_generations
from business_api.read_models import ReadModelUnavailable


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
