# Pending edit confirmation and continuous input

An upgrade or restart can reopen an encrypted request whose HTTP result was
never confirmed. The released 2.4.8 controller treated that account-scoped
request as a global edit lock. It also used the same message for an incomplete
identity and an unreadable local journal. A separate race discarded an explicit
retry-menu click while the personal-history read worker was busy.

These are reproduced mechanisms. They do not establish the exact request or
local state of the reported other-computer session, which was not available.

## Confirmation

`POST /mutations/receipt` reads an exact original request under the current
authenticated user and project scope. A committed response binds its
idempotency key, client mutation ID, original command and committed revision.
Batch confirmation additionally checks the original atomic request hash.
The database transaction is read-only; it does not enqueue work, publish
events, move history or submit a mutation. No server migration or new grant is
needed.

A missing receipt means **unknown**, not rejected. The original encrypted input
remains. Opening the program, refreshing, changing views or signing in never
replays that input. Confirmed inputs are retired conditionally and the current
authorized view is reread; a receipt is not a snapshot or event-delivery cursor.
Read confirmation retries have bounded exponential spacing from 1 to 30 seconds.

Only an explicit retry-menu selection can resend an unknown original request.
If a read is in progress, that exact selection waits for the read to finish.
Account changes, reset, a changed/confirmed request or a failed read cancel the
selection. A failed resend does not grant an automatic second resend.

## New input and concurrency

Distinct explicit forward edits keep their own durable request identities and
OCC tokens; an old unknown forward edit does not globally bar a new command.
History moves and idempotency-key reuse with different content remain fenced.
Server OCC still rejects a stale edit rather than overwriting another device.

The bounded desktop queue reuses the 3.0 queue implementation: one transport
operation per window, at most 32 waiting proposals, and coalescing only safe
unsent scalar updates without crossing field or atomic-batch dependencies.
An earlier ACK cannot paint over newer queued input. Only a confirmed own
revision can advance matching queued OCC tokens. Automatic sibling leaves
still need a proven materialization revision before they can be edited.

Queued, rejected and uncertain input is encrypted locally and inspectable from
the history menu. Cancellation removes only an unsent proposal. Reopening the
draft journal never grants authority to submit it.

## Verification and deployment boundary

Focused Qt checks cover clean first failure, startup legacy state, exact
read-confirmation, account changes, busy retry clicks, input coalescing,
same-cell order, old ACKs and durable encrypted drafts.

The PostgreSQL lane uses the runtime role and authenticated HTTP. It covers
exact single/batch receipts, unchanged audit/history/event/job counts,
unknown/wrong-owner/wrong-payload results and same-revision two-device OCC.
The real desktop lane starts with a code edit, queues a remark while its ACK is
held, then confirms the stored pre-ACK request from a separate GUI process
without a second mutation. Publication, independent readback and a final cold
GUI process are also checked. This remains isolated acceptance, not a claim
that the user's other physical computer has passed.

Deploy the API receipt route and the desktop together. An old server can leave
unknown inputs preserved because it lacks the confirmation route; it must not
be treated as proof that they failed. Keep the released 2.4.8 assets immutable
and use a new version for any subsequent package.
