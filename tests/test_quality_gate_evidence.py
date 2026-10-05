"""Credential redaction must preserve real JUnit failures and XML boundaries."""

from __future__ import annotations

import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from scripts import phase7s_pytest_lanes as lanes


@pytest.mark.parametrize("credential", [
    "password=synthetic-secret",
    "password='synthetic secret'",
    'password="synthetic secret"',
    "password='synthetic\\' secret'",
    'password="synthetic\\" secret"',
    "password='synthetic-secret",
    'password="synthetic-secret',
    "password='synthetic-secret\\",
    'password="synthetic-secret\\',
    "password='synthetic\nsecret'",
    "password='synthetic\\\nsecret'",
    "password=[redacted]]synthetic-secret",
    "postgresql://synthetic-user:synthetic-secret@localhost:5432/test",
    "POSTGRES://synthetic-user:synthetic-secret@localhost/test",
], ids=["bare", "single", "double", "escaped-single", "escaped-double",
        "unfinished-single", "unfinished-double", "dangling-single", "dangling-double",
        "multiline", "escaped-newline", "placeholder-prefix",
        "postgresql-uri", "postgres-uri"])
def test_junit_redacts_each_xml_value_without_crossing_elements(tmp_path, credential):
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", tests="3", failures="1", errors="1", skipped="1")
    cases = [ET.SubElement(suite, "testcase", classname="tests.synthetic", name=f"test_{i}")
             for i in range(3)]
    cases[0].set("name", "test_boundary[" + credential + "]")
    failure = ET.SubElement(cases[0], "failure", message=credential)
    failure.text = "Failure details: " + credential
    failure.tail = "Tail details: " + credential
    error = ET.SubElement(cases[1], "error", message="independent 'quoted' failure")
    error.text = "Keep this traceback: assertion at synthetic.py:17"
    skip = ET.SubElement(cases[2], "skipped", message="independent skip")
    skip.text = "Keep the capability reason"
    path = tmp_path / "pytest.junit.xml"
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)

    lanes._sanitize_evidence_file(path)

    sanitized = path.read_text(encoding="utf-8")
    assert "secret" not in sanitized
    assert "synthetic-user" not in sanitized
    assert "[redacted]" in sanitized
    parsed = ET.parse(path).getroot()
    actual_cases = list(parsed.iter("testcase"))
    assert len(actual_cases) == 3
    assert lanes._junit_counts(path) == {"tests": 3, "failures": 1, "errors": 1, "skipped": 1}
    assert actual_cases[0].find("failure") is not None
    assert actual_cases[1].find("error").attrib == error.attrib
    assert actual_cases[1].find("error").text == error.text
    assert actual_cases[2].find("skipped").text == skip.text
    assert not lanes.complete_junit(path, [f"tests/synthetic.py::test_{i}" for i in range(3)])
    previous = path.read_bytes()
    lanes._sanitize_evidence_file(path)
    assert path.read_bytes() == previous


def test_junit_redacts_decoded_entities_comments_and_processing_instructions(tmp_path):
    path = tmp_path / "pytest.junit.xml"
    path.write_text(
        '<testsuite tests="1" failures="1" errors="0" skipped="0">'
        '<!--password=synthetic-secret--><?diagnostic password="synthetic-secret"?>'
        '<testcase classname="tests.synthetic" name="test_real">'
        '<failure message="password=&quot;synthetic&#32;secret&quot;">'
        'postgresql://synthetic-user:synthetic&#45;secret@localhost/test; '
        'assert a &lt; b &amp; keep the traceback</failure></testcase></testsuite>',
        encoding="utf-8",
    )
    lanes._sanitize_evidence_file(path)
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    root = ET.fromstring(path.read_bytes(), parser=parser)
    assert "synthetic" not in root.find("testcase/failure").get("message")
    assert "assert a < b & keep the traceback" in root.find("testcase/failure").text
    assert len(list(root)) == 3
    assert "synthetic-secret" not in path.read_text(encoding="utf-8")
    assert lanes._junit_counts(path) == {"tests": 1, "failures": 1, "errors": 0, "skipped": 0}


def test_junit_redacts_password_attributes_and_properties(tmp_path):
    path = tmp_path / "pytest.junit.xml"
    path.write_text(
        '<testsuite tests="1" failures="1" errors="0" skipped="0">'
        '<properties><property name="password" value="synthetic-secret"/>'
        '<property name="safe" value="keep diagnostic"/></properties>'
        '<testcase classname="tests.synthetic" name="test_real" password="synthetic-secret">'
        '<failure message="keep failure">keep traceback</failure></testcase></testsuite>',
        encoding="utf-8",
    )
    lanes._sanitize_evidence_file(path)
    root = ET.parse(path).getroot()
    assert root.find("testcase").get("password") == "[redacted]"
    assert root.find("properties/property").get("value") == "[redacted]"
    assert root.findall("properties/property")[1].get("value") == "keep diagnostic"
    assert root.find("testcase/failure").text == "keep traceback"
    assert "synthetic-secret" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("contents", [
    b'<testsuite><testcase password="synthetic-secret"></testsuite>',
    b'<testsuite><failure>password=synthetic-secret',
    b'<testsuite><failure>&unknown;</failure></testsuite>',
    b'<testsuite/>extra password=synthetic-secret',
    b'<testsuite password="synthetic-secret\xff"/>',
    b'<!DOCTYPE testsuite [<!ENTITY credential "synthetic-secret">]><testsuite>&credential;</testsuite>',
    b'<!DOCTYPE testsuite SYSTEM "file:///synthetic-private"><testsuite/>',
    b'',
], ids=["mismatched", "truncated", "unknown-entity", "trailing-data", "invalid-utf8",
        "internal-doctype", "external-doctype", "empty"])
def test_invalid_or_declared_junit_is_withheld_and_never_accepted(tmp_path, contents):
    path = tmp_path / "pytest.junit.xml"
    path.write_bytes(contents)
    with pytest.raises(lanes.LaneConfigurationError, match="invalid JUnit.*withheld") as caught:
        lanes._sanitize_evidence_file(path)
    assert "synthetic-secret" not in str(caught.value)
    assert "synthetic-secret" not in path.read_text(encoding="utf-8")
    with pytest.raises(ET.ParseError):
        ET.parse(path)
    with pytest.raises(ET.ParseError):
        lanes.complete_junit(path, ["tests/synthetic.py::test_real"])


def test_credential_free_junit_is_not_rewritten(tmp_path):
    path = tmp_path / "pytest.junit.xml"
    contents = (b'<?xml version="1.0" encoding="utf-8"?>\r\n'
                b'<testsuite tests="1" failures="0" errors="0" skipped="0">'
                b'<testcase classname="tests.synthetic" name="test_real"/></testsuite>')
    path.write_bytes(contents)
    lanes._sanitize_evidence_file(path)
    assert path.read_bytes() == contents
    assert lanes.complete_junit(path, ["tests/synthetic.py::test_real"])


def test_real_failed_pytest_junit_keeps_cases_diagnostics_and_nonzero_outcome(tmp_path):
    source = tmp_path / "test_synthetic_junit.py"
    source.write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('value', [1], ids=[\"password='synthetic-secret\"])\n"
        "def test_failure(value):\n"
        "    raise AssertionError('KEEP_FAILURE_DIAGNOSTIC')\n"
        "def test_pass():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    report = tmp_path / "pytest.junit.xml"
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=",
         str(source), f"--junit-xml={report}"],
        cwd=tmp_path, capture_output=True, timeout=30,
    )
    assert completed.returncode == 1
    lanes._sanitize_evidence_file(report)
    assert lanes._junit_counts(report) == {"tests": 2, "failures": 1, "errors": 0, "skipped": 0}
    root = ET.parse(report).getroot()
    assert len(list(root.iter("testcase"))) == 2
    failure = next(root.iter("failure"))
    assert "KEEP_FAILURE_DIAGNOSTIC" in failure.text
    assert "synthetic-secret" not in report.read_text(encoding="utf-8")
    assert not lanes.complete_junit(report, [
        "test_synthetic_junit.py::test_failure[password='synthetic-secret]",
        "test_synthetic_junit.py::test_pass",
    ])
