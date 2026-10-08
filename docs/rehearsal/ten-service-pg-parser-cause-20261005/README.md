# PostgreSQL extracted-model failure: cause and controlled repair

The native configuration readback failure came from the auxiliary ordinary
PostgreSQL extraction layout. The relocated package library directory
`lib/postgresql/15/lib` was absent. Creating that empty directory, with the same
configuration and command arguments, changed `postgres -C data_directory` from
exit 1 to exit 0. All seven native configuration readbacks then passed with the
original Supabase preload list retained. No runtime candidate code changed.

This is a supplemental evidence commit, not a new construction or dispatch
reference. The existing runtime candidate remains:

| Binding | Immutable value |
| --- | --- |
| Source S | `6cc0adcbb0135deb140d10f3490452a23a0b8b99` |
| Source tree T | `389d3c894cd4ca0f7762b8e20934735b05466270` |
| Construction K | `a6f4039deefe8cbf05280a510d2c845577262780` |
| Construction tree | `b3bd26b35236c5254f0b2135238065b558405b9d` |

## Failure identity and isolation

[Cause readback](cause-readback.json) records 18 existing generated files, all
mode `0444`, and the absent relocated package directory. The native error
explicitly referenced that directory. It had no syntax, permission-denied,
invalid-parameter, preload, timezone, or library-load marker.

[Controlled repair](controlled-parser-repair.json) reproduces the failure and
success in one owned fixture using the cached ordinary PostgreSQL 15.8 image:

| Check | Exit | Sanitized result |
| --- | --- | --- |
| Directory absent; native `-C data_directory` | 1 | 424 classified bytes; `file_not_found`, `path:temporary_directory`, `postgres_fatal`; missing-directory reference matched |
| Create empty `lib/postgresql/15/lib`, mode `0700`; repeat unchanged command | 0 | Model data-directory path matched |
| Read HBA and ident paths | 0 each | Both model paths matched |
| Read `shared_buffers`, `max_connections`, `logging_collector` | 0 each | `4096` PostgreSQL blocks (32 MiB), `60`, `off` |
| Read `shared_preload_libraries` | 0 | Original complete Supabase list matched; no preload override |

The controlled repair adds no libraries and changes no configuration or command
argument between its negative and positive controls. Its 3.378-second run stayed
within a 60-second, 64-MiB-copy, 256-MiB-address-space, 5-second-child-CPU budget.
No Docker container or database server was started, image pulled, port exposed,
or production resource accessed. Owned cleanup completed without errors.

The earlier receipts in
[the configuration-route evidence](../ten-service-pg-config-route-20261005/README.md)
remain unchanged. The layout, preload-cleared, and support attempts each recorded
the same 424-byte native exit-1 classification. Clearing preloads did not repair
the missing-directory cause. The earliest flat-binary attempt recorded exit 1,
346 bytes, and `file_not_found`/`postgres_fatal`; its original literal missing
path was not retained, so this supplement does not claim to recover that path.

The support attempt also had a separate 22-byte Docker-copy failure. A bounded
[directory-copy control](directory-copy-control.json) reproduces exit 1 and the
fixed public message `cannot copy directory\n` when copying a directory onto a
precreated regular file. This was an auxiliary copy-target mistake, not a
generated configuration or container-start error. Its 3.046-second owned control
also completed cleanup without starting a container or pulling an image.

## Effect on the exact Supabase candidate

The shipping candidate uses the complete pinned image
`supabase/postgres@sha256:af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b`.
It does not extract or relocate the PostgreSQL binary or bind over package library
directories. Its generated configuration binds target `/etc/postgresql`, retained
custom files target `/etc/postgresql-custom`, and deadline helpers target
`/deadline`. The auxiliary extraction defect therefore has no matching runtime
operation in this candidate. The generated configuration syntax and relocated
path model now have positive ordinary-native evidence; this is not a proof of
exact-image startup or runtime permissions.

[Candidate impact](candidate-impact.json) also references the existing
[historical exact-image receipt](../same-host-native-path-attempt-20261003/receipt.json),
run `37146137477`: native server and SQL diagnostic passed with server version
`150008` using the same immutable Supabase image. That earlier resource and
execution contract differs from the current candidate and does not qualify the
current hardened startup.

| Scope | Current evidence |
| --- | --- |
| Core configuration syntax, includes, and seven values in the ordinary relocated model | Passed |
| Generated HBA rules loaded by a server; extension libraries loaded; extension-specific settings validated at runtime | Not exercised by `postgres -C` |
| Exact image under current UID/GID `105:106`, read-only filesystem, dropped capabilities, and 512-MiB memory limit | Not qualified |
| Current fresh bootstrap, migrations, TLS/auth, and complete ten-service chain | Not qualified |
| Production backup/restore or production deployment | Not qualified or authorized by this evidence |

The next execution requires the integration owner's independent review and
explicit current resource/budget authorization under the existing controller
gates. This supplement creates no dispatch authority. It adds no Actions run,
large image download, production access, grants, keys, storage, or paid resource.

[Validation seal](validation.json) binds the evidence bytes and unchanged runtime
source files to K. The already-sealed candidate's focused test results remain
190 passing source checks and 17 passing construction-binding checks; those suites
were not repeated for this documentation-only supplement.
