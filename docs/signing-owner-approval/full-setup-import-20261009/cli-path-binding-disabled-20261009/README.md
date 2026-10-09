# Windows CLI path binding — disabled preparation

Base: `556c04b66895762975905e9d90f5737cf6294ba1`, tree
`4033864ab71113a98e5fdcd9d77ef9532dfa7837`. That original preparation branch
is preserved for independent review. Wrapper implementation remains separate.

The CLI binds tool, installer, lock, manifest and output arguments to the caller's
absolute lexical cwd before validation or launching with the repository ROOT
cwd. It never resolves symlinks or collapses parent components; existing
no-follow ancestor/link/hard-link checks remain. Any path that still cannot be
made absolute, including a different-drive relative Windows path, rejects as
`INNO_CLI_PATH_REJECTED`. The exact absolute tool and installer strings checked
for bytes are forwarded to every Windows command.

The regression uses a caller cwd different from ROOT, supplies relative CLI
paths, records byte-verified paths and requires each executed tool/installer
argument to be absolute and identical to its verified path. A relative linked
tool directory rejects before commands. Retained CLI, Full Setup and native
diagnostic fixture checks pass (262 tests), as does Ruff. Input manifest and
workflow hashes were refreshed. No Windows tool or signing command ran; all
ready/enabled/qualification/signing switches remain false. No Actions dispatch
or integration merge occurred.
