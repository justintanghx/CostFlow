# Dedicated Tencent read-only client

The [current operations handoff](READ_ONLY_HOST_INVENTORY.md#latest-fixed-control-plane-read--2026-10-06)
records the successful October6 fixed three-query read through the existing
optional runtime. Its raw allowlisted response remains private outside Git.
The implementation/setup evidence below retains its earlier no-live-call scope;
the new read grants no DB, file, backup, TAT execution or OneDrive access.

`scripts/tencent_readonly.py` preserves the previously verified SDK connection
as standalone optional ops tooling. It does not import CostFlow or alter its
application requirements, cloud locks, deployment scripts, firewall or policy.
The existing ingress-cutover tools orchestrate a broader CLI/write workflow and
are not suitable clients for this three-query scope.

The default is a network-free plan that neither imports the SDK nor reads
credentials:

```sh
python scripts/tencent_readonly.py
```

Only an explicit `--live-read` executes the already approved reads. This task
did not execute that flag. Credentials must already exist as the owner's Personal
`TENCENTCLOUD_SECRET_ID` and `TENCENTCLOUD_SECRET_KEY` environment values. Never
put them in command arguments, files, source, receipts or environment dumps.
No default credential chain, local credential file, netrc or instance-profile
discovery is used. Live output contains only credential-presence booleans,
allowlisted data and UTC/action/instance/RequestId audit entries. Save any live
receipt outside the checkout with owner-only file permissions.
Requests ambient discovery is disabled after the SDK retains any existing
configured HTTPS proxy. This also prevents netrc discovery while requests
prepares an unfollowed redirect; it does not add or replace proxy configuration.

The fixed scope is `lhins-aj1j9uqu`, `ap-shanghai`, verified HTTPS/443 at
`lighthouse.tencentcloudapi.com`, with exactly `DescribeDockerContainers`,
`DescribeFirewallRules` and `DescribeInstancesTrafficPackages`. No CLI override
exists for action, instance, region, endpoint, CA or pagination. Each request has
Limit 100; each action is capped at 10 pages/1000 API collection entries.
Unexpected totals, changing totals, oversized/short incomplete pages and
malformed scopes stop the run. Any error stops all remaining queries, including
permission/authentication errors. There are no automatic retries or region
fallbacks; HTTP redirects are disabled and rejected at the transport boundary.

Normal TLS verification remains enabled. The SDK's certifi default is retained
when the fixed existing system bundle is unavailable. When
`/etc/ssl/certs/ca-certificates.crt` is an existing regular file without group or
other write permissions, that system trust bundle is selected instead. This
matches the verified environment's normal trust store; no new root, custom CA,
TLS bypass or trust-store/security-setting modification is performed.

Container output includes only ID/name/image/status/state/creation, explicit
port-mapping fields and mount source/destination. Command, Env, descriptions
and all unknown fields are omitted. Firewall output includes only protocol,
port, IPv4/IPv6 source and action. Traffic output includes only allowance,
used/remaining/overage bytes, cycle start/end and status. SDK diagnostics and
exception messages/headers/raw responses are discarded; errors contain only
sanitized code and RequestId. Known credential values are also redacted from
provider-returned allowlisted string fields.

The complete optional synchronous SDK runtime pins and verified public wheel SHA-256 values are in
`requirements/tencent-readonly-sdk.txt`; they are not part of the application
locks. This hash lock covers all seven active distributions with no extras:
common/lighthouse 3.1.177, requests 2.34.2, certifi 2026.7.22,
charset-normalizer 3.5.2, idna 3.20 and urllib3 2.8.0. Every wheel is universal;
its SHA-256 was checked against official version-specific PyPI metadata and
wheel metadata confirmed the dependency closure for Python 3.13.7. Async,
SOCKS and other optional extras are outside this synchronous client's scope.
The lock covers the runtime distributions, not the Python interpreter or pip
bootstrap. Those come from the separately provisioned Python 3.13.7 interpreter.

A clean isolated Python 3.13.7 venv installed all seven distributions using
`--require-hashes --only-binary=:all:` from the verified wheel directory, with
no index access. `pip check`, all 25 synthetic tool contracts and the default
dry run passed with both Tencent credential variables removed. A deliberately
wrong wheel hash was rejected in a second disposable venv. These checks do not
qualify Windows or a future machine's live network/trust configuration.

On a newly authorized Linux machine, provision Python 3.13.7 first and choose
a new venv path outside the project and application runtime. The existing setup
entry now rebuilds the optional TAT sidecar from
`requirements/tencent-tat-readonly-sdk.txt`, which includes the retained
Lighthouse lock. It runs isolated official-PyPI wheel installation with hashes,
`pip check`, and the retained SDK pin/import probe; setup subprocesses omit
Tencent credential environment variables. The application locks and runtime
stay separate. No SDK installation was performed for the carrier preparation.

Use an explicitly selected Python3.13.7 interpreter and a fresh path, for example:

```sh
python3.13 -I -B scripts/cloud_dev.py setup --ops-sdk --venv /workspace/CostFlow-ops-sdk
```

The JSON result supplies `sdk_python`. Pass that interpreter explicitly when
running an ops client, for example `<SDK_PYTHON> -I -B scripts/tencent_tat_restore.py`.
There is no date-based SDK path or application-runtime fallback. A task agent
can rebuild the sidecar through this repository entry after normal dependency
setup authorization; the user need not install an SDK manually. An existing
compatible sidecar may be used directly after the same pin/import probe.

The earlier equivalent Lighthouse-only setup remains:

```sh
python3.13 -m venv /tmp/costflow-tencent-sdk-new
env -u TENCENTCLOUD_SECRET_ID -u TENCENTCLOUD_SECRET_KEY \
  /tmp/costflow-tencent-sdk-new/bin/python -m pip --isolated install \
  --require-hashes --only-binary=:all: --index-url https://pypi.org/simple \
  -r requirements/tencent-readonly-sdk.txt
/tmp/costflow-tencent-sdk-new/bin/python -m pip check
```

Do not reuse an existing venv or alter the main project's locks. Missing pinned
artifacts, mismatched hashes or incompatible environments are blockers; do not
switch mirrors or relax hashes. The client performs no setup itself and checks
both SDK distribution versions before live credential access.

Run the focused synthetic contracts with an existing SDK interpreter:

```sh
python -m unittest discover -s tests -p test_tencent_readonly_client.py -v
```

The tests use dummy credentials, mock transport and a network tripwire. Core
scope, transport, sanitization and pagination contracts use synthetic JSON
request fixtures and run without the optional SDK. Three additional contracts
exercise the official SDK's request signing/serialization, redirect handling
and configured proxy; they explicitly skip when the pinned SDK is unavailable.
An SDK-absence contract still verifies refusal before credential access. The
synthetic request fixtures do not qualify SDK compatibility. The earlier clean
optional-runtime result above remains separate from checks on a machine without
that runtime. No test calls Tencent. This is tooling verification, not renewed live
authentication, a full product gate, complete host inventory, proof of public
reachability, billing acceptance or proof of exclusive effective permissions.
No source contains owner credentials or the previously read live responses.
