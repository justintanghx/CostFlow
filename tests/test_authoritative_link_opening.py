from __future__ import annotations

import time

import pytest


@pytest.mark.parametrize("source_key", ["speed_lark", "payment_lark", "ramp"])
def test_three_sources_dispatch_persisted_authoritative_link_under_100ms(source_key: str) -> None:
    from costflow.services.link_opening import dispatch_authoritative_links

    opened: list[str] = []
    started = time.perf_counter()
    result = dispatch_authoritative_links(
        [f"https://example.test/{source_key}/row?q=a%20b"],
        opener=lambda url: opened.append(url) or True,
    )
    elapsed = time.perf_counter() - started

    assert result.ok is True
    assert opened == [f"https://example.test/{source_key}/row?q=a%20b"]
    assert elapsed < 0.1


def test_invalid_or_missing_link_fails_immediately_with_diagnostic() -> None:
    from costflow.services.link_opening import dispatch_authoritative_links

    result = dispatch_authoritative_links(["", "javascript:alert(1)"])

    assert result.ok is False
    assert result.error_code == "invalid_or_missing_link"
    assert result.message


def test_authoritative_url_preserves_encoded_query_and_fragment() -> None:
    from costflow.services.link_opening import normalize_authoritative_url

    assert (
        normalize_authoritative_url("HTTPS://Example.TEST:443/a%20b?q=%E4%B8%AD#receipt-2")
        == "https://example.test/a%20b?q=%E4%B8%AD#receipt-2"
    )


def test_contract_candidates_match_exact_names_and_dedupe_contract_or_url() -> None:
    from costflow.services.link_opening import contract_link_candidates

    contracts = [
        {"id": "c1", "contract_name": "A", "preview_url": "HTTPS://Example.test:443/a"},
        {"id": "c1", "contract_name": "A", "preview_url": "https://example.test/a"},
        {"id": "c2", "contract_name": "A Plus", "preview_url": "https://example.test/b"},
        {"id": "c3", "contract_name": "B", "preview_url": "https://example.test/b"},
    ]

    exact = contract_link_candidates("A", contracts, "preview_url")
    multi = contract_link_candidates("A Plus\n合同金额 1\nB", contracts, "preview_url")

    assert [(candidate.contract_id, candidate.name) for candidate in exact] == [("c1", "A")]
    assert [(candidate.contract_id, candidate.name) for candidate in multi] == [("c2", "A Plus")]


def test_link_entry_never_reopens_source_workbook_for_missing_link(monkeypatch) -> None:
    from costflow.app.controllers.download_controller import DownloadMixin

    class Window(DownloadMixin):
        pass

    def forbidden(*_args, **_kwargs):
        raise AssertionError("source workbook lookup must not run from UI link opening")

    monkeypatch.setattr(
        "costflow.integrations.source_ingestion.resolve_lark_attachment_for_request",
        forbidden,
    )
    record = {
        "source_key": "payment_lark",
        "source_artifact_path": "slow-source.xlsx",
        "request_no": "REQ-1",
        "url": "",
    }

    messages: list[str] = []
    monkeypatch.setattr(
        "costflow.app.controllers.download_controller.QMessageBox.information",
        lambda _parent, _title, message: messages.append(message),
    )

    assert Window()._v2_open_authoritative_record_link(record) is False
    assert messages


def test_detached_grid_link_gesture_uses_its_own_authorized_cache(loaded_window, monkeypatch):
    from costflow.services.link_opening import LinkDispatchResult
    from costflow.views.app_widgets import V2GridDetachedDialog
    from costflow.views.grid import GridRow
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    monkeypatch.setattr(window, "_v2_cloud_authority_active", lambda: True)
    window._v2_view_mode = ViewMode.FLOW
    window._v2_dyn_grid.set_view_mode(ViewMode.FLOW)
    window._v2_dyn_grid.set_rows(
        [
            GridRow(
                "same-row",
                1,
                0,
                cells={"request_no": "MAIN"},
                raw_cells={"flow_url": "https://example.test/main"},
            ),
        ]
    )
    detached = V2GridDetachedDialog(window)
    detached.grid.set_rows(
        [
            GridRow(
                "same-row",
                1,
                0,
                cells={"request_no": "DETACHED"},
                raw_cells={"flow_url": "https://example.test/detached"},
            ),
        ]
    )
    opened = []

    def dispatch(values):
        opened.extend(values)
        return LinkDispatchResult(True, tuple(values))

    monkeypatch.setattr("costflow.services.link_opening.dispatch_authoritative_links", dispatch)
    monkeypatch.setattr(
        window,
        "_v2_resolve_record_link",
        lambda *_: (_ for _ in ()).throw(AssertionError("link click must not resolve source data")),
    )
    try:
        detached.grid.rowDoubleClicked.emit("same-row", "request_no")
        assert opened == ["https://example.test/detached"]
    finally:
        detached.close()
        detached.deleteLater()


def test_formal_link_column_negotiation_preserves_previous_contract_shape():
    from costflow.services.runtime_presentation import (
        PRESENTATION_CONTRACT_VERSION,
        presentation_contract_payload,
    )

    for view in ("flow", "cost_code"):
        current = presentation_contract_payload(view)
        previous = presentation_contract_payload(view, "costflow.view_presentation.v2")
        assert current["version"] == PRESENTATION_CONTRACT_VERSION
        assert "flow_url" in current["display_fields"]
        assert "flow_url" not in previous["display_fields"]
        assert "flow_url" not in previous["required_fields"]


@pytest.mark.parametrize("source_key", ["speed_lark", "payment_lark", "ramp"])
def test_link_user_entry_dispatches_each_source_without_slow_lookup(
    monkeypatch,
    source_key: str,
) -> None:
    from costflow.app.controllers.download_controller import DownloadMixin
    from costflow.services.link_opening import LinkDispatchResult

    dispatched: list[str] = []
    status_messages: list[tuple[str, int]] = []

    class StatusBar:
        def showMessage(self, text: str, timeout: int) -> None:
            status_messages.append((text, timeout))

    class Window(DownloadMixin):
        def statusBar(self):
            return StatusBar()

    def dispatch(values):
        dispatched.extend(values)
        return LinkDispatchResult(ok=True, opened=tuple(values))

    monkeypatch.setattr("costflow.services.link_opening.dispatch_authoritative_links", dispatch)
    started = time.perf_counter()
    ok = Window()._v2_open_authoritative_record_link(
        {
            "source_key": source_key,
            "url": f"https://example.test/{source_key}/authoritative",
            "source_artifact_path": "must-not-be-read.xlsx",
        }
    )

    assert ok is True
    assert time.perf_counter() - started < 0.1
    assert dispatched == [f"https://example.test/{source_key}/authoritative"]
    from costflow.services.i18n import t

    assert status_messages and status_messages[0] == (t("link.opening"), 1500)


def test_link_user_entry_reports_missing_authoritative_link(monkeypatch) -> None:
    from costflow.services.i18n import current_language

    previous_language = current_language()
    from costflow.app.controllers.download_controller import DownloadMixin
    from costflow.services.i18n import set_language

    messages: list[tuple[str, str]] = []

    class Window(DownloadMixin):
        pass

    monkeypatch.setattr(
        "costflow.app.controllers.download_controller.QMessageBox.information",
        lambda _parent, title, message: messages.append((title, message)),
    )

    try:
        set_language("en")
        assert Window()._v2_open_authoritative_record_link({"source_key": "payment_lark"}) is False
        assert messages == [("Open Link", "No valid current link is available for this record.")]
    finally:
        set_language(previous_language)


def test_flow_presentation_preserves_authoritative_url_outside_display_cell() -> None:
    from costflow.services.right_click_actions import SelectionResolver
    from costflow.services.runtime_presentation import normalize_runtime_presentation_row

    url = "https://www.larksuite.com/base/authoritative-row"
    structure, values = normalize_runtime_presentation_row(
        "flow",
        row_key="flow-row-1",
        raw={},
        values={
            "row_kind": "detail",
            "source_key": "speed_lark",
            "record_key": "record-1",
            "row_id": "source-row-1",
            "record_id": 1,
            "attachment": url,
            "has_attachment": True,
            "attachment_count": 1,
        },
    )

    assert values["attachment"] == "yes"
    assert values["flow_url"] == url

    context = SelectionResolver().resolve(
        view_key="flow",
        rows=[{**structure, "values": values}],
        selected_row_ids=["source-row-1"],
    )
    assert len(context.rows) == 1
    assert context.rows[0].flow_url == url
