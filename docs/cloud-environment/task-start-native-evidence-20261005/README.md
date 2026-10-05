# Native cloud-task startup evidence — 2026-10-05

A new cloud task executed the complete startup protocol explicitly forwarded by
its coordinating parent. All three dedicated 95 paths were absent as found.
The task performed one authorized initialization from the pinned GitHub Install
blob, then executed the same saved shell block again against complete state.

| Execution | Mode | Exit | Helper | Doctor | Dependency installation |
| --- | --- | --- | --- | --- | --- |
| First | `initialized_in_task` | 0 | passed: prepare, verify, verify | two successes | one prepare installed dependencies |
| Exact repeat | `verified_existing` | 0 | passed: verify | success | `dependencies_installed=false`; no prepare |

Both executions verified Python **3.13.7**, all **113** active locked
requirements, **0** lock mismatches, `pip_check=passed`, and absence of the
optional Tencent SDK from the application venv. The canonical source remained
clean and detached at commit `95fda64de9e06ddd31be23edcf09319dee42740a`, tree
`b95947a2c40e6131159b4c882e0fb7982ac72009`.

Initialization source was the complete task-prompt protocol. Install was fetched
from commit `74ba3e166dfc19c18bacaf181fc160ddd8bbb912` and SHA-256 verified before
execution. The standalone helper was bound to commit
`ce15e7364e4fd615b47489dc493a2904af02d3f9`, tree
`88ca2d9e34e58d925407146f7457c4a6c685a3ce`, and its reviewed SHA-256.
All identities, lock hashes, runtime paths, command hash and exits are in
[summary.json](summary.json) and [startup-shell.sha256](startup-shell.sha256).
The parent-supplied Start-document SHA is labeled as reported; that document
blob was not independently fetched by this task.

[as-found.json](as-found.json) contains only the relevant dedicated-path state.
[old-e7-preservation.json](old-e7-preservation.json) records identical before/after
content and metadata fingerprints for the old e7 checkout and helper. The old
e7 dedicated venv was absent before and after. Historical e7 code was neither
executed nor migrated.

`platform_auto_install_unverified=true` and
`platform_install_behavior=unverified` remain explicit. Task-local success does
not establish automatic platform Install, injected Start, inherited published
filesystem, or an updated reusable environment. The parent-reported published
version is `6ac33e6cf75c81a08911a170496290a7`; it is not a verified platform claim.
Product, Windows, signing, restore, staging, full cloud-chain and production
acceptance remain outside this evidence.

Only non-secret, necessary stdout fields are summarized. Selected source logs
and protocol were reviewed and scanned for credential patterns and exact
sensitive existing environment values; none matched. Raw logs, credentials,
environment values and unrelated workspace inventories are not archived.

This docs-only archive is based on the verified 95 source in a separate local
checkout. It leaves canonical 95 clean. It changes no business code, Secrets,
network permissions, production or signing configuration and creates no PR.
The prep branch does not match existing push workflow branch filters; the
commit also carries `[skip ci]`. Remote commit/tree/file hashes and the observed
Actions run count are reported separately after normal push.
