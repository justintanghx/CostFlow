# Read-only Docker entry and controller address-space boundary

Prep branch `prep/cloud-ten-docker-entry-20261005`, parent
`3688e9ef862593bcb1cfe9c807faf6e61633e24b`, tree
`15ef2fe20e725738a594d407f3bcc0ebf51cdb91`. Final commit/tree are reported after
publication. Integration alone reviews and authorizes any further hosted run.
This preparation performs no dispatch, retry, main/integration change,
production access, Docker mutation, SDK cleanup or new resource creation.

The single owner-dispatched [run37320176980](https://github.com/justintanghx/CostFlow/actions/runs/37320176980)
is completed/failure, attempt1, job111796954775. Its actual step5 fails at
`capacity_preparation / early_docker_info_failed`; Python setup, dependencies
and ten-service execution are skipped. Diagnostic preservation/artifact upload
succeeded, then the terminal qualification gate failed. See
[sanitized API readback](run-readback.json) and the
[unaltered original summary](observed-run-summary.json).

Artifact11349094307 is665bytes, SHA-256
`06aa168ab5d088b0a4f6e455e01a78644929c70525888770a885b621beeef195`.
The ZIP contains only987byte `summary.json`, SHA-256
`efbe69ed6e25501bb674b56b08df45dfd4a3fd760f6ac85713d7b3cd70c46794`.
No SDK manifest was created: candidates/selected are empty, confirmed deletions0.
Final root free is14,267,441,152bytes; this is not an entry observation or
capacity qualification. Cleanup is complete only for its recorded scope,
"no image or container mutation admitted". There are no SQL/worker/TLS or
ten-container results. Native and production recovery qualification are false.

## Exact earlier/new entry difference

| Property | Old6e8 acquisition wrapper | New3688 early entry |
| --- | --- | --- |
| CLI | docker, private empty --config, --host unix:///var/run/docker.sock, info --format {{json .}} | Same operation/endpoint/private config |
| Environment | PATH=/usr/local/bin:/bin:/usr/bin, LANG=C.UTF-8, PYTHONDONTWRITEBYTECODE=1, owned synthetic marker | PATH=/usr/local/bin:/usr/bin:/bin only |
| HOME/credential inheritance | Not inherited; explicit private config | Not inherited; explicit private config |
| Controller interpreter | Previously setup3.13.7 lane | python3 before setup; actual version unrecorded |
| Address space | No wrapper RLIMIT_AS change | main sets both soft/hard256MiB before prepare; Docker inherits it |
| Child file/core bounds |64KiB command output, core disabled |64KiB separate stdout/stderr, core inherited |
| Failure readback | CompletedProcess retains private command error | Nonzero code maps one fixed failure; actual code/stderr discarded |

The actual cloud failure maps only the nonzero CompletedProcess return branch.
It is not JSON parse, COW, memory, disk or SDK/ancestor refusal. Missing CLI,
exec permission and timeout exceptions would have mapped other original codes.
The old/new PATH and locale differences were tested locally without changing
HOME, credentials, socket permission or daemon configuration: both commands
return the same valid JSON when no256MiB limit is inherited.

With Docker28.4.0, hard256MiB inherited by the Go CLI deterministically gives
exit2, empty stdout and `failed to reserve page summary memory`. This happens
before the daemon read. The fixed wrapper obtains valid JSON (exit0,9464bytes,
stderr0), then sets the SDK controller's actual soft/hard limits to268435456.
Both actual system Python3.13.5 and saved Python3.13.7 were exercised in
isolated no-site/no-HOME child interpreters; the latter observations are in
[focused JUnit](focused-junit.xml), the former in
[system-interpreter observations](system-python-readonly-observations.json).
Source/hosted authority are explicit models; a deliberate test barrier stops
before capacity admission/SDK access. CLI/socket/JSON/limits are real and
read-only. This is not a native stack or hosted qualification.

Cloud logs name Ubuntu image20260927.320.1. Its
[official inventory](https://github.com/actions/runner-images/blob/ubuntu24/20260927.320/images/ubuntu/Ubuntu2404-Readme.md)
lists Docker28.0.4 and system Python3.12.3. Those versions are image metadata,
not recovered actual CLI/interpreter measurements. Hosted stderr/returncode and
actual3.12 execution remain unavailable. The reproducible address-space
mechanism explains the changed wrapper; it is not claimed as recovered cloud
stderr or proof that no other cloud failure could occur.

## Repair and validation

Move the existing hard256MiB controller limit after the read-only Docker info
exit, before all SDK inventory/planning/deletion. There is no later child CLI
in this phase. The external info read retains existing host/cgroup limits,
private empty config, fixed PATH/socket,10s timeout,64KiB per output and disabled
core dumps. No privilege, limit bypass, Docker configuration or SDK guard is
introduced. The capacity phase's60s deadline and all native gates stay intact.

Fixed classifications cover missing executable, exec/socket permission,
daemon connection, inherited address-space failure, timeout, output bound,
JSON and required schema. Summary records only inherited limits, errno, exit
code/output sizes and verified-JSON flag. Unknown failures remain generic;
raw provider text/stdout/stderr cannot appear in public receipts. Failure never
promotes qualification or admits dependency/runtime work.

Final focused result226passed/40deselected:67cloud,38cleanup,27CPU,
88retained ten-service and6storage audit. The new13cases include two real
isolated Docker read-only cases,7fixed diagnostic cases and4exec exceptions.
Ruff, compile,3.12 syntax and workflow structure/embedded Python pass.
The initial same suite under `/tmp` had225passed/1failure: the unchanged
retained ten-service model target was on device34 rather than root27 and
correctly refused `ten_service_target_filesystem`. The final suite uses the
existing `/workspace` root-device base; no runtime/filesystem guard was edited.
The cloud-only67case run under `/tmp` also passed, including the repaired SDK
fixtures that independently select real root-device directories.

Source remains `ff1d62e24aefba6628045578da85ff3fa3c32a06`, tree
`1ea7207212b1ebe3fd1a9e4b6695d3b59e11239a`; saved e7a82530/native3.13.7 and
all image pins remain unchanged. Historical evidence is preserved. Synthetic
task output expires2026-10-12. Scripts/tests/runbook only: no costflow module or
generated product documentation change, no full product/provider/native rerun.
Remaining barriers are independent review and separately authorized one-run
execution with fresh zero-cost allowance, actual hosted SDK/capacity/cleanup
readback, full ten-service SQL/worker/TLS qualification, and production recovery.
