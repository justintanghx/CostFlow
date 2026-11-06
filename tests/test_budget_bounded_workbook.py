"""Real XLSX entry regressions: bounded reading, late split headers and explicit scope."""

import asyncio
import hashlib
import selectors
import sys
from dataclasses import replace
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from openpyxl import Workbook

from business_api.file_imports import parse_import_path


def workbook(tmp_path, count=1, late=True):
    wb = Workbook()
    wb.remove(wb.active)
    for i in range(count):
        ws = wb.create_sheet(f"Project {i}")
        if late:
            ws.append(["Project", f"Project {i}"])
            ws.cell(11, 1, "Cost Codes")
            ws.cell(11, 2, "Description")
            ws.cell(12, 3, "Cost Estimate")
            ws.cell(12, 4, "Current Budget")
            ws.cell(14, 1, "01-00-0000")
            ws.cell(14, 3, 200)
            ws.cell(15, 1, "01-21-0010")
            ws.cell(15, 3, 80)
            ws.cell(16, 2, "Total")
            ws.cell(16, 3, "=C14")
        else:
            ws.append(["Cost Code", "Budget Amount"])
            ws.append(["01-21-0010", 100])
    path = tmp_path / "budget.xlsx"
    wb.save(path)
    return path


def plan(path, name="Project 0", project_id="p0"):
    return {
        "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "sheets": [
            {"sheet_name": name, "project_id": project_id, "budget_column": 3, "summary_row": 16}
        ],
    }


def test_real_entry_selects_late_split_header_without_loading_whole_workbook(tmp_path, monkeypatch):
    path = workbook(tmp_path, 100)
    import openpyxl

    original = openpyxl.load_workbook

    def bounded(*args, **kwargs):
        assert kwargs.get("read_only") is True
        return original(*args, **kwargs)

    monkeypatch.setattr(openpyxl, "load_workbook", bounded)
    parsed = parse_import_path(
        import_type="project_budget",
        filename=path.name,
        upload_path=str(path),
        column_mapping=plan(path),
    )
    assert len(parsed.rows) == 1
    row = parsed.rows[0]
    assert row["header_row_number"] == 12
    assert row["column_label_map"] == {"0": "cost_code", "1": "description", "2": "budget"}
    assert row["project_hint"] == "p0"
    assert row["validated_summary_row"] == 15
    assert row["grid"]["values"][15][2] == "200"
    from business_api.models import UserContext
    from business_api.repository import InMemoryBusinessRepository
    from business_api.secure_file_imports import (
        ImportAuthorizationError,
        ImportRequest,
        SecureImportService,
    )

    service = SecureImportService(repository=InMemoryBusinessRepository(), org_id="local")
    request = ImportRequest(
        import_type="project_budget",
        filename=path.name,
        org_id="local",
        actor_session_id="synthetic",
        idempotency_key="new-synthetic-key",
        project_ids=("p0",),
        column_mapping=plan(path),
    )
    user = UserContext(user_id="owner", org_id="local", role="super_admin")

    async def run():
        with pytest.raises(ImportAuthorizationError, match="scope_mismatch"):
            await service.authorize(user=user, request=replace(request, project_ids=("other",)))
        await service.authorize(user=user, request=request)
        report = await service._preview_report(
            request=request, parsed=parsed, payload=path.read_bytes()
        )
        assert report["sheets"] == 100 and report["rows"] == 1
        assert report["budget"]["version_records"] == 1
        assert report["budget"]["source_coded_rows"] == 2
        from business_api.import_lifecycle import ImportArchiveRejected, inspect_archive

        with pytest.raises(ImportArchiveRejected, match="sheet count"):
            inspect_archive(path.read_bytes())

    if sys.platform == "win32":
        asyncio.run(
            run(), loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())
        )
    else:
        asyncio.run(run())


def test_large_workbook_requires_sheet_selection_not_silent_subset(tmp_path):
    path = workbook(tmp_path, 9, late=False)
    with pytest.raises(ValueError, match="budget_sheet_selection_required"):
        parse_import_path(import_type="project_budget", filename=path.name, upload_path=str(path))


def test_selection_is_bound_to_file_and_unique_project(tmp_path):
    path = workbook(tmp_path, 2)
    bad = plan(path)
    bad["file_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="budget_selection_file_changed"):
        parse_import_path(
            import_type="project_budget",
            filename=path.name,
            upload_path=str(path),
            column_mapping=bad,
        )
    bad = plan(path)
    bad["sheets"].append(dict(bad["sheets"][0], sheet_name="Project 1"))
    with pytest.raises(ValueError, match="budget_selection_duplicate_project"):
        parse_import_path(
            import_type="project_budget",
            filename=path.name,
            upload_path=str(path),
            column_mapping=bad,
        )


def test_profile_rejects_coordinate_bomb_before_openpyxl(tmp_path, monkeypatch):
    path = workbook(tmp_path, late=False)
    with ZipFile(path) as z:
        data = {i.filename: z.read(i) for i in z.infolist()}
    data["xl/worksheets/sheet1.xml"] = data["xl/worksheets/sheet1.xml"].replace(
        b'r="A2"', b'r="A1048576"'
    )
    with ZipFile(path, "w", ZIP_DEFLATED) as z:
        for name, body in data.items():
            z.writestr(name, body)
    monkeypatch.setattr(
        "openpyxl.load_workbook",
        lambda *a, **k: pytest.fail("must reject before workbook allocation"),
    )
    with pytest.raises(ValueError, match="budget_.*limit"):
        parse_import_path(import_type="project_budget", filename=path.name, upload_path=str(path))


def test_ambiguous_amount_column_requires_explicit_choice(tmp_path):
    path = workbook(tmp_path)
    with pytest.raises(ValueError, match="budget_amount_column_selection_required"):
        parse_import_path(import_type="project_budget", filename=path.name, upload_path=str(path))


def test_source_percentage_footer_is_evaluated_and_zero_summary_is_preserved(tmp_path):
    from costflow.services.project_budget_workbook import _SheetFormulaCalc

    wb = Workbook()
    ws = wb.active
    ws["A1"] = 200
    ws["A2"] = "=A1*5%"
    ws["A3"] = "=A1+A2"
    calc = _SheetFormulaCalc(ws, ws)
    assert calc.value(2, 1) == 10
    assert calc.value(3, 1) == 210
    ws["A4"] = "=ROUNDUP(8.2)"
    ws["A5"] = "=ROUNDUP(-8.2)"
    ws["A6"] = "=ROUNDUP(8.21,1)"
    assert calc.value(4, 1) == 9
    assert calc.value(5, 1) == -9
    assert calc.value(6, 1) == 8.3
    ws["A7"] = '=ROUNDUP(8.21,"invalid")'
    assert calc.value(7, 1) is None
    path = workbook(tmp_path)
    from openpyxl import load_workbook

    wb = load_workbook(path)
    wb.active["C16"] = 0
    wb.save(path)
    parsed = parse_import_path(
        import_type="project_budget",
        filename=path.name,
        upload_path=str(path),
        column_mapping=plan(path),
    )
    assert parsed.rows[0]["grid"]["values"][15][2] == "0"


def test_formula_limit_cannot_be_swallowed_into_blank():
    import time

    from costflow.services.budget_workbook_reader import _BoundedCalc

    raw = {(r, 1): f"=A{r + 1}" for r in range(1, 200)}
    raw[(200, 1)] = 1
    calc = _BoundedCalc({}, raw, time.monotonic() + 30)
    with pytest.raises(ValueError, match="budget_formula_resource_limit"):
        calc.value(1, 1)


def test_serialized_grid_limit_is_checked_without_building_unbounded_json(tmp_path, monkeypatch):
    path = workbook(tmp_path, late=False)
    monkeypatch.setattr("costflow.services.budget_workbook_reader.MAX_PARSED_BYTES", 128)
    with pytest.raises(ValueError, match="budget_selected_payload_limit"):
        parse_import_path(import_type="project_budget", filename=path.name, upload_path=str(path))


def test_bad_zip_is_a_visible_file_rejection_not_a_server_error(tmp_path):
    path = tmp_path / "budget.xlsx"
    path.write_bytes(b"not an XLSX archive")
    with pytest.raises(ValueError, match="budget_invalid_workbook_metadata"):
        parse_import_path(import_type="project_budget", filename=path.name, upload_path=str(path))


def test_xml_entities_and_external_dependencies_remain_rejected(tmp_path):
    from costflow.services.budget_workbook_reader import _xml, inspect_budget_workbook

    with pytest.raises(ValueError, match="entities_not_allowed"):
        _xml(b'<!DOCTYPE a [<!ENTITY x "boom">]><a>&x;</a>')
    path = workbook(tmp_path, late=False)
    with ZipFile(path) as z:
        data = {i.filename: z.read(i) for i in z.infolist()}
    data["xl/_rels/external.xml.rels"] = (
        b'<Relationships><Relationship TargetMode="External" Type="x/oleObject" Target="file:///private"/></Relationships>'
    )
    with ZipFile(path, "w", ZIP_DEFLATED) as z:
        for name, body in data.items():
            z.writestr(name, body)
    with pytest.raises(ValueError, match="external_package_relationship"):
        inspect_budget_workbook(path)


def test_busy_reader_fails_fast_and_releases_slot(tmp_path):
    from costflow.services.budget_workbook_reader import budget_reader_slot

    path = workbook(tmp_path, late=False)
    with budget_reader_slot():
        with pytest.raises(ValueError, match="budget_parser_busy_retry"):
            parse_import_path(
                import_type="project_budget", filename=path.name, upload_path=str(path)
            )
    assert (
        len(
            parse_import_path(
                import_type="project_budget", filename=path.name, upload_path=str(path)
            ).rows
        )
        == 1
    )


def test_selected_summary_is_not_replaced_by_larger_parent_or_detail_sum(tmp_path):
    from openpyxl import load_workbook

    from costflow.cost_code import CostCodeIndex
    from costflow.services.project_budget_workbook import build_version_payload

    path = workbook(tmp_path)
    wb = load_workbook(path)
    wb.active["C14"] = 500
    wb.active["C16"] = 200
    wb.save(path)
    parsed = parse_import_path(
        import_type="project_budget",
        filename=path.name,
        upload_path=str(path),
        column_mapping=plan(path),
    )
    row = parsed.rows[0]
    version = build_version_payload(
        row,
        "p0",
        "Project 0",
        CostCodeIndex([]),
        validated_summary_row=row["validated_summary_row"],
    )
    assert version["budget_amount"] == 200
    assert version["snapshot"]["values"][13][2] == "500"
    assert version["snapshot"]["values"][14][2] == "80"


def test_total_budget_header_is_a_real_amount_candidate(tmp_path):
    from openpyxl import load_workbook

    path = workbook(tmp_path)
    wb = load_workbook(path)
    wb.active["C12"] = "Total Budget"
    wb.save(path)
    parsed = parse_import_path(
        import_type="project_budget",
        filename=path.name,
        upload_path=str(path),
        column_mapping=plan(path),
    )
    assert parsed.rows[0]["column_label_map"]["2"] == "budget"


@pytest.mark.parametrize(
    "formula, rejected", [("=G15+H15+I15", False), ("=UNKNOWN(1)", True), ("=1/0", True)]
)
def test_legitimate_blank_is_preserved_but_bad_dependency_cannot_be_omitted_from_total(
    tmp_path, formula, rejected
):
    from openpyxl import load_workbook

    path = workbook(tmp_path)
    wb = load_workbook(path)
    wb.active["C15"] = formula
    wb.active["C16"] = "=SUM(C14:C15)"
    wb.save(path)
    if rejected:
        with pytest.raises(
            ValueError,
            match="budget_selected_summary_missing|budget_selected_amount_formula_unresolved",
        ):
            parse_import_path(
                import_type="project_budget",
                filename=path.name,
                upload_path=str(path),
                column_mapping=plan(path),
            )
    else:
        parsed = parse_import_path(
            import_type="project_budget",
            filename=path.name,
            upload_path=str(path),
            column_mapping=plan(path),
        )
        assert parsed.rows[0]["grid"]["values"][14][2] == ""
        assert parsed.rows[0]["grid"]["values"][15][2] == "200"


@pytest.mark.parametrize("same_project", [False, True])
def test_apply_rejects_changed_or_duplicate_project_before_any_write(monkeypatch, same_project):
    from types import SimpleNamespace

    from business_api.file_imports import _apply_project_budget
    from business_api.models import UserContext

    async def resolve(_cur, _hint):
        pytest.fail("explicit selected IDs must never use name/number resolution")

    monkeypatch.setattr("business_api.file_imports._resolve_project_id", resolve)

    queries = []

    async def execute(query, params):
        # The deployed exact-ID correction checks active membership before
        # rejecting a missing ID or duplicate version. Permit only that read.
        assert "where org_id=%s and project_id=%s and coalesce(is_deleted,0)=0" in query
        assert params == ("local", "p0")
        queries.append(query)

    async def fetchall():
        return [{"project_id": "p0"}] if same_project else []

    row = {"project_hint": "p0", "validated_summary_row": 1}
    rows = [row, dict(row)] if same_project else [row]

    async def run():
        with pytest.raises(ValueError, match="duplicate_project_versions|identity_changed"):
            await _apply_project_budget(
                SimpleNamespace(execute=execute, fetchall=fetchall),
                rows,
                user=UserContext(user_id="owner", org_id="local", role="super_admin"),
            )

    if sys.platform == "win32":
        asyncio.run(
            run(), loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())
        )
    else:
        asyncio.run(run())
    assert len(queries) == (2 if same_project else 1)


def test_selected_project_is_rechecked_after_lock_before_budget_write(monkeypatch):
    from types import SimpleNamespace

    from business_api.file_imports import _apply_project_budget
    from business_api.models import UserContext

    async def legacy_resolve(*_args):
        pytest.fail("a decoy name or number must not replace an explicit project ID")

    monkeypatch.setattr("business_api.file_imports._resolve_project_id", legacy_resolve)
    queries = []

    async def execute(query, params):
        assert query.startswith("select project_id from cloud_project_master")
        assert "insert " not in query.lower() and "update " not in query.lower()
        queries.append((query, params))

    async def fetchall():
        # Active initially and while locking, then deleted/rebound before write.
        return [{"project_id": "p0"}] if len(queries) < 3 else []

    async def run():
        with pytest.raises(ValueError, match="budget_selected_project_identity_changed"):
            await _apply_project_budget(
                SimpleNamespace(execute=execute, fetchall=fetchall),
                [{"project_hint": "p0", "validated_summary_row": 1}],
                user=UserContext(user_id="owner", org_id="local", role="super_admin"),
            )

    if sys.platform == "win32":
        asyncio.run(run(), loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()))
    else:
        asyncio.run(run())
    assert len(queries) == 3
    assert "for update" in queries[1][0]
