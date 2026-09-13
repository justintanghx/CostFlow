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
            await cur.execute("select last_sequence,greatest(scope_history_floor,case when "
                              "coalesce((select max(delivery_sequence) from business_event_scope_heads where org_id='local'),0)<last_sequence "
                              "then last_sequence else 0 end) as scope_history_floor "
                              "from business_event_delivery_counter where org_id='local' for update", ())
            counter = await cur.fetchone()
            if not counter:
                raise ReadModelUnavailable("event delivery counter is unavailable")
            await cur.execute(
                """with pending as materialized (
                  select event_sequence,scope_key from business_change_events where org_id='local' and delivery_sequence is null
                  order by event_sequence limit %s
                ), ordered as (
                  select event_sequence,scope_key,row_number() over(order by event_sequence) as ordinal from pending
                ), sequenced as materialized (
                  select current.event_sequence,current.scope_key,%s+current.ordinal as delivery_sequence,
                    greatest(%s,coalesce((select max(head.delivery_sequence) from business_event_scope_heads head
                      where head.org_id='local' and head.scope_key in (current.scope_key,'__org__')),0),
                      coalesce((select %s+max(prior.ordinal) from ordered prior where prior.ordinal<current.ordinal
                        and prior.scope_key in (current.scope_key,'__org__')),0)) as previous_scope_sequence
                  from ordered current
                ), published as (
                  update business_change_events event set delivery_sequence=sequenced.delivery_sequence,
                    previous_scope_sequence=sequenced.previous_scope_sequence
                  from sequenced where event.event_sequence=sequenced.event_sequence returning event.*
                ), heads as (
                  insert into business_event_scope_heads(org_id,scope_key,delivery_sequence)
                  select org_id,scope_key,max(delivery_sequence) from published group by org_id,scope_key
                  on conflict(org_id,scope_key) do update set delivery_sequence=excluded.delivery_sequence
                ), receipts as (
                  insert into business_mutation_event_receipts(event_sequence,org_id,audit_id,delivery_sequence,scope_key,previous_scope_sequence)
                  select event.event_sequence,event.org_id,event.audit_id,event.delivery_sequence,event.scope_key,event.previous_scope_sequence
                  from published event join business_mutations mutation
                    on mutation.audit_id=event.audit_id and mutation.operation=event.operation
                    and mutation.entity_type=event.entity_type and mutation.revision=event.revision
                  on conflict(event_sequence) do nothing
                ) select count(*) as count,max(delivery_sequence) as last_sequence from published""",
                (DELIVERY_BATCH_SIZE, counter["last_sequence"], counter["scope_history_floor"], counter["last_sequence"]),
            )
            published = await cur.fetchone()
            if published["count"]:
                await cur.execute("update business_event_delivery_counter set last_sequence=%s,scope_history_floor=%s where org_id='local'",
                                  (published["last_sequence"], counter["scope_history_floor"]))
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
                    await cur.execute("select event_sequence,max(delivery_sequence) as delivery_sequence,max(audit_id) as audit_id from ("
                                      "select event_sequence,delivery_sequence,audit_id from business_change_events "
                                      "where org_id='local' and event_sequence=any(%s) union all "
                                      "select event_sequence,delivery_sequence,audit_id from business_mutation_event_receipts "
                                      "where org_id='local' and event_sequence=any(%s)) receipts group by event_sequence",
                                      (identities, identities))
                    rows = await cur.fetchall()
                    scope_events = {}
                    if len(rows) == len(identities) and all(row["delivery_sequence"] is not None for row in rows):
                        await cur.execute("select audit_id,scope_key,delivery_sequence as event_sequence,previous_scope_sequence "
                                          "from business_mutation_event_receipts where org_id='local' and audit_id=any(%s) "
                                          "order by delivery_sequence", ([row["audit_id"] for row in rows],))
                        for receipt in await cur.fetchall():
                            if receipt["scope_key"] is not None:
                                scope_events.setdefault(receipt["audit_id"], []).append({
                                    key: receipt[key] for key in ("scope_key", "event_sequence", "previous_scope_sequence")})
            if len(rows) != len(identities):
                raise ReadModelUnavailable("edit saved; its retained notification receipt is unavailable")
            resolved = {row["event_sequence"]: row["delivery_sequence"] for row in rows if row["delivery_sequence"] is not None}
            if len(resolved) == len(identities):
                return resolved, {row["event_sequence"]: [event for event in scope_events.get(row["audit_id"], [])
                    if event["event_sequence"] <= row["delivery_sequence"]] for row in rows}
            # Another publisher can finish between the lookup and the indexed
            # pending probe. Always re-read, even when this publisher wrote zero.
            await publish_event_batch(pool)
        raise ReadModelUnavailable("edit saved; notification delivery is pending; retry the same request")

    sequences, scope_events = await _run_cancellation_safe_db_operation(resolve())
    for item in mutations:
        if item.get("event_sequence"):
            item["scope_events"] = scope_events[item["event_sequence"]]
            item["event_sequence"] = sequences[item["event_sequence"]]
    return type(result).model_validate(payload) if is_model else payload
