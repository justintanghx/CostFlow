# Reviewed Install/Start pair for application 95fda64d

This is an archived, matched settings pair prepared for review. No environment
editor settings were saved, no editor SETUP was run, and no environment was
published. Existing tasks and the saved e7 checkout/runtime remain unchanged.

- Application commit: `95fda64de9e06ddd31be23edcf09319dee42740a`.
- Application tree: `b95947a2c40e6131159b4c882e0fb7982ac72009`.
- Helper definition commit: `ce15e7364e4fd615b47489dc493a2904af02d3f9`.
- Definition tree: `88ca2d9e34e58d925407146f7457c4a6c685a3ce`.
- Helper SHA-256: `b824b9f5a67e688dff2fce663e396f250dddeb7c3c1ea67916583f10bc5b5b1d`.
- New checkout: `/workspace/CostFlow-Recovery-task-95fda64d`.
- New virtual environment: `/workspace/CostFlow-Recovery-venv-95fda64d`.

The complete fields are [Install.sh](Install.sh) and [Start.md](Start.md).
[settings-pair.json](settings-pair.json) preserves the exact renderer output.
The archive commit is a later documentation-only commit; it does not replace the
fixed application or helper-definition identities embedded in those fields.

| Field | SHA-256 |
| --- | --- |
| Install | `14b74e11dc39b66305f2563fef3159d27b3d92fc67bbf5e2a4b4943aa1ac42e6` |
| Start | `6fbe0bee996097a057eddd3bc243bf34815ba94e81a2f7b466c7c85b57efb668` |

Fresh execution of this exact Install from `/workspace` completed with exit 0:
prepare installed the missing new venv using unchanged hash-locked inputs;
verify and doctor passed. The exact Start shell block separately passed with
exit 0 and installed no dependencies. Both checks established a clean detached
application source, Python 3.13.7, 113 matching active lock requirements,
passing pip check, and absence of the optional Tencent SDK in the application
venv. The helper was extracted unchanged from the fixed Git blob and SHA-checked.

[Validation](validation.json) includes source/runtime results, the unchanged old
state hashes, and actual refusal of wrong cwd, wrong commit, and absent explicit
bindings. All [47 contracts](contracts.xml) passed, with no failures, errors, or
skips. Ruff, AST, diff whitespace and shell syntax checks passed. The eight
published definition files were byte-compared with GitHub API readback, and
[definition publication evidence](remote-definition-readback.json) recorded zero
Actions runs for that preparation commit.

These checks qualify source/dependency preparation only. They do not establish
product, Windows, full cloud-chain, restore, performance or production acceptance.
The separate product CI candidate remains 8ba3d1c2. Credentials, Secrets,
network/privacy permissions, owner settings and operational authority are unchanged.
