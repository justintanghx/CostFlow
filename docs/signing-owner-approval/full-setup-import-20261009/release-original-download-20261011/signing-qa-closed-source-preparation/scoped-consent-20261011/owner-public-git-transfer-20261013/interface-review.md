# Owner public Git delivery — integrated docs-only closed review

The original installation task transferred the complete Signing owner source at
1241e3a0d85fd937d9dcf4255c3b6ffed3810b41. This task independently recomputed
19670 bytes, SHA256 7161254f7b39177f9d2c3763edf1368247ccc6b753e19701f1f72948642a1e5e
and Git blob 690be60cc77db91f2386de96fbf7a30ae00a5cb0. Direct Signing readback
is not claimed. The earlier 404 acquisition blocker is resolved by that transfer.

`owner-public-git.closed.patch` is the complete original-to-candidate workflow
diff. `candidate/cloud-derived-package-owner.disabled.yml` is a complete workflow
stored under docs, not installed in `.github`. Only the public-tool transport
changes: remove its two artifact-specific job fields and guard conditions, pin
the exact existing public ZIP length/hash for every consumer, and replace its
download-artifact action with the six reviewed delivery steps. The original
product ROOT_RUN_ID, ROOT_ARTIFACT_ID and ROOT_ARTIFACT_SHA256 inputs, supervisor
environment and invocation remain exact. The whole original public/profile/
validate/time/supervisor/public-cleanup/completed-package suffix is byte-identical.

The helper reuses the existing QA Git I/O methods, fixed BBC source/ZIP pins and
original source-read secret. Its owner-only mode narrows the single transfer
deadline to the original preparation 60 seconds minus elapsed time. QA default 1170
is unchanged. There is no new HTTP implementation or approval body. All five staging/reconstruction steps use built-in pwsh. Inside each script the
call operator invokes the scalar OWNER_VERIFIED_PYTHON environment value from the
original steps.python.outputs.python-path, with -I -B -c and literal here-string
Python source; Git fetch retains that same output in a step-local binding. The original setup-python 3.13.7
step and source checkouts stay unchanged. Delivery is before original public
consumers and separately guarded private custody. Git provenance stays outside
the directory containing exactly public-tools.zip; no artifact/run identity is
fabricated. The original 20257 B supplier is not overwritten.

The job is still false. OWNER_CUSTODY_WIRING_ENABLED stays false; frozen resource
policy and public-root fields remain empty. Dispatch-only inputs, contents:read,
actions:read, job 22 minutes, original admission engine and all original approval
body/host/source/qualification/cleanup controls remain. No new repository variable
or permission is introduced. A future installed workflow identity must be matched
to a real owner approval; this candidate does not rewrite an existing profile.

Sixteen directed inert regressions passed. They cover original byte/AST
consumers, unchanged network I/O, actual emitted helper, full source/identity,
whole-workflow immutable product/private-scope controls, private environment
rejection before credentials, original preparation clock, exact profile bytes,
disabled-profile rejection, strict tool inventory and owned cleanup/drift.
Network/socket/subprocess/native execution is denied. The earlier fragment
indentation failure and its corrected 12-case result remain historical evidence;
the earlier 14-case integrated result is retained separately. The current
16-case result adds a source-backed runner command-resolution regression for
Python paths with and without spaces. The actual embedded Python is executed
under the same network/subprocess prohibition; PowerShell/native execution is not
qualified by these tests.

Timing tests establish fail-closed behavior, not Windows preparation-time
qualification. With 52 seconds already elapsed, a 6-second download finishes at 58;
an 8-second download exhausts the original 60 and rejects. Setup, admission,
checkouts, staging, acquisition and subsequent original materialize/public/validate
still share that window. No clock is reset or added. Actual Windows preparation
time, native trust and owner signing/install qualification remain untested.

The remaining decisions belong to the parent/owner: actual frozen resource-policy
and existing budget admission; permission for the original fixed public-tool root
and temporaryRoot; original approval identity and operational qualification;
private custody/signing and installation/elevation. Git transport requires only
the existing CostFlow fixed-source read secret's repository contents-read access;
actions:read remains required for the unchanged product Root artifact retrieval.
No new budget, credential, permission, registration, tag or activation is proposed.

The independent shell review rejected the prior workflow identity a5624b4d: a
quoted custom shell command reaches runner WhichUtil unchanged and cannot resolve.
The corrected candidate uses only built-in pwsh shell selectors. The first-space
split and literal command lookup were read from fixed official runner source
[ScriptHandlerHelpers](https://github.com/actions/runner/blob/5f0b3ddcc6ee9fe9441e00d55e85b94ea4aad798/src/Runner.Worker/Handlers/ScriptHandlerHelpers.cs)
and [ScriptHandler](https://github.com/actions/runner/blob/5f0b3ddcc6ee9fe9441e00d55e85b94ea4aad798/src/Runner.Worker/Handlers/ScriptHandler.cs).
Source hashes and the inert verification limits are in runner-shell-provenance.json.
No permission, budget, preparation-clock, original consumer or helper code changed
in this shell correction.

Archive status: the parent reports independent review of Library version1 found
no new concrete defect and confirmed the prior shell defect closed. A separate
local task is performing actual PowerShell validation; it is still in progress
and has not passed. Neither independent review nor simulated clock checks grant
Windows/native/signing/install qualification. No16-case rerun is needed for this
metadata-only archive. See archive-status.json for the reported provenance.

Current Windows identity correction supersedes the previously reviewed helper
83733f69 and workflow aabfe52b. The parent reports actual local PowerShell/Python
3.14 succeeded in four parts but failed fifth-step reconstruction; read-only
concatenation is not a pass. Target3.13.7 has the same ctime mapping discrepancy,
verified independently from exact CPython source. The two current owner readers
now use birthtime in the common Windows file key while retaining ctime in
same-method handle/path snapshots; POSIX retains its prior ctime key. Both
post-close path guards and all lengths/hashes/ownership/deadline controls remain.

Thirteen new directed Windows-metadata regressions passed, and16 existing
contracts passed after the correction. Actual old reader functions fail the two
positive regression scenarios as expected. These are inert Linux files with
injected Windows metadata, not actual Windows or target-runtime qualification.
The new correction is pending independent review and actual local validation.
The same QA supplier, two QA reconstruction steps and input_delivery.load_bridge
remain affected and unchanged; exact paths/hashes are listed in
windows-identity-analysis.json. No wider audit or QA repair was performed.
See windows-identity.logic.diff for the minimal readable helper/reconstruction
change; full encoded candidate/workflow hashes and patch are separately supplied.
