# Fixed public cloud backend fixture — preparation only

`python -m scripts.cloud_backend_fixture` validates the fixed public vendor
defaults and prints a plan. It does not inspect Docker, read private inputs or
create resources. The candidate has not been run or qualified on Docker.

The sole execution option is `--run-fixed-public-fixture`. This is source
preparation for a later independently reviewed and authorized backend check;
its presence does not authorize execution. It has no request, path, SQL,
archive, credentials, image, budget or admission options. The fixed program
creates new template0 seed/restore databases in its own target container. The
two fresh databases share one new cluster and one owned volume; this observes
backend mechanics and does not qualify an isolated target or cross-cluster
migration. Its256MiB PGDATA budget is a soft watch threshold; whether it fits
initialization remains unverified and is not inferred by increasing the budget.
Its literal seed contains one schema, one table, three rows and one small index.
It adds no functions, triggers or extensions; built-in plpgsql is the expected
template0 baseline. No business fixture or restricted regression is invoked.

The custom dump is generated inside that target from the literal seed. Its
base64 client capture is capped below64KiB, and compression and retained zstd
decode each enforce a1MiB output-file cap. The decoded bytes must exactly match
the internally generated archive. No external archive is accepted. Restore
uses stdin and exact catalog/row readback. The fixed public run shares the
private path's owner/ACL-preserving dump and restore flags, without adding roles.
It also shares the private adapter's container isolation, OwnedStack volume ownership, reserve
watching, deadlines, child cleanup and identity-checked file cleanup.

The new startup identity includes a fixed bootstrap and the original image
argv. A16MiB private `/etc/postgresql-custom` tmpfs receives only the14 retained
hash-bound public defaults, mode0400; their hashes and modes are read back.
There are no host binds. No host key is supplied: the image's pgsodium helper
may generate its own ephemeral key there. The image digest/config identity,
startup argv, wrapper, mounts and resulting container settings are checked.
The fixed bootstrap PATH includes `/usr/local/bin`, where the image provenance
places `docker-entrypoint.sh`; the image startup argv is preserved. OwnedStack
failures produce sanitized blocked JSON and the actual cleanup receipt. An
outer failure without a receipt explicitly reports cleanup as unverified.

`CloudDockerRun.__init__`, private CLI admission and the absent admission pin
remain intact. The new bootstrap belongs only to the fixed public fixture;
the private request/startup contract gains no qualification from it.
A public result never admits private apply or marks backend,
storage, complete recovery or application recovery qualified. A micro pass
cannot establish real dump capacity, extension compatibility or business
coverage. Disk watching remains a soft reserve check; hard aggregate disk
quota and cleanup after controller loss remain unproved. Missing images fail
without pulling. This preparation changes no workflow, permissions or pin.
