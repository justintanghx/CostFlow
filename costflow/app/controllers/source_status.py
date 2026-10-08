"""Last successful source refresh, shared through cloud metadata and SSE."""

from __future__ import annotations

import math
from datetime import datetime

from costflow.constants import SOURCE_PAYMENT_LARK, SOURCE_RAMP, SOURCE_SPEED_LARK

SOURCE_STATUS_LABELS = (
    (SOURCE_SPEED_LARK, "Speed Lark", "lbl_speed_refresh_status"),
    (SOURCE_PAYMENT_LARK, "Payment Lark", "lbl_payment_refresh_status"),
    (SOURCE_RAMP, "Ramp", "lbl_ramp_refresh_status"),
)


class SourceStatusMixin:
    def _v2_source_status_identity(self):
        return (
            str(self.__dict__.get("_v2_cloud_account_id") or ""),
            str(self.__dict__.get("_v2_cloud_org_id") or ""),
            int(self.__dict__.get("_v2_cloud_transport_epoch") or 0),
        )

    def _v2_reset_source_status(self):
        worker = self.__dict__.get("_v2_source_status_worker")
        if worker is not None:
            worker.cancel()
        self._v2_source_status_worker = None
        self._v2_source_status_refresh_pending = False
        self._v2_source_status_generation = int(
            self.__dict__.get("_v2_source_status_generation") or 0
        ) + 1
        self.source_meta = {}
        self._update_source_meta_label()

    def _v2_request_source_status(self, *, force=False):
        runtime = self.__dict__.get("_v2_cloud_runtime")
        identity = self._v2_source_status_identity()
        if runtime is None or not all(identity[:2]):
            return
        if self.__dict__.get("_v2_source_status_worker") is not None:
            # An import can finish while the initial read is in flight. Read
            # once more after it finishes rather than losing that completion.
            self._v2_source_status_refresh_pending = bool(
                force or self.__dict__.get("_v2_source_status_refresh_pending")
            )
            return
        from costflow.services.cloud_runtime import CloudScope
        from costflow.workers.cloud_runtime_worker import CloudScopeBundleWorker

        scope = CloudScope(identity[0], identity[1], "__org__", "source_metadata")
        # A timestamp is historical metadata, not an editable business baseline.
        # Restore the last verified account-scoped value before the online read;
        # a failed refresh must not erase it from memory or the durable cache.
        peek = getattr(runtime, "peek_verified_snapshot", None)
        if callable(peek):
            from costflow.services.cloud_view_authority import (
                SnapshotValidationError,
                validate_view_snapshot,
            )

            cached = peek(scope)
            if cached is not None:
                try:
                    snapshot = validate_view_snapshot(cached, expected_scope=scope)
                except SnapshotValidationError:
                    snapshot = None  # The online read can replace an incompatible old cache.
                if snapshot is not None and self._v2_snapshot_is_locally_complete(snapshot):
                    for row in snapshot.rows:
                        self._v2_accept_source_meta(row)
        if force:
            runtime.invalidate_snapshot(scope)
        generation = int(self.__dict__.get("_v2_source_status_generation") or 0) + 1
        self._v2_source_status_generation = generation
        worker = CloudScopeBundleWorker(
            runtime=runtime, scopes=(scope,), generation=generation,
            request_identity=identity, parent=self,
        )
        self._v2_source_status_worker = worker
        worker.loaded.connect(self._v2_on_source_status_loaded)
        worker.failed.connect(self._v2_on_source_status_failed)
        worker.finished.connect(lambda: self._v2_source_status_finished(worker))
        self._v2_retain_cloud_worker(worker)
        worker.start()

    def _v2_source_status_finished(self, worker):
        if self.__dict__.get("_v2_source_status_worker") is not worker:
            return
        self._v2_source_status_worker = None
        if self.__dict__.pop("_v2_source_status_refresh_pending", False):
            self._v2_request_source_status(force=True)

    def _v2_on_source_status_loaded(self, generation, identity, result):
        if (generation != self.__dict__.get("_v2_source_status_generation")
                or identity != self._v2_source_status_identity()):
            return
        snapshots = result.get("snapshots") or ()
        if len(snapshots) != 1 or result.get("session_identity", (None,))[0] != identity[0]:
            self._v2_on_source_status_failed(generation, identity, None)
            return
        snapshot = snapshots[0]
        if not self._v2_snapshot_is_locally_complete(snapshot):
            self._v2_on_source_status_failed(generation, identity, None)
            return
        for row in snapshot.rows:
            self._v2_accept_source_meta(row)

    def _v2_on_source_status_failed(self, generation, identity, error):
        if (generation != self.__dict__.get("_v2_source_status_generation")
                or identity != self._v2_source_status_identity()):
            return
        from costflow.services.cloud_runtime import CloudRuntimeAuthError
        from costflow.services.i18n import t

        if isinstance(error, CloudRuntimeAuthError):
            handler = getattr(self, "_v2_handle_cloud_auth_failure", None)
            if callable(handler):
                handler(error)

        for _, _, attr in SOURCE_STATUS_LABELS:
            label = getattr(self, attr, None)
            if label is not None:
                label.setToolTip(t("status.source.timestamp_unavailable"))

    def _v2_accept_source_meta(self, meta):
        if isinstance(meta, dict) and isinstance(meta.get("values"), dict):
            meta = meta["values"]
        if not isinstance(meta, dict) or meta.get("status") not in {"success", "conflict"}:
            return
        key = str(meta.get("source_key") or "")
        if key not in {item[0] for item in SOURCE_STATUS_LABELS}:
            return
        try:
            timestamp = float(meta.get("updated_at") or 0)
            if not math.isfinite(timestamp) or timestamp < 0 or (timestamp == 0 and meta["status"] == "success"):
                return
            datetime.fromtimestamp(timestamp)
        except (TypeError, ValueError, OverflowError, OSError):
            return
        current = dict(self.__dict__.get("source_meta") or {})
        previous = current.get(key) or {}
        previous_timestamp = float(previous.get("updated_at") or 0)
        if timestamp < previous_timestamp:
            return
        # Conflict imports retain the last successful timestamp. A cached success
        # at that timestamp cannot clear the warning; a later success can.
        if timestamp == previous_timestamp and previous.get("status") == "conflict" and meta["status"] == "success":
            return
        current[key] = {"source_key": key, "updated_at": timestamp, "status": meta["status"]}
        self.source_meta = current
        self._update_source_meta_label()

    def _load_source_meta(self):
        # Cloud timestamps never come from the device's import clock or cache.
        if self.__dict__.get("_v2_cloud_runtime") is None:
            database = self.__dict__.get("_costflow_db")
            if database is not None:
                from costflow.db import DataSourceMetaDAO

                for key, meta in DataSourceMetaDAO(database).all().items():
                    self._v2_accept_source_meta({**meta, "source_key": key})
        self._update_source_meta_label()
        return self.__dict__.get("source_meta") or {}

    def _set_source_meta(self, source_key, *, status, detail="", excel_path=""):
        if status != "success":
            return
        if self.__dict__.get("_v2_cloud_runtime") is not None:
            self._v2_request_source_status(force=True)
            return
        database = self.__dict__.get("_costflow_db")
        if database is not None:
            from costflow.db import DataSourceMetaDAO

            DataSourceMetaDAO(database).set(
                source_key, status=status, detail=detail, excel_path=excel_path,
            )
            self._load_source_meta()

    def _format_source_meta_text(self):
        metadata = self.__dict__.get("source_meta") or {}
        return " | ".join(
            f"{name}: {datetime.fromtimestamp(float(metadata[key]['updated_at'])).strftime('%Y-%m-%d %H:%M:%S')}"
            if (metadata.get(key) or {}).get("updated_at") else f"{name}: --"
            for key, name, _ in SOURCE_STATUS_LABELS
        )

    def _update_source_meta_label(self):
        metadata = self.__dict__.get("source_meta") or {}
        for (key, name, attr), text in zip(
            SOURCE_STATUS_LABELS, self._format_source_meta_text().split(" | "), strict=True,
        ):
            label = getattr(self, attr, None)
            if label is not None:
                timestamp = (metadata.get(key) or {}).get("updated_at")
                label.setText(
                    f"{name}: {datetime.fromtimestamp(float(timestamp)).strftime('%m-%d %H:%M')}"
                    if timestamp else f"{name}: --"
                )
                if (metadata.get(key) or {}).get("status") == "conflict":
                    from costflow.services.i18n import t

                    label.setText(label.text() + " · " + t("status.source.conflict"))
                    text += " · " + t("status.source.conflict")
                from costflow.services.source_import_outcome import source_timestamp_explanation

                label.setToolTip(text + "\n" + source_timestamp_explanation())
