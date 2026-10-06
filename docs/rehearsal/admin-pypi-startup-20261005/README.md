# One authorized official-PyPI Admin build attempt

The normal execution tool allowed one bounded Admin build from clean
`dbc01f706673e2bd5e3aa99bd816a2b11e006776`, tree
`2a438690f3c4bba38fa9f12c31c7b7a09f4e9794`, on independent
`prep/admin-pypi-startup-20261005`. The official Python base pull succeeded,
but the pip step returned **exit1** with an empty candidate set for
`fastapi==0.115.6`. **No Admin image/process or health qualification was obtained.**
There was no second build, package probe, alternate client/source or Tsinghua
request. This is a failed attempt, not a closed Admin startup gap.

[validation.json](validation.json) binds the exact source/context/raw hashes,
resource samples, six-image cleanup manifest and observed failure.
The private raw log is
`/workspace/costflow-admin-pypi-20261005-mdbmtppz/build.log`, SHA-256 recorded in
validation.json. Existing offline/source-portability evidence and the previous
Tsinghua CONNECT403 record remain unchanged.

## Exact action, intended target and observable failure

The action was one legacy Docker build from the three-file Admin source context,
with `PIP_INDEX_URL=https://pypi.org/simple`,1024MiB RAM/equal swap,1CPU quota,
600s command deadline and840s controller alarm. The default official base resolved
to `python@sha256:02108f5d322dd89f1c9e552442c25acb0543dfdbc455693a5599624f20d9155d`,
config ID `414a398990af718f018ff9c23cea0e7489b7986eb54f2b1d7cc874c99ebc7364`.
No Supabase pull was attempted.

The first planned package path was`https://pypi.org/simple/fastapi/`. Pip printed:

```text
Could not find a version that satisfies the requirement fastapi==0.115.6 (from versions: none)
No matching distribution found for fastapi==0.115.6
```

No HTTP status,403, retry warning or explicit tool/policy rejection appears in
this run's log. Normal verbosity with zero retries did not retain the underlying
DNS/TLS/proxy/HTTP/index failure. The empty candidate message does **not** prove
the version is absent or that an allowlist denied/allowed PyPI. The tool call
starting normally establishes execution permission, not successful package access.
Current network-policy inventory and proxy-side reason logs remain unavailable.
Do not relabel this result as the previous Tsinghua403 or as an approval-review
rejection.

## Private build-environment adaptation

`app.py` and `requirements.txt` were byte-equal to dbc01f7; original Dockerfile
SHA-256 remained
`57525b19ae5249b2527b9988269e44b8462d950b5d5b27870528214b2f11487c`.
The public, credential-free daemon proxy was passed unchanged through normal
predefined build arguments. No proxy/domain/daemon setting or credential was
changed. The same previously used154-certificate host CA bundle was copied into
the private build context; it matched current host trust SHA-256
`43e169bf3454bc74c12d3df8c1403f0b4e7da135bf5959f8ab31eb634896bf73`
and contained no private key.

[build-environment.patch](build-environment.patch) records only ownership labels,
that public CA copy and install-time `PIP_CERT`, zero retries,15s request timeout
and disabled version-check probe. Index and dependency pins stayed unchanged;
hostname/chain verification remained enabled. The original repository Dockerfile
was not edited, and adapted Dockerfile byte equivalence is not claimed. The same
previous legacy backend was selected per invocation for resource limits; no
builder/daemon provisioning occurred.

Runtime-only plans were192MiB/0.5CPU, read-only UID10001, network none, no mounts
or host ports,90s timeout and synthetic health/header/docs checks. Those plans
were **not executed**, because no Admin image was produced. No auth information,
provider call, production connection or real user data was involved.

## Resource admission, cleanup and remaining barrier

Root available space started21,814,677,504bytes and never fell below
20,713,975,808bytes, above the8GiB reserve; peak measured growth was
1,100,701,696bytes, below4GiB allowance. Whole16GiB cgroup usage peaked
6,138,281,984bytes. Build RUN limits were1GiB/1CPU. These are cloud-development
measurements, not Lighthouse4GB capacity evidence.

Docker removed all intermediate containers. Exact run labels and baseline
membership bound removal of five new build-image IDs plus the newly pulled
Python base. The literal manifest was saved before deletion. Final inventory
equals preflight inventory: **zero containers/volumes, original six cached images
and bridge/host/none networks only**. No prune or daemon-filesystem deletion was
used. Source stayed clean; e7/Python3.13.7, previous staging/Nginx artifacts,
production, CI, network settings and costs were unchanged. Private evidence
expires2026-10-12.

The remaining barrier is an unclassified pip acquisition failure. Any separately
requested diagnostic attempt should use the same approved official source,
unchanged proxy/CA and zero retries, with `PIP_VERBOSE=1` before the first request,
so a rejected response or DNS/TLS failure is retained and stops the action.
This task did not perform that additional attempt or change policy to fix an
unobserved cause. Admin image/process acceptance remains open.
