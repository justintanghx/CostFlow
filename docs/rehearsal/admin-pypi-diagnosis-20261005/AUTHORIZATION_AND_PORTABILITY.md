# Exact adaptation, authority and portable prerequisites

The repair was **per-build proxy addressing**, not Docker host mapping. Both
existing proxy fields used a credential-free HTTP proxy with native alias
`proxy`. Native `socket.getaddrinfo` resolved one address; the build namespace
could not resolve the alias. The controller privately parsed existing settings,
rejected userinfo/query/fragment, checked normal resolved-address membership,
and preserved scheme, port and path. Only this build's predefined HTTP_PROXY and
HTTPS_PROXY arguments used that same endpoint address. No address is encoded in
the repository, image definition or production runtime configuration.

No `--add-host`, `--dns`, host-network build, `/etc/hosts` edit, daemon restart,
proxy service/configuration change, network/domain authorization change,
alternate/extra index, trusted-host or TLS-disable option was used. Origin
CONNECT/SNI and certificate-chain/hostname verification stayed enabled. Actual
proxy transport was HTTP. Do not generalize numeric-address substitution to an
HTTPS proxy, whose certificate hostname/SNI must also remain valid.

The owner explicitly authorized one bounded same-official-source diagnostic
read with the existing Docker base/proxy/public CA, followed by one normal build
only if an ordinary configuration defect was identified and the minimal fix
validated offline. Explicit tool/policy/network rejection required stopping.
This DNS `EAI_AGAIN` occurred before CONNECT/TLS/HTTP; no explicit rejection was
observed. Normal tools executed within that scope, without escalated approval,
new grant/key/credential, production call or CI activation. Tsinghua403 was not
retried.

Actual command categories, omitting private argument values:

1. Private `docker info --format` reads plus native resolution/offline endpoint,
   scheme and port checks. No proxy URL/authentication was printed.
2. Temporary acquisition of the same resolved official Python digest, then one
   bounded read-only container attempting a GET of
   `https://pypi.org/simple/fastapi/`; its DNS failure was retained.
3. One legacy `docker build`, this invocation's `DOCKER_BUILDKIT=0`, Linux amd64,
   1024MiB/equal swap, CPU quota1 and600second GNU timeout. The official index
   build argument and two privately validated same-endpoint proxy arguments were
   passed. The repository Dockerfile was unchanged. The recorded private patch
   pins the base/labels and copies the existing154-certificate public CA, using
   install-time PIP_CERT, zero retries, verbose output and15second request timeout.
4. Actual Uvicorn with synthetic health configuration, network none, no ports or
   mounts,90second parent timeout; real health/header/docs and shutdown readback.
   Exact owned container/image deletion restored the baseline. No real key,
   authentication backend or business data was used.

Portable definitions should name **build-namespace proxy resolution**, valid
approved public trust and approved index/package-file access as explicit build
environment prerequisites. Each selected host privately reads/validates its
existing endpoint; use build-only adaptation only if the same DNS defect exists.
Do not freeze this host's IP, hosts file, CA bytes or transient patch as universal
runtime settings. The preserved CA/endpoint hashes are this run's environment
evidence. The Dockerfile retains its official public index argument and unchanged
requirements. Accepted immutable prebuilt provenance and dependency identity
remain release inputs; this local image had no RepoDigest and was removed.
`runtime.reference.json` stays unchanged/inert, with no production proxy/IP or
readiness assertion populated.

[The exact PG disk preflight](supabase-disk-preflight.json) used only `df`, Docker
inventory and metadata-only `docker manifest inspect --verbose`; no layer pull.
The current amd64 manifest has48 layers totaling680,776,146 compressed bytes.
Current free space is about21.81GB; the existing8GiB reserve leaves13.22GB for
all added peaks. Historical layer prefixes match, but the failed run's full
manifest digest was not captured. Its pull failed with22.48GB free before other
vendor pull logs completed.

[Docker VFS documentation](https://docs.docker.com/engine/storage/drivers/vfs-driver/)
explains parent-layer deep copies and the container writable layer. Admission
must bound new expanded-prefix copies, download/extraction scratch, full rootfs
clone and fixture/restore/log/temp peaks within the remaining allowance.
Compressed/image-view sizes cannot establish that bound. No sharing or failed
residue reclamation is credited without exact identity/readback. Current VFS
acquisition stays blocked until an owner-selected already available zero-cost
target supplies trustworthy expanded/clone bounds. No daemon/storage change,
big pull, cache deletion, paid resource, production load or CI run occurred.
