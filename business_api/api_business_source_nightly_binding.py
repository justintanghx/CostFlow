"""Nightly binding for verified complete budget and contract source packets.

The injected fetcher must verify original sealed bytes, pagination, all raw
members and one disposition per member before building the packet. This module
does not turn a missing qualification into an empty or financially ready set.
"""

from __future__ import annotations

from .api_business_source_capture import (
    ROLES,
    ApiBusinessSourceCapturePublication,
    _head,
    validate_capture_packet,
)
from .api_source_nightly_worker import (
    ApiSourceNightlyWorker,
    SourceQualificationError,
    SourceRetryableError,
)
from .api_source_staging import digest


def required_directories(source_id):
    if source_id not in ROLES:
        raise ValueError("api_business_nightly_source_invalid")
    return (("project_master", "vendor_master") if source_id.endswith("contracts")
            else ("project_master",))


async def dependency_versions_for(cur, source_id, org_id):
    """Pin exact published directory heads used by the trusted qualifier."""
    versions = {}
    for directory in required_directories(source_id):
        await cur.execute(
            "select revision,source_version,candidate_hash,batch_id "
            "from business_api_scoped_source_heads "
            "where org_id=%s and source_id=%s and scope_key=%s",
            (org_id, directory, digest([directory, "complete_directory"])),
        )
        head = _head(await cur.fetchone())
        if head is None:
            raise SourceQualificationError("api_business_directory_unready")
        versions[directory] = digest(head)
    return versions


async def current_source_head(cur, source_id, org_id):
    await cur.execute(
        "select revision,source_version,candidate_hash,batch_id "
        "from business_api_scoped_source_heads "
        "where org_id=%s and source_id=%s and scope_key=%s",
        (org_id, source_id, digest(["full", source_id])),
    )
    return _head(await cur.fetchone())


class BusinessSourceWorkerAdapter:
    def __init__(self, repository, *, user, source_id, fetch_verified_packet):
        required_directories(source_id)
        if fetch_verified_packet is None:
            raise ValueError("api_business_verified_capture_required")
        self.repo = repository
        self.user = user
        self.source_id = source_id
        self.fetch_verified_packet = fetch_verified_packet
        self.publication = ApiBusinessSourceCapturePublication(repository)

    async def collect(self, claim):
        if claim.source_id != self.source_id:
            raise SourceQualificationError("api_business_claim_scope_changed")
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                head = await current_source_head(cur, self.source_id, self.user.org_id)
                dependencies = await dependency_versions_for(
                    cur, self.source_id, self.user.org_id)
        # The fetcher owns a complete source capture and conservative decisions.
        # No packet is made up from source totals or earlier candidate pages.
        try:
            packet = await self.fetch_verified_packet(
                claim, source_id=self.source_id, expected_head=head,
                dependency_versions=dependencies)
        except (SourceQualificationError, SourceRetryableError):
            raise
        except ValueError as exc:
            raise SourceQualificationError(str(exc)) from exc
        except Exception as exc:
            raise SourceRetryableError("capture_failed") from exc
        try:
            summary = validate_capture_packet(packet)
            if (packet["source_id"] != self.source_id
                    or packet["run_id"] != claim.claim_id
                    or packet["expected_head"] != head
                    or summary["financial_state"] != "not_ready"):
                raise ValueError("api_business_verified_packet_claim_changed")
        except (KeyError, TypeError, ValueError) as exc:
            raise SourceQualificationError("api_business_verified_packet_invalid") from exc
        return {"source_id": self.source_id, "claim_id": claim.claim_id,
                "batch_id": packet["run_id"],
                "source_hash": packet["source_version"],
                "base_version": digest(head),
                "dependency_versions": dependencies,
                "packet": packet}

    async def publish(self, *, claim, captured, receipt, user, mark_published):
        if (user != self.user or claim.source_id != self.source_id
                or captured.get("claim_id") != claim.claim_id
                or captured.get("batch_id") != receipt.get("batch_id")):
            raise SourceQualificationError("api_business_nightly_receipt_changed")
        try:
            return await self.publication.publish(
                captured["packet"], user=user, claim=claim, receipt=receipt,
                mark_published=mark_published,
                dependency_versions=captured["dependency_versions"])
        except ValueError as exc:
            if str(exc) in {"api_master_inputs_changed",
                            "api_business_capture_head_changed"}:
                raise SourceRetryableError("inputs_changed") from exc
            raise SourceQualificationError(str(exc)) from exc


def build_business_source_worker(repository, *, user, source_id,
                                 fetch_verified_packet, schedule=None):
    adapter = BusinessSourceWorkerAdapter(
        repository, user=user, source_id=source_id,
        fetch_verified_packet=fetch_verified_packet)
    return ApiSourceNightlyWorker(
        repository, user=user, source_id=source_id,
        collector=adapter.collect, publisher=adapter.publish,
        schedule=schedule)
