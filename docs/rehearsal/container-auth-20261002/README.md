# Real container authentication evidence — 2026-10-02

Executed runtime source: `453aa8d232e2799fb1ac75a0fe3f04147f75e78c`, tree `979ee2d3765d522d21c68ec52cb49d72bd5700af`. This later evidence commit did not execute runtime code. The manifests bind the same four observed official image digests and retained dependency locks; these are synthetic identities, not historical production image assertions.

The compatibility probe passed with positive owned cleanup. The unchanged full session protocol failed at `invalid_token:unexpected_status_403`: the gateway contract requires 401, while the actual GoTrue response through Kong was 403. Source order establishes completion of synthetic user creation, rejected password, login, and provider token validation before that failed fifth check. The receipt does not retain a partial check list. The remaining ten checks were not reached. Full execution took 13.786 seconds and exited 2. No assertion was relaxed.

Both runs positively removed their owned processes, containers, internal networks, listeners and private configuration files/directories. The exact original JSON receipts and manifests are copied byte-for-byte; `archive-integrity.json` binds their hashes. Original `/tmp` paths are historical execution paths, not portable rerun destinations.

Compatibility alone does not establish session revocation, complete authentication acceptance, full cloud-chain acceptance or production parity. Windows, Supavisor, TLS edge, performance and production remain outside this bounded run. No code, settings, credentials, production or CI changes were made. This evidence-only branch matches no retained push-trigger branch; no PR or dispatch is created.
