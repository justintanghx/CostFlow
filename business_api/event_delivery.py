"""Commit-ordered notification delivery without serializing business writers."""

from copy import deepcopy

from .read_models import ReadModelUnavailable

DELIVERY_BATCH_SIZE = 2000


async def publish_event_batch(pool):
    """Assign cursors to a bounded set of already committed source events.

    This owns a new transaction and must never run on a mutation/job cursor.
    The counter lock remains held through commit, so no reader can observe a
    larger delivery cursor before a smaller one. Source rows are immutable;
    their allocation sequence and audit identity remain intact.
    """
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select 1 from business_change_events where org_id='local' "
                              "and delivery_sequence is null limit 1", ())
            if not await cur.fetchone():
                return 0
            await cur.execute("set local lock_timeout='2s'", ())
            await cur.execute("set local statement_timeout='5s'", ())
            await cur.execute("select last_sequence from business_event_delivery_counter where org_id='local' for update", ())
            counter = await cur.fetchone()
            if not counter:
                raise ReadModelUnavailable("event delivery counter is unavailable")
            await cur.execute(
                """with pending as materialized (
                  select event_sequence from business_change_events where org_id='local' and delivery_sequence is null
                  order by event_sequence limit %s
                ), ordered as (
                  select event_sequence,row_number() over(order by event_sequence) as ordinal from pending
                ), published as (
                  update business_change_events event set delivery_sequence=%s+ordered.ordinal
                  from ordered where event.event_sequence=ordered.event_sequence returning event.*
                ), receipts as (
                  insert into business_mutation_event_receipts(event_sequence,org_id,audit_id,delivery_sequence)
                  select event.event_sequence,event.org_id,event.audit_id,event.delivery_sequence
                  from published event join business_mutations mutation
                    on mutation.audit_id=event.audit_id and mutation.operation=event.operation
                    and mutation.entity_type=event.entity_type and mutation.revision=event.revision
                  on conflict(event_sequence) do nothing
                ) select count(*) as count,max(delivery_sequence) as last_sequence from published""",
                (DELIVERY_BATCH_SIZE, counter["last_sequence"]),
            )
            published = await cur.fetchone()
            if published["count"]:
                await cur.execute("update business_event_delivery_counter set last_sequence=%s where org_id='local'",
                                  (published["last_sequence"],))
            return int(published["count"])


async def delivered_mutation_result(pool, result):
    """Translate retained source receipts only after their transaction commits."""
    from .change_events import _run_cancellation_safe_db_operation

    is_model = hasattr(result, "model_dump")
    payload = result.model_dump(mode="json") if is_model else deepcopy(result)
    mutations = payload.get("mutations", [payload])
    identities = sorted({int(item.get("event_sequence") or 0) for item in mutations} - {0})
    if not identities:
        return result

    async def resolve():
        # Batches release the delivery lock/connection between transactions.
        # Excess backlog remains recoverable with the original idempotency key.
        for _ in range(51):
            async with pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select event_sequence,max(delivery_sequence) as delivery_sequence from ("
                                      "select event_sequence,delivery_sequence from business_change_events "
                                      "where org_id='local' and event_sequence=any(%s) union all "
                                      "select event_sequence,delivery_sequence from business_mutation_event_receipts "
                                      "where org_id='local' and event_sequence=any(%s)) receipts group by event_sequence",
                                      (identities, identities))
                    rows = await cur.fetchall()
            if len(rows) != len(identities):
                raise ReadModelUnavailable("edit saved; its retained notification receipt is unavailable")
            resolved = {row["event_sequence"]: row["delivery_sequence"] for row in rows if row["delivery_sequence"] is not None}
            if len(resolved) == len(identities):
                return resolved
            # Another publisher can finish between the lookup and the indexed
            # pending probe. Always re-read, even when this publisher wrote zero.
            await publish_event_batch(pool)
        raise ReadModelUnavailable("edit saved; notification delivery is pending; retry the same request")

    sequences = await _run_cancellation_safe_db_operation(resolve())
    for item in mutations:
        if item.get("event_sequence"):
            item["event_sequence"] = sequences[item["event_sequence"]]
    return type(result).model_validate(payload) if is_model else payload
