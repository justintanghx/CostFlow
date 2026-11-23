"""Additional full workspaces with independent presentation and one login owner."""

from copy import deepcopy

from PyQt6.QtWidgets import QMessageBox

from costflow.services.error_guard import record_error_diagnostic
from costflow.services.i18n import t


class BorrowedRuntime:
    """Share the verified cache/HTTP transport; only the login owner closes it."""

    def __init__(self, runtime):
        self.runtime = runtime

    def __getattr__(self, name):
        return getattr(self.runtime, name)

    def close(self):
        pass

    def set_session_boundary_callback(self, callback):
        # The owner fans out the single authenticated transport boundary on Qt.
        pass


class IndependentViewsMixin:
    def _v2_workspace_owner(self):
        return self.__dict__.get("_v2_view_owner") or self

    def _v2_workspace_windows(self):
        owner = self._v2_workspace_owner()
        return (owner, *tuple(owner.__dict__.get("_v2_independent_views", ())))

    def _v2_open_independent_view(self):
        if not self._v2_cloud_authority_active() or self.__dict__.get("_v2_cloud_session_loss_applied"):
            QMessageBox.warning(self, t("view.open_independent"), t("view.independent_unavailable"))
            return
        from costflow.views.independent_view_window import IndependentViewWindow

        owner = self._v2_workspace_owner()
        child = IndependentViewWindow(owner)
        owner.__dict__.setdefault("_v2_independent_views", []).append(child)
        try:
            child._costflow_db = owner._costflow_db
            child._costflow_cloud = owner._costflow_cloud
            child._costflow_cache = owner._costflow_cache
            child.session = owner.session
            child._v2_configure_cloud_runtime(BorrowedRuntime(owner._v2_cloud_runtime),
                account_id=owner._v2_cloud_account_id, org_id=owner._v2_cloud_org_id,
                project_id=self._v2_cloud_project_id, authorized_project_ids=owner._v2_cloud_authorized_project_ids,
                scope_factory=owner._v2_cloud_scope_factory, mutation_factory=owner._v2_cloud_mutation_factory,
                job_factory=owner._v2_cloud_job_factory, conflict_resolver=owner._v2_cloud_conflict_resolver)
            for key in ("_v2_view_mode", "_v2_cloud_selected_project_ids", "_v2_cloud_project_catalog_ids",
                        "_v2_hidden_keys", "_v2_hidden_keys_by_mode", "_v2_frozen_count_by_mode",
                        "_v2_header_filters_by_mode", "_v2_header_sorts_by_mode",
                        "_v2_grid_header_filters", "_v2_grid_header_sorts", "_v2_flow_group_by_cost_code",
                        "_v2_subject_group_by", "_v2_summary_project_filter", "_v2_summary_drilldown_active",
                        "_v2_summary_drilldown_record_ids", "_v2_summary_drilldown_label",
                        "_v2_summary_flow_types", "_v2_summary_statuses"):
                if key in self.__dict__:
                    setattr(child, key, deepcopy(self.__dict__[key]))
            child._v2_restore_combo_filter(deepcopy(self._v2_collect_combo_filter_payload()))
            child._v2_restore_source_filter(deepcopy(self._v2_collect_source_filter_payload()))
            child._v2_top_toolbar.set_view_mode(child._v2_view_mode.value)
            child._v2_update_master_edit_buttons()
            child._v2_update_subject_group_buttons()
            child._v2_update_split_page_button()
            child._v2_update_flow_group_cost_button()
            child._v2_update_metric_mode_button()
            source_payment = self.__dict__.get("_v2_payment_widget")
            child_payment = getattr(child, "_v2_payment_widget", None) if source_payment is not None else None
            if source_payment is not None and child_payment is not None:
                combo = child_payment._granularity_combo
                combo.blockSignals(True)
                combo.setCurrentIndex(combo.findData(source_payment.current_granularity()))
                combo.blockSignals(False)
            snapshot = self.__dict__.get("_v2_cloud_snapshot")
            needs_validation = bool(
                self.__dict__.get("_v2_cloud_showing_last_known")
                or self.__dict__.get("_v2_cloud_loading_scope")
                or self.__dict__.get("_v2_cloud_publication_error")
            )
            if snapshot is not None and needs_validation:
                # Reuse the visible bytes, never the stale parent's freshness.
                # Only this child's successful online response grants editing.
                child._v2_request_authoritative_view()
                scope = child._v2_cloud_scope_for_mode(child._v2_view_mode)
                generation = child._v2_cloud_authority_state.current_generation(scope)
                child._v2_on_last_known_view_loaded(generation, scope, snapshot)
            elif snapshot is not None:
                scope = child._v2_cloud_scope_for_mode(child._v2_view_mode)
                state = child._v2_cloud_authority_state
                generation = state.begin(scope)
                state.restore(scope, snapshot, generation=generation)
            if not needs_validation and not child._v2_restore_cached_authoritative_view():
                child._v2_request_authoritative_view()
            elif snapshot is None and needs_validation:
                child._v2_request_authoritative_view()
            source_report = self.__dict__.get("_v2_cost_report_widget")
            child_report = getattr(child, "_v2_cost_report_widget", None) if source_report is not None else None
            if source_report is not None and child_report is not None:
                child_report._tabs.setCurrentIndex(source_report._tabs.currentIndex())
            child.setWindowTitle(f"{t('view.' + child._v2_view_mode.value)} — {self.windowTitle()}")
            child.resize(self.size())
            child.show()
            child.raise_()
        except Exception as exc:
            child.close()
            diagnostic = record_error_diagnostic(exc, context="independent_view.open")
            QMessageBox.warning(self, t("view.open_independent"), t("view.independent_failed").format(id=diagnostic))

    def _v2_close_independent_views(self):
        children = tuple(self.__dict__.get("_v2_independent_views", ()))
        for child in children:
            child.close()
        return not self.__dict__.get("_v2_independent_views")

    def _v2_fanout_session_boundary(self, method, argument):
        if self._v2_workspace_owner() is self:
            for child in tuple(self.__dict__.get("_v2_independent_views", ())):
                getattr(child, method)(argument)
