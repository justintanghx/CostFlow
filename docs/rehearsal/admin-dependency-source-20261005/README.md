# Admin dependency-source portability, offline candidate

The previous Admin Dockerfile forced every builder to the Tsinghua index with
`-i`, overriding pip's ordinary configuration. Moving between environments
therefore required editing source even though dependency versions were unchanged.
The minimal candidate replaces that fixed CLI source with build-time
`ARG PIP_INDEX_URL=https://pypi.org/simple` and the ordinary
`python -m pip install --no-cache-dir -r requirements.txt` command. Pip reads that
environment variable; the argument is not persisted as a runtime ENV.
The [official pip options](https://pip.pypa.io/en/stable/cli/pip_install/)
document this default and configuration mechanism.

An override must name an already approved credential-free index. Credentials
must never enter this argument, source, image history or logs; Docker documents
that [ARG can remain in history/provenance](https://docs.docker.com/build/building/variables/).
Authenticated package access requires an approved builder's
[secret mount](https://docs.docker.com/build/building/secrets/), rather than ARG.
No credential or authenticated source was introduced. An existing approved
offline package set could use `--no-index --find-links`, once complete/platform-
matching packages are actually made available inside the builder. No such
Admin/Python3.12 cache has been selected or verified in this task.

Four direct pins and requirements bytes are unchanged:
FastAPI0.115.6, uvicorn[standard]0.34.0, httpx0.28.1 and Pydantic2.10.4;
requirements SHA-256 remains
`9dfee7d27d7dfe892158abb5f1bb793151559e20a3b10edc5a641b4a85e269cd`.
The base image tag and transitive dependency locking remain unchanged. This
candidate does not attest reproducible image/package contents or deployment.

## Offline evidence and inert-reference binding

Base source was clean `be931ecfa0ce0bf0f67017d332d2d301544daeb6`, tree
`153517438950054516185102e163456b8ca9f660`, on independent
`prep/admin-dependency-source-20261005`. Only the Dockerfile, its README and one
canonical artifact hash changed before checks. No application/runtime source,
production input, gate flag or workflow was changed.

- The installed pip25.2 parser selected official PyPI and an explicit
  `approved-source.invalid` placeholder override, with socket connections
  forbidden. No extra index or trusted-host was active.
- Existing Python3.13.7 `pip --isolated install --dry-run --no-index
  --disable-pip-version-check --no-cache-dir` returned0 with an empty install
  plan. No network/download/install or venv mutation occurred. This is the
  native installed-dependency lane, not a fresh Python3.12 image/cache build.
- Before updating the one Dockerfile hash, the canonical validator rejected
  `artifact_changed`. After the exact hash refresh it returned a valid inert
  definition, `ready=false execution_supported=false production_parity=unverified`.
  JSON comparison proves no other reference field changed.
- Focused reference tests: **124 passed,6 skipped,0 failures/errors**,3.65s.
  The six native Compose opt-in cases were not selected; their skips remain
  unexecuted/unqualified and are unrelated to index parameterization. No full
  stack or full product gate was rerun.

[validation.json](validation.json) binds source/raw/JUnit hashes, commands,
parser/solver results and all skipped nodes. Private0700/0600 evidence expires
2026-10-12. Current Dockerfile SHA-256 is
`57525b19ae5249b2527b9988269e44b8462d950b5d5b27870528214b2f11487c`.
Any older staging resolution bound to the prior canonical reference still
requires fresh review/rebinding; refreshing source metadata grants no execution.

## What the403 establishes and the supported owner process

The retained build log establishes a proxy HTTPS CONNECT403 for index host
`pypi.tuna.tsinghua.edu.cn`, planned path category`/simple/fastapi/`, while trying
`fastapi==0.115.6`. CONNECT was refused before an origin response. This was not
an origin HTTP403 or a tool approval-review rejection. It does not establish
that the package/version is missing, or identify a particular host allowlist,
authorization, tenant or proxy rule. Policy configuration, response headers/body
and proxy-side reason logs were not available. The old single pip invocation
logged five automatic retry warnings; no operator retry or new probe/build has
occurred after the known denial.

[Official Cloud Environment documentation](https://learn.chatgpt.com/docs/environments/cloud-environments)
describes saved domain controls and applicable organization Agent Security
requirements. An authorized owner can review/edit allowed domains; an
organization administrator reviews governing restrictions. The documented
Package managers preset includes `pypi.org` and `files.pythonhosted.org`.
The actual current preset/allowlist was not read, so its relationship to this403
is an inference, not an established cause. The documented setup/save/publish/
fresh-task process is available to the owner; this task did not change network
settings, secrets or the saved e7 environment.

The coordinating owner decides whether any future build or network configuration
change is authorized. This delivery makes no new request to PyPI/Tsinghua, does
not execute the new Dockerfile or retry that403, and uses no mirror fallback, TLS bypass, new account,
key, paid resource, production action or CI activation. Online Admin image/process
qualification remains open.
