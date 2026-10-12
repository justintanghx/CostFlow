# Optional TLS query-only recovery entry — preparation for review

`scripts/tls_query_only_recovery.py` is optional recovery glue around the accepted
immutable TLS client and the previously demonstrated migration steps. It does
not replace canonical Install/Start. Ordinary development startup is unchanged;
default/no arguments and `--plan` do not prepare files, read credentials or use
Git/Tencent. This candidate has only offline/mock qualification so far.

This is a Linux cloud operations entry. Its Unix ownership/link/clock/deadline
tests join `LINUX_OWNER_MODULES` before Windows imports, like the existing host
custody/orchestration modules. Portable product tests retain their ownership.

After the existing canonical bootstrap prepares Python3.13.7, use a clean,
independently reviewed control checkout of this candidate. An explicit authorized
diagnostic recovery request uses:

```sh
/workspace/CostFlow-Recovery-venv-95fda64d/bin/python -I -B \
  /path/to/reviewed-control-checkout/scripts/tls_query_only_recovery.py --recover-query-only
```

The only operational argument is `--recover-query-only`; `--live-report`, custom
commands/instances/paths, arbitrary modes and extra arguments are rejected. A
startup invocation or presence of credentials is not new submission authority.

## Fixed recovery stages and separation

1. Create the dedicated source directory only if absent; fetch the exact accepted
   executable `d16aaa8dc247787aca92bbd1a87cdd99fbd91fe7` / tree
   `6c7b80d52d4be4df9b4b064eeb489c351c33def2` and fixed template definition
   `e33a1f6b29785859002e9fe454ba92bf622e38ee`. Verify clean detached source,
   root/origin/push URL, both SDK lock hashes and template SHA256
   `4e54663f77e6149e0d0e000b5f4f7c6272f7c8f17fcf446f515dbdc35b4a7de7`.
   Existing wrong/partial/symlinked state stops; it is not fetched/reset/repaired.
2. Create only the separate SDK venv at
   `/workspace/CostFlow-TLS-Query-SDK-d16aaa8d` if absent. Use existing hash-locked,
   binary-only, isolated pip with retries0; setup children exclude secret/token/
   password/credential-valued environment keys. Verify Python/prefix and existing
   eight SDK/dependency pins using retained `sdk_models()`. Existing partial SDK
   stops without reinstall. Application venv and existing optional runtimes remain
   untouched. Enter the SDK process once; no query retry is introduced.
3. Use existing native Git authentication and a restricted `NativeGit` subclass
   to fetch immutable objects and validate the actual remote custody with retained
   `Custody`. Keep the accepted epoch/parentless anchor. Require captured accepted
   head `88536c99b77081a5ecfc31cf6f044bca1f525766` in current ancestry; missing,
   rewound, malformed, foreign or unknown-submission state stops before activation
   creation or Tencent credentials. A real `KernelClock.sample()` must pass.
4. Create only `/workspace/.costflow-tls-query-only-v1.activation.json`,0600,
   no-follow/exclusive-create, with the existing closed schema and accepted bindings.
   Existing records receive full owner/mode/single-link/schema/source checks and
   exact expected-record equality, without rewriting. Its authority reference
   appends `explicit_query_only_entry`; it does not assert a live-executor transfer.
   The accepted live activation `/workspace/.costflow-tls-diagnostic-v1.activation.json`
   and old v2 activation/state are never opened or modified by this entry.
5. Reuse the existing injected principal and fixed SDK/client/query executor with
   `query_only=True`. Source/SDK/state/time checks precede credential access.
   SDK and final HTTP guards accept only DescribeCommands/DescribeInvocationTasks;
   direct client Invoke is refused. Restricted Git permits only exact metadata/
   immutable fetch commands, never push/ref/config/commit writes. Custody reserve,
   permit/adoption/completion/write methods are refused independently. Refresh
   afterward and require exact unchanged head/closed state. Close the client.

The query record uses enabled=true only at its separate path. It is not read by
the accepted live CLI, and the new wrapper has no live mode. Query-only safety
comes from the fixed entry and explicit SDK/HTTP/Git/custody guards; the boolean
alone is not an IAM capability restriction. Raw credential holders outside this
entry still have their existing CAM permissions; no policy is changed here.

Repeated valid recovery verifies existing source/SDK/configuration and queries
the ledger's known Invocation. It never initializes a new epoch/anchor, changes
custody, resumes another PID's permit or retries an unknown submission. Report
freshness and terminal success remain distinct: a stale known SUCCESS returns
report_qualified=false. No user computer/web login is required by this path.

## Qualification and platform boundary

New tests cover default/argument isolation, fresh versus existing setup, secret
exclusion, create-only and rejected activation states, source/SDK drift, mutation
guards, rewind/unknown/clock refusal, retained query execution and idempotent
recovery with an unchanged historical ledger. No production/API run is performed
for this candidate and old passed suites are not rerun.

The coordinator reports that the separate browser task's read-only saved-environment
inspection is blocked by `credential_observation_restricted`. Actual current
Install/Start/config/version fields therefore remain unknown; this does not prove
that the environment is unconfigured. No Install/Start text, saved environment,
secret or publication is changed here. Platform wiring/SETUP/publication and a
fresh environment's candidate-entry acceptance require later review and authority.

The server monitor fix belongs to the separate sole server task. Its forwarded
source/diff/mock/install/natural-timer evidence is preserved under
`rehearsal/tls-fixed-diagnostics-20261012/monitor-read-only-fix-20261012/`.
Archiving that evidence neither executes the monitor nor repeats server validation.
