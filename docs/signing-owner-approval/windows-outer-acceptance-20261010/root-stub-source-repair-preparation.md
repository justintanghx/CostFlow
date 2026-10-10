# Completed root stub source repair

Frozen combined source `5fda42bb1a0f8bc9ed151b55aff4fce2a7c4b95f`, tree
`bc04fcadcd18e3a58a0650bd5a6cb8d1589295fb`, retained an incompatible second
stub consumer in `MachinePublicStores.child_proof`. Its root-stub branch still
looked in the producer's original application `fixture_files`, which excludes
the generated ExecutionStub. The earlier integration native-flow double did
not call this branch. A real completed producer would be rejected there.

The successor changes only completed-mode source selection to the already
authenticated retained `completed_package.signed_stub_identity`. It first
runs the existing retained package/evidence guard, then keeps all existing
candidate-template, generated-stub hash, installed-image, fixed argv, owned
first/ordinary root and allowed-parent checks. Legacy-mode fixture selection
and trust/cleanup gates remain unchanged. Only the disabled outer approval's
matching code hash is refreshed; no authority is enabled.

The combined tests now copy the stub from the actual producer full package
and call the actual `child_proof` before both modeled installations. They
explicitly require that the real producer readback has no fixture stub.
Direct first/ordinary cases reject candidate, installed, retained-evidence,
argument and unowned-root drift. The external process/store/UI/compiler/API
boundaries remain inert doubles; this does not establish Windows acceptance.

The old combined branch and its Library evidence remain frozen. A controlled
old-method substitution reproduces the rejection without changing repository
files. This preparation introduces no Actions, fixed tags, operational
profiles, signing, certificate imports, Secrets reads or product installation.
The final readiness packet distinguishes source preparation from absent
operational installation identities, fresh inputs, approvals and native results.
