"""Lark / Ramp data-refresh orchestration for the main window.

Extracted verbatim from ``CostFlow.py`` as a behavior-preserving mixin (an
intermediate step toward a composed controller). ``MainWindow`` mixes
``RefreshMixin`` in, so every ``self`` reference resolves through the normal MRO
and runtime behavior is unchanged.

The actual browser automation lives in ``costflow.integrations`` (Speed/Payment
Lark + Ramp workers); this mixin only sequences those workers, wires their Qt
signals to UI state and reloads the workbook when a combined refresh finishes.
"""

from __future__ import annotations

import os

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QDialog, QMessageBox

from costflow.app.controllers.source_status import SourceStatusMixin
from costflow.constants import (
    SOURCE_LABELS,
    SOURCE_PAYMENT_LARK,
    SOURCE_PROJECT,
    SOURCE_RAMP,
    SOURCE_SPEED_LARK,
)
from costflow.integrations import (
    PaymentLarkRefreshWorker,
    RampDataRefreshWorker,
    SpeedLarkRefreshWorker,
)
from costflow.master_data_sync import LOCAL_ORG_ID
from costflow.services.error_guard import safe_error_detail, safe_error_message
from costflow.services.i18n import t as _ui_t
from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog

_SOURCE_STAGE_KEYS = {
    "idle": "refresh.stage.idle",
    "waiting": "refresh.stage.waiting",
    "skipped": "refresh.stage.skipped",
    "fetching_latest": "refresh.stage.fetching_latest",
    "organizing_analysis": "refresh.stage.organizing_analysis",
    "presenting_data": "refresh.stage.presenting_data",
    "preparing_cloud_preview": "refresh.stage.preparing_cloud_preview",
    "awaiting_display_refresh": "refresh.stage.awaiting_display_refresh",
    "triggering_ramp_export": "refresh.stage.triggering_ramp_export",
    "waiting_for_mail_link": "refresh.stage.waiting_for_mail_link",
    "downloading_ramp_file": "refresh.stage.downloading_ramp_file",
    "parsing_ramp_file": "refresh.stage.parsing_ramp_file",
    "writing_ramp_data": "refresh.stage.writing_ramp_data",
    "complete": "refresh.stage.complete",
    "saved": "refresh.data.saved",
    "failed": "ui.chrome.update_failed",
    "action_required": "refresh.source.action_required",
    "confirmed_waiting": "refresh.ramp.confirmed_waiting",
    "opening_browser": "refresh.ramp.opening_browser",
    "uploaded_reloading": "refresh.source.uploaded_reloading",
}

_RAMP_SUMMARY_FIELD_KEYS = {
    "amount": "import.ramp.field.amount",
    "transaction_date": "import.ramp.field.transaction_date",
    "project": "import.ramp.field.project",
    "merchant_name": "import.ramp.field.merchant_name",
    "user": "import.ramp.field.user",
    "card_last_4": "import.ramp.field.card_last_4",
    "memo": "import.ramp.field.memo",
    "category": "import.ramp.field.category",
    "cost_code_id": "import.ramp.field.cost_code_id",
    "cost_code": "import.ramp.field.cost_code",
}


def format_ingest_summary(
    label, rows_imported, new_count, affected_projects,
    conflicts_logged=0, identity_migrated=0,
) -> str:
    """R13: 数据源导入/更新摘要——本次行数 + 新增条数 + 涉及项目(大概内容)。manual 与 online 共用。

    R1/R2: 另带「自动迁移改名流程的手改」与「源改∩你改过、待复核」(默认 0 → 不显示, 向后兼容)。"""
    parts = [
        _ui_t("refresh.ingest.rows").format(
            label=label,
            rows=int(rows_imported or 0),
        )
    ]
    if new_count:
        seg = _ui_t("refresh.ingest.new_rows").format(count=int(new_count))
        projs = list(affected_projects or [])
        if projs:
            preview = _ui_t("common.list_separator").join(map(str, projs[:5]))
            more = (
                _ui_t("refresh.ingest.more_projects").format(count=len(projs))
                if len(projs) > 5
                else ""
            )
            seg = _ui_t("refresh.ingest.projects").format(
                summary=seg,
                projects=preview,
                more=more,
            )
        parts.append(seg)
    if identity_migrated:
        parts.append(
            _ui_t("refresh.ingest.identity_migrated").format(
                count=int(identity_migrated)
            )
        )
    if conflicts_logged:
        parts.append(
            _ui_t("refresh.ingest.conflicts").format(count=int(conflicts_logged))
        )
    return _ui_t("refresh.ingest.segment_separator").join(parts)


def format_lark_source_conflicts(conflicts: list[dict]) -> str:
    from costflow.services.i18n import t

    numbers = sorted({str(item.get("request_no") or "").strip() for item in conflicts} - {""})
    shown = ", ".join(numbers[:20]) + (" …" if len(numbers) > 20 else "")
    return t("import.lark.conflicts").format(count=len(conflicts), numbers=shown or "—")


def recovery_deferred_message() -> tuple[str, str]:
    """Describe dismissing recovery without cancelling the retained operation."""
    from costflow.services.i18n import current_language

    if current_language() == "en":
        return ("Import recovery deferred",
                "Recovery deferred. The original operation is retained. Select the same file to resume it.")
    return ("导入恢复已暂缓", "已暂缓恢复，原操作仍保留。重新选择同一文件即可继续恢复。")


def format_source_import_preview(label: str, preview: dict) -> str:
    """Render aggregate durable-preview facts for the confirm prompt."""
    from costflow.services.i18n import t

    report = preview.get("report") if isinstance(preview, dict) else None
    report = report if isinstance(report, dict) else {}
    budget_detail = ""
    if isinstance(report.get("budget"), dict):
        from costflow.services.budget_import_selection import format_budget_server_preview
        from costflow.services.i18n import current_language

        budget_detail = format_budget_server_preview(label, preview, current_language() == "en")
    rows = report.get("rows", report.get("rows_imported", report.get("rows_parsed", 0)))
    rows_skipped = report.get("rows_skipped", report.get("skipped", 0))
    import_mode = str(report.get("import_mode") or "incremental")
    import_mode_text = t(
        {
            "incremental": "import.preview.mode.incremental",
            "snapshot": "import.preview.mode.snapshot",
            "replace_all_recoverable": "import.preview.mode.contract_replacement",
            "contract_capture_upsert": "import.preview.mode.contract_upsert",
        }.get(import_mode, "import.preview.identity.unknown")
    )
    form_key = str(report.get("form_key") or "")
    form_text = t(
        {
            "construction_ramp": "import.ramp.form.construction",
            "other_ramp": "import.ramp.form.other",
            "": "common.not_applicable",
        }.get(form_key, "import.preview.identity.unknown")
    )
    reconciliation = report.get("identity_reconciliation")
    reconciliation = reconciliation if isinstance(reconciliation, dict) else {}
    counts = reconciliation.get("counts")
    counts = counts if isinstance(counts, dict) else {}
    unsafe = list(reconciliation.get("unsafe_manual_state_migrations") or [])
    ambiguous = list(reconciliation.get("ambiguous_matches") or [])
    manual_impacts = list(reconciliation.get("manual_overlay_impacts") or [])
    retired_keys = [
        str(value)
        for value in reconciliation.get("missing_record_keys") or ()
        if str(value)
    ]
    matched_columns = report.get("matched_columns")
    matched_columns = matched_columns if isinstance(matched_columns, dict) else {}
    run_id = str(preview.get("run_id") or "") if isinstance(preview, dict) else ""
    exact_existing = counts.get(
        "exact_existing",
        reconciliation.get("reliable_matches", 0),
    )
    new_rows = counts.get("new", reconciliation.get("new_rows"))
    retired = counts.get("retire", reconciliation.get("missing_rows", 0))
    confirm_allowed = reconciliation.get("confirm_allowed", True) is True
    changes = report.get("source_change_counts")
    summary_key = ("import.preview.business_summary" if isinstance(changes, dict) else
                   "import.preview.delta_summary" if "delta_upload_rows" in report else "import.preview.summary")
    changes = changes if isinstance(changes, dict) else {}
    lines = [
        t(summary_key).format(
            label=label,
            rows=int(rows or 0),
            rows_skipped=int(rows_skipped or 0),
            import_mode=import_mode_text,
            form_key=form_text,
            exact_existing=int(exact_existing or 0),
            upload_rows=int(report.get("delta_upload_rows") or 0),
            new_rows=int(new_rows) if new_rows is not None else t("import.preview.not_checked"),
            added_rows=changes.get("added_rows", t("import.preview.not_checked")),
            updated_rows=int(changes.get("content_changed_rows", 0)) + int(changes.get("provenance_only_rows", 0)),
            unchanged_rows=changes.get("unchanged_rows", 0),
            restored_rows=changes.get("restored_rows", 0),
            removed_rows=changes.get("removed_rows", 0),
            conflict_groups=len(report.get("source_conflicts") or []),
            amount_changes=int(counts.get("amount_only_change") or 0),
            retired=int(retired or 0),
            reactivated=int(counts.get("reactivate") or 0),
            ambiguous=len(ambiguous),
            manual_impacts=len(manual_impacts),
            mapped_headers=len(matched_columns),
            run_id=run_id,
        )
    ]
    if isinstance(report.get("source_contract_replacement"), dict):
        lines.insert(0, t("import.preview.contract_json.replace_warning"))
        if preview.get("status") == "recovery_confirmation_required":
            lines.insert(0, t("import.preview.contract_json.recovery_warning"))
    if budget_detail:
        lines.insert(0, budget_detail + "\n\n")
    if unsafe:
        lines.append(t("import.preview.unsafe").format(items="\n".join(map(str, unsafe))))
    conflicts = report.get("source_conflicts") or []
    if conflicts:
        lines.append(format_lark_source_conflicts(conflicts))
    if retired_keys:
        # Source record keys are internal lifecycle identities. Hundreds of
        # them make the confirmation unreadable without adding a business
        # decision. Keep exact identities in durable diagnostics and expose
        # the authoritative aggregate here.
        lines.append(t("import.preview.retired").format(count=len(retired_keys)))
    impact_lines = []
    yes_word = t("common.yes_word")
    no_word = t("common.no_word")
    for impact in manual_impacts:
        if not isinstance(impact, dict):
            continue
        impact_lines.append(
            t("import.preview.manual_impact.line").format(
                record_key=str(impact.get("record_key") or ""),
                kind=t(
                    {
                        "retire": "import.preview.impact.retire",
                        "amount_only_change": "import.preview.impact.amount_only_change",
                        "reactivate": "import.preview.impact.reactivate",
                        "new": "import.preview.impact.new",
                    }.get(
                        str(impact.get("kind") or ""),
                        "import.preview.identity.unknown",
                    )
                ),
                inactive=(
                    yes_word
                    if bool(impact.get("manual_overlay_becomes_inactive"))
                    else no_word
                ),
                rebase=(
                    yes_word if bool(impact.get("manual_rebase_required")) else no_word
                ),
            )
        )
    if impact_lines:
        lines.append(t("import.preview.manual_impacts").format(items="\n".join(impact_lines)))
    rebase_lines = []
    for impact in manual_impacts:
        if not isinstance(impact, dict):
            continue
        rebase = impact.get("manual_rebase_plan")
        if not isinstance(rebase, dict):
            continue
        rebase_lines.append(
            t("import.preview.rebase.line").format(
                record_key=str(impact.get("record_key") or ""),
                old_amount=str(rebase.get("old_amount") or ""),
                new_amount=str(rebase.get("new_amount") or ""),
                ratio=str(rebase.get("ratio") or ""),
            )
        )
        for leaf in list(rebase.get("leaves") or []):
            if not isinstance(leaf, dict):
                continue
            rebase_lines.append(
                f"  {str(leaf.get('row_id') or '')}: "
                f"{str(leaf.get('old_amount') or '')} → "
                f"{str(leaf.get('new_amount') or '')}"
            )
        rebase_lines.append(
            t("import.preview.rebase.residual").format(
                residual=str(rebase.get("residual") or ""),
                row_id=str(rebase.get("residual_row_id") or ""),
            )
        )
    if rebase_lines:
        lines.append(t("import.preview.rebases").format(items="\n".join(rebase_lines)))
    if ambiguous or not confirm_allowed:
        lines.append(t("import.preview.blocked"))
    else:
        lines.append(t("import.preview.question"))
    if preview.get("status") == "recovery_confirmation_required":
        from costflow.services.i18n import current_language
        warning = (
            "The previous confirmation was interrupted. Confirm explicitly to retry the same operation."
            if current_language() == "en" else
            "上次确认执行已中断。请明确点击确认，以重试同一操作。"
        )
        lines.insert(0, warning + "\n\n")
    return "".join(lines)


def _source_import_failure_facts(error: object) -> dict:
    """Log a raw source failure once and return language-neutral UI facts."""
    import uuid

    error_obj = error if isinstance(error, Exception) else RuntimeError(str(error))
    code = str(getattr(error_obj, "code", "") or type(error_obj).__name__).strip()
    diagnostics_id = str(getattr(error, "diagnostics_id", "") or uuid.uuid4().hex).strip()
    operation_id = str(getattr(error, "operation_id", "") or "").strip()
    status = int(getattr(error, "status", 0) or 0)
    batch = {}
    completed = getattr(error, "completed_groups", None)
    total = getattr(error, "total_groups", None)
    if type(completed) is int and type(total) is int and 0 <= completed < total:
        batch = {"completed_groups": completed, "total_groups": total}
    ramp_columns = {}
    if code == "invalid_import_file" and status == 400:
        # Deployed servers report this validation with the generic import code.
        # Accept only fixed header names; never put arbitrary server text in UI.
        for form, allowed in (
            ("other_ramp", ("Cost Code ID", "Cost Code")),
            ("construction_ramp", ("Sage Intacct Cost Code ID", "Sage Intacct Cost Code")),
        ):
            prefix = f"secure import failed with HTTP 400: Ramp form {form} is missing required identifying headers: "
            message = str(error_obj)
            if message.startswith(prefix):
                missing = message[len(prefix):].split(", ")
                if missing and all(header in allowed for header in missing) and len(set(missing)) == len(missing):
                    ramp_columns = {"ramp_form": form, "ramp_missing_headers": missing}
    safe_error_detail(
        error_obj,
        context="source import lifecycle failure",
        correlation_id=diagnostics_id,
    )
    return {
        "code": code,
        "diagnostics_id": diagnostics_id,
        "operation_id": operation_id,
        "status": status,
        **batch,
        **ramp_columns,
    }


def _render_source_import_failure(facts: dict) -> str:
    """Render language-neutral failure facts in the active UI language."""
    from costflow.services.i18n import t

    code = str(facts.get("code") or "Error")
    diagnostics_id = str(facts.get("diagnostics_id") or "")
    operation_id = str(facts.get("operation_id") or "")
    status = int(facts.get("status") or 0)
    form = str(facts.get("ramp_form") or "")
    budget_batch = "completed_groups" in facts and "total_groups" in facts
    summary = t("import.failed.lifecycle")
    if code == "budget_project_catalog_unavailable":
        summary = t("import.failed.budget_project_catalog")
    if code in {"preview_file_required", "preview_file_mismatch"}:
        summary = t("import.failed.budget_original_file")
    if code == "preview_result_pending" or (code == "preview_validating" and budget_batch):
        summary = t("import.failed.budget_pending")
    if facts.get("source_conflicts"):
        summary = format_lark_source_conflicts(facts["source_conflicts"])
    if code == "ramp_form_undetermined":
        summary = t("import.failed.ramp_form_undetermined")
    if form in {"other_ramp", "construction_ramp"}:
        summary = t("import.failed.ramp_columns").format(
            form=t("import.ramp.form.other" if form == "other_ramp" else "import.ramp.form.construction"),
            headers=", ".join(facts["ramp_missing_headers"]),
        )
    lines = [summary]
    if budget_batch:
        lines.append(t("import.failed.budget_batch").format(
            completed=facts["completed_groups"], total=facts["total_groups"],
            stopped=facts["completed_groups"] + 1))
        if code == "network_error":
            lines.append(t("import.failed.budget_pending"))
    lines.extend([
        t("import.failed.code").format(code=code),
        t("import.failed.diagnostics").format(diagnostics_id=diagnostics_id),
    ])
    if operation_id:
        lines.append(t("import.failed.operation").format(operation_id=operation_id))
    if status:
        lines.append(t("import.failed.http").format(status=status))
    lines.append(
        t("error.detail.diagnostics_reference").format(
            diagnostics_id=diagnostics_id,
        )
    )
    return "\n".join(lines)


def format_source_import_failure(error: Exception) -> str:
    """Expose safe lifecycle diagnostics without credentials or payloads."""
    return _render_source_import_failure(_source_import_failure_facts(error))


class RefreshMixin(SourceStatusMixin):
    """Sequences Lark/Ramp refresh workers and reacts to their Qt signals."""

    def _v2_source_refresh_states(self) -> dict:
        states = getattr(self, "_v2_source_refresh_ui_state", None)
        if states is None:
            states = {}
            self._v2_source_refresh_ui_state = states
        return states

    @staticmethod
    def _v2_source_status_style(tone: str) -> str:
        color = {
            "success": "#188038",
            "failed": "#d93025",
            "idle": "#5f6368",
            "warning": "#6f42c1",
        }.get(tone, "#174ea6")
        return f"color: {color}; font-weight: bold;"

    def _v2_set_source_refresh_state(
        self,
        source_key: str,
        stage_id: str,
        percent: int | None,
        *,
        visible: bool = True,
        tone: str = "active",
        stage_params: dict | None = None,
    ) -> None:
        state = {
            "source_key": str(source_key),
            "stage_id": str(stage_id),
            "stage_params": dict(stage_params or {}),
            "percent": None if percent is None else max(0, min(100, int(percent))),
            "visible": bool(visible),
            "tone": str(tone),
        }
        self._v2_source_refresh_states()[str(source_key)] = state
        self._v2_render_source_refresh_state(source_key)

    def _v2_render_source_refresh_state(self, source_key: str) -> None:
        state = self._v2_source_refresh_states().get(str(source_key))
        if not state:
            return
        stage_key = _SOURCE_STAGE_KEYS.get(
            str(state.get("stage_id") or ""),
            "refresh.stage.unknown",
        )
        stage_text = _ui_t(stage_key).format(**dict(state.get("stage_params") or {}))
        source_text = SOURCE_LABELS.get(str(source_key), str(source_key))
        text = _ui_t("refresh.source.status").format(
            source=source_text,
            stage=stage_text,
        )
        bar = getattr(self, {
            SOURCE_SPEED_LARK: "speed_refresh_progress",
            SOURCE_PAYMENT_LARK: "payment_refresh_progress",
            SOURCE_RAMP: "ramp_refresh_progress",
        }.get(source_key, ""), None)
        if bar is not None:
            bar.setToolTip(text)
            bar.setVisible(bool(state.get("visible")))
            percent = state.get("percent")
            if percent is not None:
                bar.setValue(int(percent))
                bar.setFormat(f"{int(percent)}%")

    def _v2_render_source_refresh_statuses(self) -> None:
        states = self._v2_source_refresh_states()
        for source_key in (SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK, SOURCE_RAMP):
            states.setdefault(
                source_key,
                {
                    "source_key": source_key,
                    "stage_id": "idle",
                    "stage_params": {},
                    "percent": 0,
                    "visible": False,
                    "tone": "idle",
                },
            )
        for source_key in tuple(states):
            self._v2_render_source_refresh_state(source_key)
        render_overall = getattr(self, "_v2_render_refresh_overall_state", None)
        if callable(render_overall):
            render_overall()

    def _v2_record_source_refresh_failure(self, source_key: str, error: object) -> dict:
        facts = _source_import_failure_facts(error)
        failure = {
            "source_key": str(source_key),
            "facts": facts,
        }
        self.refresh_failures.append(failure)
        self.refresh_results[str(source_key)] = ("failed", dict(facts))
        set_meta = getattr(self, "_set_source_meta", None)
        if callable(set_meta):
            set_meta(
                source_key,
                status="failed",
                detail=(
                    f"code={facts['code']};"
                    f"diagnostics_id={facts['diagnostics_id']}"
                ),
                excel_path="",
            )
        self._v2_set_source_refresh_state(
            source_key,
            "failed",
            100,
            visible=True,
            tone="failed",
        )
        return failure

    def _v2_refresh_failure_detail(self, failures=None) -> str:
        parts: list[str] = []
        normalized: list[dict] = []
        for failure in failures if failures is not None else getattr(self, "refresh_failures", ()):
            if isinstance(failure, dict) and isinstance(failure.get("facts"), dict):
                source_key = str(failure.get("source_key") or "")
                facts = dict(failure.get("facts") or {})
            else:
                # Legacy in-memory state can survive a language toggle during an
                # upgrade.  Do not expose its raw rendered text; log it and show
                # only a fresh diagnostic reference.
                source_key = ""
                facts = _source_import_failure_facts(RuntimeError(str(failure)))
            normalized.append({"source_key": source_key, "facts": facts})
            source_text = SOURCE_LABELS.get(source_key, source_key)
            parts.append(
                _ui_t("refresh.failure.detail").format(
                    source=source_text or _ui_t("refresh.sources.selected"),
                    detail=_render_source_import_failure(facts),
                )
            )
        if failures is None:
            self.refresh_failures = normalized
        return "\n\n".join(parts)

    @staticmethod
    def _v2_normalize_source_key(value: object) -> str:
        text = str(value or "")
        if text in SOURCE_LABELS:
            return text
        for source_key, label in SOURCE_LABELS.items():
            if text == label:
                return source_key
        return text

    def _v2_source_list_text(self, values) -> str:
        labels = [
            SOURCE_LABELS.get(self._v2_normalize_source_key(value), str(value))
            for value in values or ()
        ]
        return _ui_t("common.list_separator").join(labels)

    def _v2_render_refresh_overall_state(self) -> None:
        state = getattr(self, "_v2_refresh_overall_ui_state", None)
        label = getattr(self, "lbl_excel_status", None)
        if not state or label is None:
            return
        kind = str(state.get("kind") or "")
        sources = self._v2_source_list_text(state.get("source_keys") or ())
        if kind == "running":
            text = _ui_t("refresh.background.sources_in_progress").format(sources=sources)
            style = self._v2_source_status_style("active")
        elif kind == "uploaded_reloading":
            text = _ui_t("refresh.source.uploaded_reloading")
            style = self._v2_source_status_style("active")
        elif kind == "partial_failed":
            text = _ui_t("refresh.sources.partial_failed")
            style = self._v2_source_status_style("failed")
        elif kind == "failed":
            text = _ui_t("refresh.sources.failed")
            style = self._v2_source_status_style("failed")
        elif kind == "success_new_rows":
            text = _ui_t("refresh.sources.updated_reloading").format(
                sources=sources or _ui_t("refresh.sources.selected"),
                new_count=int(state.get("new_count") or 0),
            )
            style = self._v2_source_status_style("success")
        else:
            text = _ui_t("refresh.sources.success_reloading").format(
                sources=sources or _ui_t("refresh.sources.selected")
            )
            style = self._v2_source_status_style("success")
        if kind in {"partial_failed", "failed"}:
            tooltip = self._v2_refresh_failure_detail(state.get("failures") or ())
        elif kind == "success_new_rows":
            tooltip = format_ingest_summary(
                _ui_t("refresh.ingest.current_update"),
                int(state.get("new_count") or 0),
                int(state.get("new_count") or 0),
                list(state.get("projects") or ()),
            )
        else:
            tooltip = ""
        label.setText(text)
        label.setStyleSheet(style)
        label.setToolTip(tooltip)

    def _build_flow_source_import_adapter(self):
        import_adapter = None
        business_api_mode = True
        import_adapter_error: Exception | None = None
        db = getattr(self, "_costflow_db", None)
        if db is None:
            import_adapter_error = RuntimeError("Business API source refresh requires an initialized database")
            self._mark_business_api_source_unavailable()
            return business_api_mode, import_adapter, import_adapter_error
        try:
            from costflow.services.business_api_read_models import business_api_read_models_enabled

            business_api_mode = business_api_read_models_enabled(db)
            if business_api_mode:
                from costflow.services.business_api_source_imports import (
                    BusinessApiFlowSourceImportAdapter,
                )

                import_adapter = BusinessApiFlowSourceImportAdapter(
                    db,
                    getattr(self, "_costflow_cloud", None),
                    org_id=(
                        str(self.__dict__.get("_v2_cloud_org_id") or "")
                        if (
                            hasattr(self, "_v2_cloud_authority_active")
                            and self._v2_cloud_authority_active()
                        )
                        else LOCAL_ORG_ID
                    ),
                )
        except Exception as e:
            import_adapter_error = e
            print(f"source import adapter warning: {e}")
        if business_api_mode and import_adapter is None:
            self._mark_business_api_source_unavailable()
        return business_api_mode, import_adapter, import_adapter_error

    def _mark_business_api_source_unavailable(self) -> None:
        """Keep source refresh fail-closed when the cloud import boundary is unavailable."""
        marker = getattr(self, "_set_business_api_source_unavailable", None)
        if callable(marker):
            marker()

    def ask_initial_lark_refresh(self):
        """Startup data-refresh prompt (Batch B2: costflow.StartupDialog)。

        owner 2026-06-18: 开机不要再自动弹这个「启动检查/导入」窗。默认**静默加载已有数据**,
        要更新数据源走「数据 → 从 Lark/Ramp 更新数据源」菜单(ask_manual_data_refresh)。
        想开回自动弹: 设置 ``startup.show_initial_refresh_dialog`` = "1"。"""
        try:
            from costflow.db import SettingsDAO

            show = (
                SettingsDAO(self._costflow_db).get("startup.show_initial_refresh_dialog", "0")
                == "1"
            )
        except Exception:
            show = False
        if not show:
            try:
                self.load_default_excel(startup=True)  # 静默加载已有数据, 不弹窗
            except Exception as e:  # noqa: BLE001
                print(f"startup silent load warning: {e}")
            return
        try:
            from costflow.views.startup_dialog import StartupDialog

            self._manual_import_done = False
            self._manual_import_refreshed = False
            dlg = StartupDialog(
                self,
                cloud_enabled=False,
                source_meta=self._load_source_meta(),
                on_import=self._import_source_artifact_manual,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted:
                sel = set(dlg.selected())
                selected_sources = sel & {
                    SOURCE_SPEED_LARK,
                    SOURCE_PAYMENT_LARK,
                    SOURCE_RAMP,
                    SOURCE_PROJECT,
                }
                if selected_sources:
                    self.start_lark_data_refresh(sources=selected_sources)
                elif not getattr(self, "_manual_import_refreshed", False):
                    self.load_default_excel(startup=True)
            elif not getattr(self, "_manual_import_refreshed", False):
                self.load_default_excel(startup=True)
            return
        except Exception as e:
            import traceback

            traceback.print_exc()
            print(f"StartupDialog failed, falling back to QMessageBox: {e}")
        # Fallback if StartupDialog import/exec fails.
        box = QMessageBox(self)
        box.setWindowTitle(_ui_t("ui.chrome.fetch_latest_lark_ramp_data"))
        box.setText(_ui_t("ui.chrome.please_select_the_data_source_to_update_when_the_program_starts"))
        box.setInformativeText(_ui_t("refresh.initial.ramp_only_hint"))
        btn_lark = box.addButton(_ui_t('refresh.choice.lark_only'), QMessageBox.ButtonRole.AcceptRole)
        btn_ramp = box.addButton(_ui_t('refresh.choice.ramp_only'), QMessageBox.ButtonRole.AcceptRole)
        btn_both = box.addButton(_ui_t('refresh.choice.all'), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(_ui_t('refresh.choice.not_now'), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_ramp)
        box.exec()
        clicked = box.clickedButton()
        if clicked == btn_lark:
            self.start_lark_data_refresh(update_lark=True, update_ramp=False)
        elif clicked == btn_ramp:
            self.start_lark_data_refresh(update_lark=False, update_ramp=True)
        elif clicked == btn_both:
            self.start_lark_data_refresh(update_lark=True, update_ramp=True)
        else:
            self.load_default_excel(startup=True)

    def ask_manual_data_refresh(self):
        """Manual data-refresh prompt (Batch B2: costflow.StartupDialog)."""
        try:
            from costflow.views.startup_dialog import StartupDialog

            self._manual_import_done = False
            self._manual_import_refreshed = False
            dlg = StartupDialog(
                self,
                cloud_enabled=False,
                source_meta=self._load_source_meta(),
                on_import=self._import_source_artifact_manual,
            )
            dlg.setWindowTitle(_ui_t("ui.chrome.update_lark_ramp_data_source"))
            accepted = dlg.exec() == QDialog.DialogCode.Accepted
            selected_sources = set()
            if accepted:
                selected_sources = set(dlg.selected()) & {
                    SOURCE_SPEED_LARK,
                    SOURCE_PAYMENT_LARK,
                    SOURCE_RAMP,
                    SOURCE_PROJECT,
                }
            if selected_sources:
                # 勾选了在线下载 → 下载完成后自动重载。
                self.start_lark_data_refresh(sources=selected_sources)
            elif getattr(self, "_manual_import_done", False) and not getattr(
                self, "_manual_import_refreshed", False
            ):
                # 只手动导入了本地文件(没勾下载) → 直接重载展示新数据。
                self.load_default_excel(startup=False)
            return
        except Exception as e:
            import traceback

            traceback.print_exc()
            print(f"StartupDialog (manual) failed, fallback: {e}")
        # Fallback if StartupDialog import/exec fails.
        box = QMessageBox(self)
        box.setWindowTitle(_ui_t("ui.chrome.update_lark_ramp_data_source"))
        box.setText(_ui_t("ui.chrome.please_select_the_data_source_to_update"))
        box.setInformativeText(_ui_t('refresh.upload_then_reload.info'))
        btn_lark = box.addButton(_ui_t('refresh.choice.lark_only'), QMessageBox.ButtonRole.AcceptRole)
        btn_ramp = box.addButton(_ui_t('refresh.choice.ramp_only'), QMessageBox.ButtonRole.AcceptRole)
        btn_both = box.addButton(_ui_t('refresh.choice.all'), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(_ui_t('common.cancel'), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_ramp)
        box.exec()
        clicked = box.clickedButton()
        if clicked == btn_lark:
            self.start_lark_data_refresh(update_lark=True, update_ramp=False)
        elif clicked == btn_ramp:
            self.start_lark_data_refresh(update_lark=False, update_ramp=True)
        elif clicked == btn_both:
            self.start_lark_data_refresh(update_lark=True, update_ramp=True)

    def _import_source_artifact_manual(
        self,
        source_key: str,
        *,
        artifact_path: str = "",
        refresh_after: bool = True,
        capture=None,
    ) -> bool:
        """Run the explicit server preview/confirm/cancel lifecycle for a source file."""
        from PyQt6.QtCore import QEventLoop, Qt
        from PyQt6.QtWidgets import QFileDialog, QMessageBox, QProgressDialog

        from costflow.services.i18n import t

        if getattr(self, "_costflow_db", None) is None:
            QMessageBox.warning(self, t("import.title"), t("import.database_unavailable"))
            return False
        if (
            not artifact_path
            and (self.refresh_active() or getattr(self, "download_active", False))
        ):
            QMessageBox.information(self, t("import.title"), t("import.busy"))
            return False
        if getattr(self, "_manual_source_import_active", False):
            QMessageBox.information(
                self,
                t("import.title"),
                t("import.preview_active"),
            )
            return False
        label = SOURCE_LABELS.get(source_key, source_key)
        if source_key == SOURCE_RAMP:
            file_filter = _ui_t("file_dialog.import_ramp.filter")
        else:
            file_filter = _ui_t("file_dialog.import_source.filter")
        path = str(artifact_path or "").strip()
        if not path:
            path, _ = QFileDialog.getOpenFileName(
                self,
                t("import.select_source_file").format(label=label),
                self.script_dir(),
                file_filter,
            )
        if not path:
            return False
        import_mode = "snapshot" if source_key == SOURCE_RAMP else "incremental"
        _business_api_mode, import_adapter, import_adapter_error = (
            self._build_flow_source_import_adapter()
        )
        if import_adapter is None:
            message = safe_error_message(
                "import.setup_failed",
                import_adapter_error or RuntimeError("import_adapter_unavailable"),
                context=f"source_import_setup:{source_key}",
            )
            QMessageBox.warning(self, t("import.title"), message)
            return False
        begin_kwargs = {
            "source_key": source_key,
            "file_path": path,
            "source_detail": os.path.basename(path),
            "import_mode": import_mode,
        }
        if capture is not None:
            begin_kwargs["capture"] = capture

        def build_lifecycle():
            return import_adapter.begin_import(**begin_kwargs)

        from costflow.workers.business_api_source_import_worker import (
            BusinessApiSourceImportWorker,
        )

        loop = QEventLoop(self)
        worker = BusinessApiSourceImportWorker(build_lifecycle, parent=self)
        self._manual_source_import_active = True
        self._manual_source_import_loop = loop
        self._manual_source_import_worker = worker
        self._manual_source_import_label = label
        self._manual_source_import_source_key = source_key
        self._manual_source_import_capture = capture
        self.__dict__.setdefault("_source_import_receipts_by_source", {}).pop(source_key, None)
        self._manual_source_import_result = False
        self._manual_source_import_preview_response = {}
        self._manual_source_import_confirmed_response = {}
        self._manual_source_import_terminal = False
        progress_dialog = QProgressDialog(
            t("import.progress.uploading").format(file=label),
            t("common.cancel"),
            0,
            0,
            self,
        )
        progress_dialog.setObjectName("costflow_source_import_progress")
        progress_dialog.setWindowTitle(t("import.title"))
        progress_dialog.setWindowModality(Qt.WindowModality.WindowModal)
        progress_dialog.setMinimumDuration(0)
        progress_dialog.setAutoClose(False)
        progress_dialog.setAutoReset(False)
        self._manual_source_import_progress_dialog = progress_dialog
        queued = Qt.ConnectionType.QueuedConnection
        worker.progress.connect(
            self._on_manual_source_import_progress,
            queued,
        )
        progress_dialog.canceled.connect(self._cancel_manual_source_import)
        worker.preview_ready.connect(
            self._on_manual_source_import_preview_signal,
            queued,
        )
        worker.confirmed.connect(
            self._on_manual_source_import_confirmed_signal,
            queued,
        )
        worker.cancelled.connect(
            self._on_manual_source_import_cancelled_signal,
            queued,
        )
        worker.failed.connect(
            self._on_manual_source_import_failed_signal,
            queued,
        )
        worker.finished.connect(
            self._on_manual_source_import_worker_finished_signal,
            queued,
        )
        try:
            progress_dialog.show()
            worker.start()
            loop.exec()
            worker.wait()
            accepted = bool(self._manual_source_import_result)
            if accepted and refresh_after:
                self._refresh_after_manual_source_import()
            return accepted
        finally:
            self._close_manual_source_import_progress()
            self._manual_source_import_active = False
            self._manual_source_import_loop = None
            self._manual_source_import_worker = None
            self._manual_source_import_source_key = ""
            worker.deleteLater()
            self._start_next_collected_source_import()

    def _on_manual_source_import_progress(self, sent: int, total: int) -> None:
        dialog = getattr(self, "_manual_source_import_progress_dialog", None)
        if dialog is None:
            return
        sent = max(0, int(sent))
        total = max(0, int(total))
        if total and sent < total:
            dialog.setRange(0, total)
            dialog.setValue(min(sent, total))
            from costflow.services.i18n import t

            dialog.setLabelText(
                t("import.progress.uploading").format(
                    file=getattr(
                        self,
                        "_manual_source_import_label",
                        t("import.source_fallback"),
                    )
                )
            )
            return
        from costflow.services.i18n import t

        dialog.setRange(0, 0)
        dialog.setLabelText(t("import.progress.server_preview"))

    def _cancel_manual_source_import(self) -> None:
        dialog = getattr(self, "_manual_source_import_progress_dialog", None)
        if dialog is not None:
            from costflow.services.i18n import t

            dialog.setRange(0, 0)
            dialog.setLabelText(t("import.progress.cancelling"))
        worker = getattr(self, "_manual_source_import_worker", None)
        if worker is not None:
            request_user_cancel = getattr(worker, "request_user_cancel", None)
            if callable(request_user_cancel):
                request_user_cancel()
            else:
                worker.cancel()

    def _close_manual_source_import_progress(self) -> None:
        dialog = getattr(self, "_manual_source_import_progress_dialog", None)
        self._manual_source_import_progress_dialog = None
        if dialog is None:
            return
        dialog.blockSignals(True)
        dialog.close()
        dialog.deleteLater()

    def _choose_ramp_ambiguity_resolutions(
        self,
        reconciliation: dict,
        *,
        preview_text: str,
    ) -> list[dict] | None:
        """Collect explicit pair/new choices; cancellation leaves authority untouched."""
        from PyQt6.QtWidgets import QInputDialog, QMessageBox

        proceed = SourceImportPreviewDialog.question(
            self,
            _ui_t('ramp.match.resolve.title'),
            preview_text + '\n\n' + _ui_t('ramp.match.resolve_now.prompt'),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if proceed != QMessageBox.StandardButton.Yes:
            return None
        resolutions: list[dict] = []
        for group_number, raw in enumerate(
            reconciliation.get("ambiguous_matches") or (),
            start=1,
        ):
            ambiguity = raw if isinstance(raw, dict) else {}
            ambiguity_id = str(ambiguity.get("ambiguity_id") or "").strip()
            old_keys = [
                str(value).strip()
                for value in ambiguity.get("existing_record_keys") or ()
                if str(value).strip()
            ]
            incoming_indexes = [
                int(value) for value in ambiguity.get("incoming_indexes") or ()
            ]
            if len(ambiguity_id) != 64 or not old_keys or not incoming_indexes:
                return None
            forbidden_pairs = {
                (
                    str(item.get("existing_record_key") or "").strip(),
                    int(item.get("incoming_index")),
                )
                for item in ambiguity.get("forbidden_pairs") or ()
                if isinstance(item, dict)
                and str(item.get("existing_record_key") or "").strip()
                and not isinstance(item.get("incoming_index"), bool)
                and isinstance(item.get("incoming_index"), int)
            }
            existing_summaries = {
                str(item.get("record_key") or "").strip(): item
                for item in ambiguity.get("existing_summaries") or ()
                if isinstance(item, dict)
                and str(item.get("record_key") or "").strip()
            }
            incoming_summaries = {
                int(item.get("incoming_index")): item
                for item in ambiguity.get("incoming_summaries") or ()
                if isinstance(item, dict)
                and not isinstance(item.get("incoming_index"), bool)
                and isinstance(item.get("incoming_index"), int)
            }

            def summary_text(item: dict) -> str:
                return ", ".join(
                    f"{_ui_t(_RAMP_SUMMARY_FIELD_KEYS[key])}={value}"
                    for key, value in item.items()
                    if key not in {"record_key", "incoming_index"}
                    and key in _RAMP_SUMMARY_FIELD_KEYS
                    and value not in (None, "")
                )

            remaining = list(old_keys)
            pairs: list[dict] = []
            as_new: list[int] = []
            for incoming_index in incoming_indexes:
                allowed_existing = [
                    record_key
                    for record_key in remaining
                    if (record_key, incoming_index) not in forbidden_pairs
                ]
                choices = tuple(
                    (
                        "pair",
                        record_key,
                        _ui_t("ramp.match.choice.pair").format(record_key=record_key),
                    )
                    for record_key in allowed_existing
                )
                choices += (("new", "", _ui_t("ramp.match.choice.as_new")),)
                options = tuple(item[2] for item in choices)
                incoming_summary = summary_text(
                    dict(incoming_summaries.get(incoming_index) or {})
                )
                old_summary_lines = [
                    (
                        f"{record_key}: "
                        f"{summary_text(dict(existing_summaries.get(record_key) or {}))}"
                    )
                    for record_key in remaining
                ]
                choice, accepted = QInputDialog.getItem(
                    self,
                    _ui_t('ramp.match.group.title').format(group_number=group_number),
                    (
                        _ui_t('ramp.match.group.prompt').format(incoming_index=incoming_index, incoming_summary=incoming_summary, existing_candidates='\n'.join(old_summary_lines))
                    ),
                    options,
                    len(options) - 1,
                    False,
                )
                if not accepted:
                    return None
                try:
                    choice_kind, selected, _label = choices[options.index(choice)]
                except ValueError:
                    return None
                if choice_kind == "new":
                    as_new.append(incoming_index)
                    continue
                if selected not in allowed_existing:
                    return None
                remaining.remove(selected)
                pairs.append(
                    {
                        "existing_record_key": selected,
                        "incoming_index": incoming_index,
                    }
                )
            resolutions.append(
                {
                    "ambiguity_id": ambiguity_id,
                    "pairs": pairs,
                    "as_new_incoming_indexes": as_new,
                    "retire_existing_record_keys": remaining,
                }
            )
        pair_count = sum(len(item["pairs"]) for item in resolutions)
        new_count = sum(
            len(item["as_new_incoming_indexes"]) for item in resolutions
        )
        retire_count = sum(
            len(item["retire_existing_record_keys"]) for item in resolutions
        )
        confirmed = QMessageBox.question(
            self,
            _ui_t('ramp.match.confirm.title'),
            (
                _ui_t('ramp.match.confirm.message').format(pair_count=pair_count, new_count=new_count, retire_count=retire_count)
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        return resolutions if confirmed == QMessageBox.StandardButton.Yes else None

    def _on_manual_source_import_preview(self, worker, preview: dict) -> None:
        from PyQt6.QtWidgets import QMessageBox

        from costflow.services.i18n import t

        if worker is not getattr(self, "_manual_source_import_worker", None):
            return
        if bool(getattr(worker, "close_cancel_requested", False)):
            return
        if (getattr(self, "_manual_source_import_capture", None) is not None
                and preview.get("status") != "recovery_confirmation_required"):
            # The normal refresh button already requested this collection.
            # Server preview remains mandatory; it is not a second user prompt.
            worker.confirm_preview()
            return
        self._close_manual_source_import_progress()
        self._manual_source_import_preview_response = (
            dict(preview) if isinstance(preview, dict) else {}
        )
        label = str(getattr(self, "_manual_source_import_label", "Data source"))
        report = preview.get("report") if isinstance(preview, dict) else None
        report = report if isinstance(report, dict) else {}
        reconciliation = report.get("identity_reconciliation")
        reconciliation = reconciliation if isinstance(reconciliation, dict) else {}
        is_ramp = (
            str(getattr(self, "_manual_source_import_source_key", "") or "").strip()
            == SOURCE_RAMP
        )
        if (
            is_ramp
            and reconciliation
            and reconciliation.get("confirm_allowed") is not True
        ):
            preview_text = format_source_import_preview(label, preview)
            resolutions = self._choose_ramp_ambiguity_resolutions(
                reconciliation,
                preview_text=preview_text,
            )
            if resolutions is None:
                SourceImportPreviewDialog.warning(
                    self,
                    t("import.preview.blocked.title"),
                    preview_text,
                )
                worker.cancel_preview()
            else:
                worker.confirm_preview(resolutions)
            return
        try:
            decision = SourceImportPreviewDialog.question(
                self,
                t("import.preview.confirm.title"),
                format_source_import_preview(label, preview),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
        except Exception:  # pragma: no cover - defensive UI fallback remains cancel
            decision = QMessageBox.StandardButton.Cancel
        if decision == QMessageBox.StandardButton.Yes:
            worker.confirm_preview()
        else:
            worker.cancel_preview()

    def _on_manual_source_import_preview_signal(self, preview: dict) -> None:
        worker = getattr(self, "_manual_source_import_worker", None)
        if worker is not None:
            self._on_manual_source_import_preview(worker, preview)

    def _on_manual_source_import_confirmed(self, worker, response: dict) -> None:
        if worker is not getattr(self, "_manual_source_import_worker", None):
            return
        if bool(getattr(worker, "close_cancel_requested", False)):
            return
        self._close_manual_source_import_progress()
        self._manual_source_import_terminal = True
        self._manual_source_import_result = True
        self._manual_import_done = True
        self._manual_import_refreshed = False
        self._manual_source_import_confirmed_response = (
            dict(response) if isinstance(response, dict) else {}
        )
        form_status = response.get("original_form_refresh", {}) if isinstance(response, dict) else {}
        if form_status.get("status") in {"pending", "blocked"}:
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "Source import",
                "Source data was committed, but original-form verification is not complete. "
                f"Remaining: {form_status.get('remaining', 'unknown')}. "
                "Retry this import to read its receipt and continue unfinished batches.\n"
                + str(form_status.get("error_code") or "original_form_pending"))
        source_key = self.__dict__.get("_manual_source_import_source_key", "")
        if source_key and isinstance(response, dict):
            self.__dict__.setdefault("_source_import_receipts_by_source", {})[source_key] = dict(response)
            accept_meta = getattr(self, "_v2_accept_source_meta", None)
            if callable(accept_meta):
                accept_meta(response.get("source_meta"))
        if isinstance(response, dict) and response.get("source_conflicts"):
            from costflow.services.i18n import t
            from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog

            SourceImportPreviewDialog.warning(self, t("import.title"),
                format_lark_source_conflicts(response["source_conflicts"]))
        self._quit_manual_source_import_loop()

    def _on_manual_source_import_confirmed_signal(self, response: dict) -> None:
        worker = getattr(self, "_manual_source_import_worker", None)
        if worker is not None:
            self._on_manual_source_import_confirmed(worker, response)

    def _on_manual_source_import_cancelled(self, worker, _response: dict) -> None:
        from PyQt6.QtWidgets import QMessageBox

        from costflow.services.i18n import t

        if worker is not getattr(self, "_manual_source_import_worker", None):
            return
        if bool(getattr(worker, "close_cancel_requested", False)):
            return
        self._close_manual_source_import_progress()
        self._manual_source_import_terminal = True
        self._manual_source_import_result = False
        title, message = (
            recovery_deferred_message() if _response.get("status") == "recovery_deferred"
            else (t("import.cancelled.title"), t("import.cancelled.no_change"))
        )
        QMessageBox.information(self, title, message)
        self._quit_manual_source_import_loop()

    def _on_manual_source_import_cancelled_signal(self, response: dict) -> None:
        worker = getattr(self, "_manual_source_import_worker", None)
        if worker is not None:
            self._on_manual_source_import_cancelled(worker, response)

    def _on_manual_source_import_failed(self, worker, error: Exception) -> None:
        from PyQt6.QtWidgets import QMessageBox

        from costflow.services.i18n import t

        if worker is not getattr(self, "_manual_source_import_worker", None):
            return
        if bool(getattr(worker, "close_cancel_requested", False)):
            return
        self._close_manual_source_import_progress()
        self._manual_source_import_terminal = True
        self._manual_source_import_result = False
        QMessageBox.warning(
            self,
            t("import.failed.title"),
            format_source_import_failure(error),
        )
        self._quit_manual_source_import_loop()

    def _on_manual_source_import_failed_signal(self, error: Exception) -> None:
        worker = getattr(self, "_manual_source_import_worker", None)
        if worker is not None:
            self._on_manual_source_import_failed(worker, error)

    def _on_manual_source_import_worker_finished(self, worker) -> None:
        if worker is not getattr(self, "_manual_source_import_worker", None):
            return
        if not getattr(self, "_manual_source_import_terminal", False):
            if bool(getattr(worker, "close_cancel_requested", False)):
                from PyQt6.QtWidgets import QMessageBox

                from costflow.services.i18n import t

                self._manual_source_import_terminal = True
                QMessageBox.information(
                    self,
                    t("import.cancelled.title"),
                    t("import.cancelled.no_change"),
                )
            self._manual_source_import_result = False
            self._close_manual_source_import_progress()
            self._quit_manual_source_import_loop()

    def _on_manual_source_import_worker_finished_signal(self) -> None:
        worker = getattr(self, "_manual_source_import_worker", None)
        if worker is not None:
            self._on_manual_source_import_worker_finished(worker)

    def _refresh_after_manual_source_import(self) -> None:
        from PyQt6.QtWidgets import QMessageBox

        from costflow.services.i18n import t
        response = self.__dict__.get("_manual_source_import_confirmed_response") or {}
        if response.get("business_changed") is False:
            self._manual_import_refreshed = True
            if not response.get("source_conflicts"):
                QMessageBox.information(self, t("import.confirmed.title"), t("import.confirmed.unchanged"))
            return
        try:
            self.load_default_excel(startup=True)
        except Exception as exc:  # noqa: BLE001 - confirmation already succeeded
            QMessageBox.warning(
                self,
                t("import.confirmed_refresh_failed.title"),
                format_source_import_failure(exc),
            )
            return
        self._manual_import_refreshed = True
        QMessageBox.information(
            self,
            t("import.confirmed.title"),
            t("import.confirmed.refreshing"),
        )

    def _quit_manual_source_import_loop(self) -> None:
        loop = getattr(self, "_manual_source_import_loop", None)
        if loop is not None and loop.isRunning():
            loop.quit()

    def refresh_active(self):
        return (
            bool(getattr(self, "refresh_pending", set()))
            or self.lark_refresh_active
            or self.ramp_refresh_active
        )

    def _r13_all_flow_keys(self) -> set[str]:
        """全部流程 record_key(R13 online: 刷新前后 diff 出新增)。"""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return set()
        from costflow.recovery.runtime_mode import local_flow_recovery_explicitly_enabled

        if local_flow_recovery_explicitly_enabled(db):
            from costflow.recovery.legacy_flow_runtime import all_flow_keys

            try:
                return all_flow_keys(self)
            except Exception:
                return set()

        source_state = str(getattr(self, "_business_api_source_runtime_state", ""))
        if source_state in {"unavailable", "api_unavailable", "api_cache_stale"}:
            self._business_api_source_read_only = True
            if hasattr(self, "_set_business_api_source_unavailable"):
                self._set_business_api_source_unavailable()
            return set()
        return {
            str(getattr(record, "record_key", "") or "")
            for record in getattr(self, "_costflow_records", [])
            if str(getattr(record, "record_key", "") or "").strip()
        }

    def _r13_projects_for_keys(self, keys) -> list:
        """这些 record_key 涉及的项目(desc_project_addr 去重, 大概内容)。"""
        db = getattr(self, "_costflow_db", None)
        keys = list(keys or [])[:800]
        if db is None or not keys:
            return []
        from costflow.recovery.runtime_mode import local_flow_recovery_explicitly_enabled

        if local_flow_recovery_explicitly_enabled(db):
            from costflow.recovery.legacy_flow_runtime import projects_for_keys

            try:
                return projects_for_keys(self, keys)
            except Exception:
                return []

        source_state = str(getattr(self, "_business_api_source_runtime_state", ""))
        if source_state in {"unavailable", "api_unavailable", "api_cache_stale"}:
            self._business_api_source_read_only = True
            if hasattr(self, "_set_business_api_source_unavailable"):
                self._set_business_api_source_unavailable()
            return []
        selected = {str(key or "").strip() for key in keys if str(key or "").strip()}
        out: list = []
        for record in getattr(self, "_costflow_records", []):
            record_key = str(getattr(record, "record_key", "") or "").strip()
            if record_key not in selected:
                continue
            getter = getattr(record, "get", None)
            value = getter("desc_project_addr", "") if callable(getter) else ""
            project = str(value or "").strip()
            if project and project not in out:
                out.append(project)
        return out

    def start_lark_data_refresh(self, update_lark=True, update_ramp=True, sources=None):
        if self.download_active:
            QMessageBox.information(
                self, _ui_t("ui.chrome.downloading"), _ui_t("ui.chrome.a_download_task_is_running_please_complete_or_cancel_it_before_updating_the_data_source")
            )
            return
        if self.excel_worker and self.excel_worker.isRunning():
            QMessageBox.information(
                self, _ui_t("ui.chrome.importing"), _ui_t("ui.chrome.excel_is_being_imported_please_wait_for_completion_before_updating_the_data_source")
            )
            return
        if self.refresh_active():
            return
        selected_sources = set(sources or [])
        if not selected_sources:
            if update_lark:
                selected_sources.update({SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK})
            if update_ramp:
                selected_sources.add(SOURCE_RAMP)
        if not selected_sources:
            self.load_default_excel(startup=True)
            return

        cloud_authority_active = (
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        )

        self.refresh_failures = []
        self.refresh_successes = []
        self.refresh_pending = set(selected_sources)
        self.refresh_results = {}
        self.source_refresh_workers = {}
        self._source_import_artifact_queue = []
        # R13: 刷新前记录流程 record_key 快照, 完成后 diff 出"新增几条/涉及项目"告知用户。
        # Browser collection remains a desktop concern in cloud mode. The
        # workers upload their raw artifacts through the Business API adapter,
        # so no local shared-business snapshot or flow-key read is authoritative.
        self._r13_keys_before = (
            None if cloud_authority_active else self._r13_all_flow_keys()
        )
        self.defer_excel_calculation_for_batch = len(selected_sources) > 1
        self.pending_lark_sources = [
            key for key in (SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK) if key in selected_sources
        ]
        show_lark = bool(selected_sources & {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK})
        show_ramp = SOURCE_RAMP in selected_sources
        labels = self._v2_source_list_text(selected_sources)
        self._v2_refresh_overall_ui_state = {
            "kind": "running",
            "source_keys": sorted(selected_sources),
            "tooltip": "",
        }
        self.set_refresh_ui(
            True,
            _ui_t("refresh.background.sources_in_progress").format(sources=labels),
            show_lark=show_lark,
            show_ramp=show_ramp,
        )
        if show_lark:
            self.update_lark_refresh_stage("waiting", 0)
            self.set_source_refresh_progress(
                SOURCE_SPEED_LARK, "waiting", 0, visible=SOURCE_SPEED_LARK in selected_sources
            )
            self.set_source_refresh_progress(
                SOURCE_PAYMENT_LARK, "waiting", 0, visible=SOURCE_PAYMENT_LARK in selected_sources
            )
        else:
            self.update_lark_refresh_stage("skipped", 0, tone="idle")
            self.set_source_refresh_progress(SOURCE_SPEED_LARK, "skipped", 0, visible=False)
            self.set_source_refresh_progress(SOURCE_PAYMENT_LARK, "skipped", 0, visible=False)
        if show_ramp:
            self.update_ramp_refresh_stage("opening_browser", 0)
            if hasattr(self, "btn_ramp_manual_done"):
                self.btn_ramp_manual_done.setVisible(False)
                self.btn_ramp_manual_done.setEnabled(False)
        else:
            self._v2_set_source_refresh_state(
                SOURCE_RAMP,
                "skipped",
                0,
                visible=False,
                tone="idle",
            )

        for source_key in list(selected_sources):
            if source_key in {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK}:
                continue
            worker = self._create_source_refresh_worker(source_key)
            if worker is None:
                self.refresh_pending.discard(source_key)
                self._v2_record_source_refresh_failure(
                    source_key,
                    RuntimeError("source refresh worker is unavailable"),
                )
                continue
            self.source_refresh_workers[source_key] = worker
            if source_key == SOURCE_RAMP:
                worker.defer_excel_calculation = self.defer_excel_calculation_for_batch
                worker.progress.connect(self.on_ramp_refresh_progress)
                worker.require_action_signal.connect(self.show_ramp_refresh_action_warning)
                worker.succeeded.connect(
                    lambda target, artifact, sk=source_key: self.on_source_refresh_succeeded(
                        sk, target, artifact
                    )
                )
                worker.failed.connect(
                    lambda error, sk=source_key: self.on_source_refresh_failed(sk, error)
                )
            else:
                worker.progress.connect(
                    lambda text, sk=source_key: self.on_lark_source_refresh_progress(sk, text)
                )
                worker.require_login_signal.connect(self.show_lark_refresh_login_warning)
                worker.succeeded.connect(self.on_source_refresh_succeeded)
                worker.failed.connect(self.on_source_refresh_failed)
            worker.start()

        self._start_next_lark_source_refresh()
        self.finish_combined_refresh_if_ready()

    def _start_next_lark_source_refresh(self):
        if self.__dict__.get("_v2_close_requested"):
            self.pending_lark_sources = []
            return
        if not getattr(self, "pending_lark_sources", None):
            return
        if any(
            key in self.source_refresh_workers and self.source_refresh_workers[key].isRunning()
            for key in (SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK)
        ):
            return
        source_key = self.pending_lark_sources.pop(0)
        try:
            worker = self._create_source_refresh_worker(source_key)
        except Exception as e:
            self.refresh_pending.discard(source_key)
            self._v2_record_source_refresh_failure(source_key, e)
            self._start_next_lark_source_refresh()
            return
        if worker is None:
            self.refresh_pending.discard(source_key)
            self._v2_record_source_refresh_failure(
                source_key,
                RuntimeError("source refresh worker is unavailable"),
            )
            self._start_next_lark_source_refresh()
            return
        self.source_refresh_workers[source_key] = worker
        worker.defer_excel_calculation = self.defer_excel_calculation_for_batch
        worker.progress.connect(
            lambda text, sk=source_key: self.on_lark_source_refresh_progress(sk, text)
        )
        worker.require_login_signal.connect(self.show_lark_refresh_login_warning)
        worker.succeeded.connect(lambda sk, target, artifact, owner=worker:
            self.on_source_refresh_succeeded(sk, target, artifact,
                capture=getattr(owner, "capture", None)))
        worker.failed.connect(self.on_source_refresh_failed)
        # ``failed``/``succeeded`` are emitted from ``run`` before QThread has
        # transitioned out of Running.  The immediate completion callback is
        # therefore allowed to observe the worker as active and leave the next
        # collector queued.  Retry once at the authoritative thread terminal;
        # the queue/running guards make this a no-op when another path already
        # advanced it.
        worker.finished.connect(self._start_next_lark_source_refresh)
        worker.start()

    def _create_source_refresh_worker(self, source_key):
        business_api_mode, import_adapter, import_adapter_error = self._build_flow_source_import_adapter()
        if business_api_mode and import_adapter is None:
            message = "cloud source refresh setup failed"
            if import_adapter_error is not None:
                message = f"{message}: {import_adapter_error}"
            raise RuntimeError(message)
        if source_key == SOURCE_SPEED_LARK:
            return SpeedLarkRefreshWorker(
                self.script_dir(),
                import_adapter=None if business_api_mode else import_adapter,
                defer_import=business_api_mode,
                capture_factory=(lambda: import_adapter.begin_capture(
                    source_key=source_key, download_root=self.script_dir())) if business_api_mode else None,
            )
        if source_key == SOURCE_PAYMENT_LARK:
            return PaymentLarkRefreshWorker(
                self.script_dir(),
                import_adapter=None if business_api_mode else import_adapter,
                defer_import=business_api_mode,
                capture_factory=(lambda: import_adapter.begin_capture(
                    source_key=source_key, download_root=self.script_dir())) if business_api_mode else None,
            )
        if source_key == SOURCE_RAMP:
            return RampDataRefreshWorker(
                self.script_dir(),
                import_adapter=None if business_api_mode else import_adapter,
                defer_import=business_api_mode,
            )
        return None

    def set_refresh_ui(self, refreshing, text=None, show_lark=None, show_ramp=None):
        self.btn_refresh_lark_data.setEnabled(not refreshing)
        self.btn_start.setEnabled(False if refreshing else self.btn_start.isEnabled())
        self.btn_retry_failed.setEnabled(False if refreshing else self.btn_retry_failed.isEnabled())
        self.lark_refresh_progress.setVisible(refreshing if show_lark is None else bool(show_lark))
        self.ramp_refresh_progress.setVisible(refreshing if show_ramp is None else bool(show_ramp))
        if not refreshing and hasattr(self, "btn_ramp_manual_done"):
            self.btn_ramp_manual_done.setVisible(False)
        if not refreshing:
            for key in (SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK):
                self.set_source_refresh_progress(key, "idle", 0, visible=False)
        if text:
            if getattr(self, "_v2_refresh_overall_ui_state", None):
                self._v2_render_refresh_overall_state()
            else:
                self.lbl_excel_status.setText(text)
                self.lbl_excel_status.setStyleSheet("color: #174ea6; font-weight: bold;")

    def restore_after_refresh(self):
        self.btn_refresh_lark_data.setEnabled(True)
        self.check_ready()
        self.btn_retry_failed.setEnabled(len(self.failed_task_list) > 0)

    def on_lark_refresh_progress(self, text):
        if text.startswith("__STAGE_ID__|"):
            parts = text.split("|", 2)
            if len(parts) == 3:
                try:
                    self.update_lark_refresh_stage(parts[1], int(parts[2]))
                except ValueError:
                    pass

    def update_lark_refresh_stage(self, stage_id, percent, source_key="", tone="active"):
        percent = max(0, min(100, percent))
        self._v2_lark_refresh_ui_state = {
            "source_key": str(source_key or ""),
            "stage_id": str(stage_id),
            "stage_params": {},
            "tone": str(tone),
        }
        self._v2_render_source_refresh_statuses()
        self.lark_refresh_progress.setVisible(True)
        self.lark_refresh_progress.setValue(percent)
        self.lark_refresh_progress.setFormat(f"{percent}%")

    def on_lark_source_refresh_progress(self, source_key, text):
        if text.startswith("__STAGE_ID__|"):
            parts = text.split("|", 2)
            if len(parts) == 3:
                try:
                    self.update_lark_refresh_stage(parts[1], int(parts[2]), source_key)
                    self.set_source_refresh_progress(
                        source_key, parts[1], int(parts[2]), visible=True
                    )
                except ValueError:
                    pass

    def set_source_refresh_progress(
        self,
        source_key,
        stage_id,
        percent,
        visible=True,
        tone=None,
    ):
        self._v2_set_source_refresh_state(
            source_key,
            stage_id,
            percent,
            visible=visible,
            tone=str(tone or ("active" if visible else "idle")),
        )

    def on_ramp_refresh_progress(self, text):
        if text.startswith("__STAGE_ID__|"):
            parts = text.split("|", 2)
            if len(parts) == 3:
                try:
                    self.update_ramp_refresh_stage(parts[1], int(parts[2]))
                except ValueError:
                    pass

    def update_ramp_refresh_stage(self, stage_id, percent):
        self._v2_set_source_refresh_state(
            SOURCE_RAMP,
            stage_id,
            percent,
            visible=True,
            tone="warning" if stage_id in {"opening_browser", "action_required"} else "active",
        )

    def show_lark_refresh_login_warning(self):
        QMessageBox.information(
            self,
            _ui_t("ui.chrome.lark_login_required"),
            _ui_t("ui.chrome.the_system_detects_you_have_not_logged_into_lark_please_complete_login_in_the_browser_window_that_appears_the_program_will_automatically_continue_exporting_the_latest_data"),
        )

    def show_ramp_refresh_action_warning(self, message):
        # The worker message can contain provider wording in either language.
        # Keep it out of the persistent UI state; the worker log remains the
        # diagnostic source and the user sees a stable localized instruction.
        self._v2_set_source_refresh_state(
            SOURCE_RAMP,
            "action_required",
            None,
            visible=True,
            tone="warning",
        )
        if hasattr(self, "btn_ramp_manual_done"):
            self.btn_ramp_manual_done.setVisible(False)
            self.btn_ramp_manual_done.setEnabled(False)

    def confirm_ramp_manual_download_link(self):
        worker = getattr(self, "source_refresh_workers", {}).get(SOURCE_RAMP)
        if worker is not None and hasattr(worker, "confirm_manual_download_link_sent"):
            worker.confirm_manual_download_link_sent()
            self._v2_set_source_refresh_state(
                SOURCE_RAMP,
                "confirmed_waiting",
                None,
                visible=True,
                tone="warning",
            )
            self.btn_ramp_manual_done.setEnabled(False)
            self.btn_ramp_manual_done.setVisible(False)

    def on_source_refresh_succeeded(self, source_key, target_path, artifact_path, *, capture=None):
        if self.__dict__.get("_v2_close_requested"):
            if capture is not None:
                capture.stop_heartbeat()
            return
        business_changed = True
        source_receipt = {}
        db = getattr(self, "_costflow_db", None)
        if db is not None:
            from costflow.services.business_api_read_models import (
                business_api_read_models_enabled,
            )

            if business_api_read_models_enabled(db):
                if getattr(self, "_manual_source_import_active", False):
                    self._source_import_artifact_queue.append(
                        (source_key, target_path, artifact_path, capture)
                    )
                    return
                imported = self._import_source_artifact_manual(
                    source_key,
                    artifact_path=artifact_path,
                    refresh_after=False,
                    **({"capture": capture} if capture is not None else {}),
                )
                if not imported:
                    if capture is not None:
                        capture.stop_heartbeat()
                    self.on_source_refresh_failed(
                        source_key,
                        "downloaded artifact was not confirmed for cloud import",
                    )
                    self._start_next_collected_source_import()
                    return
                source_receipt = (self.__dict__.get("_source_import_receipts_by_source") or {}).get(source_key) or {}
                business_changed = source_receipt.get("business_changed") is not False
                if source_key == SOURCE_RAMP:
                    worker = getattr(self, "source_refresh_workers", {}).get(source_key)
                    cleanup = getattr(worker, "cleanup_success_files", None)
                    if callable(cleanup):
                        cleanup()
        self.refresh_pending.discard(source_key)
        conflicts = source_receipt.get("source_conflicts") or []
        form_refresh = source_receipt.get("original_form_refresh") or {}
        forms_pending = form_refresh.get("status") in {"pending", "blocked"}
        if forms_pending:
            facts = {"code": form_refresh.get("error_code") or "original_form_pending",
                "source_committed": True, "original_form_refresh": form_refresh, "status": 0}
            self.refresh_failures.append({"source_key": source_key, "facts": facts})
            self.refresh_results[source_key] = ("original_form_pending", facts)
        elif conflicts:
            facts = {"code": "lark_source_conflict", "source_conflicts": conflicts,
                "diagnostics_id": source_receipt.get("diagnostics_id", ""),
                "operation_id": source_receipt.get("operation_id", ""), "status": 0}
            self.refresh_failures.append({"source_key": source_key, "facts": facts})
            self.refresh_results[source_key] = ("conflict", facts)
        else:
            self.refresh_successes.append(source_key)
            self.refresh_results[source_key] = ("success", target_path, artifact_path)
        if not isinstance(source_receipt.get("source_meta"), dict):
            self._set_source_meta(
                source_key,
                status="success",
                detail=os.path.basename(artifact_path or target_path or ""),
                excel_path=target_path or "",
            )
        if source_key == SOURCE_RAMP:
            self._v2_set_source_refresh_state(
                SOURCE_RAMP,
                "saved",
                100,
                visible=True,
                tone="success",
            )
            if hasattr(self, "btn_ramp_manual_done"):
                self.btn_ramp_manual_done.setVisible(False)
        else:
            stage, tone = ("action_required", "warning") if (conflicts or forms_pending) else ("saved", "success")
            self.update_lark_refresh_stage(stage, 100, source_key, tone=tone)
            self.set_source_refresh_progress(
                source_key,
                stage,
                100,
                visible=True,
                tone=tone,
            )
            self._start_next_lark_source_refresh()
        if db is not None and business_changed:
            from costflow.services.business_api_read_models import business_api_read_models_enabled

            if business_api_read_models_enabled(db) and hasattr(
                self, "_start_business_api_flow_projection_refresh"
            ):
                self._start_business_api_flow_projection_refresh()
        if business_changed:
            self.schedule_refresh_reload()
        self.finish_combined_refresh_if_ready()
        self._start_next_collected_source_import()

    def _start_next_collected_source_import(self) -> None:
        if self.__dict__.get("_v2_close_requested"):
            for item in getattr(self, "_source_import_artifact_queue", ()):
                if len(item) > 3 and item[3] is not None:
                    item[3].stop_heartbeat()
            self._source_import_artifact_queue = []
            return
        if getattr(self, "_manual_source_import_active", False):
            return
        queue = getattr(self, "_source_import_artifact_queue", None)
        if not queue:
            return
        item = queue.pop(0)
        source_key, target_path, artifact_path = item[:3]
        self.on_source_refresh_succeeded(source_key, target_path, artifact_path,
            **({"capture": item[3]} if len(item) > 3 and item[3] is not None else {}))

    def on_source_refresh_failed(self, source_key, error):
        if self.__dict__.get("_v2_close_requested"):
            return
        self.refresh_pending.discard(source_key)
        self._v2_record_source_refresh_failure(source_key, error)
        if source_key == SOURCE_RAMP:
            if hasattr(self, "btn_ramp_manual_done"):
                self.btn_ramp_manual_done.setVisible(False)
        else:
            self.update_lark_refresh_stage("failed", 100, source_key, tone="failed")
            self._start_next_lark_source_refresh()
        self.finish_combined_refresh_if_ready()

    def schedule_refresh_reload(self):
        if self.refresh_reload_timer is None:
            self.refresh_reload_timer = QTimer(self)
            self.refresh_reload_timer.setSingleShot(True)
            self.refresh_reload_timer.timeout.connect(self._run_scheduled_refresh_reload)
        self.refresh_reload_timer.start(900)

    def _run_scheduled_refresh_reload(self):
        if self.excel_worker and self.excel_worker.isRunning():
            self.schedule_refresh_reload()
            return
        previous = getattr(self, "_v2_refresh_overall_ui_state", {}) or {}
        self._v2_refresh_overall_ui_state = {
            "kind": "uploaded_reloading",
            "source_keys": list(previous.get("source_keys") or self.refresh_successes),
            **{
                key: value
                for key, value in previous.items()
                if key not in {"kind", "source_keys"}
            },
        }
        self._v2_render_refresh_overall_state()
        self.load_default_excel(startup=True, allow_during_refresh=True)

    def finish_combined_refresh_if_ready(self):
        if self.refresh_active():
            return
        self.restore_after_refresh()
        if self.refresh_failures:
            detail = self._v2_refresh_failure_detail()
            if self.refresh_successes:
                kind = "partial_failed"
            else:
                kind = "failed"
            self._v2_refresh_overall_ui_state = {
                "kind": kind,
                "source_keys": list(self.refresh_successes),
                "failures": list(self.refresh_failures),
            }
            self._v2_render_refresh_overall_state()
            try:
                from PyQt6.QtWidgets import QMessageBox

                box = QMessageBox(self)
                box.setIcon(QMessageBox.Icon.Warning)
                box.setWindowTitle(_ui_t("refresh.sources.failed"))
                box.setText(
                    _ui_t("refresh.sources.failed_help")
                )
                box.setDetailedText(detail)
                box.exec()
            except Exception as e:  # noqa: BLE001 — 弹窗失败不应中断刷新收尾
                print(f"refresh failure dialog warning: {e}")
        else:
            success_keys = [
                self._v2_normalize_source_key(value)
                for value in self.refresh_successes
            ]
            new_count = 0
            projects = []
            # R13: diff 刷新前后 record_key → 告知"新增几条 / 涉及哪些项目"。
            try:
                before = getattr(self, "_r13_keys_before", None)
                if before is not None:
                    new_keys = self._r13_all_flow_keys() - before
                    if new_keys:
                        projects = self._r13_projects_for_keys(new_keys)
                        new_count = len(new_keys)
                        if hasattr(self, "_v2_set_import_flash"):
                            self._v2_set_import_flash(new_keys)  # R13: 流程视角短暂标色新增行
            except Exception as e:
                print(f"R13 online diff warning: {e}")
            source_state = str(getattr(self, "_business_api_source_runtime_state", ""))
            if source_state in {
                "unavailable",
                "api_unavailable",
                "api_cache_stale",
            }:
                self._business_api_source_read_only = True
                if hasattr(self, "_set_business_api_source_unavailable"):
                    self._set_business_api_source_unavailable()
                return
            self._v2_refresh_overall_ui_state = {
                "kind": "success_new_rows" if new_count else "success",
                "source_keys": success_keys,
                "new_count": new_count,
                "projects": list(projects),
            }
            self._v2_render_refresh_overall_state()
