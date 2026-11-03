"""Prepare one retained Payment capture for source-scoped publication.

This adapter reuses the existing Payment mapper and paged capture preparation.
It intentionally does not claim a schedule slot or publish financial rows: the
source-scoped publisher must commit those rows and the schedule receipt in one
transaction before the nightly worker may report success.
"""

from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import urlsplit

from costflow.integrations.lark_api_capture import CaptureError
from costflow.integrations.lark_api_registry import registered_sources
from costflow.integrations.lark_candidate_projection import (
    bind_candidate_fields, project_candidate_page,
)

from .lark_payment_mapper import MAPPER_VERSION, map_payment_record


async def capture_payment_source(stage, reader, *, claim, user):
    """Capture only the registered Payment table, then prepare mapped pages.

    The reader is injected by the existing application transport. No master,
    Speed, budget, contract, or navigation view is fetched by this adapter.
    """
    if getattr(claim, "source_id", None) != "payment":
        raise CaptureError("api_payment_source_claim_invalid")
    source, = (item for item in registered_sources() if item.source_id == "payment")
    schema, schema_hash = await reader.fields(source)
    bound = bind_candidate_fields("payment", schema)
    session_id = f"api-source:{claim.claim_id}"
    run = await stage.begin(
        user=user, session_id=session_id, source_key="payment_lark",
        begin_key=claim.claim_id, mapper_version=MAPPER_VERSION,
        schema_hashes={"payment": schema_hash},
    )
    target = source.bitable_target()

    async def search(url, *, params, body):
        if (url != target.search_url or body != {}
                or set(params) - {"page_size", "page_token"}):
            raise CaptureError("lark_base_filtered_request_forbidden")
        envelope = await reader.transport.request(
            "POST", urlsplit(url).path, params=params, body={},
        )
        return project_candidate_page(envelope, bound, source_id="payment")

    async def read_schema_hash():
        _, current_hash = await reader.fields(source)
        return current_hash

    captured = await stage.capture(
        run, "payment", search=search, read_schema_hash=read_schema_hash,
        user=user, session_id=session_id,
    )
    try:
        prepared = await prepare_payment_source_run(
            stage, run, user=user, session_id=session_id,
        )
    except BaseException:
        await stage.stop(run, user=user, session_id=session_id, action="failed")
        raise
    return {"run": prepared, "source_hash": captured.semantic_hash,
            "provider_total": captured.provider_total}


async def prepare_payment_source_run(stage, run, *, user, session_id):
    """Seal an existing complete Payment run using the shared mapper.

    Returns only the run descriptor needed by the existing publication
    preparation code. A mapped manifest is not a published financial result.
    """
    if not isinstance(run, Mapping) or run.get("source_key") != "payment_lark":
        raise CaptureError("api_payment_source_run_invalid")
    if not isinstance(run.get("run_id"), str) or not run["run_id"]:
        raise CaptureError("api_payment_source_run_invalid")
    if not isinstance(run.get("base_revision"), int) or run["base_revision"] < 0:
        raise CaptureError("api_payment_source_run_invalid")
    if not isinstance(session_id, str) or not session_id:
        raise CaptureError("api_payment_source_session_invalid")

    completed = await stage.captured_sources(run, user=user, session_id=session_id)
    if completed != frozenset({"payment"}):
        raise CaptureError("api_payment_source_capture_incomplete")
    manifest = await stage.prepare_pages(
        run, mapper=map_payment_record, mapper_version=MAPPER_VERSION,
        user=user, session_id=session_id,
    )
    if (not isinstance(manifest, Mapping) or manifest.get("state") != "mapped"
            or manifest.get("schema") != "api.normalized-pages.v1"
            or manifest.get("mapper_version") != MAPPER_VERSION
            or not isinstance(manifest.get("count"), int)
            or manifest["count"] < 0
            or not isinstance(manifest.get("content_hash"), str)
            or len(manifest["content_hash"]) != 64):
        raise CaptureError("api_payment_source_mapping_incomplete")
    return {
        "run_id": run["run_id"],
        "source_key": "payment_lark",
        "session_id": session_id,
        "base_revision": run["base_revision"],
        "mapped_hash": manifest["content_hash"],
        "mapped_count": manifest["count"],
    }
