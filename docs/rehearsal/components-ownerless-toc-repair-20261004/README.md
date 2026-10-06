# Empty extension owner: necessary pre-run TOC correction

2026-10-04. The parent transferred the same unconsumed single native attempt to
source `b5781752336117cdaac9906da655a3a0a0be4b39`, tree
`549471292abf9f8d3e9236242f47de29965b8a8b`, and expressly permitted necessary
offline pre-run repairs with exact differences reported before execution.

Read-only `pg_restore --list` on the existing private PG17 hstore surrogate
found `2; 3079 16390 EXTENSION - hstore `, with an empty owner field. The
previous anchored pg_graphql pattern required an owner identifier or `-` and
would silently undercount the analogous native extension entry. The
[candidate](../../../tests/native_same_host_components_recovery.py) changes
only that owner group to optional; descriptor/schema/extension name remain
exact. Three regression cases cover empty, `-` and identifier owners, while
similar extension/function names remain excluded. No dump filtering, owner/ACL
change, SQL change or new recovery framework is introduced.

[format-observation.json](format-observation.json) binds the previously created
synthetic dump and exact actual TOC, without starting a server. Replacing only
its fixed hstore name with pg_graphql tests the observed entry format; this is
explicitly a parser surrogate, not an actual Supabase15 pg_graphql observation.

The final focused offline suite passed all80 tests, Ruff and three-file compile
passed. No real PostgreSQL suite was rerun because no SQL/client path changed;
the previous eight actual PG17 contracts and nine stopped servers are retained
at the [b578 evidence package](../components-toc-repair-20261004/README.md).
[validation.json](validation.json) records new hashes and the focused JUnit.

The prepared b578 activation was never pushed. New activation must check out
the corrected frozen source, bind its exact tree and the unchanged existing
15-minute/128KiB/one-day/$0 parent reservation, and receive independent diff
review. The fresh remote ref and branch run count remain empty/zero. There is
one unconsumed standard Linux attempt, no rerun/production authority, and no
new billing/storage measurement or budget-setting change.
