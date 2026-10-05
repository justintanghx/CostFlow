# Quoted PostgreSQL configuration-error classification

PostgreSQL 15.8 reports a configuration failure with a quoted filename between
`configuration file` and `contains errors` in its
[official implementation](https://github.com/postgres/postgres/blob/REL_15_8/src/backend/utils/misc/guc-file.l#L463).
The retained literal marker only recognized the form without that filename.
Two lines in `startup_codes` now recognize the quoted form and emit the existing
fixed code `postgres_configuration_failed`. The private filename and error text
remain excluded from reduced and public diagnostics.

Four supplied review cases cover a quoted failure, a quoted failure after a
syntax-error line, the existing unquoted form, and a missing-file control. They
exercise the real command classifier, two successive diagnostic reductions, and
public output. The quoted cases reproduce the original defect:
[before-patch JUnit](regression-before-patch-junit.xml) has **2 failed /2 passed**.
[Source-focused JUnit](source-focused-junit.xml) has **194 passed /0 failed
/0 skipped**, in 81.282 seconds: the prior exact 190-case focused set plus four
new regressions. Its 17 construction cases are included in that count. After
binding the new source tuple, the retained
[construction subset](construction-binding-junit.xml) passed **17/17**, in
0.479 seconds. Ruff and whitespace checks pass.

| Binding | Immutable value |
| --- | --- |
| Base proof commit | `c743c92429e6f2004c7feff4857193109c77d3a3` |
| Source S | `7df871b0c5a6a3bef1042006cb8711fa150bb7c2` |
| Source tree T | `599e302dafbea4ad5c3d84ef0de48c3251fc0f39` |
| Construction K/tree | Published preparation-branch completion; cannot self-embed |

S changes only `scripts/real_auth_stack.py` by the exact reviewed two-line
insertion and adds the four-case regression file. Construction changes only the
SDK eligibility tuple to this S/T and adds this evidence directory.
[Bindings](candidate-bindings.json) and [validation](validation.json) seal the
bytes. All other runtime logic, configuration routes and contents, image pins,
shipping commands, permissions, resource/deadline gates, migration safeguards,
ownership and cleanup rules, workflow, and inventory-only audit remain unchanged.

The parent supplied the complete patch and review results. Its C-local receipt
and patch files were unavailable in this selected environment; their provided
hashes are explicitly recorded as parent attestations in
[the review handoff](review-handoff.json), not as locally reverified file hashes.
The exact two-line insertion and four cases were independently checked here.

[The ordinary-model closure](../ten-service-pg-parser-cause-20261005/README.md)
remains intact: creating the omitted empty package directory made seven native
readbacks pass with the original preload list. This is historical evidence bound
to the preceding K. The configuration generator, paths and commands are byte
unchanged in this S; this classification repair does not require a native rerun.

Exact Supabase startup under the current UID/resource/permission contract,
server-loaded HBA rules and extensions, fresh bootstrap/migrations, TLS/auth,
the complete ten-service chain, and production recovery remain unqualified.
The new immutable tuple still requires independent binding review and owner
execution/budget authorization. This packet grants no runner or dispatch
authority. No Actions, large-image download, production access, grants, keys,
storage, deployment, integration merge, or paid resource was used.

Saved clean `e7a82530`, Python 3.13.7, and the existing five worktrees are preserved.
Ordinary local test evidence retains the seven-day expiry. No full product gate
or native model was repeated for this bounded diagnostics change, and no
`costflow/` code or generated product documentation changed.
