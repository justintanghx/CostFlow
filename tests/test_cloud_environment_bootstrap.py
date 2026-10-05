"""Source/installation boundaries; real fresh-checkout validation is separate."""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from scripts import cloud_environment_bootstrap as tool

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def source(tmp_path, monkeypatch):
    target = tmp_path / "checkout"
    target.mkdir()
    for name in (
        *tool.LOCK_INPUTS,
        "requirements/cloud-locks.json",
        ".python-version",
        *tool.REQUIRED_HELPERS,
    ):
        file = target / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes((ROOT / name).read_bytes())
    outputs = {
        ("rev-parse", "--show-toplevel"): str(target),
        ("rev-parse", "HEAD"): tool.COMMIT,
        ("rev-parse", "HEAD^{tree}"): tool.TREE,
        ("status", "--porcelain", "--untracked-files=all"): "",
        ("branch", "--show-current"): "",
    }
    calls = []

    def run(arguments, **kwargs):
        assert arguments[0] == "git", "Source verification must not run setup/runtime"
        calls.append(arguments)
        return outputs[tuple(arguments[1:])]

    monkeypatch.setattr(tool, "run", run)
    return target, outputs, calls


def test_default_plan_has_no_processes_or_installation(monkeypatch, capsys):
    monkeypatch.setattr(tool, "run", lambda *_a, **_kw: pytest.fail("Plan ran a process"))
    assert tool.main([]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["source"]["commit"] == tool.COMMIT
    assert result["network_calls"] == 0 and result["settings_published"] is False


@pytest.mark.parametrize(
    "key,value,error",
    [
        (("rev-parse", "HEAD"), "a32b1b99c91da55323f38f2711ade2e0c3400616", "SourceCommitMismatch"),
        (("rev-parse", "HEAD^{tree}"), "0" * 40, "SourceTreeMismatch"),
        (
            ("status", "--porcelain", "--untracked-files=all"),
            " M user-file",
            "PreparedCheckoutDirty",
        ),
        (("rev-parse", "--show-toplevel"), "/workspace", "CheckoutRootMismatch"),
    ],
)
def test_wrong_source_refused_before_runtime(source, key, value, error):
    target, outputs, _calls = source
    outputs[key] = value
    with pytest.raises(tool.BootstrapError, match=f"^{error}$"):
        tool.check_source(target)


def test_verified_source_retains_detached_identity(source):
    target, _outputs, _calls = source
    result = tool.check_source(target)
    assert result["branch"] == "detached" and result["git_status"] == ""


@pytest.mark.parametrize("name", list(tool.LOCK_HASHES))
def test_pinned_lock_changes_refused_even_if_git_probe_says_clean(source, name):
    target, _outputs, _calls = source
    with (target / name).open("ab") as output:
        output.write(b"\n# changed")
    with pytest.raises(tool.BootstrapError, match="^PinnedLockDrift$"):
        tool.check_source(target)


def test_input_drift_and_missing_published_helper_refused(source):
    target, _outputs, _calls = source
    (target / "requirements.txt").write_text("changed")
    with pytest.raises(tool.BootstrapError, match="^LockInputDrift$"):
        tool.check_source(target)
    (target / "requirements.txt").write_bytes((ROOT / "requirements.txt").read_bytes())
    (target / tool.REQUIRED_HELPERS[0]).unlink()
    with pytest.raises(tool.BootstrapError, match="^PublishedHelpersMissing$"):
        tool.check_source(target)


def test_wrong_task_cwd_cannot_pass_by_pointing_at_another_checkout(source, monkeypatch):
    target, _outputs, calls = source
    monkeypatch.chdir(target.parent)
    with pytest.raises(tool.BootstrapError, match="^TaskCwdMismatch$"):
        tool.verify(target, target.parent / "venv")
    assert calls == []


def test_symlink_and_outside_workspace_paths_refused(tmp_path):
    link = tmp_path / "alias"
    link.symlink_to(tmp_path, target_is_directory=True)
    for path in (link / "checkout", Path("/usr/local/checkout")):
        with pytest.raises(tool.BootstrapError):
            tool.checked_path(path)


@pytest.mark.parametrize(
    "changes,error",
    [
        ({"python_version": "3.13.6"}, "PythonIdentityMismatch"),
        ({"prefix": "/usr"}, "PythonIdentityMismatch"),
        ({"active_locked_requirements": 0}, "LockedRuntimeMismatch"),
        ({"lock_mismatches": 1}, "LockedRuntimeMismatch"),
        ({"optional_tencent_sdk_in_application_venv": True}, "OptionalSDKMustRemainIsolated"),
    ],
)
def test_incompatible_existing_venv_never_installed_over(tmp_path, monkeypatch, changes, error):
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python").write_text("synthetic executable placeholder")
    result = dict(
        python_version=tool.PYTHON_VERSION,
        prefix=str(venv),
        active_locked_requirements=113,
        lock_mismatches=0,
        optional_tencent_sdk_in_application_venv=False,
    )
    result.update(changes)
    calls = []
    monkeypatch.setattr(
        tool, "run", lambda arguments, **_kw: calls.append(arguments) or json.dumps(result)
    )
    with pytest.raises(tool.BootstrapError, match=f"^{error}$"):
        tool.check_runtime(tmp_path / "checkout", venv)
    assert len(calls) == 1 and "install" not in calls[0]


def test_existing_stale_checkout_is_not_reset_or_overwritten(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    user_file = checkout / "user-file"
    user_file.write_text("preserve")

    def reject(_checkout, **_binding):
        raise tool.BootstrapError("SourceCommitMismatch", "source_identity")

    monkeypatch.setattr(tool, "check_source", reject)
    monkeypatch.setattr(
        tool, "run", lambda *_a, **_kw: pytest.fail("Stale checkout triggered a process")
    )
    with pytest.raises(tool.BootstrapError, match="^SourceCommitMismatch$"):
        tool.prepare(checkout, tmp_path / "venv", allow_locked_install=True)
    assert user_file.read_text() == "preserve"


def test_missing_venv_needs_explicit_install_approval(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.setattr(tool, "check_source", lambda _p, **_binding: {})
    monkeypatch.setattr(tool, "run", lambda *_a, **_kw: pytest.fail("Unapproved setup"))
    with pytest.raises(tool.BootstrapError, match="^LockedInstallApprovalRequired$"):
        tool.prepare(checkout, tmp_path / "missing-venv")


def test_checkout_venv_overlap_and_repository_nesting_refused(tmp_path):
    with pytest.raises(tool.BootstrapError, match="^CheckoutVenvOverlap$"):
        tool.prepare(tmp_path / "target", tmp_path / "target/venv")
    with pytest.raises(tool.BootstrapError, match="^CheckoutInsideRepository$"):
        tool.prepare(ROOT / "nested-prepared-checkout", tmp_path / "venv")
    assert not (ROOT / "nested-prepared-checkout").exists()


def test_prepare_only_flags_and_invalid_arguments_are_sanitized(capsys):
    for args in (["verify", "--allow-locked-install"], ["--token", "SYNTHETIC_SECRET"]):
        assert tool.main(args) == 1
        output = capsys.readouterr()
        assert "SYNTHETIC_SECRET" not in output.out + output.err


def test_subprocess_failure_diagnostics_do_not_leak(monkeypatch, capsys):
    def failing(*_a, **_kw):
        raise subprocess.CalledProcessError(
            1, ["git"], output="SYNTHETIC_SECRET", stderr="SYNTHETIC_SECRET"
        )

    monkeypatch.setattr(tool.subprocess, "run", failing)
    assert tool.main(["verify", "--checkout", str(Path.cwd()), "--venv", str(tool.VENV),
                      "--commit", tool.COMMIT, "--tree", tool.TREE]) == 1
    output = capsys.readouterr().out
    assert "SYNTHETIC_SECRET" not in output
    assert json.loads(output)["error"] == "CommandFailed"


def test_review_settings_bind_exact_standalone_script_and_source():
    settings = json.loads(
        (ROOT / "docs/cloud_environment_installation_settings.candidate.json").read_text()
    )
    assert settings["source"]["commit"] == tool.COMMIT
    assert settings["source"]["tree"] == tool.TREE
    assert settings["workspace_directory"] == str(tool.CHECKOUT)
    assert settings["venv_directory"] == str(tool.VENV)
    assert (
        settings["standalone_script"]["sha256"]
        == hashlib.sha256(Path(tool.__file__).read_bytes()).hexdigest()
    )
    assert settings["publication_status"] == "owner_review_only_not_installed"
    assert settings["optional_sdk"]["install_in_application_venv"] is False


def test_managed_empty_marker_allowed_but_repository_worktree_markers_refused(tmp_path):
    marker = tmp_path / ".git"
    marker.mkdir()
    assert tool.repository_marker(marker) is False
    (marker / "HEAD").write_text("ref: refs/heads/main\n")
    assert tool.repository_marker(marker) is True
    worktree_marker = tmp_path / "worktree.git"
    worktree_marker.write_text("gitdir: /synthetic/metadata\n")
    assert tool.repository_marker(worktree_marker) is True
    linked_marker = tmp_path / "linked.git"
    linked_marker.symlink_to(marker)
    assert tool.repository_marker(linked_marker) is True


def test_missing_lock_reports_actual_stage(source):
    target, _outputs, _calls = source
    (target / "requirements/cloud-dev.lock").unlink()
    with pytest.raises(tool.BootstrapError, match="^SourceLockReadInvalid$") as error:
        tool.check_source(target)
    assert error.value.stage == "source_locks"


@pytest.mark.parametrize("probe", [{}, [], {"prefix": "SYNTHETIC_SECRET"}])
def test_incomplete_runtime_probe_reports_actual_stage(tmp_path, monkeypatch, probe):
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python").write_text("synthetic placeholder")
    monkeypatch.setattr(tool, "run", lambda *_a, **_kw: json.dumps(probe))
    with pytest.raises(tool.BootstrapError, match="^RuntimeProbeInvalid$") as error:
        tool.check_runtime(tmp_path / "checkout", venv)
    assert error.value.stage == "runtime"


def test_named_branch_is_not_a_detached_source(source):
    target, outputs, _calls = source
    outputs[("branch", "--show-current")] = "main"
    with pytest.raises(tool.BootstrapError, match="^DetachedSourceRequired$"):
        tool.check_source(target)


def test_explicit_source_pin_is_used_without_modifying_helper(source):
    target, outputs, _calls = source
    commit, tree = "a" * 40, "b" * 40
    outputs[("rev-parse", "HEAD")] = commit
    outputs[("rev-parse", "HEAD^{tree}")] = tree
    result = tool.check_source(target, commit=commit, tree=tree)
    assert result["commit"] == commit and result["tree"] == tree
    assert tool.COMMIT != commit and tool.TREE != tree


@pytest.mark.parametrize("mode", ["prepare", "verify", "render-settings"])
@pytest.mark.parametrize("missing", ["commit", "tree", "checkout", "venv"])
def test_execution_never_falls_back_to_implicit_pins_or_old_paths(monkeypatch, capsys, mode, missing):
    monkeypatch.setattr(tool, "run", lambda *_a, **_kw: pytest.fail("Unbound command ran"))
    values = {"commit": tool.COMMIT, "tree": tool.TREE,
              "checkout": str(tool.CHECKOUT), "venv": str(tool.VENV)}
    args = [mode]
    for key, value in values.items():
        if key != missing:
            args.extend(["--" + key, value])
    assert tool.main(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["error"] == ("ExplicitFullSourcePinRequired" if missing in {"commit", "tree"}
                               else "ExplicitTaskPathsRequired")


@pytest.mark.parametrize("commit,tree", [("main", "b" * 40), ("A" * 40, "b" * 40),
                                        ("a" * 40, "SYNTHETIC_SECRET"), (None, "b" * 40)])
def test_unqualified_source_pins_fail_before_source_access(commit, tree, monkeypatch):
    monkeypatch.setattr(tool, "run", lambda *_a, **_kw: pytest.fail("Bad pin ran Git"))
    with pytest.raises(tool.BootstrapError, match="^ExplicitFullSourcePinRequired$"):
        tool.check_source(tool.CHECKOUT, commit=commit, tree=tree)


def test_pair_renderer_binds_both_settings_and_requires_clean_definition(monkeypatch, tmp_path):
    commit, tree = "a" * 40, "b" * 40
    outputs = {("git", "rev-parse", "HEAD"): commit,
               ("git", "rev-parse", "HEAD^{tree}"): tree,
               ("git", "status", "--porcelain", "--untracked-files=all"): ""}
    monkeypatch.setattr(tool, "run", lambda args, **_kw: outputs[tuple(args)])
    pair = tool.render_settings(tool.CHECKOUT, tool.VENV, commit=tool.COMMIT, tree=tool.TREE,
                                helper_source_commit=commit, helper_source_tree=tree)
    for field in ("install_script", "start_skill"):
        assert tool.COMMIT in pair[field] and tool.TREE in pair[field]
        assert str(tool.CHECKOUT) in pair[field] and str(tool.VENV) in pair[field]
        assert pair["helper_sha256"] in pair[field] and "@COSTFLOW_" not in pair[field]
        assert pair[field + "_sha256"] == hashlib.sha256(pair[field].encode()).hexdigest()
    script = tmp_path / "install.sh"
    script.write_text(pair["install_script"])
    subprocess.run(["bash", "-n", str(script)], check=True)
    assert "source.decode().replace" not in pair["install_script"]
    outputs[("git", "status", "--porcelain", "--untracked-files=all")] = " M owner-file"
    with pytest.raises(tool.BootstrapError, match="^DefinitionDirty$"):
        tool.render_settings(tool.CHECKOUT, tool.VENV, commit=tool.COMMIT, tree=tool.TREE,
                             helper_source_commit=commit, helper_source_tree=tree)


def _explicit_task_start(paths):
    text = (ROOT / "docs/cloud-environment/task-start-95fda64d-20261005/Start.md").read_text()
    blocks = re.findall(r"```bash\n(.*?)\n```", text, re.S)
    assert len(blocks) == 1
    script = blocks[0]
    for original, replacement in zip(
            [str(tool.CHECKOUT), str(tool.VENV),
             "/workspace/CostFlow-Recovery-bootstrap-b824b9f5a67e.py"], paths, strict=True):
        script = script.replace(original, str(replacement))
    return script


@pytest.mark.skipif(os.name == "nt", reason="Explicit startup profile uses Linux /workspace paths and raw LF blobs")
def test_explicit_task_start_retains_original_install_and_helper_bindings():
    archive = ROOT / "docs/cloud-environment/validated-95fda64d-20261005"
    assert hashlib.sha256((archive / "Install.sh").read_bytes()).hexdigest() == (
        "14b74e11dc39b66305f2563fef3159d27b3d92fc67bbf5e2a4b4943aa1ac42e6")
    assert hashlib.sha256((archive / "Start.md").read_bytes()).hexdigest() == (
        "6fbe0bee996097a057eddd3bc243bf34815ba94e81a2f7b466c7c85b57efb668")
    script = _explicit_task_start([tool.CHECKOUT, tool.VENV,
                                 Path("/workspace/CostFlow-Recovery-bootstrap-b824b9f5a67e.py")])
    assert "74ba3e166dfc19c18bacaf181fc160ddd8bbb912" in script
    assert hashlib.sha256(Path(tool.__file__).read_bytes()).hexdigest() in script
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)


@pytest.mark.parametrize("present", [0, 1, 2])
@pytest.mark.parametrize("symlink", [False, True])
@pytest.mark.skipif(os.name == "nt", reason="Explicit startup profile executes Linux /workspace paths")
def test_explicit_task_start_preserves_partial_and_dangling_paths(tmp_path, present, symlink):
    paths = [tmp_path / "checkout", tmp_path / "venv", tmp_path / "helper.py"]
    if symlink:
        paths[present].symlink_to(tmp_path / "absent-target")
    else:
        paths[present].write_bytes(b"preserve existing owner bytes")
    result = subprocess.run(["bash"], input=_explicit_task_start(paths), text=True,
                            capture_output=True, cwd=tmp_path)
    assert result.returncode == 1
    assert ("DedicatedPathSymlinkRefused" if symlink else "ExistingPartialState") in result.stderr
    assert "initialized_in_task" not in result.stdout
    assert paths[present].is_symlink() if symlink else (
        paths[present].read_bytes() == b"preserve existing owner bytes")
    assert all(not path.exists() and not path.is_symlink()
               for index, path in enumerate(paths) if index != present)


@pytest.mark.parametrize("failure", ["helper-drift", "missing-python"])
@pytest.mark.skipif(os.name == "nt", reason="Explicit startup profile executes Linux /workspace paths")
def test_explicit_task_start_never_repairs_complete_invalid_state(tmp_path, failure):
    checkout, venv, helper = tmp_path / "checkout", tmp_path / "venv", tmp_path / "helper.py"
    checkout.mkdir()
    venv.mkdir()
    helper.write_bytes(b"preserve wrong helper" if failure == "helper-drift"
                       else Path(tool.__file__).read_bytes())
    before = helper.read_bytes()
    if failure == "helper-drift":
        (venv / "bin").mkdir()
        python = venv / "bin/python"
        python.write_text("#!/usr/bin/env bash\nexit 93\n")
        python.chmod(0o700)
    result = subprocess.run(["bash"], input=_explicit_task_start([checkout, venv, helper]),
                            text=True, capture_output=True, cwd=tmp_path)
    assert result.returncode == 1
    assert ("HelperHashMismatch" if failure == "helper-drift" else "DedicatedPythonMissing") in result.stderr
    assert "result=passed" not in result.stdout and "initialized_in_task" not in result.stdout
    assert helper.read_bytes() == before
    assert not list(checkout.iterdir())


@pytest.mark.skipif(os.name == "nt", reason="Explicit startup profile executes Linux /workspace paths")
def test_explicit_task_start_refuses_changed_install_before_execution(tmp_path):
    paths = [tmp_path / "checkout", tmp_path / "venv", tmp_path / "helper.py"]
    tools = tmp_path / "tools"
    tools.mkdir()
    git = tools / "git"
    git.write_text('''#!/usr/bin/env bash
set -euo pipefail
case "$1" in
  init) exit 0 ;;
  -C)
    case "$3" in
      fetch) exit 0 ;;
      show) printf '#!/usr/bin/env bash\\nexit 93\\n' ;;
      *) exit 92 ;;
    esac ;;
  *) exit 92 ;;
esac
''')
    git.chmod(0o700)
    result = subprocess.run(["bash"], input=_explicit_task_start(paths), text=True,
                            capture_output=True, cwd=tmp_path,
                            env=dict(os.environ, PATH=str(tools) + os.pathsep + os.environ["PATH"]))
    assert result.returncode == 1 and "InstallHashMismatch" in result.stderr
    assert "result=passed" not in result.stdout
    assert all(not path.exists() for path in paths)
