#!/usr/bin/env bash
set -euo pipefail
stage=preflight
fail() { printf 'CostFlow bootstrap blocked: stage=%s error=%s\n' "$stage" "$1" >&2; exit 1; }
export GIT_TERMINAL_PROMPT=0
export PYTHONDONTWRITEBYTECODE=1
export PIP_NO_CACHE_DIR=1
checkout=/workspace/CostFlow-Recovery-task-95fda64d
venv=/workspace/CostFlow-Recovery-venv-95fda64d
helper=/workspace/CostFlow-Recovery-bootstrap-b824b9f5a67e.py
commit=95fda64de9e06ddd31be23edcf09319dee42740a
tree=b95947a2c40e6131159b4c882e0fb7982ac72009
helper_source_commit=ce15e7364e4fd615b47489dc493a2904af02d3f9
helper_source_tree=88ca2d9e34e58d925407146f7457c4a6c685a3ce
expected_helper=b824b9f5a67e688dff2fce663e396f250dddeb7c3c1ea67916583f10bc5b5b1d
command -v git >/dev/null || fail GitMissing
command -v sha256sum >/dev/null || fail Sha256ToolMissing
[ ! -L "$checkout" ] || fail CheckoutSymlinkRefused
stage=source_checkout
if [ ! -e "$checkout" ]; then
  git clone --no-checkout --no-tags --depth 1 --single-branch \
    --branch cloud/cloud-chain-integration-20261002 \
    https://github.com/justintanghx/CostFlow.git "$checkout" >/dev/null 2>&1 || fail CloneFailed
  git -C "$checkout" fetch --no-tags --depth 1 origin "$commit" >/dev/null 2>&1 || fail PinFetchFailed
  git -C "$checkout" checkout --detach "$commit" >/dev/null 2>&1 || fail PinCheckoutFailed
fi
stage=source_identity
[ -d "$checkout" ] || fail CheckoutNotDirectory
actual_root=$(git -C "$checkout" rev-parse --show-toplevel 2>/dev/null) || fail SourceRootProbeFailed
[ "$actual_root" = "$checkout" ] || fail SourceRootMismatch
actual_head=$(git -C "$checkout" rev-parse HEAD 2>/dev/null) || fail SourceHeadProbeFailed
[ "$actual_head" = "$commit" ] || fail SourceCommitMismatch
actual_tree=$(git -C "$checkout" rev-parse 'HEAD^{tree}' 2>/dev/null) || fail SourceTreeProbeFailed
[ "$actual_tree" = "$tree" ] || fail SourceTreeMismatch
actual_branch=$(git -C "$checkout" branch --show-current 2>/dev/null) || fail SourceBranchProbeFailed
[ -z "$actual_branch" ] || fail DetachedSourceRequired
actual_status=$(git -C "$checkout" status --porcelain --untracked-files=all 2>/dev/null) || fail SourceStatusProbeFailed
[ -z "$actual_status" ] || fail PreparedCheckoutDirty
stage=python_provisioning
bootstrap_python=/workspace/.python/cpython-3.13.7-linux-x86_64-gnu/bin/python
if [ ! -x "$bootstrap_python" ]; then
  command -v uv >/dev/null || fail ApprovedUvMissing
  export UV_CACHE_DIR=/workspace/.cache/uv
  export UV_PYTHON_INSTALL_DIR=/workspace/.python
  export UV_PYTHON_BIN_DIR=/workspace/.local/bin
  uv python install 3.13.7 >/dev/null 2>&1 || fail ApprovedPythonProvisionFailed
fi
[ -x "$bootstrap_python" ] || fail ApprovedPythonPathMissing
actual_python=$("$bootstrap_python" -I -B -c 'import platform; print(platform.python_version())') || fail PythonProbeFailed
[ "$actual_python" = 3.13.7 ] || fail PythonVersionMismatch
stage=helper_delivery
[ ! -L "$helper" ] || fail HelperSymlinkRefused
if [ ! -e "$helper" ]; then
  git -C "$checkout" fetch --no-tags --depth 1 origin "$helper_source_commit" >/dev/null 2>&1 || fail HelperSourceFetchFailed
  actual_helper_tree=$(git -C "$checkout" rev-parse "$helper_source_commit^{tree}" 2>/dev/null) || fail HelperSourceTreeProbeFailed
  [ "$actual_helper_tree" = "$helper_source_tree" ] || fail HelperSourceTreeMismatch
  "$bootstrap_python" -I -B - "$checkout" "$helper" "$helper_source_commit" "$expected_helper" <<'COSTFLOW_STAGE_EXACT_HELPER'
import hashlib, pathlib, subprocess, sys
try:
    checkout, target = map(pathlib.Path, sys.argv[1:3])
    source_commit, expected = sys.argv[3:]
    source = subprocess.run(
        ['git', '-C', str(checkout), 'show', source_commit + ':scripts/cloud_environment_bootstrap.py'],
        check=True, capture_output=True, timeout=30,
    ).stdout
    if hashlib.sha256(source).hexdigest() != expected or target.is_symlink():
        raise ValueError('integrity')
    with target.open('xb') as stream:
        stream.write(source)
except Exception:
    print('CostFlow bootstrap blocked: stage=helper_delivery error=HelperIntegrityOrDeliveryFailed', file=sys.stderr)
    raise SystemExit(1)
COSTFLOW_STAGE_EXACT_HELPER
fi
[ -f "$helper" ] || fail HelperNotFile
actual_helper=$(sha256sum -- "$helper") || fail HelperHashReadFailed
[ "${actual_helper%% *}" = "$expected_helper" ] || fail HelperHashMismatch
stage=pinned_prepare
cd "$checkout" || fail CheckoutCwdFailed
binding=(--commit "$commit" --tree "$tree" --checkout "$checkout" --venv "$venv")
"$bootstrap_python" -I -B "$helper" prepare "${binding[@]}" --allow-locked-install
"$venv/bin/python" -I -B "$helper" verify "${binding[@]}"
"$venv/bin/python" -I -B scripts/cloud_dev.py doctor
