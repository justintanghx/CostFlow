# Preserve exact migration inventory across path separators

The owner reported25 same-root failures from the formal [Windows A log](https://github.com/justintanghx/CostFlow/actions/runs/37277861168/job/111658825071#step:9:164).
At source `496184e3c614a442a3ec4809786f1a1796b07a9d`, tree
`56ca922373ab5cd1bfb504f86f1d367ca4e03a17`, the validator compared canonical
manifest `/` paths with `str(relative_path)`. Windows yields backslashes, so an
otherwise valid86-migration inventory failed `migration_paths` before later
guards. This follows the independently retained LF-byte preservation repair;
it does not replace or weaken it.

The narrow production-code change uses `relative_to(root).as_posix()` and sorts
those canonical strings before the same exact ordered equality comparison.
Every actual numbered migration, manifest version/order and raw-byte SHA256
check remains required. No path row, checksum, acceptance flag or migration file
was rewritten, and no skip or hash normalization was introduced.

The regression uses real copied repository artifact/migration files and the
complete validator. It models only relative-path representation with
PureWindowsPath and reverses glob iteration. Before the fix, legal inventory
and real byte-drift cases both failed early with `migration_paths`: **2 failed,
4 passed**. After the fix, the entire module passed **48 tests, zero failures,
errors or skips**, exit0. Missing and extra actual migrations, backslash manifest
rows and reordered paths remain rejected. Actual SQL byte drift reaches and
fails `artifact_changed`. Ruff and diff checks passed; the inert CLI still
reports86 migrations, `ready=false` and `execution_supported=false`.

[baseline-model.xml](baseline-model.xml), [module-fixed.xml](module-fixed.xml)
and [validation.json](validation.json) retain original JUnit and exact file/hash
bindings. This is Linux execution with a Windows path model, **not native Windows
or a complete CI-lane qualification**. No production, Docker image, secret,
provider or CI operation was invoked; saved e7/Python3.13.7 and existing resources
are unchanged. The integration owner should retain the LF-byte patch and run the
accepted native Windows gate on the integrated candidate. Other Windows A
failures remain separate. Private ordinary evidence expires2026-10-12.
