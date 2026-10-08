# Native artifact auth/session integration

This is a bounded synthetic profile using official GoTrue v2.189.0 and
PostgREST v14.12 Linux x86 release binaries plus the existing ordinary cached
PostgreSQL 15.8 image. A native loopback HTTP forwarder supplies the shipping
`/auth/v1` and `/rest/v1` base URL. It makes real HTTP requests to those binaries;
it is not Kong and does not qualify Kong, exact container compatibility, full
Supabase/CostFlow stack acceptance or production parity. All those gates remain
false. No provider mock is substituted.

The reusable extraction verifier and component/integration harness are committed
as `scripts/native_auth_artifacts.py` and `scripts/native_auth_integration.py`.
They use existing locked dependencies only. Neither downloads nor installs.
Acquire only the two official URLs recorded in their constants through authorized
access. PostgREST release metadata came from the supported GitHub connector;
a denied shell API transport must not be retried or bypassed. The extractor checks
pinned archive sizes and SHA256 before parsing, checks the complete member list
before creating output, rejects path escapes/devices/hardlinks, and omits the
GoTrue compatibility symlink. Only exact binary/SQL paths are materialized.
Official archive/release/tag binding and actual binary hashes establish provenance;
version strings alone do not prove source commits. No local compilation is claimed.

On a new authorized machine, use fresh absolute directories outside the checkout:

```sh
python -B scripts/native_auth_artifacts.py gotrue --archive /absolute/auth-v2.189.0-x86.tar.gz --output /absolute/new-gotrue
python -B scripts/native_auth_artifacts.py postgrest --archive /absolute/postgrest-v14.12-linux-static-x86-64.tar.xz --output /absolute/new-postgrest
python -B scripts/native_auth_integration.py \
  --source-commit <reviewed-clean-commit> --source-tree <reviewed-tree> \
  --auth-dir /absolute/new-gotrue --auth-archive /absolute/auth-v2.189.0-x86.tar.gz \
  --postgrest /absolute/new-postgrest/postgrest \
  --postgrest-archive /absolute/postgrest-v14.12-linux-static-x86-64.tar.xz \
  --output /absolute/new-result
```

Run from the exact clean committed checkout with Python3.13.7 and its hash-locked
venv. Source/lock/dependency identity, binary hashes/versions, both archive hashes
and all 69 extracted GoTrue migration bytes are checked before resource creation.
Receipts bind commit/tree and harness/extractor hashes. Existing-result paths are
refused. The cached ordinary PG digest/image ID is exact; no pulls occur. Its
identity does not establish compatibility with the owner's Supabase PostgreSQL.

Execution creates only an owned internal bridge and labeled tmpfs PG container,
with no host-published DB port or persistent volume. The exact single container,
network, private IPv4/IPAM and endpoint identities are checked before connection.
Inherited libpq routing is refused; all child environments are scrubbed. Native
providers, router and shipping Business/Admin API processes listen only on loopback
and have nonce/PID/create-time/command/listener ownership readback. Limits include
300 seconds total, PG768MiB/one CPU/128pids/512MiB tmpfs, providers/router90CPU seconds
and2GiB address space, shipping APIs120CPU seconds/1GiB address space, nofile256,
provider DB pools2 and PostgREST heap128MiB. No SMTP/OAuth/AI/production calls occur.

Initialization requires an empty synthetic database. It loads only canonical
Admin session schema, auth-security015 and ACL032; this is not the numbered
business migration or backup/restore gate. GoTrue owns its69auth migrations.
Synthetic roles have NOSUPERUSER/NOCREATEDB/NOCREATEROLE/NOREPLICATION/NOBYPASSRLS.
Service-role session access is provided by an explicit synthetic RLS policy,
not production role/permission parity. Shipping API constructors assert real
SupabaseAuthBackend, PostgresSessionChecker with enforcement enabled, and
PostgresAccountSecurityStore.

The first component uses a real GoTrue user/token, shipping Admin heartbeat,
PostgREST readback and independent read-only SQL. Malformed/anon/authenticated
REST reads must be denied; the owned component session is removed and SQL verifies
absence. A fresh synthetic identity then exercises the retained shipping lifecycle:
wrong password, login, provider token validation, missing/unknown actor session,
heartbeat, REST/SQL readback, protected Business auth/me, logout/revocation SQL,
revoked-session and revoked-heartbeat rejection.

Tokens/passwords/request bodies are never written to evidence or process logs.
The sole temporary PG credential file is owned and deleted by retained cleanup;
this harness additionally records file and directory absence. Process/container/
network removal and every loopback listener's closure are positively checked.
Failures receive fixed sanitized stage/error codes and are preserved; never
replace a failed receipt with later success or clean unowned resources.

The first committed native run reached PostgREST heartbeat/readback and shipping
login, then stopped because the retained gateway protocol expected malformed
provider tokens to return401. Tagged GoTrue source and actual native execution
return403 with `error_code=bad_jwt`. The native profile now requires exactly that
status/code; the existing container/gateway protocol default remains401. The
failed source-bound receipt and its complete cleanup readback remain preserved.

## Recorded execution

The affected native integration passed in8.05seconds at clean committed source
`1a8a790c3445dd9b5b0cc72da5c2955a46937843`, tree
`65a3271f752733c398fbf34cdf6480b9b0b37ec9`. The actual harness SHA256 was
`770c161dcf990d7206beab74ef8c32a812083ae61e020485a7ff872501a3a9cf`,
extractor `fe76314a8c5411bbbae4032f713b78006cfd0d5ed29c9cb4d427250e9dbb3e33`.
[Run1](native-auth-run-1.json) preserves the first failure and successful PostgREST
component; [run2](native-auth-run-2.json) preserves the successful component plus
all15 shipping lifecycle checks. These are byte-for-byte copies of the original
sanitized runtime receipts, with no tokens, passwords or credential file contents.
Both include exact-resource cleanup and temporary credential absence readback.
The subsequent documentation/receipt publication does not claim execution at a
new source commit; runtime identity remains the one recorded in each receipt.
No container/Kong/full-stack/production gate is promoted by these results.
