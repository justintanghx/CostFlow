# CostFlow 2.2.2 Internal Team Release Plan

## Authority and state

This document is the sole current authority for the CostFlow 2.2.2 internal-team
release path. It is established by the user's explicit current-turn approval of
one control-only internal release reset on 2026-08-03.

```text
workspace = C:\tmp\CostFlow-parity-53377312
intake_H = 6cd1083d517d66e86d9d27fe669ddbe252f5676e
intake_tree = 95c1e14a31662e4537c2275112cc14c23edd9adb
intake_detached = true
intake_P = 63571feecc46eb21e7fd4aa94e862a49e74b99d6bb738097537369cc18f4b1c1
intake_T_dirty = c5219b7c524f58199e0694f11f8279e98f7f423a38028a08d001db0e084623d9
P_count = 413
T_count = 690
identity_policy = costflow.phase7s.pt.v3
identity_policy_sha256 = 3f022501f168849e958f3452d23873aa59b3d9c89a45cbcf4e42cd590bc57ae9
state = INTERNAL_TEAM_READY
readiness_scope = CONTROL_PLANE_ONLY
```

The former canonical plan
`docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md` remains immutable history at
154258 bytes and SHA-256
`cb1ab9b41246e02a5715e58eec45caebfbf1ee295a4d06d52d2893080d5dead5`.
It has no current or future controlling authority under this plan. Its former
attestation at intake was 19313 bytes and SHA-256
`23846fddd7fb8f118284b16f6c0c09bb0a1cdb8fda30ea864ec9b8f7ce429714`.

The following are also immutable, noncontrolling history:

- `C:\tmp\costflow-remaining-release-supersession-2c2d1d41-01\checkpoint-0020.json`,
  6632 bytes, SHA-256
  `5749ae7c55b035780a982946b5e0278ce7e64723150b07d23f489765531f5f60`;
- `C:\tmp\costflow-remaining-release-supersession-2c2d1d41-01\PRODUCT_FIRST_SCOPE_RESET_TOOLING_PRESERVATION-0001.json`,
  17122 bytes, SHA-256
  `7b6da695bb65dce5a88e4e98d0ef4ddd382f101f3a199096d73a86dd602077cb`;
- all Phase 2-7 evidence, receipts, checkpoints, outcomes, and diagnostics. They
  are not rerun, rewritten, reclassified, or promoted by this reset.

The exact historical tooling patch remains byte-for-byte unstaged and
uncommitted:

| Path | Bytes | SHA-256 |
|---|---:|---|
| `scripts/phase9_staging_client_performance.py` | 217315 | `042010bc10c477a79bfe29aea674cda6e34b90ad886a304ee28fa905ff7dd28f` |
| `tests/test_phase9_staging_client_performance.py` | 117395 | `49221242ecea953359e9c99eb6ad2fd8b06e19e471602c515887502948fca4dc` |
| `tests/test_phase9_staging_client_transport_timeout.py` | 20922 | `0a9623071c7100d18dd9fa7313da89d20e8e57161b51c8ac43997bccf6ffaef3` |

Its exact `git diff --binary --no-ext-diff` is 70848 bytes, SHA-256
`8eda932b8bbb185f824b799bda8180572816a25740a61aa0ffc796745b8c8d89`.
It is retained only as protected historical tooling and is not an execution
queue.

The two `product-user-path-evidence-0001.json` and `0002.json` artifacts are
interrupted, nonterminal diagnostics only. Both have `actions=[]`, completed
0/14 views, and have no terminal receipt or checkpoint. Their local
`product_verdict` fields have no authority under this plan.

## Meaning of INTERNAL_TEAM_READY

`INTERNAL_TEAM_READY` means only that this control-plane authority switch is
complete. It is `CONTROL_PLANE_ONLY` and is not a product verdict, R1 verdict,
Gate verdict, performance verdict, package verdict, deployment verdict, or
production verdict. It does not claim that any of the 14 views succeeded. No
product path, test, build, gate, measurement, package, deployment, or production
operation is run or claimed by this reset.

## Supersession matrix

| Historical or proposed control path | Current disposition |
|---|---|
| `R0_QT_RELIABILITY` loop | Retired from future control. No diagnose/fix/qualification loop is required by this internal plan. |
| `R1_PRODUCT_QUALIFICATION` and 168-operation certification loop | Retired from future control. No R1 certification loop is required by this internal plan. |
| `R2_FORMAL_RELEASE`, restore, and formal-performance certification loop | Retired as a mandatory path under this internal plan. |
| Formal composite and Lane replay | Retired. No composite or Lane A/B/C replay is required or authorized by this reset. |
| New certification tooling/framework/scaffold/test-file construction | Prohibited. Existing tooling may remain as immutable history; no new certification machinery is constructed. |
| `T@R0`, `T@R1_R2`, `T@R3`, `T@R4` required-path requalification loops | Retired for this internal plan. Global P/T v3 is retained only to identify repository content. |
| Phase 2-7 evidence and conclusions | Immutable history only; no rerun, rewrite, or compatibility producer. |
| Build or internal distribution | Outside this reset and allowed only by separate user authorization. |
| Package, deployment, and production | Wholly outside this plan and separately authorized. |

The superseded R0/R1/R2 certification loops, formal composite, and Lane replay
have no residual mandatory control authority. This plan does not silently
replace them with another certification loop.

## Retained performance guardrails

The performance guardrails remain unchanged for any later measurement that the
user separately authorizes:

```text
direct feedback max <= 150 ms

cold event loop:
p95 <= 50 ms
p99 <= 150 ms
max <= 500 ms

cold end-to-end:
p95 <= 3 s
max <= 5 s

hot end-to-end:
p95 <= 1 s
```

Whenever measurement is later authorized, `normal` and `3Mbps` must be
measured and reported separately; an overall aggregate cannot mask a failure
in either profile. This reset runs no measurement and claims no performance
result.

## Separately authorized future internal work

Only after separate user authorization, internal work may use the existing
minimal real PostgreSQL/API/Qt path and existing user entry points/tests. A
valid product issue may receive a minimal P-path fix with the existing relevant
user-path coverage. No new certification tooling, framework, scaffold, runner,
or test file may be constructed. Any build or internal distribution requires
its own authorization. Deployment and production remain excluded.

## Stop rule

This reset ends immediately after the control-plane switch, direct-successor
control commit, synchronized attestation, and immutable successor checkpoint.

```text
only_allowed_next_action = STOP_INTERNAL_TEAM_READY_AWAIT_USER_DIRECTION
```
