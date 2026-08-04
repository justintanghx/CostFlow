# CostFlow 2.2.2 Plan Attestation

## Current authority

- Sole current plan: `docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md`
- Absolute plan path:
  `C:\tmp\CostFlow-parity-53377312\docs\plans\COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md`
- Plan SHA-256: `CB1AB9B41246E02A5715E58EEC45CAEBFBF1EE295A4D06D52D2893080D5DEAD5`
- Current state: `PHASE8_GATE_RECOVERY`
- Current authority: the user explicitly froze the Phase 7 release-final
  successor and authorized the original Phase 8 quality gate with at most one
  direct-successor correction and one Gate 2.

The canonical plan hash is computed by strictly decoding UTF-8, removing an
optional UTF-8 BOM if present, normalizing only CRLF and CR line endings to LF,
and SHA-256 hashing the resulting UTF-8 bytes. The plan hash above equals the
current plan's mechanically computed canonical hash.

Post-commit H, tree, P, and T are intentionally recorded in the immutable
successor checkpoint rather than in this tracked self-referential attestation.
Global policy `costflow.phase7s.pt.v3` is retained only for P/T identity.

## Immutable historical descriptors

The final-cloud plan descriptor at the internal-team baseline was:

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

## Release binding rule

This tracked attestation does not attempt to contain the SHA-1 of the future
commit that contains itself. The release-final commit and tree are bound by the
immutable successor and quality receipts.

The two external terminal anchors are the annotated `v2.2.2` tag and the
immutable promotion manifest. Release tooling must prove that source commit,
tree, migrations, signed assets, deployed source, promoted feed, `main`, tag
and GitHub Release all resolve to the same final commit.

Phase 8 remains bounded to the quality gate, one no-cache signed asset set and
signed-byte GUI acceptance. Phase 9, deployment and production remain
unauthorized until Phase 8 is terminal GREEN and the user authorizes them.
