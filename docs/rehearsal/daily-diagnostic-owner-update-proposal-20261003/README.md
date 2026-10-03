# Deferred update of the existing read-only command

Prepared only. No owner action is requested during the current resting window.
This supersedes the archived packet's new-command suggestion: reuse **cmd-580w5nc8**
in **ap-shanghai**, change **Content only**, and preserve every current setting.
No new command, policy, grant, key, storage destination or resource is needed.

The complete new [command file](new.command.txt) is **20,497 bytes**, SHA-256
**76849a4fe0258864f7c1212287f05782b9bf22b3b15cdb2179910cc68073fc5a**,
with no final LF. Its read-only diagnostic selects today's/previous Shanghai-date
daily file under the fixed directory, reports precise safe metadata failures,
and hashes at most one accepted file. Its archived native qualification remains
in [the preparation packet](../daily-file-diagnostic-preparation-20261003/README.md).
It starts no database or Docker container and outputs no dump bytes.

One future owner window can perform this exact bounded operation:

1. Describe the existing command and require the old accepted wire body:
   **11,668 bytes**, SHA-256
   **9e7f628b321a0ba327cc132834de88cbdbde973fe6b7bff4a169261c5d8f5066**.
   Check all settings in [plan.json](plan.json); stop on any unexpected difference.
2. Submit [modify-existing-command.input.json](modify-existing-command.input.json)
   to Tencent TAT `ModifyCommand` in Shanghai using the owner's existing authority.
   Its only request fields are `CommandId` and Base64 `Content`.
3. Describe again, decode Content and require the exact new length/hash and every
   unchanged setting. Archive sanitized readback; do not invoke automatically.

`ModifyCommand` does not expose `EnableParameter` in its request schema; a
Content-only request preserves it, and both readbacks must prove it remains
false. [Official API](https://cloud.tencent.com/document/api/1340/52677).
The existing child policy does not authorize ModifyCommand; this proposal asks
for no policy expansion. Use the existing owner console/API in that future window.

[old.accepted-wire.command.txt](old.accepted-wire.command.txt) archives exactly
the already accepted wire body, not a generic whitespace-normalized variant.
[rollback-content-only.input.json](rollback-content-only.input.json) restores only
that body on the same command ID if the owner chooses rollback; verify it afterward.
Never reset the consumed old execution ledger or invoke that old body again.

The current caller deliberately rejects a changed body. Before a future invocation,
the integration owner must review a new exact body/output profile and a new
body-version execution record under the existing private state directory, using
the same command-ID cross-version lock. Updating Content does not itself supply
that caller binding or execution authorization. The old consumed ledger remains
terminal and unchanged. This packet makes no server call.
