# Scoped owned UIA candidate review and cleanup evidence

Candidate: `90d14165ca0aafc156b0bcae61abe34287daea6b`; tree: `8cdbb2e4ddd1a68805b6fed635939a63f0b4f6c7`.

The owner reported completion of independent read-only review with no defect found in exactly four areas: routing, result classification, source preservation, and the exact fixture bytes. This statement records the owner-provided review conclusion; it does not claim an independent review of every product layer or complete product acceptance.

The 19 previously environment-blocked PostgreSQL cleanup contract cases were selected from the original failed JUnit cases and executed once: 19 passed, zero failures/errors/skips, pytest exit 0, 11.893 seconds. Five cases exercise real bounded loopback observations; six execute existing PowerShell stop control flow; eight execute existing PowerShell startup and ACL-observation contracts with the tests' existing explicit models. Existing Python 3.13.7 and PowerShell 7.5.4 were used. No real PostgreSQL server or Windows native qualification was run. The candidate HEAD/tree and clean status matched before and after.

Evidence: [JUnit](windows-uia-cleanup-19-20261007.xml), [log](windows-uia-cleanup-19-20261007.log), [result and exact nodes](windows-uia-cleanup-19-result-20261007.json). No source or dependency lock changed. The original failed evidence remains separate.

## Same-environment new checkout rebuild

Standard `cloud_dev.py setup --venv` completed with exit 0 in 69.367 seconds; explicit `cloud_dev.py doctor` completed with exit 0 in 0.822 seconds. Doctor checks Python 3.13.7, all seven original lock/input bindings, 113 active locked requirements with zero mismatches, optional Tencent SDK isolation and passing pip check. Source HEAD/tree/clean state match the candidate. This is a new checkout and new venv in the same environment, reusing host Python, OS/toolchain and local Git objects, with a new per-task pip cache. It is not fully cold or complete migration acceptance.

[Exact commands, resource admission, hashes and cleanup receipt](windows-uia-rebuild-result-20261007.json), [setup log](windows-uia-rebuild-setup-20261007.log), [doctor log](windows-uia-rebuild-doctor-20261007.log), [literal per-node cleanup inventory](windows-uia-rebuild-cleanup-manifest-20261007.json.gz). All inventoried paths in the newly owned temporary root were removed; original checkout/runtime/locks remain. No full test gate, native qualification or operational action was run.
