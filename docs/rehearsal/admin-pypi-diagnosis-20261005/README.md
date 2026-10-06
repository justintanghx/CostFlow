# Admin proxy DNS diagnosis and successful bounded startup

The earlier [official-PyPI build failure](../admin-pypi-startup-20261005/README.md)
is now classified: Docker could not resolve the existing approved proxy hostname
`proxy` (`gaierror`, errno -3, `EAI_AGAIN`). One public read attempt to
`https://pypi.org/simple/fastapi/` failed at DNS, before proxy CONNECT, TLS or
origin HTTP. It reported no HTTP status or certificate error; it was not an
explicit permission rejection. The native host's existing hosts mapping resolved
that same proxy normally. Docker's bridge did not inherit that host alias.

An offline identity check bound the native resolved address to the existing
credential-free proxy's scheme, port and endpoint. Only per-build proxy arguments
used that normally resolved address. No proxy service, daemon configuration,
Docker DNS/hosts, domain authorization or trust policy changed. The official
index, public CA, hostname/chain verification and zero automatic retries stayed
in place. There was one diagnostic read and one corrected build, not a full
stack rerun. Earlier failed records and raw logs remain unchanged.

[Exact actions, authorization and portable prerequisites](AUTHORIZATION_AND_PORTABILITY.md)
make the temporary same-endpoint addressing explicit: no Docker host mapping,
fixed repository IP, network-policy change or universal host dependency claim.

## Source, environment and actual result

Execution source was clean `3d810bc7bdf9b287e3812a9e800162094468a43a`, tree
`bbd9fc41d7bf57f9c225e49a923279bd508b5e71`, branch
`prep/admin-pypi-diagnosis-20261005`. Admin application and requirements bytes
equal the original implementation `dbc01f706673e2bd5e3aa99bd816a2b11e006776`.
The repository Dockerfile was unchanged. The private
[build-environment.patch](build-environment.patch) pins the already resolved base,
adds ownership labels, reuses the existing public CA and enables sanitized
verbose pip output with zero retries. Dockerfile byte equivalence is not claimed.

- Base: `python@sha256:02108f5d322dd89f1c9e552442c25acb0543dfdbc455693a5599624f20d9155d`,
  Linux amd64, Python3.12.15, pip25.0.1.
- Build: exit0 in18.27seconds; actual image
  `sha256:d71f2839d383f84f5cb5fb390800a05117f9d3bd578777d0373ec221581fa7ab`,
  176,166,815bytes, no RepoDigest. All four direct pins matched:
  FastAPI0.115.6, Uvicorn0.34.0, HTTPX0.28.1, Pydantic2.10.4.
- Actual shipping Uvicorn command started. `/health` returned200 with
  `{"ok":true,"configured":true}`; unauthenticated `/admin/users` returned401;
  `/docs` and `/openapi.json` returned404. Runtime used only synthetic health
  configuration, network none, no mounts/host ports, read-only UID10001,
  capability drop,192MiB/equal swap,0.5CPU and128pids.
- Completed startup and shutdown were logged. Parent GNU timeout received TERM;
  container exit143 and start/die/destroy events were recorded. This was an
  intentional stop, not a forced137 or a90second deadline-expiry qualification.

`configured=true` checks environment presence; it does not verify a service-role
key. No real GoTrue, DB, provider, user workflow or business data was accessed.
Transitive packages remain unlocked. The local image was removed after checks,
not promoted or retained as an accepted production image.

## Budgets, cleanup and inspectable evidence

Build limits were1GiB/equal swap and1CPU,600second command and840second controller
deadlines. Runtime had a90second parent timeout with5second kill grace and16MiB
tmpfs. Root free never fell below20,074,967,040bytes; measured growth from the
corrected-run preflight was1,299,709,952bytes, below4GiB, with8GiB reserve.
The base had already been acquired for the diagnostic probe at that preflight.
Whole16GiB cloud cgroup usage peaked6,801,735,680bytes. These observations do not
qualify the Lighthouse4GB production host.

The literal cleanup manifest removed nine run-owned build images and the exact
newly acquired base. The runtime container and log reader were reaped. Final
inventory restored zero containers/volumes, the original six cached images and
bridge/host/none networks. No broad prune or daemon-filesystem deletion occurred.
Source remained clean. Saved e7/Python3.13.7, production, CI, costs and network
policy were unchanged; private ordinary evidence expires2026-10-12.

[validation.json](validation.json) retains the actual success record, raw SHA-256
bindings, resource samples and cleanup IDs. [dns-probe.json](dns-probe.json)
retains the failed diagnostic; [proxy-addressing-proof.json](proxy-addressing-proof.json)
records endpoint identity without proxy address/authentication; and
[installed-packages.json](installed-packages.json) records the actual package set.
Private raw success evidence is under
`/workspace/costflow-admin-pypi-repaired-20261005-_dgdd6ie`; diagnosis is under
`/workspace/costflow-admin-pypi-diagnosis-20261005-kohone23`.

Together with earlier serial startup phases, nine of ten canonical service
processes have now been observed. Exact Supabase PG15.8.1.085 acquisition remains
unqualified; ordinary PG support is different. Simultaneous ten-service Compose,
full authentication/TLS/real-data restoration, production capacity, deployment
and rollback remain unqualified. Inert production reference gates are unchanged.
