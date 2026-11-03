"""Capture real Speed/Payment API pages through the existing durable staging lane.

The existing source-refresh lease, API page table and generation fences own the
run. Only field-ID-bound business cells reach that table; mapper preparation is
a separate qualification gate and no financial source is committed here.
"""

from __future__ import annotations

from functools import partial
from urllib.parse import urlsplit

from costflow.integrations.lark_api_capture import CaptureError
from costflow.integrations.lark_api_registry import registered_sources
from costflow.integrations.lark_candidate_projection import (
    bind_candidate_fields,
    project_candidate_page,
)
from costflow.integrations.lark_live_capture import LarkLiveCapture
from costflow.integrations.lark_read_transport import LarkReadTransport

from .api_source_staging import ApiSourceStaging


class _CapturedPageReceipt(dict):
    """Read-only count compatibility; serialized capture evidence is unchanged."""
    def __getitem__(self, key):
        if key == "pages_received":
            pages = self.get("pages")
            if (not isinstance(pages, list) or not 1 <= len(pages) <= 10000
                    or any(not isinstance(page, dict) or type(page.get("page")) is not int
                           or page["page"] != number for number, page in enumerate(pages, 1))):
                raise CaptureError("api_speed_parent_pages_invalid")
            return len(pages)
        return super().__getitem__(key)


class _SpeedCaptureStaging(ApiSourceStaging):
    async def _load(self, *args, **kwargs):
        row, lease = await super()._load(*args, **kwargs)
        manifest = row.get("manifest") or {}
        if lease.source_key == "speed_lark" and isinstance(manifest.get("speed_1"), dict):
            row = {**row, "manifest": {**manifest,
                "speed_1": _CapturedPageReceipt(manifest["speed_1"])}}
        return row, lease


_FLOW_ROLES = {
    "speed_lark": ("speed_1", "speed_2", "speed_3"),
    "payment_lark": ("payment",),
}


async def prepare_captured_payment(repository, run, *, user, session_id: str,
                                   stage=None, progress=None):
    """Replay sealed Payment pages into existing durable mapped rows.

    The caller still has to prepare the complete dependency closure and pass
    the existing fenced publication gate; mapping alone never changes finance.
    """
    from .lark_payment_mapper import MAPPER_VERSION, map_payment_record

    staging = stage if stage is not None else ApiSourceStaging(repository)
    return await staging.prepare_pages(run, mapper=map_payment_record,
                                       mapper_version=MAPPER_VERSION,
                                       user=user, session_id=session_id,
                                       progress=progress)


async def prepare_captured_speed(repository, run, *, user, session_id: str,
                                 stage=None, progress=None):
    """Replay all three pinned Speed tables through the shared FLOW mapper."""
    from .lark_speed_mapper import MAPPER_VERSION, map_speed_record

    staging = stage if stage is not None else _SpeedCaptureStaging(repository)
    mappers = {
        source_id: partial(map_speed_record, source_id=source_id)
        for source_id in _FLOW_ROLES["speed_lark"]
    }
    return await staging.prepare_pages(run, mapper=mappers,
                                       mapper_version=MAPPER_VERSION,
                                       user=user, session_id=session_id,
                                       progress=progress)


async def capture_lark_flow_pages(
    repository, *, user, session_id: str, begin_key: str, source_key: str,
    mapper_version: str, transport=None, stage=None,
):
    """Return a sealed unpublished run; never prepare/commit a guessed mapper."""
    if source_key not in _FLOW_ROLES:
        raise CaptureError("lark_flow_source_unregistered")
    sources = {source.source_id: source for source in registered_sources()}
    staging = stage if stage is not None else ApiSourceStaging(repository)
    if transport is None:
        async with LarkReadTransport() as connected:
            return await _capture(staging, LarkLiveCapture(connected), connected, sources,
                                  user, session_id, begin_key, source_key, mapper_version)
    return await _capture(staging, LarkLiveCapture(transport), transport, sources,
                          user, session_id, begin_key, source_key, mapper_version)


async def _capture(stage, reader, transport, sources, user, session_id, begin_key,
                   source_key, mapper_version):
    hashes, bindings = {}, {}
    for source_id in _FLOW_ROLES[source_key]:
        schema, digest = await reader.fields(sources[source_id])
        bindings[source_id] = bind_candidate_fields(source_id, schema)
        hashes[source_id] = digest
    run = await stage.begin(user=user, session_id=session_id, source_key=source_key,
                            begin_key=begin_key, mapper_version=mapper_version,
                            schema_hashes=hashes)
    completed = await stage.captured_sources(run, user=user, session_id=session_id)
    for source_id in _FLOW_ROLES[source_key]:
        if source_id in completed:
            continue
        source = sources[source_id]
        target = source.bitable_target()

        async def search(url, *, params, body, source_id=source_id, target=target):
            if (url != target.search_url or body != {}
                    or set(params) - {"page_size", "page_token"}):
                raise CaptureError("lark_flow_filtered_request_forbidden")
            payload = await transport.request("POST", urlsplit(url).path,
                                              params=params, body={})
            return project_candidate_page(payload, bindings[source_id], source_id=source_id)

        async def schema_hash(source=source):
            return (await reader.fields(source))[1]

        await stage.capture(run, source_id, search=search, read_schema_hash=schema_hash,
                            user=user, session_id=session_id)
    return run
