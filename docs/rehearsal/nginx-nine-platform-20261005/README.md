# Real Nginx nine-parent qualification, 2026-10-05

The unchanged `tests/test_source_ingress.py` passed **9 parents, zero
failures/errors/skips, exit0** on clean source
`496184e3c614a442a3ec4809786f1a1796b07a9d`, tree
`56ca922373ab5cd1bfb504f86f1d367ca4e03a17`, using the preserved Python3.13.7
environment. Source and tree remained unchanged/clean after execution.
The original [JUnit](nginx-nine.xml) has SHA-256
`23271697cde717da39ccf238908994d961dee42b9ed7481b56b6ff7a0ed1da51`.
[validation.json](validation.json) preserves exact argv, parent names, image,
resource/cleanup contract and private evidence hashes. No full Linux A756/B1
qualification is claimed.

One authorized official pull of `nginx:1.27.5-alpine` succeeded. The selected
immutable RepoDigests[0] was
`nginx@sha256:65645c7bb6a0661892a8b03b89d0743208a18dd2f3f17a54ef4b76fb8e2f2a10`,
config ID `sha256:6769dc3a703c719c1d2756bda113659be28ae16cf0da58dd5fd823d6b9a050ea`,
linux/amd64. No alternate registry, retry after denial or production data was
used. Bodies were spaces of the retained test's declared sizes.

The exact requested `python -I -B -m pytest -q tests/test_source_ingress.py
--strict-markers --junitxml=<new-directory>/nginx-nine.xml` ran. Environment
settings selected the immutable image, headless Qt, one math-library thread,
disabled pytest cache and a private independent basetemp. A private Docker
invocation adapter added literal ownership labels/name, a separate bridge with
IP masquerade disabled, pull=never,256MiB RAM/equal swap cap,0.5CPU,128PIDs,
read-only root, UID:GID101:101, cap-drop ALL/no-new-privileges and bounded tmpfs/logs.
The original loopback publication, isolated HTTP receiver, config, test assertions
and real `/docker-entrypoint.sh nginx -g 'daemon off;'` were retained. The
corrected standard shell/timeout parent bounded the container to90s/5s grace;
pytest/controller bounds were120/150s. Deadline expiry was not exercised.

The first attempt had nine fixture setup errors: the private umask produced a
0600 synthetic config incompatible with UID101. Only that owned temporary config
was made0644, while its parent stayed0700. A new independent run passed the
original assertions. The failed JUnit/log remain at the private path recorded in
validation.json; they were not rewritten as passing results.

The fixture's two-second Docker stop reached SIGKILL, exit137; graceful stop is
not qualified. Exact start/die/destroy events and ID/name absence prove removal.
The owned empty bridge was removed, final resource inventory equals pre-test
inventory: zero containers/volumes, original bridge/host/none networks, original
five images plus the newly qualified Nginx cache. The cache and private0700/0600
test outputs expire2026-10-12. No prune, production operation, new account/resource,
CI activation or added spend occurred. Prior staging evidence stays unchanged.
