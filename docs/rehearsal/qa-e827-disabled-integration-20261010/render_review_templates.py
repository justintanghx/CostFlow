"""Render disabled review artifacts; never install, dispatch, mint or mutate Git."""

import base64
import hashlib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
CONTROLLER = Path("/workspace/CostFlow-CI-integration-20261008")
code = (ROOT / "exact_run_delivery.py").read_bytes()
code_sha = hashlib.sha256(code).hexdigest()
code_b64 = base64.b64encode(code).decode()
admission = (CONTROLLER / "scripts/cloud_shipping_admission.py").read_bytes()
admission_sha = hashlib.sha256(admission).hexdigest()
admission_b64 = base64.b64encode(admission).decode()

bootstrap = f'''import base64, hashlib, os
from pathlib import Path
raw = base64.b64decode("{code_b64}", validate=True)
assert hashlib.sha256(raw).hexdigest() == "{code_sha}", "Bridge code hash"
root = Path(os.environ.get("RUNNER_TEMP", ""))
assert root.is_absolute() and ".." not in root.parts
assert not any(p.is_symlink() or p.is_junction() for p in (root, *root.parents))
path = root / "costflow-exact-run-bridge.py"
with path.open("xb") as stream:
    stream.write(raw)
'''

owner_bootstrap = (
    bootstrap
    + """inputs = {
    "owner-authorization.json": os.environ.get("OWNER_AUTHORIZATION_JSON", ""),
    "qa-approval.json": os.environ.get("QA_APPROVAL_JSON", ""),
    "outer-approval.json": os.environ.get("OUTER_APPROVAL_JSON", ""),
}
assert sum(len(v.encode("utf-8")) for v in inputs.values()) <= 60000, "Owner input bound"
assert all(0 < len(v.encode("utf-8")) <= 65536 for v in inputs.values()), "Owner input missing"
assert hashlib.sha256(inputs["owner-authorization.json"].encode("utf-8")).hexdigest() == os.environ.get("OWNER_AUTHORIZATION_SHA256"), "External owner hash"
target = root / "costflow-qa-exact-run-owner"
target.mkdir()
for name, text in inputs.items():
    with (target / name).open("xb") as stream:
        stream.write(text.encode("utf-8"))
"""
)

receiver_bootstrap = (
    bootstrap
    + """raw_pin = os.environ.get("ISSUER_PIN_JSON", "").encode("utf-8")
assert 0 < len(raw_pin) <= 65536 and hashlib.sha256(raw_pin).hexdigest() == os.environ.get("ISSUER_PIN_SHA256"), "Independent issuer pin"
target = root / "costflow-qa-exact-run-receiver"
target.mkdir()
with (target / "issuer-pin.json").open("xb") as stream:
    stream.write(raw_pin)
"""
)

issuer = {
    "name": "Disabled exact-run approval qualification bridge",
    "run-name": "costflow-qa-exact-run-${{ inputs.qa_run_id }}-attempt1-${{ inputs.owner_authorization_sha256 }}",
    "on": {
        "workflow_dispatch": {
            "inputs": {
                name: {"required": True, "type": "string"}
                for name in (
                    "qa_run_id",
                    "owner_authorization_json",
                    "owner_authorization_sha256",
                    "qa_approval_json",
                    "outer_approval_json",
                    "resource_admission_json",
                    "resource_admission_sha256",
                )
            }
        }
    },
    "permissions": {},
    "jobs": {
        "exact_run_approvals": {
            "if": False,
            "runs-on": "ubuntu-24.04",
            "timeout-minutes": 1,
            "permissions": {"actions": "read"},
            "steps": [
                {
                    "name": "Independent qualification installation and owner grants remain unapproved",
                    "shell": "bash",
                    "run": "exit 1 # Separate installation, zero-overage admission and exact-run owner consent required.",
                },
                {
                    "name": "Unchanged credential-free resource admission, policy pending",
                    "shell": "python",
                    "env": {
                        "COSTFLOW_ADMISSION_POLICY_JSON": "",
                        "RESOURCE_ADMISSION_JSON": "${{ inputs.resource_admission_json }}",
                        "RESOURCE_ADMISSION_SHA256": "${{ inputs.resource_admission_sha256 }}",
                    },
                    "run": f'import base64, hashlib\nraw = base64.b64decode("{admission_b64}", validate=True)\nassert hashlib.sha256(raw).hexdigest() == "{admission_sha}"\nexec(compile(raw, "<frozen-resource-admission>", "exec"), {{"__name__": "__main__"}})\n',
                },
                {
                    "uses": "actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803",
                    "with": {
                        "repository": "justintanghx/CostFlow",
                        "ref": "71a3d52c83fd0a7b42e6476c72949b80859b972e",
                        "path": "source",
                        "persist-credentials": False,
                        "token": "${{ secrets.COSTFLOW_FIXED_SOURCE_READ_TOKEN }}",
                    },
                },
                {
                    "uses": "actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1",
                    "with": {"python-version": "3.13.7"},
                },
                {
                    "name": "Preserve external owner authorization and both exact input bodies",
                    "shell": "python",
                    "env": {
                        "OWNER_AUTHORIZATION_JSON": "${{ inputs.owner_authorization_json }}",
                        "OWNER_AUTHORIZATION_SHA256": "${{ inputs.owner_authorization_sha256 }}",
                        "QA_APPROVAL_JSON": "${{ inputs.qa_approval_json }}",
                        "OUTER_APPROVAL_JSON": "${{ inputs.outer_approval_json }}",
                    },
                    "run": owner_bootstrap,
                },
                {
                    "name": "Verify exact owner run and emit the original externally approved bytes",
                    "shell": "python",
                    "env": {
                        "GITHUB_TOKEN": "${{ github.token }}",
                        "OWNER_AUTHORIZATION_SHA256": "${{ inputs.owner_authorization_sha256 }}",
                    },
                    "run": 'import os, subprocess, sys\nfrom pathlib import Path\nscript = Path(os.environ["RUNNER_TEMP"]) / "costflow-exact-run-bridge.py"\nroot = Path(os.environ["GITHUB_WORKSPACE"]) / "source"\nsubprocess.run([sys.executable, "-I", "-B", str(script), "issuer", "--controller-root", str(root), "--apply"], check=True)\n',
                },
                {
                    "uses": "actions/upload-artifact@b7c566a772e6b6bfb58ed0dc250532a479d7789f",
                    "with": {
                        "name": "costflow-qa-exact-run-approvals-${{ inputs.qa_run_id }}-attempt1",
                        "path": "${{ runner.temp }}/costflow-qa-exact-run-owner/packet/*.json",
                        "retention-days": 1,
                        "overwrite": False,
                        "if-no-files-found": "error",
                        "compression-level": 9,
                        "include-hidden-files": False,
                    },
                },
            ],
        }
    },
}

receiver = {
    "steps": [
        {
            "name": "Prepare the exact reviewed bridge outside the frozen controller",
            "if": False,
            "shell": "python",
            "env": {"ISSUER_PIN_JSON": "", "ISSUER_PIN_SHA256": ""},
            "run": receiver_bootstrap,
        },
        {
            "name": "Receive one independent exact-run approval pair inside the existing clock",
            "if": False,
            "shell": "pwsh",
            "env": {"GITHUB_TOKEN": "${{ github.token }}", "ISSUER_PIN_SHA256": ""},
            "run": "$ErrorActionPreference = 'Stop'\n$script = Join-Path $env:RUNNER_TEMP 'costflow-exact-run-bridge.py'\n$source = Join-Path $env:GITHUB_WORKSPACE 'source'\n& $env:QA_PYTHON -I -B $script receiver --controller-root $source --apply\nif ($LASTEXITCODE -ne 0) { throw 'Exact-run approval delivery failed; no continuation' }\n",
        },
        {
            "name": "Original independent-delivery stop remains",
            "shell": "pwsh",
            "run": "throw 'Independent owner approval delivery qualification and installation remain unapproved'\n",
        },
    ]
}

challenge_clock = {
    "steps": [
        {
            "name": "Retain original challenge clock BEFORE existing challenge creation/upload",
            "if": False,
            "shell": "pwsh",
            "run": "$ErrorActionPreference = 'Stop'\nif ($env:COSTFLOW_QA_CHALLENGE_STARTED_UTC) { throw 'Original challenge clock already retained' }\n\"COSTFLOW_QA_CHALLENGE_STARTED_UTC=$([DateTimeOffset]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.ffffffZ'))\" >> $env:GITHUB_ENV\n",
        }
    ],
}

(ROOT / "cloud-qa-exact-run-approval-owner.disabled.yml").write_text(
    "# Review-only single-job issuer. No claim writer, signing secret or activated authority.\n"
    "# Queue, admission, checkout, setup, approval and upload must all fit the original QA challenge's 60 seconds.\n"
    + yaml.safe_dump(issuer, sort_keys=False, width=1000000),
    encoding="utf-8",
)
(ROOT / "qa-exact-run-receiver.disabled.steps.yml").write_text(
    "# Review fragment; 96017e60 source was not supplied, so no exact-base patch applicability is claimed.\n"
    "# Future integration is immediately after challenge upload and before existing acquisition.\n"
    "# Requires the separately reviewed clock step BEFORE existing challenge creation/upload; never recapture here.\n"
    "# Preserve the QA job literal false, actions:read, original clock/budget and native gates.\n"
    + yaml.safe_dump(receiver, sort_keys=False, width=1000000),
    encoding="utf-8",
)
(ROOT / "qa-exact-run-challenge-clock.disabled.steps.yml").write_text(
    "# Review fragment: insert immediately BEFORE existing challenge creation/upload, not at receiver entry.\n"
    "# This conservative local clock only bounds I/O and grants no consent; authenticate artifact ordering later.\n"
    + yaml.safe_dump(challenge_clock, sort_keys=False, width=1000000),
    encoding="utf-8",
)
print("Rendered disabled review templates; code SHA-256 " + code_sha)
