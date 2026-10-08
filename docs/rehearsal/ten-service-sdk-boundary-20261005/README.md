# SDK ancestor boundary repair

Branch `prep/cloud-ten-sdk-boundary-20261005`, parent
`a6ad90ac1935637da6c9ecd1c8ce8cf7c68b4504`, tree
`52c1afdbdbde666d8dc8ed9818102ee871c7ed62`. The final repair commit/tree are
reported after publication. Integration remains the review/dispatch authority;
all dispatch is paused and this prep performs no hosted SDK measurement job.

The [unaltered independent review](integration-review.json) is Git blob
`03074fc8240bf854fd75b425c61f2ecafba3eb92`, SHA-256
`18379d8b37c25301c2c05c7483775ebf52cd9e0b38a3426ee7f1a4b1b5426ee5`.
It correctly blocked a6ad90ac: replacing an SDK ancestor with a symlink could
follow the relocated package and delete its inventoried leaf. Final-component
`O_NOFOLLOW` plus leaf/package inode validation did not protect upper ancestors.
The earlier package-internal tests were insufficient. The old candidate must
not execute; its receipts and the real disk-refusal summary are preserved.

The smallest shared fix extends the existing read-only inventory FD path.
Open from `/` one literal component at a time with `O_DIRECTORY|O_NOFOLLOW`.
Capture device/inode/UID/GID/mode at every level before package identity reads;
read `source.properties` through that FD. Use the captured ancestor identities
for inventory and every deletion, including the parent of a package-root
directory removal. Persist the original identities in the existing plan.
Directory content timestamps/link counts may change during normal child
removal; identity/ownership/mode may not. The delete helper refuses when the
original ancestor snapshot is missing, and never silently recaptures it.
Internal directories and leaves retain their existing checks and no-follow
FD operations. No new deletion framework, cleanup mode, scope or grant exists.

New real owned-file cases cover aliases at `ndk`, SDK root and the fixture
ancestor, each for a leaf and an empty package-root removal. All refuse and
preserve the relocated original. Another test replaces a parent with an
ordinary directory and moves the original package inode back; both inventory
and deletion refuse the changed ancestor. A missing-snapshot case refuses
before deletion. Existing changed-leaf/inner-symlink, hardlink, ownership,
revision, mount and pending-event tests remain.

The reviewer environment's `/tmp` and `/` differ in device. The whole-prep
fixtures now select a unique task-owned directory on the real root filesystem
when necessary, assert actual matching devices for source/control/private/
public/Docker-root paths, and assert each specific SDK terminal reason.
They do not mock filesystem devices or weaken the production same-device gate.
This makes successful deletion and ordinary-user permission denial reachable
when running the test command with a `/tmp` pytest base.

[Reviewer-device JUnit](reviewer-device-junit.xml) records60passed:54cloud
adapter/SDK cases plus6canonical storage audit cases, with `/tmp` as pytest
base. The success fixture confirms35actual deleted entries and0pending;
permission denial confirms0deleted/1pending and preserves the payload.
Their receipts and exact manifest samples are preserved here. Docker/source
identity/root-free inputs in the whole-prep fixture remain explicit models;
ordinary user, actual device checks, inventory, FD reads/unlink/rmdir and
permission denial are real. These results are not hosted capacity or native
ten-service qualification.

[All focused JUnit](focused-junit.xml) records213passed/40deselected including
the retained38cleanup,27CPU and88ten-service cases. Ruff, compilation,3.12
syntax, isolated stdlib startup, workflow structure and embedded Python pass.
No full provider/native ten-service rerun was performed. The unchanged13/8GiB
thresholds, SDK allowlist,60s/256MiB limits, metadata allowance, image pins,
frozen runtime source and failure/qualification behavior remain in force.

Source remains `ff1d62e24aefba6628045578da85ff3fa3c32a06`, tree
`1ea7207212b1ebe3fd1a9e4b6695d3b59e11239a`; e7a82530/Python3.13.7 remain
unchanged. No integration/main change, dispatch, production call, real Docker
mutation, new resource, SDK access on a hosted VM or user-computer cleanup was
performed. Task-owned output expires2026-10-12. Actual hosted SDK allocation/
permissions/reclaim timing, actual3.12 early execution and full ten-service/
production recovery remain unqualified. A new integration review of this exact
repair is required before any separately authorized one-run execution.
