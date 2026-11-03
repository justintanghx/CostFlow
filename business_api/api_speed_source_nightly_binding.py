"""Default-off complete Speed JSON capture through the original durable import."""
from __future__ import annotations

import os

from costflow.integrations.lark_api_capture import CaptureError

from .api_source_nightly_worker import FEATURE, ApiSourceNightlyWorker
from .lark_speed_mapper import MAPPER_VERSION

SOURCE = "speed_lark"


def mapped_speed_tables(tables):
    from functools import partial

    from .api_paged_preparation import _blank_speed, _inherit_speed_parent_project
    from .api_payment_source_nightly_binding import mapped_table_records
    from .lark_payment_mapper import _text
    from .lark_speed_mapper import map_speed_record

    if [table["source_id"] for table in tables] != ["speed_1", "speed_2", "speed_3"]:
        raise CaptureError("speed_schedule_capture_incomplete")
    projects = {}
    for page in tables[0]["pages"]:
        for record in page["envelope"]["data"]["items"]:
            fields = record["fields"]
            project = next((fields[name] for name in ("Project", "Project (Street #+Street Name Only)")
                            if _text(fields.get(name))), None)
            if project is not None:
                projects[record["record_id"]] = project
    rows = []
    for table in tables:
        rows.extend(mapped_table_records(
            table, partial(map_speed_record, source_id=table["source_id"]), SOURCE, MAPPER_VERSION,
            transform=(partial(_inherit_speed_parent_project, projects=projects)
                       if table["source_id"] == "speed_1" else None),
            skip=lambda record: _blank_speed(record["fields"])
            and record["fields"].get("Request No.") in (None, "", [], 0)))
    return rows


async def capture_speed_artifact(claim, *, transport=None, on_page=None):
    """Keep all three full tables and every mapped physical version before selection."""
    from costflow.integrations.lark_live_capture import LarkLiveCapture
    from costflow.integrations.lark_read_transport import LarkReadTransport

    from .api_payment_source_nightly_binding import collect_flow_tables

    if claim.source_id != SOURCE:
        raise CaptureError("speed_schedule_scope_changed")

    async def collect(connected):
        tables = await collect_flow_tables(
            LarkLiveCapture(connected), ("speed_1", "speed_2", "speed_3"), on_page=on_page)
        rows = mapped_speed_tables(tables)
        return {"source_id": SOURCE, "source_key": SOURCE, "mapper_version": MAPPER_VERSION,
                "tables": tables, "mapped_rows": rows}

    if transport is None:
        async with LarkReadTransport() as connected:
            return await collect(connected)
    return await collect(transport)


def build_speed_worker(repository, *, transport=None, user, schedule, app):
    from .api_payment_source_nightly_binding import capture_flow_file
    from .api_source_nightly_worker import build_scheduled_original_flow_import_factory

    async def capture_file(source_id, *, claim, user):
        return await capture_flow_file(repository, source_id, claim=claim, user=user, transport=transport)

    adapter = build_scheduled_original_flow_import_factory(
        app=app, source_id=SOURCE, user=user, capture_file=capture_file)
    worker = ApiSourceNightlyWorker(repository, user=user, source_id=SOURCE,
                                   collector=adapter.collect, publisher=adapter.publish, schedule=schedule)
    worker.original_import_adapter = adapter
    return worker


class ConfiguredSpeedSourceWorker(ApiSourceNightlyWorker):
    """Resolve the real current configuration owner for each original Speed run."""

    def __init__(self, repository, *, app, transport=None, schedule):
        if (not callable(getattr(schedule, "configured_import_actor", None))
                or not callable(getattr(schedule, "require_backend_flow_import_authorization", None))):
            raise ValueError("api_speed_backend_identity_unwired")
        super().__init__(repository, user=None, source_id=SOURCE,
                         collector=None, publisher=None, schedule=schedule)
        self.app, self.transport = app, transport

    async def run_once(self):
        if (os.environ.get(FEATURE, "0") != "1"
                or os.environ.get("BUSINESS_API_LARK_API_SYNC_ENABLED", "0") != "1"):
            return {"status": "disabled"}
        user = await self.schedule.configured_import_actor(SOURCE)
        if user is None:
            return {"status": "not_configured"}
        worker = build_speed_worker(
            self.repo, app=self.app, user=user, transport=self.transport, schedule=self.schedule)
        await worker.original_import_adapter.reconcile_pending()
        return await worker.run_once()
