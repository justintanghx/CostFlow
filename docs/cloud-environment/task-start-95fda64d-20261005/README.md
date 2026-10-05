# Explicit task startup for source 95fda64d

[Start.md](Start.md) is the complete startup prompt for the coordinating parent
to prepend to each new task input, including `cloud_threads.create` input when
that tool is available to the parent. Fetch the whole file from the reviewed
immutable preparation commit and carry its text into the task; do not rely on
an environment skill being injected, local prepared files, or a user pasting
commands. Its SHA-256 is `f413b15c6c55f0fef7d8a074255917b8f857814234b0009d6d59490b9fb64b61`.

The same text is suitable for a later reviewed Start field. This work does not
edit or publish that field. The original Install/Start archive and renderer
remain unchanged; this is an explicitly authorized task-start extension for the
fixed source, rather than a replacement platform lifecycle.

The shell block records dedicated paths as found. If checkout, venv and helper
are all absent, it fetches the exact Install Git blob from `74ba3e16`, checks
SHA-256 `14b74e11dc39b66305f2563fef3159d27b3d92fc67bbf5e2a4b4943aa1ac42e6`,
and runs it once. A complete existing state takes the verification-only path.
Partial or linked paths are refused before fetch/install; wrong source/helper,
named branch, dirty state and incompatible runtime are refused without repair.
The unchanged helper verifies before doctor. No fallback to saved e7 is used.
Failures remain failures and are not retried automatically.

[Validation](validation.json) records an actual clean initialization after all
three dedicated paths were observed absent, followed by a passing repeated
execution without Install. Both verified the exact detached application source,
Python 3.13.7, 113 matching active locked requirements, pip check and optional
SDK isolation. Actual wrong-commit, named-branch and dirty-checkout negatives
were refused with source and dirty bytes unchanged. All 57 focused contracts
passed, including 10 new path/integrity cases. Maintained Ruff, documentation
consistency, shell syntax and whitespace checks passed. The saved e7 checkout,
helper, venv configuration and package inventory hashes were unchanged.

The [official current lifecycle](https://learn.chatgpt.com/docs/environments/cloud-environments)
says publication captures the prepared filesystem for new tasks, while
repository refresh does not rerun installation/startup commands. This explicit
prompt is a task-local initialization path. Its successful execution does not
prove the platform ran Install, injected Start, published the new files or
repaired automatic startup. In the owner's independent fresh task, Start text,
executor skills and environment version were unobservable; dedicated paths were
absent. Those observations remain unchanged by this separate validation.

No environment settings, Secrets, variables, networking, privacy or owner
permissions were edited. No environment was published, no CI was activated and
no service, signing, release or production qualification is claimed. Existing
Git/package access remains necessary; access failure stops initialization without
expanding permissions.
