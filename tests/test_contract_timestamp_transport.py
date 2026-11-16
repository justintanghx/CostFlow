"""Pure original-provider contract; not a PostgreSQL execution claim."""
import ast
import collections.abc
import datetime
import decimal
import json
import sys
import uuid
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from costflow.services.cloud_runtime import canonical_snapshot_content_hash  # noqa: E402


def function(path, name, namespace):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), namespace)
    return namespace[name]

restore = function(SOURCE / 'scripts/contract_publication_queries.py', 'restore_fixed_timestamp_column', {})
original = function(SOURCE / 'business_api/postgres_read_models.py', '_json_value',
    {'Any': object, 'json': json, 'UUID': uuid.UUID, 'Decimal': decimal.Decimal,
     'date': datetime.date, 'datetime': datetime.datetime, 'Mapping': collections.abc.Mapping})
SITE = ('_project_financial_snapshot_rows', 1146)


@pytest.mark.parametrize('fraction', ['', '.123456', '.12345', '.1234', '.12', '.000001'])
@pytest.mark.parametrize('offset', ['+00:00', '+05:30', '-07:00'])
def test_exact_original_datetime_and_canonical(fraction, offset):
    text = '2026-11-16T12:34:56' + fraction + offset
    actual = datetime.datetime.fromisoformat(text)
    row = {'generated_at': text, 'values': {'date_text': text}, 'other_date': text}
    restored = restore([row], SITE)[0]
    assert restored['generated_at'] == actual
    assert restored['generated_at'].utcoffset() == actual.utcoffset()
    assert restored['values'] is row['values'] and restored['other_date'] == text
    assert row['generated_at'] == text
    expected = {'rows': [], 'generated_at': original(actual)}
    observed = {'rows': [], 'generated_at': original(restored['generated_at'])}
    assert expected == observed
    assert canonical_snapshot_content_hash(expected) == canonical_snapshot_content_hash(observed)


@pytest.mark.parametrize('value', [None, 1, True, {}, [], 'infinity', '-infinity',
    '2026-11-16', '2026-11-16T12:34:56', '2026-11-16 12:34:56+00:00',
    '2026-13-16T12:34:56+00:00', '2026-11-16T12:34:56.1234567+00:00',
    '2026-11-16T12:34:56+24:00'])
def test_reject_non_timestamp(value):
    with pytest.raises(ValueError):
        restore([{'generated_at': value}], SITE)


def test_no_generic_date_conversion():
    rows = [{'generated_at': 'invalid'}]
    assert restore(rows, ('_project_financial_snapshot_rows', 1147)) is rows
    assert restore(rows, ('other', 1146)) is rows
    with pytest.raises(ValueError):
        restore([{}], SITE)
