"""Default-off Payment worker binding inside the existing trusted app process.

The caller supplies its already connected Lark transport and an isolated
PostgresBusinessRepository. No app secret, DSN or row body is constructed,
printed, persisted or transferred here. The existing capture, mapper,
source-scoped publisher and scheduler own every business operation.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

from costflow.integrations.lark_live_capture import LarkLiveCapture

from .api_atomic_publication import require_publication_enabled
from .api_payment_source_adapter import capture_payment_source
from .api_payment_source_publication import (
    ApiPaymentSourcePublication,
    PaymentSourceWorkerAdapter,
)
from .api_source_nightly_worker import ApiSourceNightlyWorker, FEATURE
from .api_source_staging import ApiSourceStaging

SOURCE = "payment"
DATABASE = "costflow_api_shadow"
ROLE = "costflow_api_shadow_task5"
STOP_AT = datetime(2026, 10, 26, 1, 23, 40, tzinfo=timezone.utc)


def _now():
    return datetime.now(timezone.utc)


class ShadowPaymentWorker(ApiSourceNightlyWorker):
    """Reject an incorrect database before claiming a writable schedule slot."""

    async def run_once(self):
        if (os.environ.get(FEATURE, "0") != "1"
                or os.environ.get("BUSINESS_API_LARK_API_SYNC_ENABLED", "0") != "1"):
            return await super().run_once()
        await assert_payment_ready(self.repo, user=self.user)
        return await super().run_once()


async def assert_payment_ready(repository, *, user) -> None:
    """Read existing publication prerequisites before any Payment request."""
    await assert_shadow_target(repository, user=user)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await ApiPaymentSourcePublication(repository)._dependencies(cur)


async def assert_shadow_target(repository, *, user) -> None:
    """Fail before any source write or schedule claim outside this one batch."""
    if user.org_id != "local" or user.role != "super_admin":
        raise ValueError("api_payment_shadow_user_unqualified")
    if _now() >= STOP_AT:
        raise ValueError("api_payment_shadow_window_closed")
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "select current_database() as db,current_user as role,"
                "inet_server_addr() is null as unix_socket"
            )
            target = await cur.fetchone()
            if (target is None or target["db"] != DATABASE
                    or target["role"] != ROLE or target["unix_socket"] is not True):
                raise ValueError("api_payment_shadow_target_changed")
            require_publication_enabled(allow_deferred=True)


async def publish_initial_speed(repository, *, run, user, session_id):
    """Bind the existing three-table run to the real source-only bootstrap.

    This accepts the sealed server-side run, not a scoped export or a capture
    receipt. It never interprets source publication as a financial result.
    """
    await assert_shadow_target(repository, user=user)
    from .api_speed_source_bootstrap import ApiSpeedSourceBootstrap

    publisher = ApiSpeedSourceBootstrap(repository)
    prepared = await publisher.prepare(run, user=user, session_id=session_id)
    result = await publisher.publish(prepared["batch_id"], user=user)
    verified = await publisher.readback(prepared["batch_id"], user=user)
    if result != verified or verified.get("financial_state") != "not_ready":
        raise ValueError("api_speed_shadow_readback_changed")
    return verified


async def queue_first_rollup(repository, *, user):
    """Queue existing compute only after six real published business roles."""
    await assert_shadow_target(repository, user=user)
    from .api_speed_source_bootstrap import ApiSpeedSourceBootstrap

    return await ApiSpeedSourceBootstrap(repository).queue_rollup_bootstrap(user=user)


def build_payment_worker(repository, *, transport, user):
    """Return existing source worker; caller deliberately controls its clock."""
    if transport is None:
        raise ValueError("api_payment_transport_required")
    stage = ApiSourceStaging(repository)
    reader = LarkLiveCapture(transport)

    async def fetch_capture(claim):
        await assert_payment_ready(repository, user=user)
        return await capture_payment_source(
            stage, reader, claim=claim, user=user,
        )

    adapter = PaymentSourceWorkerAdapter(
        repository, user=user, fetch_capture=fetch_capture,
    )
    return ShadowPaymentWorker(
        repository, user=user, source_id=SOURCE,
        collector=adapter.collect, publisher=adapter.publish,
    )
