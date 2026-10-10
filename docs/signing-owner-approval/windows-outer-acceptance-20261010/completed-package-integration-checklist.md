# Completed-package integration checklist

Frozen installation candidate: `a9d0cf3b10c86f466676bbe721cb0afcd4f15289`, tree
`0b5fe2843dda5935b7c4a24ec7ab90e5b6e84356`. CI SHA-256 remains
`b1a8ce43ebf6f1b482089e58fa2fbf39aefea49a66b33b9092a4af217e38bbf0`.
Its source preparation passed 1,752 Linux tests; this is not Windows acceptance.
This checklist changes no controller, installation source, authority or workflow.

**Dependency:** review the parallel author's delivered intake before coding.
Its API, schema, layout, evidence names and installation identities are pending.
Do not edit their reserved owner/intake files, disabled profile/workflow or tests.

## 1. Exact consumer boundary

| Existing file / boundary at the frozen source | Integration action after interface review |
| --- | --- |
| `scripts/cloud_windows_acceptance.py`: `main`, `current_source_payload_input`, `prepare_payload_context` | Route the delivered intake explicitly. Keep original signed-directory provenance separate: its no-installer envelope is not the new transport. Preserve source/host, archive, baseline and signed-EXE verification. |
| Same file: `run_payload_functional`, from `pack_options = payload_checkpoint_options(...)` through `packer.pack_verified_payload(...)` and following checkpoint comparisons | Replace repacking/completion selection with authenticated intake. No QA vpk, FullSetup compilation, signTemplate or signer. |
| Same file: `payload_pack_manifest`, initial provenance guard of `functional_native_flow` | Preserve inventory/signature checks; review provenance mapping. Never fabricate `pack_calls == 1`/invocation seals, restore `_INVOCATIONS` or replay completion JSON. Distinguish producer packing from zero QA packing calls. |
| `scripts/cloud_windows_outer_acceptance.py`: `approval`, `run_outer_functional`, `MachinePublicStores.child_proof` bindings | Rebind reviewed evidence; connect existing outer continuation after intake and before install, sharing clock/root. Preserve approval, identity, receipt and teardown. The default entry currently calls the inner flow directly. |
| `scripts/cloud_release_assets.py`: host/acquisition planning; `scripts/cloud_shipping_observation.py` dispatch planning if callers are affected | Preserve installed host/controller/source bindings. Update only affected caller projections after delivery. |
| `scripts/cloud_velopack_fixture.py`, `scripts/cloud_wrapper_checkpoint.py`, `scripts/cloud_full_setup.py`; `installer/CostFlow-Full-Setup.iss`, `velopack_poc/InstallCert.ps1` | Reuse producer verification and frozen install logic. Preserve live-state guards. Refresh disabled consumer code pins only for actual reviewed changes. |

Current installer consumers read `root/pack/packages`, its Setup/full/feed,
the package stub template, and `root/pack/full-setup/signed/CostFlow-Full-Setup-<version>.exe`.
Reconcile these requirements with the author's actual layout using verified
unchanged bytes; this list does not prescribe the new transport layout.
Rebind `scripts/cloud_windows_outer_approval.disabled.json` for actual consumer
changes; update producer checkpoint pins only if their pinned code changes.
Keep execution switches false and runtime pins unqualified until separately reviewed.

## 2. Evidence before installation

- [ ] Authenticate completed owner run/attempt/conclusion, immutable controls,
  installed policy/authority and artifact identity/expiry/download hash; JSON alone
  is insufficient.
- [ ] Bind product commit/tree/version/lock, QA controller, fixed CI, original
  unsigned request and fixed signing source/13 receipts. Preserve latest/same-source/
  attempt-one six-job admission; retained diagnostic transport stays ineligible.
- [ ] Verify full inventory and actual Setup/full/feed/stub/outer bytes and native
  signatures, embedded inner Setup, public CA/script, version/baked source and
  distinct locked Squirrel vendor role. Completion cannot replace these checks.
- [ ] Verify delivered owner-stage cross-bindings/final readbacks and producer
  cleanup separately from QA cleanup. Reject stale/substituted evidence. No private
  key, PFX or signing credentials enter QA.

## 3. Reports, cleanup and budget

- [ ] Preserve original one-job/one-attempt 1,200-second QA clock: work before 1,170;
  outer process cleanup before 1,190; public-context cleanup before 1,195; final
  report reserve. Acquisition/intake must consume this clock, never renew it.
- [ ] Keep bounded sanitized metadata reports, 64 KiB outer receipt and one-day
  retention. Persist the negative `outer-installation.json` before machine-store
  access. Aggregate actual execution/completion and process/trust outcomes; the
  entry's current hard-coded `full_setup_installer_executed=False` projection must
  not hide a real outer run. Do not upload package bytes or increase other limits.
- [ ] Preserve held image/parent/lifetime checks, all-zero natural exits,
  forced-stop acceptance failure, and positive process proof before public-context
  removal. Delete only this run's held new public contexts and verify persisted
  baseline/absence. Partial imports/files, missing terminal proof or failed cleanup
  remain negative. No rollback inference, consent automation or broader trust removal.
- [ ] Retain baseline 2.4.6, cold/ordinary upgrade, shipping/restart/profile and
  fresh-root recovery. Keep installation, cleanup and qualification claims separate.

## 4. Test changes after the interface arrives

- `tests/test_windows_payload_checkpoint_wiring.py`: replace QA live-selector/repack
  expectations with reviewed intake routing, zero QA pack/sign/compile calls and
  one verified outer continuation.
- `tests/test_cloud_windows_payload_functional.py`: update entry/manifest provenance;
  test substitution, expiry, aliases, incomplete evidence and cleanup. Rejected
  intake must produce no installer/store/packing/signer side effect.
- `tests/test_cloud_windows_outer_acceptance.py`: update context/report bindings;
  retain root-stub/parent, CA/nested failure, incomplete cleanup, persisted-store
  replacement and UAC/window negatives.
- Keep producer live-state/replay and signature tests in
  `tests/test_cloud_wrapper_checkpoint.py`, `tests/test_cloud_full_setup.py` and
  `tests/test_cloud_velopack_fixture.py`; they must not be rewritten as QA receipt
  restoration. Reuse the author's intake tests without editing their files.
  Run focused checks, then the appropriate existing combined gate, JUnit,
  base095 incremental Ruff and source/CI readback on the final combined candidate.

## 5. Native-only gates and explicit unresolved limits

- [ ] Compile Inno 6.4.0; observe `dontcopy`/extraction, `ssInstall` CA/nested failure
  exit before marker/start, temporary-file and partial external-state cleanup.
- [ ] Derive six runtime pins; observe actual descendants, signed Setup/stub/outer,
  vendor identities, held terminals and persisted crypt32 context ownership.
- [ ] Observe real cold/upgrade/shipping/recovery and owner UAC/warnings on the
  disposable desktop; hosted admin/Linux fixtures cannot qualify these layers.
- **Unresolved:** synchronous WMI has no intrinsic deadline; only the existing outer
  QA timeout supplies a watchdog. The source installer outside QA has no such bound.
  Existing `/IM CostFlow.exe /F /T` is machine-wide by-name termination, including
  matching images outside the selected root and descendants, subject to existing
  rights. The clean-host preflight does not establish owned-PID scope or solve races.

The next coding step is interface review and a concrete final-source diff. This
checklist authorizes no installation, authority update, merge/tag or Actions run.
