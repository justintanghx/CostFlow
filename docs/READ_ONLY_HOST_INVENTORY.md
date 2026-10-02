# Fixed host inventory candidate

`scripts/ops_host_inventory.py` is a repository-only candidate for an eventual
owner-created, immutable Tencent TAT command, restricted to one owner-confirmed
instance. **It is not ready for server execution:** no host or TAT prerequisites
below have been checked. No TAT command, permissions, sudoers entry, Docker group
membership, socket access, server file or installed package was created by this
task. The previous manual `sudo -n` inventory authorization does not authorize
this bootstrap or persistent TAT access.

## Fixed entry and authority

After separate owner approval and bootstrap, the fixed command body would be:

```sh
exec /usr/bin/timeout --signal=TERM --kill-after=2s 45s /usr/bin/python3.10 -I -S -B /usr/local/libexec/costflow/host-inventory.py
```

No arguments, substitutions, custom parameters, shell fragments, SQL, URLs,
paths, environment-derived targets or fallback commands are accepted by the
routine. It requires UID/EUID 0. A changed TAT Username either still satisfies
the fixed root prerequisites or fails before Docker; a changed WorkingDirectory
does not become an import, configuration or command source. Python isolation
flags and an explicit `/` working directory prevent that use.

**Blocking prerequisite:** the owner must verify that TAT's actual launcher,
including its handling of Username/WorkingDirectory, uses a trusted shell and
clean startup environment without user-writable profiles, `BASH_ENV`, `ENV`,
`LD_*`, Python hooks or other pre-exec hooks. `/usr/bin/env -i` and checks inside
Python cannot neutralize code run by a loader or shell *before* those checks.
If this cannot be guaranteed for the fixed TAT CommandId, do not use TAT for this
routine; an owner-controlled launcher boundary must be designed first. The
fixed command body alone does not establish that boundary.

The owner must separately approve all of these bootstrap permissions/actions;
none are applied here:

1. Inspect the exact instance identity, TAT execution semantics and trusted
   startup environment; verify the existing Ubuntu 22.04 host runtime, Python
   3.10, Docker client/server 26, systemd PID 1 and host network namespace.
2. Place reviewed script bytes at the fixed entry and root-own its ancestors;
   ensure no path component is a symlink or group/world writable. Verify the
   existing `/usr/bin/python3.10`, its loaded `/usr/lib/python3.10` modules,
   `/usr/bin/docker`, `/usr/bin/timeout` and the launcher are root-controlled.
   Do not install missing binaries as part of inventory execution.
3. Create root-owned `/etc/costflow-host-inventory/approval.json` binding the
   deployed script, Python executable and Docker CLI SHA-256 values. The owner
   must hash the reviewed deployed bytes, not accept untrusted supplied hashes.
   Executable updates require review and a new approval. Independently bind the
   trusted timeout/launcher bytes to the owner's command approval.
4. Create the root-owned, exactly `0700`, empty directory
   `/etc/costflow-host-inventory/docker`. Verify `/run/docker.sock` is the
   intended local daemon socket, root-owned and exactly `0660`, with trusted
   non-writable ancestors; no agent Docker group/socket permissions are needed
   or granted. Verify approved image references and mount paths do not themselves
   contain secrets before authorizing their disclosure.
5. Create and bind one fixed CommandId to the approved command bytes and this
   single instance. Disable custom parameters; grant only execution of that
   exact ID/instance. Do not grant CreateCommand, command updates, arbitrary
   RunCommand, SSH, sudoers changes or Docker socket access to the agent.
   CommandId creation, grants and execution remain separately unapproved.

Approval file shape (replace placeholders with actual reviewed SHA-256 values):

```json
{"schema":"costflow.host_inventory_owner_approval.v1","script_sha256":"<64 lowercase hex>","python_sha256":"<64 lowercase hex>","docker_sha256":"<64 lowercase hex>"}
```

## Read and output boundary

The direct-entry bootstrap uses only builtin sys to validate entry, interpreter
and isolation flags before importing os. It then verifies root, clears all
environment values and fixes the working directory before importing remaining
standard-library modules. This also removes
library hooks such as `OPENSSL_CONF` before importing hashlib. Full preflight
checks occur before any Docker command. The routine never uses inherited
PATH, HOME, Docker contexts, proxies, netrc,
credential helpers or CLI plugins, and addresses only `unix:///run/docker.sock`
with the empty fixed Docker config. Its built-in Docker commands are `version`,
`container ls`, formatted `container inspect` and `container stats --all
--no-stream`. There is no general command executor. Inspect templates request
only the approved fields; complete inspect JSON never enters routine output.

The exact required container set is:

```text
costflow-projection-job-executor
costflow-diagnostics-retention
costflow-business-api
costflow-admin
ai-gateway
supabase-auth
supabase-kong
supabase-rest
supabase-pooler
supabase-db
```

Missing, duplicate or additional names block the whole result. Every returned
object is checked for exact keys; only the fixed ten names, image references,
status, port bindings, mount type/source/target/read-write flag, CPU percentage
and memory used/limit are serialized. Host fields are uptime, four memory/swap
counters, root filesystem total/available bytes, CPU count/one-second sample,
and listening TCP/UDP addresses/ports read from fixed procfs files. No process
command lines, environment, container commands, logs, database queries/contents,
credentials or raw exception/stderr content are emitted. The routine SHA-256
and fixed schema/status accompany successful results.

The observed values are sequential samples, not an atomic snapshot or identity
proof. Containers can change between reads. Docker CPU samples follow Docker's
stats interval; the one-second interval is only the host CPU sample. Procfs
checks are necessary runtime checks, not proof of the intended cloud instance
or absence of a privileged nested environment. Owner verification must supply
that identity. The reported production capacity and ten-container list are
user-provided expectations, not observations made by this task.

## Bounds and failure

Each Docker child has an eight-second deadline and 64 KiB stdout cap. Stderr is
discarded. The routine's 40-second alarm covers preflight/reads as well as the
command deadlines; only its own CLI child may be killed on failure. No container
stop/kill action is issued. Final UTF-8 JSON, including newline, is capped at
64 KiB; failed results contain only fixed schema/status/error codes, never a
partial host/container result. Fixed input files and binaries have size caps.

The separately approved `timeout` launcher is the final 45-second wall bound
with a two-second TERM-to-KILL grace period. Kernel-level uninterruptible I/O
cannot be given a userspace termination guarantee. Launcher/TAT stdout/stderr
handling must also be verified so it does not add raw loader, shell or setup
diagnostics to the allowlisted JSON channel. Until those startup, target,
ownership, hash and output prerequisites are verified, this remains a locally
tested candidate, not an operationally accepted TAT component.

Focused tests use only synthetic files, fake procfs values and mocked subprocess
objects; they do not run Docker, SSH, TAT, cloud APIs or any server command.
