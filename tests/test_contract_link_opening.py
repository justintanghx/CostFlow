from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from costflow.app.controllers.grid_interaction import GridInteractionMixin
from costflow.views.grid import GridRow


class _Model:
    def __init__(self, raw_cells=None):
        self._raw_cells = raw_cells or {}

    def rows(self):
        return [
            GridRow(
                row_id="cc-1",
                record_id=-1,
                level=0,
                cells={"subject_contract_names": "A\nB"},
                raw_cells=self._raw_cells,
            )
        ]


class _Grid:
    def __init__(self, raw_cells=None):
        self._raw_cells = raw_cells

    def grid_model(self):
        return _Model(self._raw_cells)


class _Status:
    def __init__(self):
        self.messages: list[str] = []

    def showMessage(self, message, _timeout):
        self.messages.append(message)


class _Window(GridInteractionMixin):
    def __init__(self):
        self._costflow_db = object()
        self._status = _Status()

    def statusBar(self):
        return self._status


def test_contract_link_user_entry_chooses_one_distinct_link(monkeypatch, qapp, request) -> None:
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    heads = [
        ({"id": "c1", "contract_name": "A", "preview_url": "https://example.test/a"}, []),
        ({"id": "c2", "contract_name": "B", "preview_url": "https://example.test/b"}, []),
    ]

    class DAO:
        def __init__(self, _db):
            pass

        def list_with_lines(self, _org_id):
            return heads

    opened: list[str] = []
    monkeypatch.setattr("costflow.db.ContractLedgerDAO", DAO)
    monkeypatch.setattr(
        "PyQt6.QtWidgets.QInputDialog.getItem",
        lambda *_args, **_kwargs: ("B — https://example.test/b", True),
    )
    monkeypatch.setattr(
        "costflow.services.link_opening.dispatch_authoritative_links",
        lambda urls: opened.extend(urls) or type("Result", (), {"ok": True})(),
    )

    window = _Window()
    assert window._v2_open_contract_links(_Grid(), "cc-1", "subject_contract_names", "preview_url")
    assert opened == ["https://example.test/b"]
    assert window._status.messages == ["正在打开链接…"]


def test_contract_link_user_entry_dedupes_same_url_without_prompt(monkeypatch, qapp) -> None:
    heads = [
        ({"id": "c1", "contract_name": "A", "preview_url": "https://example.test/shared"}, []),
        ({"id": "c2", "contract_name": "B", "preview_url": "https://example.test/shared"}, []),
    ]

    class DAO:
        def __init__(self, _db):
            pass

        def list_with_lines(self, _org_id):
            return heads

    opened: list[str] = []
    monkeypatch.setattr("costflow.db.ContractLedgerDAO", DAO)
    monkeypatch.setattr(
        "PyQt6.QtWidgets.QInputDialog.getItem",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("no prompt expected")),
    )
    monkeypatch.setattr(
        "costflow.services.link_opening.dispatch_authoritative_links",
        lambda urls: opened.extend(urls) or type("Result", (), {"ok": True})(),
    )

    window = _Window()
    assert window._v2_open_contract_links(_Grid(), "cc-1", "subject_contract_names", "preview_url")
    assert opened == ["https://example.test/shared"]


def test_contract_link_cloud_entry_uses_authoritative_row_metadata_without_local_fallback(
    monkeypatch,
    qapp,
) -> None:
    opened: list[str] = []

    class CloudWindow(_Window):
        def __init__(self):
            super().__init__()
            self._v2_cloud_snapshot = SimpleNamespace(
                presentation={
                    "metadata": {
                        "contract_links": [
                            {
                                "id": "c2",
                                "contract_name": "B",
                                "preview_url": "https://example.test/cloud-b",
                            }
                        ]
                    }
                }
            )

        def _v2_cloud_authority_active(self):
            return True

    monkeypatch.setattr(
        "costflow.db.ContractLedgerDAO.list_with_lines",
        lambda *_args: (_ for _ in ()).throw(AssertionError("local DAO fallback is forbidden")),
    )
    monkeypatch.setattr(
        "costflow.services.link_opening.dispatch_authoritative_links",
        lambda urls: opened.extend(urls) or type("Result", (), {"ok": True})(),
    )
    grid = _Grid()
    window = CloudWindow()
    sections = window._v2_build_grid_context_extra_sections(
        "cc-1",
        "subject_contract_names",
        grid=grid,
    )
    action_ids = [entry[3] for section in sections for entry in section.actions]
    source = inspect.getsource(GridInteractionMixin._v2_build_grid_context_extra_sections)

    assert action_ids == [
        "contract.open_source_record",
        "contract.open_preview_link",
        "contract.open_download_link",
    ]
    assert source.count('"contract.open_preview_link"') == 1
    assert source.count('"contract.open_download_link"') == 1
    assert window._v2_open_contract_links(
        grid,
        "cc-1",
        "subject_contract_names",
        "preview_url",
    )
    assert opened == ["https://example.test/cloud-b"]


@pytest.mark.parametrize(
    ("language", "source_label", "preview_label"),
    [
        ("zh", "查看源记录 / View source record",
         "预览文件 / 查看源记录 (Preview file / View source record)"),
        ("en", "View source record", "Preview file / View source record"),
    ],
)
def test_source_link_menu_labels_follow_language(language, source_label, preview_label, qapp):
    from costflow.services.i18n import current_language, set_language

    previous = current_language()
    try:
        set_language(language)
        window = _Window()
        window._v2_cloud_authority_active = lambda: True
        sections = window._v2_build_grid_context_extra_sections(
            "cc-1", "subject_contract_names", grid=_Grid())
        labels = {entry[3]: entry[0] for section in sections for entry in section.actions}
        assert labels["contract.open_source_record"] == source_label
        assert labels["contract.open_preview_link"] == preview_label
    finally:
        set_language(previous)


def test_default_source_entry_repeat_and_cancel(monkeypatch, qapp):
    from costflow.services.contract_source_links import contract_source_record_url
    from tests.test_contract_source_links import evidence

    cid, raw = evidence()
    url = contract_source_record_url(raw, cid)
    row = dict(id=cid, contract_name="A", source_record_url=url, has_source_proposals=True)
    window = _Window()
    window._v2_cloud_authority_active = lambda: True
    window._v2_cloud_snapshot = SimpleNamespace(presentation={"metadata": {"contract_links": [row]}})
    window._v2_resolve_source_proposals = lambda *a: (_ for _ in ()).throw(AssertionError("no resolver"))
    opened = []
    monkeypatch.setattr("costflow.services.link_opening.dispatch_authoritative_links",
                        lambda urls: opened.extend(urls) or SimpleNamespace(ok=True))
    for _ in range(2):
        assert window._v2_open_contract_links(_Grid(), "cc-1", "subject_contract_names", "preview_url")
    assert opened == [url, url]
    sections = window._v2_build_grid_context_extra_sections("cc-1", "subject_contract_names", grid=_Grid())
    labels = [entry[0] for section in sections for entry in section.actions]
    assert any("View source record" in label for label in labels)
    window._v2_cloud_snapshot.presentation["metadata"]["contract_links"].append(
        dict(id="legacy", contract_name="B", preview_url="https://example.test/file.pdf"))
    monkeypatch.setattr("PyQt6.QtWidgets.QInputDialog.getItem", lambda *a: ("", False))
    assert not window._v2_open_contract_links(_Grid(), "cc-1", "subject_contract_names", "preview_url")
    assert opened == [url, url]
    assert "_contract_proposal_workers" not in window.__dict__
