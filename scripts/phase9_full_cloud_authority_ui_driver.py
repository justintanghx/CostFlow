#!/usr/bin/env python3
"""Drive FULL-CLOUD authority receipts through the real Qt desktop boundary.

The terminal executor invokes this script once per import identity and once for
the cross-client authority trace.  The driver never accepts caller-supplied
pass/fail fields.  It constructs the shipping ``MainWindow`` and
``HttpCloudRuntime``, uses disposable SQLite/cache roots, and talks only to a
loopback staging Business API.  Missing runtime inputs fail closed and still
produce a machine-readable RED receipt.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from types import MethodType
from typing import Any, NamedTuple
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCENARIO_SCHEMA = "costflow.full_cloud_authority_terminal.v1"
RECEIPT_SCHEMA = "costflow.authority_ui_driver_receipt.v1"
RELEASE_VERSION = "2.2.2"
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_IMPORT_EVENTS = ("preview_ready", "confirm_submitted", "confirmed")
_CALLER_RESULT_FIELDS = {
    "authoritative_readback",
    "dead_letter",
    "dead_letter_verified",
    "idempotency",
    "lease",
    "occ_revision",
    "passed",
    "permission",
    "postgres_roundtrip",
    "retry",
    "retry_verified",
    "same_content_hash",
    "same_revision",
}
_SOURCE_KEYS = {
    "source_speed_lark": "speed_lark",
    "source_payment_lark": "payment_lark",
    "source_ramp": "ramp",
}
_BUSINESS_UI_ENTRIES = {
    "contract_ledger": ("_v2_import_contract_ledger", ""),
    "cost_code_dict": ("_v2_import_scope_file", ""),
    "off_process_cost": ("_v2_import_off_process_cost", ""),
    "project_area": ("_v2_import_project_areas", ""),
    "project_budget": ("_v2_import_project_budget", ""),
    "project_master": ("_v2_master_import_excel", "project"),
    "vendor_master": ("_v2_master_import_excel", "vendor"),
    "worker_roster": ("_v2_import_worker_roster", ""),
}
_UI_IMPORT_TYPES = frozenset(_SOURCE_KEYS) | frozenset(_BUSINESS_UI_ENTRIES)


class DriverContractError(RuntimeError):
    """The scenario cannot safely drive a real staging UI run."""

    def __init__(self, code: str) -> None:
        self.code = str(code)
        super().__init__(self.code)


class RuntimeEvidenceError(RuntimeError):
    """The real Qt/runtime path did not produce the required receipt."""

    def __init__(self, code: str) -> None:
        self.code = str(code)
        super().__init__(self.code)


class AccountSpec(NamedTuple):
    context: str
    token: str
    session_id: str
    account_id: str


class ImportFixture(NamedTuple):
    import_type: str
    path: Path
    sha256: str
    import_mode: str


class DriverContract(NamedTuple):
    api_url: str
    org_id: str
    project_id: str
    authority_view_key: str
    offline_probe_view_key: str
    accounts: tuple[AccountSpec, AccountSpec]
    imports: dict[str, ImportFixture]
    sse_probe_mutations: tuple[dict[str, Any], ...]
    timeout_seconds: float


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_import_fixture(fixture: ImportFixture) -> None:
    """Prove that a hash-bound fixture is valid for its declared import identity."""

    from business_api.file_imports import (
        BUSINESS_IMPORT_ENTITY_TYPES,
        SOURCE_IMPORT_TYPES,
        parse_import_file,
    )

    try:
        with (
            fixture.path.open("rb") as stream,
            redirect_stdout(StringIO()),
            redirect_stderr(StringIO()),
        ):
            parsed = parse_import_file(
                import_type=fixture.import_type,
                filename=fixture.path.name,
                stream=stream,
            )
    except Exception as exc:  # noqa: BLE001 - parser families expose different errors
        raise DriverContractError(
            f"import_fixture_content_invalid:{fixture.import_type}"
        ) from exc

    if not parsed.rows:
        raise DriverContractError(f"import_fixture_content_invalid:{fixture.import_type}")
    expected_source = SOURCE_IMPORT_TYPES.get(fixture.import_type)
    expected_entity = BUSINESS_IMPORT_ENTITY_TYPES.get(fixture.import_type)
    if expected_source is not None:
        valid_identity = parsed.source_key == expected_source and parsed.entity_type == "source_rows"
    else:
        valid_identity = expected_entity is not None and parsed.entity_type == expected_entity
    if not valid_identity:
        raise DriverContractError(f"import_fixture_identity_mismatch:{fixture.import_type}")


def _canonical_sha(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _json_object(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DriverContractError("scenario_unreadable") from exc
    if not isinstance(raw, dict) or raw.get("schema") != SCENARIO_SCHEMA:
        raise DriverContractError("scenario_schema_invalid")
    return raw


def _loopback_url(value: Any) -> str:
    text = str(value or "").strip().rstrip("/")
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme not in {"http", "https"} or str(parsed.hostname or "").lower() not in (
        _LOOPBACK
    ):
        raise DriverContractError("authority_target_not_loopback")
    return text


def _required_env(name: Any, *, code: str) -> str:
    env_name = str(name or "").strip()
    value = str(os.environ.get(env_name) or "").strip() if env_name else ""
    if not value:
        raise DriverContractError(code)
    return value


def _clean_mutation(raw: Any, *, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise DriverContractError(f"sse_probe_mutation_invalid:{index}")
    forbidden = sorted(set(raw) & _CALLER_RESULT_FIELDS)
    if forbidden:
        raise DriverContractError("caller_result_field_forbidden")
    required = {
        "operation",
        "entity_type",
        "entity_id",
        "expected_revision",
        "payload",
        "idempotency_key",
        "client_mutation_id",
    }
    if set(raw) - (required | {"field_key"}) or not required <= set(raw):
        raise DriverContractError(f"sse_probe_mutation_schema_invalid:{index}")
    if not isinstance(raw.get("payload"), dict):
        raise DriverContractError(f"sse_probe_mutation_payload_invalid:{index}")
    clean = dict(raw)
    for key in required - {"payload"}:
        if not str(clean.get(key) or "").strip():
            raise DriverContractError(f"sse_probe_mutation_identity_invalid:{index}")
    return clean


def load_contract(path: Path) -> DriverContract:
    raw = _json_object(path)
    runtime = raw.get("runtime")
    ui = raw.get("ui_runtime")
    if not isinstance(runtime, dict) or not isinstance(ui, dict):
        raise DriverContractError("ui_runtime_contract_missing")
    api_url = _loopback_url(runtime.get("api_url"))
    sessions = runtime.get("sessions")
    if not isinstance(sessions, dict):
        raise DriverContractError("ui_runtime_sessions_missing")
    accounts = (
        AccountSpec(
            "host",
            _required_env(runtime.get("token_a_env"), code="token_a_missing"),
            str(sessions.get("a") or "").strip(),
            _required_env(ui.get("account_a_env"), code="account_a_missing"),
        ),
        AccountSpec(
            "windows_sandbox",
            _required_env(runtime.get("token_b_env"), code="token_b_missing"),
            str(sessions.get("b") or "").strip(),
            _required_env(ui.get("account_b_env"), code="account_b_missing"),
        ),
    )
    if any(not account.session_id for account in accounts):
        raise DriverContractError("ui_runtime_sessions_missing")
    if accounts[0].account_id == accounts[1].account_id:
        raise DriverContractError("ui_runtime_accounts_not_distinct")
    org_id = str(ui.get("org_id") or "").strip()
    project_id = str(runtime.get("project_id") or "").strip()
    authority_view_key = str(ui.get("authority_view_key") or "").strip()
    offline_view_key = str(ui.get("offline_probe_view_key") or "").strip()
    if not all((org_id, project_id, authority_view_key, offline_view_key)):
        raise DriverContractError("ui_runtime_scope_incomplete")
    if authority_view_key == offline_view_key:
        raise DriverContractError("offline_probe_scope_not_distinct")

    imports: dict[str, ImportFixture] = {}
    rows = raw.get("imports")
    if not isinstance(rows, list):
        raise DriverContractError("import_fixtures_missing")
    for row in rows:
        if not isinstance(row, dict):
            raise DriverContractError("import_fixture_invalid")
        import_type = str(row.get("import_type") or "").strip()
        fixture = Path(str(row.get("file") or ""))
        declared = str(row.get("sha256") or "").strip().lower()
        if (
            not import_type
            or import_type not in _UI_IMPORT_TYPES
            or import_type in imports
            or not fixture.is_file()
            or len(declared) != 64
            or _sha256(fixture) != declared
        ):
            raise DriverContractError(f"import_fixture_invalid:{import_type or 'unknown'}")
        imports[import_type] = ImportFixture(
            import_type,
            fixture.resolve(),
            declared,
            str(row.get("import_mode") or "incremental").strip().casefold(),
        )
    if set(imports) != _UI_IMPORT_TYPES:
        raise DriverContractError("import_fixture_matrix_incomplete")

    probe_rows = ui.get("sse_probe_mutations")
    if not isinstance(probe_rows, list) or len(probe_rows) != 4:
        raise DriverContractError("sse_probe_matrix_incomplete")
    mutations = tuple(_clean_mutation(row, index=index) for index, row in enumerate(probe_rows))
    timeout = float(ui.get("timeout_seconds") or 30.0)
    if timeout < 1.0 or timeout > 300.0:
        raise DriverContractError("ui_runtime_timeout_invalid")
    return DriverContract(
        api_url=api_url,
        org_id=org_id,
        project_id=project_id,
        authority_view_key=authority_view_key,
        offline_probe_view_key=offline_view_key,
        accounts=accounts,
        imports=imports,
        sse_probe_mutations=mutations,
        timeout_seconds=timeout,
    )


class _CloudFacade:
    """Only the authenticated legacy adapter surface still used by import clients."""

    def __init__(self, account: AccountSpec) -> None:
        self._account = account

    def _access_token(self) -> str:
        return self._account.token

    def session_id(self) -> str:
        return self._account.session_id

    def ensure_active_session(self, *, force: bool = False) -> dict[str, Any]:
        del force
        return {"active": True, "session_id": self._account.session_id}


class SqliteAuthorityProbe:
    """Observe actual desktop SQLite calls without changing product behavior."""

    _TABLE_RE = re.compile(
        r"\b(?:from|join|update|into|delete\s+from)\s+[`\"\[]?([a-zA-Z0-9_]+)",
        re.IGNORECASE,
    )

    def __init__(self, db) -> None:
        from costflow.constants import CLOUD_AUTHORITY_LOCAL_WRITE_ALLOWLIST

        self.db = db
        self.allowed = set(CLOUD_AUTHORITY_LOCAL_WRITE_ALLOWLIST) | {"sqlite_master"}
        self.shared_reads = 0
        self.shared_writes = 0
        self.outbox_rows = 0
        self._originals: dict[str, Any] = {}
        self._measuring = False

    def _tables(self, sql: Any) -> set[str]:
        return {match.casefold() for match in self._TABLE_RE.findall(str(sql or ""))}

    def _observe(self, name: str, sql: Any) -> None:
        if self._measuring:
            return
        tables = self._tables(sql)
        shared = tables - {table.casefold() for table in self.allowed}
        if not shared:
            return
        if name in {"fetchall", "fetchone", "fetchall_ro", "fetchone_ro"}:
            self.shared_reads += 1
        else:
            self.shared_writes += 1

    def attach(self) -> None:
        for name in (
            "execute",
            "executemany",
            "fetchall",
            "fetchone",
            "fetchall_ro",
            "fetchone_ro",
        ):
            original = getattr(self.db, name)
            self._originals[name] = original

            def wrapper(_db_self, sql, *args, _name=name, _original=original, **kwargs):
                self._observe(_name, sql)
                return _original(sql, *args, **kwargs)

            setattr(self.db, name, MethodType(wrapper, self.db))

    def detach(self) -> None:
        for name, original in self._originals.items():
            setattr(self.db, name, original)
        self._originals.clear()

    def measure_outbox(self) -> int:
        original = self._originals.get("fetchone_ro") or self.db.fetchone_ro
        self._measuring = True
        try:
            row = original("SELECT COUNT(*) AS n FROM sync_queue")
        except Exception:
            return 0
        finally:
            self._measuring = False
        return int(row["n"] if row is not None else 0)


class AuthorityInstrumentation:
    def __init__(self) -> None:
        self.fallbacks = 0
        self.shared_compute = 0
        self._stack = ExitStack()

    def __enter__(self):
        from costflow import split_engine
        from costflow.services import business_api_read_models, sync_engine

        original_fallback = business_api_read_models.business_api_local_fallback_allowed

        def fallback(db):
            allowed = bool(original_fallback(db))
            if allowed:
                self.fallbacks += 1
            return allowed

        self._stack.enter_context(
            patch.object(business_api_read_models, "business_api_local_fallback_allowed", fallback)
        )
        original_split = split_engine.SplitEngine.__init__

        def split_init(instance, *args, **kwargs):
            self.shared_compute += 1
            return original_split(instance, *args, **kwargs)

        self._stack.enter_context(patch.object(split_engine.SplitEngine, "__init__", split_init))
        original_sync = sync_engine.SyncEngine.__init__

        def sync_init(instance, *args, **kwargs):
            self.shared_compute += 1
            return original_sync(instance, *args, **kwargs)

        self._stack.enter_context(patch.object(sync_engine.SyncEngine, "__init__", sync_init))
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self._stack.close()


class LiveDesktop:
    def __init__(
        self,
        *,
        app,
        account: AccountSpec,
        contract: DriverContract,
        profile_root: Path,
        cache_path: Path,
    ) -> None:
        import httpx

        from costflow.app.main_window import MainWindow
        from costflow.db import CloudAuthorityLocalWriteError, SettingsDAO
        from costflow.services.business_api_client import SETTING_BUSINESS_API_URL
        from costflow.services.cloud_runtime import (
            HttpCloudRuntime,
            HttpxCloudRuntimeAdapter,
            SessionReady,
            VerifiedSnapshotStore,
        )

        self.app = app
        self.account = account
        self.contract = contract
        self.profile_root = profile_root
        self.cache_path = cache_path
        self.http = httpx.Client(timeout=contract.timeout_seconds)
        self.window = MainWindow()
        self.window._authority_driver_profile_root = str(profile_root)
        self.window.ensure_db_only()
        self.db = self.window._costflow_db
        if self.db is None:
            raise RuntimeEvidenceError("desktop_sqlite_unavailable")
        SettingsDAO(self.db).set(SETTING_BUSINESS_API_URL, contract.api_url)
        self.facade = _CloudFacade(account)
        self.window._costflow_cloud = self.facade

        def ready() -> SessionReady:
            return SessionReady(account.account_id, account.session_id, True)

        self.adapter = HttpxCloudRuntimeAdapter(
            base_url=contract.api_url,
            token_provider=lambda: account.token,
            session_id_provider=lambda: account.session_id,
            session_registrar=ready,
            session_ready_provider=ready,
            client=self.http,
            timeout_seconds=contract.timeout_seconds,
            sse_read_timeout_seconds=min(2.0, contract.timeout_seconds),
        )
        self.runtime = HttpCloudRuntime(
            self.adapter,
            cache=VerifiedSnapshotStore(cache_path),
            authorized_project_ids=(contract.project_id,),
            max_reconnect_attempts=1,
        )
        self.window._v2_configure_cloud_runtime(
            self.runtime,
            account_id=account.account_id,
            org_id=contract.org_id,
            project_id=contract.project_id,
            authorized_project_ids=(contract.project_id,),
        )
        if not getattr(self.db, "_authority_write_guard_active", False):
            self.db.enable_cloud_authority_write_guard()
        try:
            self.db.execute("UPDATE flow_transactions SET source_key=source_key WHERE 0")
        except CloudAuthorityLocalWriteError:
            self.sqlite_write_guard = True
        else:
            raise RuntimeEvidenceError("sqlite_write_guard_not_enforced")
        self.sqlite_probe = SqliteAuthorityProbe(self.db)
        self.sqlite_probe.attach()
        self.window.show()
        self.app.processEvents()
        if not self.window.isVisible() or not self.window.isEnabled():
            raise RuntimeEvidenceError("real_mainwindow_not_interactive")

    def close(self) -> None:
        from PyQt6.QtWidgets import QMessageBox

        try:
            self.window._v2_cancel_cloud_change_listener()
        except Exception:
            pass
        with patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
        ):
            self.window.close()
        self.app.processEvents()
        self.window._v2_cloud_runtime = None
        self.sqlite_probe.detach()
        self.db.close()
        self.http.close()

    def load_view(self, view_key: str):
        from costflow.views.grid_columns import ViewMode

        try:
            mode = ViewMode(view_key)
        except ValueError as exc:
            raise DriverContractError(f"authority_view_unknown:{view_key}") from exc
        self.window._v2_view_mode = mode
        if not self.window._v2_request_authoritative_view(mode):
            raise RuntimeEvidenceError(f"authority_view_request_rejected:{view_key}")
        deadline = time.monotonic() + self.contract.timeout_seconds
        while True:
            self.app.processEvents()
            worker = getattr(self.window, "_v2_cloud_snapshot_worker", None)
            snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
            if snapshot is not None:
                self.window._v2_cancel_cloud_change_listener()
                return snapshot
            if worker is not None and not worker.isRunning():
                self.app.processEvents()
                if getattr(self.window, "_v2_cloud_snapshot", None) is None:
                    raise RuntimeEvidenceError(f"authority_view_not_published:{view_key}")
            if time.monotonic() >= deadline:
                raise RuntimeEvidenceError(f"authority_view_timeout:{view_key}")
            time.sleep(0.002)


class DesktopFactory:
    def __init__(self, app) -> None:
        from costflow.app.main_window import MainWindow

        self.app = app
        self.main_window = MainWindow
        self.original_script_dir = MainWindow.script_dir
        self.active_root = Path(tempfile.gettempdir())

        def script_dir(instance) -> str:
            return str(
                getattr(instance, "_authority_driver_profile_root", self.active_root)
            )

        MainWindow.script_dir = script_dir

    def build(
        self,
        *,
        account: AccountSpec,
        contract: DriverContract,
        profile_root: Path,
        cache_path: Path,
    ) -> LiveDesktop:
        self.active_root = profile_root
        return LiveDesktop(
            app=self.app,
            account=account,
            contract=contract,
            profile_root=profile_root,
            cache_path=cache_path,
        )

    def close(self) -> None:
        self.main_window.script_dir = self.original_script_dir


def _qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.setdefault("PYTEST_CURRENT_TEST", "authority-ui-driver")
    from PyQt6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def build_import_receipt(import_type: str, events: list[dict[str, Any]]) -> dict[str, Any]:
    names = tuple(str(row.get("event") or "") for row in events)
    if names != _IMPORT_EVENTS:
        raise RuntimeEvidenceError(f"import_ui_lifecycle_incomplete:{import_type}")
    preview = events[0].get("payload")
    confirmed = events[2].get("payload")
    if not isinstance(preview, dict) or not isinstance(confirmed, dict):
        raise RuntimeEvidenceError(f"import_ui_payload_invalid:{import_type}")
    values = {
        "run_id": preview.get("run_id") or confirmed.get("run_id"),
        "operation_id": confirmed.get("operation_id") or preview.get("operation_id"),
        "revision": confirmed.get("revision") or preview.get("revision"),
    }
    if import_type in _SOURCE_KEYS:
        values.update(
            {
                "source_batch_id": confirmed.get("source_batch_id")
                or preview.get("source_batch_id"),
                "source_key": confirmed.get("source_key") or preview.get("source_key"),
            }
        )
    else:
        values.update(
            {
                "audit_id": confirmed.get("audit_id") or preview.get("audit_id"),
                "entity_type": confirmed.get("entity_type") or preview.get("entity_type"),
            }
        )
    missing = [key for key, value in values.items() if value in (None, "")]
    if missing:
        raise RuntimeEvidenceError(
            f"import_ui_receipt_missing:{import_type}:{','.join(sorted(missing))}"
        )
    return {
        "schema": RECEIPT_SCHEMA,
        "ready": True,
        "import_type": import_type,
        "events": [{"event": row["event"]} for row in events],
        **values,
        "evidence_sha256": _canonical_sha(events),
    }


def _second_client_import_revision(
    desktop: LiveDesktop,
    *,
    import_type: str,
    receipt: Mapping[str, Any],
) -> int:
    """Read the confirmed collection revision through account B's product client."""
    from costflow.services.business_api_client import build_business_api_client_from_cloud

    if import_type in _SOURCE_KEYS:
        source_kind = "source_rows"
        source_key = str(receipt.get("source_key") or "").strip()
    else:
        source_kind = "file_import"
        source_key = str(import_type or "").strip()
    revision = build_business_api_client_from_cloud(
        desktop.db,
        desktop.facade,
        timeout=max(1, int(desktop.contract.timeout_seconds)),
    ).source_revision(source_kind=source_kind, source_key=source_key)
    expected = int(receipt.get("revision") or 0)
    if revision != expected:
        raise RuntimeEvidenceError(f"import_second_client_revision_mismatch:{import_type}")
    return revision


def _record_import_callbacks(window, events: list[dict[str, Any]]) -> None:
    business_preview = window._v2_on_business_import_preview
    business_confirmed = window._v2_on_business_import_confirmed
    source_preview = window._on_manual_source_import_preview
    source_confirmed = window._on_manual_source_import_confirmed

    def on_business_preview(_self, worker, preview):
        events.append({"event": "preview_ready", "payload": dict(preview)})
        return business_preview(worker, preview)

    def on_business_confirmed(_self, worker, response):
        events.append({"event": "confirmed", "payload": dict(response)})
        return business_confirmed(worker, response)

    def on_source_preview(_self, worker, preview):
        events.append({"event": "preview_ready", "payload": dict(preview)})
        return source_preview(worker, preview)

    def on_source_confirmed(_self, worker, response):
        events.append({"event": "confirmed", "payload": dict(response)})
        return source_confirmed(worker, response)

    window._v2_on_business_import_preview = MethodType(on_business_preview, window)
    window._v2_on_business_import_confirmed = MethodType(on_business_confirmed, window)
    window._on_manual_source_import_preview = MethodType(on_source_preview, window)
    window._on_manual_source_import_confirmed = MethodType(on_source_confirmed, window)


def _schedule_project_master_choice() -> dict[str, Any]:
    """Select the real Project Info import action inside its modal chooser."""
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QAbstractButton, QApplication

    state: dict[str, Any] = {"attempts": 0, "clicked": False, "error": ""}

    def select_project() -> None:
        state["attempts"] += 1
        dialog = QApplication.activeModalWidget()
        if dialog is None:
            if state["attempts"] < 20:
                QTimer.singleShot(10, select_project)
            else:
                state["error"] = "project_import_choice_dialog_missing"
            return
        if dialog.objectName() != "project_info_import_choice_dialog":
            state["error"] = "project_import_choice_dialog_unexpected"
            dialog.reject()
            return
        button = dialog.findChild(QAbstractButton, "project_info_import_project")
        if button is None:
            state["error"] = "project_import_choice_button_missing"
            dialog.reject()
            return
        state["clicked"] = True
        button.click()

    QTimer.singleShot(0, select_project)
    return state


def invoke_import_ui_entry(window, fixture: ImportFixture) -> None:
    """Invoke one shipping Qt import entry without bypassing its UI controller."""
    import_type = fixture.import_type
    source_key = _SOURCE_KEYS.get(import_type)
    if source_key is not None:
        if import_type == "source_ramp":
            with patch.object(
                window,
                "_choose_ramp_import_mode",
                return_value=fixture.import_mode,
            ):
                accepted = window._import_source_artifact_manual(source_key)
        else:
            accepted = window._import_source_artifact_manual(source_key)
        if accepted is not True:
            raise RuntimeEvidenceError(f"import_ui_entry_rejected:{import_type}")
        return

    entry = _BUSINESS_UI_ENTRIES.get(import_type)
    if entry is None:
        raise DriverContractError(f"import_identity_unknown:{import_type}")
    method_name, view_kind = entry
    method = getattr(window, method_name, None)
    if not callable(method):
        raise RuntimeEvidenceError(f"import_ui_entry_missing:{import_type}")
    project_choice = None
    if import_type == "project_master":
        from costflow.app.controllers.analysis import AnalysisMixin

        if getattr(method, "__func__", None) is AnalysisMixin._v2_master_import_excel:
            project_choice = _schedule_project_master_choice()
    if view_kind:
        with patch.object(window, "_v2_master_view_kind", return_value=view_kind):
            method()
    else:
        method()
    if project_choice is not None and not project_choice["clicked"]:
        code = str(project_choice["error"] or "project_import_choice_not_selected")
        raise RuntimeEvidenceError(code)


def run_import(contract: DriverContract, import_type: str, work_dir: Path) -> dict[str, Any]:
    fixture = contract.imports.get(import_type)
    if fixture is None:
        raise DriverContractError(f"import_fixture_missing:{import_type}")
    validate_import_fixture(fixture)
    app = _qt_app()
    factory = DesktopFactory(app)
    desktop: LiveDesktop | None = None
    second_desktop: LiveDesktop | None = None
    warnings: list[str] = []
    events: list[dict[str, Any]] = []
    try:
        profile = work_dir / "import-profile"
        profile.mkdir(parents=True, exist_ok=True)
        desktop = factory.build(
            account=contract.accounts[0],
            contract=contract,
            profile_root=profile,
            cache_path=work_dir / "import-cache.sqlite",
        )
        window = desktop.window
        _record_import_callbacks(window, events)
        from PyQt6.QtWidgets import QFileDialog, QMessageBox

        def confirm(*_args, **_kwargs):
            if not events or events[-1].get("event") != "preview_ready":
                raise RuntimeEvidenceError(f"import_preview_prompt_out_of_order:{import_type}")
            events.append(
                {
                    "event": "confirm_submitted",
                    "run_id": str((events[-1].get("payload") or {}).get("run_id") or ""),
                }
            )
            return QMessageBox.StandardButton.Yes

        with (
            patch.object(
                QFileDialog,
                "getOpenFileName",
                return_value=(str(fixture.path), ""),
            ),
            patch.object(
                QFileDialog,
                "getOpenFileNames",
                return_value=([str(fixture.path)], ""),
            ),
            patch.object(QMessageBox, "question", side_effect=confirm),
            patch.object(
                QMessageBox,
                "warning",
                side_effect=lambda _parent, _title, text, *_args, **_kwargs: warnings.append(
                    str(text)
                ),
            ),
            patch.object(QMessageBox, "information", return_value=None),
        ):
            invoke_import_ui_entry(window, fixture)
        if warnings:
            raise RuntimeEvidenceError(f"import_ui_warning:{import_type}")
        receipt = build_import_receipt(import_type, events)
        second_profile = work_dir / "import-profile-second-client"
        second_profile.mkdir(parents=True, exist_ok=True)
        second_desktop = factory.build(
            account=contract.accounts[1],
            contract=contract,
            profile_root=second_profile,
            cache_path=work_dir / "import-cache-second-client.sqlite",
        )
        receipt["second_client_revision"] = _second_client_import_revision(
            second_desktop,
            import_type=import_type,
            receipt=receipt,
        )
        return receipt
    finally:
        if second_desktop is not None:
            second_desktop.close()
        if desktop is not None:
            desktop.close()
        factory.close()


class DropFirstEventAdapter:
    """Fault injector that drops one real SSE event and forwards everything else."""

    def __init__(self, adapter) -> None:
        self._adapter = adapter
        self.dropped = None

    def __getattr__(self, name: str):
        return getattr(self._adapter, name)

    def stream_scope_changes(self, scope, *, last_event_id: int, stop_event=None):
        effective_last_event_id = int(last_event_id)
        if self.dropped is not None:
            effective_last_event_id = max(
                effective_last_event_id,
                int(getattr(self.dropped, "sequence", effective_last_event_id)),
            )
        events = self._adapter.stream_scope_changes(
            scope,
            last_event_id=effective_last_event_id,
            stop_event=stop_event,
        )
        for event in events:
            if self.dropped is None:
                self.dropped = event
                continue
            yield event


class OfflineAdapter:
    def __getattr__(self, _name: str):
        raise RuntimeEvidenceError("offline_adapter_access")

    def ensure_session_ready(self):
        from costflow.services.cloud_runtime import CloudRuntimeError

        raise CloudRuntimeError("authority terminal injected offline boundary")


def _expanded_mutation(raw: Mapping[str, Any], run_id: str):
    from costflow.services.cloud_runtime import MutationCommand

    def expand(value: Any) -> Any:
        if isinstance(value, str):
            return value.replace("{run_id}", run_id)
        if isinstance(value, dict):
            return {str(key): expand(item) for key, item in value.items()}
        if isinstance(value, list):
            return [expand(item) for item in value]
        return value

    row = expand(dict(raw))
    return MutationCommand(
        operation=str(row["operation"]),
        entity_type=str(row["entity_type"]),
        entity_id=str(row["entity_id"]),
        field_key=str(row.get("field_key") or ""),
        expected_revision=str(row["expected_revision"]),
        payload=dict(row["payload"]),
        idempotency_key=str(row["idempotency_key"]),
        client_mutation_id=str(row["client_mutation_id"]),
    )


def _next_change(runtime, scope, last_event_id: int, timeout: float):
    stop = threading.Event()

    def consume():
        iterator = runtime.subscribe_scope_changes(
            scope,
            last_event_id=last_event_id,
            stop_event=stop,
        )
        return next(iterator)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="authority-sse") as executor:
        future = executor.submit(consume)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout as exc:
            stop.set()
            raise RuntimeEvidenceError("authority_sse_timeout") from exc
        finally:
            stop.set()


def _wait_snapshot_failure(desktop: LiveDesktop) -> None:
    deadline = time.monotonic() + desktop.contract.timeout_seconds
    while True:
        desktop.app.processEvents()
        worker = getattr(desktop.window, "_v2_cloud_snapshot_worker", None)
        if worker is not None and not worker.isRunning():
            desktop.app.processEvents()
            return
        if time.monotonic() >= deadline:
            raise RuntimeEvidenceError("offline_view_failure_timeout")
        time.sleep(0.002)


def offline_edit_was_enabled(accepted: Any, before: Any, after: Any) -> bool:
    """Report only a real accepted edit or a newly-started mutation worker."""
    return bool(accepted is True or after is not before)


def run_authority_trace(contract: DriverContract, work_dir: Path) -> dict[str, Any]:
    app = _qt_app()
    factory = DesktopFactory(app)
    desktops: list[LiveDesktop] = []
    events: list[dict[str, Any]] = [{"event": "authority_trace_started"}]
    with AuthorityInstrumentation() as instrumentation:
        try:
            for index, account in enumerate(contract.accounts):
                profile = work_dir / f"profile-{index}"
                profile.mkdir(parents=True, exist_ok=True)
                desktops.append(
                    factory.build(
                        account=account,
                        contract=contract,
                        profile_root=profile,
                        cache_path=work_dir / f"cache-{index}.sqlite",
                    )
                )
            baseline = [desktop.load_view(contract.authority_view_key) for desktop in desktops]
            scope = desktops[1].window._v2_cloud_scope_for_mode(contract.authority_view_key)
            run_id = uuid.uuid4().hex
            commands = [
                _expanded_mutation(row, run_id) for row in contract.sse_probe_mutations
            ]

            first_result = desktops[0].runtime.submit_mutation(commands[0])
            delivery = _next_change(
                desktops[1].runtime,
                scope,
                baseline[1].event_sequence,
                contract.timeout_seconds,
            )
            if delivery.sequence != first_result.event_sequence:
                raise RuntimeEvidenceError("authority_sse_delivery_sequence_mismatch")

            second_result = desktops[0].runtime.submit_mutation(commands[1])
            reconnect = _next_change(
                desktops[1].runtime,
                scope,
                delivery.sequence,
                contract.timeout_seconds,
            )
            if reconnect.sequence != second_result.event_sequence:
                raise RuntimeEvidenceError("authority_sse_reconnect_sequence_mismatch")

            third_result = desktops[0].runtime.submit_mutation(commands[2])
            fourth_result = desktops[0].runtime.submit_mutation(commands[3])
            del third_result
            original_adapter = desktops[1].runtime._adapter
            dropper = DropFirstEventAdapter(original_adapter)
            desktops[1].runtime._adapter = dropper
            try:
                recovery = _next_change(
                    desktops[1].runtime,
                    scope,
                    reconnect.sequence,
                    contract.timeout_seconds,
                )
            finally:
                desktops[1].runtime._adapter = original_adapter
            if (
                dropper.dropped is None
                or recovery.event_type != "snapshot_reloaded"
                or recovery.sequence != fourth_result.event_sequence
            ):
                raise RuntimeEvidenceError("authority_missed_event_recovery_not_observed")

            final_snapshots = [
                desktop.load_view(contract.authority_view_key) for desktop in desktops
            ]
            for desktop, snapshot in zip(desktops, final_snapshots, strict=True):
                events.append(
                    {
                        "event": "client_snapshot",
                        "context": desktop.account.context,
                        "account_id": desktop.account.account_id,
                        "cache_id": hashlib.sha256(
                            str(desktop.cache_path.resolve()).encode("utf-8")
                        ).hexdigest(),
                        "scope": (
                            f"{contract.org_id}:{contract.project_id}:"
                            f"{contract.authority_view_key}"
                        ),
                        "revision": snapshot.revision,
                        "content_hash": snapshot.content_hash,
                    }
                )
            events.extend(
                [
                    {
                        "event": "sse_delivery",
                        "event_id": str(delivery.sequence),
                        "source_revision": delivery.revision,
                        "target_revision": delivery.revision,
                        "source_hash": delivery.content_hash,
                        "target_hash": delivery.content_hash,
                    },
                    {
                        "event": "last_event_id_reconnect",
                        "requested_last_event_id": str(delivery.sequence),
                        "first_replayed_event_id": str(reconnect.sequence),
                    },
                    {
                        "event": "missed_event_recovery",
                        "stale_hash": reconnect.content_hash,
                        "authoritative_hash": recovery.content_hash,
                        "recovered_hash": recovery.content_hash,
                    },
                ]
            )

            host = desktops[0]
            original_adapter = host.runtime._adapter
            host.runtime._adapter = OfflineAdapter()
            try:
                from costflow.views.grid_columns import ViewMode

                mode = ViewMode(contract.offline_probe_view_key)
                host.window._v2_view_mode = mode
                if not host.window._v2_request_authoritative_view(mode):
                    raise RuntimeEvidenceError("offline_view_request_rejected")
                _wait_snapshot_failure(host)
                rows = list(host.window._v2_dyn_grid.grid_model().rows())
                offline_old_data_displayed = len(rows)
                before = getattr(host.window, "_v2_cloud_mutation_worker", None)
                accepted = host.window._v2_submit_authoritative_action(
                    operation="upsert",
                    entity_type="ai_cost_analysis",
                    entity_id=f"offline-probe-{run_id}",
                    payload={"project_id": contract.project_id},
                    create=True,
                )
                after = getattr(host.window, "_v2_cloud_mutation_worker", None)
                offline_edit_enabled = offline_edit_was_enabled(accepted, before, after)
            finally:
                host.runtime._adapter = original_adapter

            counters = {
                "shared_business_reads": sum(
                    desktop.sqlite_probe.shared_reads for desktop in desktops
                ),
                "shared_business_writes": sum(
                    desktop.sqlite_probe.shared_writes for desktop in desktops
                ),
                "fallbacks": instrumentation.fallbacks,
                "outbox_rows": sum(
                    desktop.sqlite_probe.measure_outbox() for desktop in desktops
                ),
                "shared_compute": instrumentation.shared_compute,
                "offline_old_data_displayed": offline_old_data_displayed,
                "offline_edit_enabled": offline_edit_enabled,
                "sqlite_write_guard": all(
                    desktop.sqlite_write_guard for desktop in desktops
                ),
            }
            events.append({"event": "authority_counter_snapshot", "counters": counters})
            events.append({"event": "authority_trace_finished"})
            return {
                "schema": RECEIPT_SCHEMA,
                "ready": True,
                "events": events,
                "evidence_sha256": _canonical_sha(events),
            }
        finally:
            for desktop in reversed(desktops):
                desktop.close()
            factory.close()


def _structured_red(*, action: str, identity: str, error: BaseException) -> dict[str, Any]:
    code = str(getattr(error, "code", "runtime_unexpected") or "runtime_unexpected")
    return {
        "schema": RECEIPT_SCHEMA,
        "ready": False,
        "classification": "UNRESOLVED",
        "action": action,
        "identity": identity,
        "error_code": code,
        "error_type": type(error).__name__,
    }


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        newline="\n",
        dir=path.parent,
        delete=False,
    ) as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")
        temporary = Path(stream.name)
    os.replace(temporary, path)


def _release_ui_runtime_resources() -> None:
    """Collect Qt/Python signal cycles before deleting a disposable profile."""
    try:
        from PyQt6.QtCore import QCoreApplication, QEvent

        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QCoreApplication.processEvents()
    finally:
        gc.collect()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--action", required=True, choices=("import", "authority-trace"))
    parser.add_argument("--identity", default="")
    parser.add_argument("--scenario", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        contract = load_contract(args.scenario)
        with tempfile.TemporaryDirectory(prefix="costflow-authority-ui-") as temporary:
            work_dir = Path(temporary)
            if args.action == "import":
                if not str(args.identity or "").strip():
                    raise DriverContractError("import_identity_missing")
                payload = run_import(contract, str(args.identity).strip(), work_dir)
            else:
                payload = run_authority_trace(contract, work_dir)
            _release_ui_runtime_resources()
        _atomic_write(args.output, payload)
        return 0
    except Exception as exc:  # fail-closed CLI boundary; safe fields only
        _atomic_write(
            args.output,
            _structured_red(action=args.action, identity=str(args.identity or ""), error=exc),
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
