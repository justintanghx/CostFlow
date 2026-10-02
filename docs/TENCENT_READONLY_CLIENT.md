# Dedicated Tencent read-only client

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

The optional SDK pins and verified public wheel SHA-256 values are in
`requirements/tencent-readonly-sdk.txt`; they are not part of the application
locks. This is an SDK-wheel pin file, not a complete transitive dependency lock.
The previously installed Python 3.13.7 venv was reused without downloads for
preservation tests: common/lighthouse 3.1.177, requests 2.34.2, certifi 2026.7.22,
charset-normalizer 3.5.2, idna 3.20, urllib3 2.8.0. A fresh environment still needs
compatible dependencies through separately authorized official package setup.
The tool checks both SDK distribution versions before live credential access.

Run the focused synthetic contracts with an existing SDK interpreter:

```sh
python -m unittest discover -s tests -p test_tencent_readonly_client.py -v
```

The tests use dummy credentials, mock transport and a network tripwire. They
exercise the official SDK's request signing/serialization and response models;
they do not call Tencent. This is tooling verification, not renewed live
authentication, a full product gate, complete host inventory, proof of public
reachability, billing acceptance or proof of exclusive effective permissions.
No source contains owner credentials or the previously read live responses.
