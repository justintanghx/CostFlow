# CostFlow 2.2.2 Internal Team Release Plan Attestation

## Current authority

- Sole current plan:
  `docs/plans/COSTFLOW_2_2_2_INTERNAL_TEAM_RELEASE_PLAN.md`
- Absolute plan path:
  `C:\tmp\CostFlow-parity-53377312\docs\plans\COSTFLOW_2_2_2_INTERNAL_TEAM_RELEASE_PLAN.md`
- Plan raw bytes: `6153`
- Plan raw SHA-256:
  `771da427e6bef96175a823f4bf8e3e292203b0d915f94516daaf2e0360e364de`
- Plan canonical UTF-8 logical SHA-256:
  `771da427e6bef96175a823f4bf8e3e292203b0d915f94516daaf2e0360e364de`
- Current state: `INTERNAL_TEAM_READY`
- Readiness scope: `CONTROL_PLANE_ONLY`
- Current-turn approval: the user explicitly authorized exactly one
  control-only internal release reset on 2026-08-03 and required the resulting
  state `INTERNAL_TEAM_READY`.

The canonical plan hash is computed by strictly decoding UTF-8, removing an
optional UTF-8 BOM if present, normalizing only CRLF and CR line endings to LF,
and SHA-256 hashing the resulting UTF-8 bytes. The embedded canonical hash above
equals the current plan's mechanically computed canonical hash.

Post-commit H, tree, P, and T are intentionally recorded in the immutable
successor checkpoint rather than in this tracked self-referential attestation.
Global policy `costflow.phase7s.pt.v3` is retained only for P/T identity.

## Immutable historical descriptors

The former plan is historical and noncontrolling:

```text
path = C:\tmp\CostFlow-parity-53377312\docs\plans\COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md
bytes = 154258
sha256 = cb1ab9b41246e02a5715e58eec45caebfbf1ee295a4d06d52d2893080d5dead5
```

The former attestation at intake is historical at 19313 bytes and SHA-256
`23846fddd7fb8f118284b16f6c0c09bb0a1cdb8fda30ea864ec9b8f7ce429714`.
The direct predecessor checkpoint is historical and noncontrolling:

```text
path = C:\tmp\costflow-remaining-release-supersession-2c2d1d41-01\checkpoint-0020.json
bytes = 6632
sha256 = 5749ae7c55b035780a982946b5e0278ce7e64723150b07d23f489765531f5f60
```

Its preservation receipt remains immutable history:

```text
path = C:\tmp\costflow-remaining-release-supersession-2c2d1d41-01\PRODUCT_FIRST_SCOPE_RESET_TOOLING_PRESERVATION-0001.json
bytes = 17122
sha256 = 7b6da695bb65dce5a88e4e98d0ef4ddd382f101f3a199096d73a86dd602077cb
```

The exact historical dirty tooling remains byte-for-byte unstaged and
uncommitted:

| Path | Bytes | SHA-256 |
|---|---:|---|
| `scripts/phase9_staging_client_performance.py` | 217315 | `042010bc10c477a79bfe29aea674cda6e34b90ad886a304ee28fa905ff7dd28f` |
| `tests/test_phase9_staging_client_performance.py` | 117395 | `49221242ecea953359e9c99eb6ad2fd8b06e19e471602c515887502948fca4dc` |
| `tests/test_phase9_staging_client_transport_timeout.py` | 20922 | `0a9623071c7100d18dd9fa7313da89d20e8e57161b51c8ac43997bccf6ffaef3` |

Its exact `git diff --binary --no-ext-diff` is 70848 bytes, SHA-256
`8eda932b8bbb185f824b799bda8180572816a25740a61aa0ffc796745b8c8d89`.

All Phase 2-7 evidence remains immutable history and is not rerun or rewritten.
`product-user-path-evidence-0001.json` and `0002.json` are interrupted,
nonterminal diagnostics with `actions=[]`, 0/14 views, and no terminal
receipt/checkpoint. Their local `product_verdict` fields are not authoritative.

## Scope and nonclaims

`INTERNAL_TEAM_READY` attests only to the control-plane switch. It is not a
product, R1, Gate, performance, package, deployment, or production verdict and
does not claim 14-view success. This reset runs or claims no product path, test,
build, gate, performance measurement, package, deployment, or production action.

The R0 reliability loop, R1 168-operation certification loop, R2 formal
release/restore/performance certification loop, formal composite, Lane replay,
and T-stage-snapshot required-path requalification loops are retired from this
internal plan. New certification tooling, frameworks, scaffolds, runners, and
test files are prohibited. Package, deployment, and production remain wholly
outside this plan and require separate authorization.

The existing performance thresholds remain unchanged for any separately
authorized future measurement. `normal` and `3Mbps` must be reported separately,
and overall results cannot mask a profile failure. This reset performs no such
measurement.

Only after separate user authorization may future internal work use the
existing minimal real PostgreSQL/API/Qt path and existing user entry points and
tests. Valid product issues may receive minimal P-path fixes without new
tooling. Build or internal distribution requires separate authorization;
deployment and production are excluded.

```text
only_allowed_next_action = STOP_INTERNAL_TEAM_READY_AWAIT_USER_DIRECTION
```
