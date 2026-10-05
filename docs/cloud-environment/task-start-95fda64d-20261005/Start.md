Execute this startup protocol before task edits in a new CostFlow cloud task.
The coordinating parent must include this complete text in the new task prompt
when environment Start-skill injection is unobservable. A repository link alone
does not establish that the task received these instructions. Do not ask the
user to paste commands or send commands into an environment editor conversation.

This task prompt explicitly authorizes one initialization only when all three
dedicated paths below are absent. It reuses the exact reviewed Install script,
without changing its source, helper, Python, lock, permissions or Secrets.
Existing complete state is verified without installation. Partial, symlinked,
dirty or mismatched state is preserved and rejected. Do not retry a failed
initialization or migrate an old task in place to conceal its original failure.

Application: commit `95fda64de9e06ddd31be23edcf09319dee42740a`, tree
`b95947a2c40e6131159b4c882e0fb7982ac72009`, detached checkout
`/workspace/CostFlow-Recovery-task-95fda64d`.
Runtime: Python 3.13.7 at `/workspace/CostFlow-Recovery-venv-95fda64d/bin/python`.
Helper: commit `ce15e7364e4fd615b47489dc493a2904af02d3f9`, tree
`88ca2d9e34e58d925407146f7457c4a6c685a3ce`, SHA-256
`b824b9f5a67e688dff2fce663e396f250dddeb7c3c1ea67916583f10bc5b5b1d`.
Install: commit `74ba3e166dfc19c18bacaf181fc160ddd8bbb912`, repository path
`docs/cloud-environment/validated-95fda64d-20261005/Install.sh`, SHA-256
`14b74e11dc39b66305f2563fef3159d27b3d92fc67bbf5e2a4b4943aa1ac42e6`.

Run this complete shell block automatically using the task's existing authorized
Git/package access. It requires no prepared application checkout or injected
skill. Capture its as-found line before initialization and its exit code and
source/runtime reports afterward. Do not change networking or credentials if
access fails.

```bash
set -euo pipefail
stage=task_start_paths
fail() { printf 'CostFlow task startup blocked: stage=%s error=%s\n' "$stage" "$1" >&2; exit 1; }
export GIT_TERMINAL_PROMPT=0
export PYTHONDONTWRITEBYTECODE=1
checkout=/workspace/CostFlow-Recovery-task-95fda64d
venv=/workspace/CostFlow-Recovery-venv-95fda64d
helper=/workspace/CostFlow-Recovery-bootstrap-b824b9f5a67e.py
expected_helper=b824b9f5a67e688dff2fce663e396f250dddeb7c3c1ea67916583f10bc5b5b1d
existing=0
for path in "$checkout" "$venv" "$helper"; do
  [ ! -L "$path" ] || fail DedicatedPathSymlinkRefused
  if [ -e "$path" ]; then existing=$((existing + 1)); fi
done
case "$existing" in
  0)
    printf 'CostFlow task startup: as_found=dedicated_paths_absent inheritance=unverified\n'
    mode=initialized_in_task
    stage=installer_delivery
    command -v git >/dev/null || fail GitMissing
    command -v sha256sum >/dev/null || fail Sha256ToolMissing
    definition=$(mktemp -d /tmp/costflow-install-95fda64d.XXXXXX) || fail DefinitionStagingFailed
    git init --bare --quiet "$definition/source.git" >/dev/null 2>&1 || fail DefinitionRepositoryFailed
    git -C "$definition/source.git" fetch --no-tags --depth 1 \
      https://github.com/justintanghx/CostFlow.git \
      74ba3e166dfc19c18bacaf181fc160ddd8bbb912 >/dev/null 2>&1 || fail DefinitionFetchFailed
    git -C "$definition/source.git" show \
      74ba3e166dfc19c18bacaf181fc160ddd8bbb912:docs/cloud-environment/validated-95fda64d-20261005/Install.sh \
      > "$definition/Install.sh" 2>/dev/null || fail InstallBlobReadFailed
    printf '%s\n' "14b74e11dc39b66305f2563fef3159d27b3d92fc67bbf5e2a4b4943aa1ac42e6  $definition/Install.sh" \
      | sha256sum --check --status || fail InstallHashMismatch
    stage=initial_install
    bash "$definition/Install.sh" || fail PinnedInstallFailed
    ;;
  3)
    printf 'CostFlow task startup: as_found=dedicated_paths_present verification=pending\n'
    mode=verified_existing
    ;;
  *) fail ExistingPartialState ;;
esac
stage=strict_preflight
[ -d "$checkout" ] || fail CheckoutNotDirectory
[ -f "$helper" ] || fail HelperNotFile
[ -x "$venv/bin/python" ] || fail DedicatedPythonMissing
printf '%s\n' "$expected_helper  $helper" | sha256sum --check --status || fail HelperHashMismatch
cd "$checkout" || fail CheckoutCwdFailed
"$venv/bin/python" -I -B "$helper" verify \
  --commit 95fda64de9e06ddd31be23edcf09319dee42740a --tree b95947a2c40e6131159b4c882e0fb7982ac72009 \
  --checkout "$checkout" --venv "$venv" || fail StrictPreflightFailed
stage=doctor
"$venv/bin/python" -I -B scripts/cloud_dev.py doctor || fail DoctorFailed
printf 'CostFlow task startup: result=passed mode=%s platform_install_behavior=unverified\n' "$mode"
```

Require exit 0, the helper's `status: passed`, and doctor success before dependent
work. Verification binds the actual cwd, clean detached commit/tree, unchanged
dependency inputs and lock hashes, Python/venv identity, all 113 active locked
requirements, pip check and optional Tencent SDK isolation. A later repeated
execution against complete valid state performs verification only.

Use only the SHA-verified standalone helper with the explicit bindings above.
Never execute the historical application-copy bootstrap, fall back to the old
e7 checkout/venv/helper or substitute the latest branch HEAD. Preserve existing
and partial contents. Failure stops dependent work with the original failure
record intact; no reset, overwrite, dependency repair or automatic retry.

Report `initialized_in_task` as task-local preparation after an as-found absence.
Report `verified_existing` only after strict checks pass. Neither result proves
that the platform automatically ran Install, injected Start, inherited the
published filesystem or updated the reusable environment. This protocol does
not publish an environment, activate CI or establish product, Windows, signing,
restore, staging, full cloud-chain or production acceptance. It grants no
operational authority beyond this explicitly requested task initialization.
