# Current-source recovery definition candidate

The existing `server_rebuild_reference.py --recovery-audit` rejects the retained
definition with `artifact_changed`: one of its 112 public artifact references
still binds an older `phase9_local_dump_restore.py`. This prevents the existing
offline recovery inventory and configuration template from being generated.

`deployment/server-reference/runtime.current-source.candidate.json` changes only
that artifact's SHA-256 to the current `079064ed...304795d` source. The retained
definition, accepted native packets, fixed TAT command bodies/policies and their
receipts remain unchanged. No helper, SQL, service, default, image or operational
permission is changed. The candidate remains `ready:false`,
`execution_supported:false`, `production_parity:unverified`.

The unchanged compiler passes its existing recovery audit and staging-template
entry on this candidate. All 112 artifact hashes match current source; reverting
the one hash makes the candidate data identical to the retained definition.
This repairs source compatibility only. It neither rebinds historical native
qualification nor supplies real backup coverage, independent source oracles,
current/rollback image/configuration identity, private recovery inputs or fresh
capacity. No database or production operation, Actions, or offline test rerun
was performed.

Use `--definition deployment/server-reference/runtime.current-source.candidate.json`
only for the reviewed current-source offline inventory/template. A native or
production consumer still needs its own exact source/packet/reference acceptance
and existing owner-controlled inputs. Do not use this candidate to enable a
consumed command/ledger or replay the denied database operation.
