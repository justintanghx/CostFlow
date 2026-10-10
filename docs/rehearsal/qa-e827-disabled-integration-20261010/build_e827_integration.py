"""Prepare one disabled source integration; no installation or native execution."""

import difflib
import hashlib
import html
import json
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "integration-e827"
CONTROLLER = Path("/workspace/CostFlow-CI-integration-20261008")
PRIOR = Path("/workspace/costflow-qa-source-consolidation-20261010")
CAPSULE = Path("/workspace/costflow-qa-disabled-adaptation-20261010/capsule-source")
QA_PATH = ".github/workflows/cloud-signing-prepared.yml"
ISSUER_PATH = ".github/workflows/cloud-qa-exact-run-approval-owner.disabled.yml"
CODE_PATH = "scripts/qa/exact-run/exact_run_delivery.py"
PIN_PATH = "scripts/qa/exact-run/issuer-pin.disabled.json"
AUTH_PATH = "scripts/qa/exact-run/owner-delivery-authorization.disabled.json"
COMMIT = "71a3d52c83fd0a7b42e6476c72949b80859b972e"
TREE = "26914ff1c82be4893ae3a3f84feacd29c1faea7e"
BASE_COMMIT = "e82724131f0eb9372ae034b80e903b37741f8a62"
BASE_SHA = "60420f310742427f9307afe0d758fad8c75c3f8985429539e09e9a4ed2d4734c"
ACCEPTED_SHA = "d946c52a5a726374a67b617a90f1a6a390e4b9ca0d2c75d70062be83dc69618c"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def put(relative, raw):
    path = OUT / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(raw)
    return path


def encoded(value):
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def patch(cwd, path, check):
    args = ["git", "-C", str(cwd), "apply", "--whitespace=error-all"]
    if check:
        args.append("--check")
    args.append(str(path))
    result = subprocess.run(args, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr.decode()
    return {"argv": args, "exit_code": result.returncode, "stderr": result.stderr.decode()}


assert not OUT.exists(), "Preserve existing integration; no overwrite/reinitialization"
assert (
    subprocess.check_output(["git", "-C", str(CONTROLLER), "rev-parse", "HEAD"], text=True).strip()
    == COMMIT
)
assert (
    subprocess.check_output(
        ["git", "-C", str(CONTROLLER), "rev-parse", "HEAD^{tree}"], text=True
    ).strip()
    == TREE
)
assert not subprocess.check_output(["git", "-C", str(CONTROLLER), "status", "--porcelain=v1"])
raw_transport = (CAPSULE / "received-text.utf8").read_bytes()
assert sha(raw_transport) == "765d233a833e5eaeb3b4f6082ec3c93245b8fc0ed56e7dab92949ff9e537806f"
# The previously authorized single transport decode is independently hash verified.
base = html.unescape(raw_transport.decode()).encode()
assert len(base) == 19498 and sha(base) == BASE_SHA
put("source-e827/" + QA_PATH, base)
for name in ("capsule-provenance.json", "normalization-receipt.json"):
    put("provenance/" + name, (CAPSULE / name).read_bytes())
accepted_patch = (PRIOR / "reviewed-signing-qa-v10-disabled-review.patch").read_bytes()
assert sha(accepted_patch) == "cde2dd2eb0db2a1bee62c212ebfa80fab31f3543ce8a053e388191b4be3ba235"
prior_patch = put("patches/01-accepted-completed-package-winapp.patch", accepted_patch)
check_root = OUT / "patch-check"
put("patch-check/" + QA_PATH, base)
applications = [patch(check_root, prior_patch, True), patch(check_root, prior_patch, False)]
accepted = (check_root / QA_PATH).read_bytes()
assert sha(accepted) == ACCEPTED_SHA
assert (
    accepted
    == (
        CONTROLLER / "scripts/qa/completed-package/signing-completed-package.disabled.yml"
    ).read_bytes()
)
put("source-accepted/" + QA_PATH, accepted)

qa = yaml.safe_load(accepted)
job = qa["jobs"]["completed_package_qa"]
job["env"]["FROZEN_SOURCE_SHA"] = COMMIT
job["env"]["FROZEN_SOURCE_TREE"] = TREE
job["env"]["ISSUER_PIN_SHA256"] = ""
job["env"]["REVIEW_CONTROLLER_COMMIT"] = COMMIT
job["env"]["REVIEW_CONTROLLER_TREE"] = TREE
# Match the strict retained-clock format without changing the original clock origin.
job["steps"][0]["run"] = job["steps"][0]["run"].replace(
    "UtcNow.ToString('o')", "UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.ffffffZ')"
)
clock = yaml.safe_load((ROOT / "qa-exact-run-challenge-clock.disabled.steps.yml").read_text())[
    "steps"
][0]
clock.pop("if")  # The enclosing QA job remains literally false.
challenge_index = next(
    i
    for i, s in enumerate(job["steps"])
    if s.get("name") == "Read-only runtime challenge; no approval or trust mutation"
)
job["steps"].insert(challenge_index, clock)
receiver = yaml.safe_load((ROOT / "qa-exact-run-receiver.disabled.steps.yml").read_text())["steps"][
    :2
]
for step in receiver:
    step.pop("if")
receiver[0]["id"] = "bridge_prepare"
receiver[1]["id"] = "exact_run_delivery"
receiver[1]["if"] = "success() && steps.bridge_prepare.outcome == 'success'"
receiver[1]["continue-on-error"] = False
receiver[1]["run"] += "'delivered=true' >> $env:GITHUB_OUTPUT\n"
old_stop = next(
    i
    for i, s in enumerate(job["steps"])
    if s.get("name") == "Independent owner delivery remains uninstalled"
)
job["steps"][old_stop : old_stop + 1] = receiver
gate = "steps.exact_run_delivery.outcome == 'success' && steps.exact_run_delivery.outputs.delivered == 'true'"
for step in job["steps"]:
    name = step.get("name", "")
    if name == "Exact current-source immutable read phase":
        step["id"] = "acquire_inputs"
        step["if"] = "success() && " + gate
    elif name == "Existing completed-package intake and signed outer continuation":
        step["if"] = "success() && " + gate + " && steps.acquire_inputs.outcome == 'success'"
    elif step.get("id") == "safe_report":
        step["if"] = "always() && " + gate
    elif step.get("uses", "").startswith("actions/upload-artifact@") and "summary" in step.get(
        "with", {}
    ).get("name", ""):
        step["if"] = "always() && " + gate + " && steps.safe_report.outputs.upload == 'true'"
assert job["if"] is False
final_qa = (
    "# Disabled integrated review only; exact e827 workflow plus accepted completed-package/WinApp patch.\n"
    "# No live installation/activation; exact independent owner inputs and issuer pins remain pending.\n"
    + yaml.safe_dump(qa, sort_keys=False, width=1000000)
).encode()
issuer = (ROOT / "cloud-qa-exact-run-approval-owner.disabled.yml").read_bytes()
code = (ROOT / "exact_run_delivery.py").read_bytes()
assert sha(code) == "df9b790588ea32c33bf2695471e143d1cbc3a7143ff1df0618eb43f4068c6c8a"
issuer_pin = {
    "repository": "justintanghx/CostFlow-Signing",
    "commit": "",
    "ref": "",
    "workflow_path": ISSUER_PATH,
    "workflow_sha256": "",
    "job_name": "exact_run_approvals",
}
qa_pin = {**issuer_pin, "workflow_path": QA_PATH, "job_name": "completed_package_qa"}
pin = {
    "schema": "costflow.qa_exact_run_receiver_pin.v1",
    "controller_source": {"commit": COMMIT, "tree": TREE},
    "delivery_code_sha256": sha(code),
    "issuer_pin": issuer_pin,
    "qa_job_name": "completed_package_qa",
}
auth = {
    "schema": "costflow.qa_exact_run_delivery_authorization.v1",
    "delivery_approved": False,
    "qualification_bridge_only": True,
    "unattended_allowed": False,
    "signing_allowed": False,
    "production_allowed": False,
    "controller_source": pin["controller_source"],
    "delivery_code_sha256": sha(code),
    "issuer_pin": issuer_pin,
    "qa_pin": qa_pin,
    "qa_context": {
        "repository": "justintanghx/CostFlow-Signing",
        "event": "workflow_dispatch",
        "workflow_sha": "",
        "ref": "",
        "run_id": "",
        "actor": "",
        "triggering_actor": "",
        "attempt": 1,
        "account_sid": "",
    },
    "qa_job_started_utc": "",
    "challenge": {
        "artifact_id": 0,
        "archive_bytes": 0,
        "archive_sha256": "",
        "json_sha256": "",
        "created_utc": "",
    },
    "approval_hashes": {"qa": "", "outer": ""},
    "approved_utc": "",
    "expires_utc": "",
}
new_files = {
    QA_PATH: final_qa,
    ISSUER_PATH: issuer,
    CODE_PATH: code,
    PIN_PATH: encoded(pin),
    AUTH_PATH: encoded(auth),
}
diffs = []
for name, raw in new_files.items():
    old = accepted if name == QA_PATH else b""
    diffs.append(f"diff --git a/{name} b/{name}\n")
    if not old:
        diffs.append("new file mode 100644\n")
    diffs.extend(
        difflib.unified_diff(
            old.decode().splitlines(keepends=True),
            raw.decode().splitlines(keepends=True),
            fromfile="a/" + name if old else "/dev/null",
            tofile="b/" + name,
        )
    )
    put("Signing-review/" + name, raw)
bridge_patch = put("patches/02-exact-run-bridge-integration.patch", "".join(diffs).encode())
applications += [patch(check_root, bridge_patch, True), patch(check_root, bridge_patch, False)]
for name, raw in new_files.items():
    assert (check_root / name).read_bytes() == raw

# Preserve all immutable controller files and lock/tool inputs as an inspection archive.
# No .git, credentials or environment files are archived; CI still requires real Git checkout.
archive = OUT / "controller-source-71a3d52c.tar.gz"
subprocess.run(
    [
        "git",
        "-C",
        str(CONTROLLER),
        "archive",
        "--format=tar.gz",
        "--prefix=CostFlow-71a3d52c/",
        "--output=" + str(archive),
        COMMIT,
    ],
    check=True,
    timeout=30,
)
assert archive.stat().st_size < 55 * 1024 * 1024
manifest = {
    "status": "disabled_source_integration_only",
    "base": {
        "repository": "justintanghx/CostFlow-Signing",
        "commit": BASE_COMMIT,
        "workflow": QA_PATH,
        "bytes": len(base),
        "sha256": sha(base),
        "whole_signing_archive_received": False,
    },
    "accepted_workflow": {"bytes": len(accepted), "sha256": sha(accepted)},
    "controller": {
        "commit": COMMIT,
        "tree": TREE,
        "clean": True,
        "archive": archive.name,
        "archive_bytes": archive.stat().st_size,
        "archive_sha256": sha(archive.read_bytes()),
        "archive_is_inspection_only_not_git_checkout": True,
    },
    "bridge_code_sha256": sha(code),
    "integrated_files": {
        name: {"bytes": len(raw), "sha256": sha(raw)} for name, raw in new_files.items()
    },
    "cumulative_patch_applications": applications,
    "latest_signing_96017e60_applicability_claimed": False,
    "operational_approval_generated": False,
    "actions_run": False,
    "native_windows_acceptance": False,
}
put("actual-source-manifest.json", encoded(manifest))
print(
    json.dumps(
        {
            "integration": str(OUT),
            "qa_workflow_sha256": sha(final_qa),
            "issuer_workflow_sha256": sha(issuer),
            "controller_archive_bytes": archive.stat().st_size,
            "cumulative_apply_checks": "passed",
        }
    )
)
