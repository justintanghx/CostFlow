"""Qualification orchestration guards; these tests do not qualify Windows or PG."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import cloud_dev


@pytest.mark.parametrize("body", [
    '<testsuite tests="0"/>',
    '<testsuite tests="1" skipped="1"><testcase><skipped/></testcase></testsuite>',
    '<testsuite tests="1"><testcase><failure/></testcase></testsuite>',
    '<testsuite tests="2"><testcase/></testsuite>',
])
def test_incomplete_qualification_is_rejected(tmp_path, body):
    (tmp_path / "junit.xml").write_text(body)
    with pytest.raises(RuntimeError, match="Incomplete"):
        cloud_dev.require_complete_qualification(tmp_path, "finance-windows")


def test_complete_qualification_report_accepted(tmp_path):
    import json
    import xml.etree.ElementTree as ET

    nodes = json.loads((cloud_dev.ROOT / "scripts/cloud_qualification_nodes.json").read_text())
    cases = nodes["finance-windows"]
    suite = ET.Element("testsuite", tests=str(len(cases)))
    for node in cases:
        module, *classes, name = node.split("::")
        ET.SubElement(suite, "testcase", name=name,
                      classname=".".join([module[:-3].replace("/", "."), *classes]))
    ET.ElementTree(suite).write(tmp_path / "junit.xml")
    cloud_dev.require_complete_qualification(tmp_path, "finance-windows")


def test_financial_desktop_refuses_linux_before_database(monkeypatch):
    monkeypatch.setattr(cloud_dev, "os", SimpleNamespace(name="posix", environ={}))
    with pytest.raises(RuntimeError, match="Real Windows"):
        cloud_dev.check_qualification_platform("finance-windows")


@pytest.mark.parametrize("command,version,accepted", [
    ("finance-windows", 170011, True), ("finance-windows", 150008, False),
    ("finance-pg", 150008, True), ("finance-pg", 160002, False),
])
def test_database_version_is_explicit(monkeypatch, command, version, accepted):
    import psycopg

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query):
            assert query == "show server_version_num"
            return SimpleNamespace(fetchone=lambda: (version,))

    monkeypatch.setenv("COSTFLOW_TEST_POSTGRES_DSN", "synthetic-only")
    checked = []
    monkeypatch.setattr(cloud_dev, "check_test_database", lambda: checked.append(True))
    monkeypatch.setattr(psycopg, "connect", lambda dsn: Connection())
    if accepted:
        cloud_dev.check_qualification_database(command)
    else:
        with pytest.raises(RuntimeError, match="version mismatch"):
            cloud_dev.check_qualification_database(command)
    assert checked == [True]


def test_qualification_retains_all_five_financial_entries():
    windows = cloud_dev.QUALIFICATION["finance-windows"]
    assert "tests/test_financial_ledger_desktop_postgres.py" in windows
    assert "tests/test_financial_ledger_network_postgres.py" in windows
    for paths in cloud_dev.QUALIFICATION.values():
        assert len(paths) == len(set(paths))
        assert all((cloud_dev.ROOT / Path(path)).is_file() for path in paths)


def test_one_passing_case_is_not_complete_financial_qualification(tmp_path):
    (tmp_path / "junit.xml").write_text('<testsuite tests="1"><testcase/></testsuite>')
    with pytest.raises(RuntimeError, match="Incomplete"):
        cloud_dev.require_complete_qualification(tmp_path, "finance-windows")


def test_external_pytest_options_refused(monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k one_test")
    with pytest.raises(RuntimeError, match="PYTEST_ADDOPTS"):
        cloud_dev.check_qualification_platform("finance-pg")
