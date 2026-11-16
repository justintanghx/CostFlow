"""Fail-closed production facade boundary; NOT an enabled release adapter.

Four callback entrypoints exist, but no production preflight can currently be
issued. Fixed publication/summary readers and protocol orchestration exist, but
isolated integration is verified. Production owner admission, independent
production reference and four public entrypoint qualification remain unverified.
Refuse BEFORE probe/staging/confirm.
No caller capability flag, callable injection, worker reference or scope rename
can disable the fixed unverified-integration check. Main is deliberately unchanged.

The reviewed bridge supplies the implemented wire protocol; this module
does not reimplement its wire framing, manufacture success dictionaries,
or promote an isolated exchange to production qualification.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from pathlib import Path

BRIDGE_FILES = (
    "capture_current.py", "duplex_client.py", "export_capture_protocol.py",
    "export_input_identity.py", "export_packet.py", "facts_wire_link.py",
    "isolated_export_exchange.py", "preflight_protocol.py", "probe_worker.py",
    "publication_capture_binding.py", "publication_link.py",
    "publication_link_deferred.py", "publication_link_dispatch.py",
    "test_live_capture_export.py", "verify_rendered_bytes.py", "verify_summary_bytes.py",
)
MISSING_DEPENDENCIES = (
    "production_owner_admission_and_independent_production_reference",
    "four_public_entrypoint_production_qualification",
)
EXCHANGE_KEYS = frozenset(("nonce", "client_source_hash", "run_id", "rebuild_id",
    "candidate_image", "org_id", "project_id", "protocol", "deadline"))
# No state is inserted until a real production-capable implementation exists.
# In particular, a caller-written io attribute is never accepted as this proof.
_STATES: dict[int, object] = {}


class ProductionExportNotReady(ValueError):
    """Sanitized non-retryable pre-confirm failure, not rollback permission."""
    code = "production_native_export_integration_unverified"
    missing = MISSING_DEPENDENCIES


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "Duplicate export reference field")
        result[key] = value
    return result


def _bound_json(reference):
    _require(type(reference) is dict and set(reference) == {"path", "sha256"},
             "Exact owner reference required")
    path = Path(reference["path"])
    _require(path.is_absolute() and path.is_file() and not path.is_symlink(),
             "Owner reference must be an existing regular file")
    _require(type(reference["sha256"]) is str
             and re.fullmatch("[0-9a-f]{64}", reference["sha256"]), "Invalid reference hash")
    _require(path.stat().st_size <= 16 * 1024**2, "Owner reference size exceeded")
    raw = path.read_bytes()
    _require(len(raw) <= 16 * 1024**2 and _sha(raw) == reference["sha256"],
             "Owner reference changed")
    value = json.loads(raw, object_pairs_hook=_unique,
                       parse_constant=lambda _: _require(False, "Nonfinite reference rejected"))
    _require(type(value) is dict, "Owner reference object required")
    return value


def _guard(io, owner, identity):
    from contract_production_admission import ContractProductionAdmission
    from contract_transition_identity import ContractTransitionIdentity

    _require(type(identity) is ContractTransitionIdentity, "Original identity frame required")
    _require(type(io.contract_admission) is ContractProductionAdmission,
             "Original production admission required")
    _require(io.plan.get("operation") == "contract-091092"
             and io.plan["io"].get("scope") == "production", "Production owner scope required")
    io.guard(owner)
    io.contract_admission.guard(io, owner)
    _require(io.deadline.tzinfo is not None and io.clock() < io.deadline,
             "Native export deadline elapsed")


def _qualification(io):
    """Reference provenance is necessary, never sufficient runtime capability."""
    admission = io.contract_admission
    proof = admission.qualification.get("native_export")
    _require(type(proof) is dict and set(proof) == {
        "schema", "scope", "candidate_image", "client_root", "client_source_hash",
        "bridge_root", "bridge_modules", "reference", "project_id"},
        "Exact independently reviewed native export qualification required")
    _require(proof["schema"] == "contract_native_export_qualification.v1"
             and proof["scope"] == "independent_production_review"
             and proof["candidate_image"] == io.plan["candidate_image"]
             and proof["project_id"] == "S0047", "Native export qualification scope mismatch")
    _require(admission.qualification.get("operational_modules", {}).get(Path(__file__).name)
             == _sha(Path(__file__).read_bytes()), "Native export facade source is not reviewed")
    root = _packaged_bridge_root(proof["bridge_root"])
    client = Path(proof["client_root"])
    _require(root.is_absolute() and root.is_dir() and not root.is_symlink()
             and client.is_absolute() and client.is_dir() and not client.is_symlink(),
             "Bound bridge/client roots required")
    _require(type(proof["bridge_modules"]) is dict
             and set(proof["bridge_modules"]) == set(BRIDGE_FILES),
             "Complete bridge source manifest required")
    for name in BRIDGE_FILES:
        path = root / name
        _require(path.is_file() and not path.is_symlink()
                 and _sha(path.read_bytes()) == proof["bridge_modules"][name],
                 "Native export bridge source changed")
    # Execute only the already hash-reviewed bridge module's own definition.
    # Never maintain a divergent source-hash filename list in this facade.
    path = root / "export_packet.py"
    spec = importlib.util.spec_from_file_location("_reviewed_contract_export_packet", path)
    _require(spec is not None and spec.loader is not None, "Reviewed bridge module unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _require_live_protocol(module)
    _require(module.source_hash(client) == proof["client_source_hash"], "Bound client source changed")
    _require(_sha(path.read_bytes()) == proof["bridge_modules"][path.name], "Bridge changed during source read")
    reference = _bound_json(proof["reference"])
    _require(reference.get("schema") == "costflow.native_export_qualified_render.v1"
             and reference.get("scope") == "independent_production_render_reference",
             "Worker/isolated render references cannot qualify production")
    identity = reference.get("input_identity", {})
    _require(identity.get("schema") == "costflow.native_export_qualified_input.v1"
             and identity.get("client_source_hash") == proof["client_source_hash"]
             and type(identity.get("normalized_input_sha256")) is str
             and re.fullmatch("[0-9a-f]{64}", identity["normalized_input_sha256"]),
             "Complete independently bound render input missing")
    return proof, reference


def _require_live_protocol(module):
    """The reviewed client framing must distinguish live from isolated input."""
    _require(getattr(module, "LIVE_PROTOCOL", None) == "costflow.native_export_duplex.live.v1"
             and getattr(module, "ISOLATED_PROTOCOL", None) == "costflow.native_export_duplex.v1",
             "Reviewed live protocol implementation missing")
    _require(module.protocol_scope(module.LIVE_PROTOCOL) == "live_post_transition"
             and module.protocol_scope(module.ISOLATED_PROTOCOL) == "isolated_rehearsal",
             "Reviewed live and isolated scopes are not distinct")

def _require_registered_dependencies():
    """Fixed code gate, not a caller-controlled capability or completion flag.

    Isolated fixed-reader/HTTP and shared-state/native evidence exists.
    Production owner admission, independent production reference and the four
    public entrypoints still require their own reviewed qualification.
    Adding a similarly named attribute/function cannot unlock this boundary.
    """
    raise ProductionExportNotReady(
        "Production native export still requires production owner admission, independent production reference and four-public-entry qualification")


class _NativeExportState:
    """Shared bounded exchange state, never an admission or source authority.

    Production entrypoints perform their existing qualification guards around
    this core. Isolated callers prove only this same transport/artifact state.
    No database reader, renderer callback or capability Boolean is accepted.
    """
    def __init__(self, io, owner, binding, reference, modules, writer):
        import copy

        self._io, self._owner = io, owner
        self._binding = copy.deepcopy(binding)
        self._reference = copy.deepcopy(reference)
        self._modules, self._writer = modules, writer
        self._phase = "new"
        self._raw = self._packet = self._rendered = self._packet_hash = None
        _require(set(binding) == EXCHANGE_KEYS, "Exact native state binding required")
        _require(type(reference) is dict
                 and reference.get("schema") == "costflow.native_export_qualified_render.v1",
                 "Native state requires owner-bound render reference schema")
        self._checked(io, owner, {"new"})

    def _checked(self, io, owner, phases):
        _require(io is self._io and owner is self._owner and self._phase in phases,
                 "Native state owner or phase differs")
        io.guard(owner)
        _require(io.deadline.isoformat() == self._binding["deadline"]
                 and io.clock() < io.deadline, "Native state deadline differs or elapsed")

    def probe(self, io, owner):
        import copy

        self._checked(io, owner, {"new"})
        _require(io.contract_input_phase == "preflight", "Native state preflight phase required")
        self._phase = "probing"
        try:
            result = self._modules["preflight_protocol"].preflight_exchange(
                self._writer, io.input_stream, self._binding)
            _require(result["binding"] == self._binding
                     and result["scope"] == "native_grid_duplex_probe_only",
                     "Original native probe binding differs")
            self._phase = "probed"
            self._checked(io, owner, {"probed"})
            return copy.deepcopy(result)
        except BaseException:
            self._phase = "failed"
            raise

    def validate_probe(self, io, owner, binding):
        self._checked(io, owner, {"probed"})
        _require(binding == self._binding, "Native state probe binding changed")
        # Deliberately no reader/writer access.

    def receive(self, io, owner, packet):
        import copy

        self._checked(io, owner, {"probed"})
        _require(io.contract_input_phase == "export", "Native state export phase required")
        _require(packet["binding"] == self._binding, "Native capture state binding changed")
        self._phase = "receiving"
        try:
            protocol = self._modules["export_capture_protocol"]
            self._packet = copy.deepcopy(packet)
            self._packet_hash = _sha(protocol.canonical(self._packet))
            self._modules["export_input_identity"].require_qualified_input(
                self._packet, self._reference["input_identity"],
                client_source_hash=self._binding["client_source_hash"])
            self._checked(io, owner, {"receiving"})
            written = protocol.write_capture(self._writer, self._packet, self._binding)
            _require(written == self._packet_hash, "Written capture hash differs")
            self._raw = self._modules["export_packet"].read_return(io.input_stream, self._binding)
            self._rendered = self._modules["verify_rendered_bytes"].verify_qualified_render_bytes(
                self._raw, self._packet, self._reference, expected_binding=self._binding,
                expected_input_hash=self._packet_hash)
            self._phase = "rendered"
            self._checked(io, owner, {"rendered"})
            return copy.deepcopy(self._rendered)
        except BaseException:
            self._phase = "failed"
            raise

    def finish_input(self, io, owner):
        self._checked(io, owner, {"rendered"})
        try:
            io.finish_contract_input(owner)
            _require(io.contract_input_phase == "complete", "Original input EOF not complete")
            self._phase = "complete"
            self._checked(io, owner, {"complete"})
        except BaseException:
            self._phase = "failed"
            raise

    def validate_result(self, io, owner, packet, rendered):
        import copy

        self._checked(io, owner, {"complete"})
        _require(io.contract_input_phase == "complete" and packet == self._packet
                 and rendered == self._rendered, "Native state retained result differs")
        _require(_sha(self._modules["export_capture_protocol"].canonical(self._packet)) == self._packet_hash,
                 "Retained capture bytes changed")
        actual = self._modules["verify_rendered_bytes"].verify_qualified_render_bytes(
            self._raw, self._packet, self._reference, expected_binding=self._binding,
            expected_input_hash=self._packet_hash)
        _require(actual == self._rendered, "Retained actual XLSX readback changed")
        return copy.deepcopy(actual)


class _ProtocolWriter:
    """Only original stdout pipe; bounded writes, no caller-selected destination."""
    def __init__(self, io, owner):
        import os
        import stat
        import sys

        self.io, self.owner = io, owner
        self.fd = sys.stdout.fileno()
        _require(self.fd == 1 and stat.S_ISFIFO(os.fstat(self.fd).st_mode),
                 "Native protocol requires original stdout pipe")

    def write(self, data):
        import os
        import select

        _require(type(data) is bytes, "Native protocol bytes required")
        offset = 0
        while offset < len(data):
            self.io.guard(self.owner)
            remaining = (self.io.deadline - self.io.clock()).total_seconds()
            _require(remaining > 0, "Native protocol write deadline elapsed")
            _, ready, _ = select.select([], [self.fd], [], remaining)
            _require(bool(ready), "Native protocol write deadline elapsed")
            # PIPE_BUF-sized writes cannot wait for an entire large capture.
            written = os.write(self.fd, data[offset:offset + 4096])
            _require(written > 0, "Native protocol output closed")
            offset += written
        return offset

    def flush(self):
        self.io.guard(self.owner)


def _load_bridge(proof):
    """Only reviewed non-Qt protocol/readback modules, in dependency order."""
    import sys

    root = _packaged_bridge_root(proof["bridge_root"])
    order = ("export_packet", "verify_summary_bytes", "export_input_identity",
             "verify_rendered_bytes", "preflight_protocol", "export_capture_protocol",
             "capture_current", "facts_wire_link")
    modules = {}
    for name in order:
        path = root / (name + ".py")
        _require(_sha(path.read_bytes()) == proof["bridge_modules"][path.name],
                 "Reviewed protocol module changed")
        module = sys.modules.get(name)
        if module is not None:
            _require(Path(module.__file__).resolve() == path.resolve(), "Protocol module import collision")
        else:
            spec = importlib.util.spec_from_file_location(name, path)
            _require(spec is not None and spec.loader is not None, "Reviewed protocol module missing")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            try:
                spec.loader.exec_module(module)
            except BaseException:
                if sys.modules.get(name) is module:
                    sys.modules.pop(name)
                raise
        modules[name] = module
    return modules


def _bind_reader_mode(io, owner):
    from contract_publication_queries import api_publication_mode, verify_reader_mode
    from image_only_controller import fingerprint

    io.guard(owner)
    name = io.cfg["managed_names"][0]
    before = io.inspect(name)
    _require(before["State"]["Running"] and before["Image"] == io.plan["current_image"],
             "Bound preflight API identity differs")
    _require(fingerprint({"config": before["Config"], "host": before["HostConfig"]})
             == io.plan["runtime_sha256"][name], "Bound preflight API configuration differs")
    mode = api_publication_mode(before["Config"])
    verify_reader_mode(mode)
    previous = getattr(io, "contract_publication_mode", None)
    _require(previous is None or previous == mode, "Preflight API mode changed")
    io.contract_publication_mode = mode
    return mode


def _public_result(state, schema):
    import copy

    binding = state["binding"]
    return {"schema": schema, "candidate_image": binding["candidate_image"],
            "run_id": binding["run_id"], "rebuild_id": binding["rebuild_id"],
            "binding": copy.deepcopy(binding)}


def _state(io, owner, identity, phases):
    from contract_publication_queries import verify_reader_mode

    _guard(io, owner, identity)
    state = _STATES.get(id(io))
    _require(state is not None and state["io"] is io and state["owner"] is owner
             and state["identity"] is identity and state["phase"] in phases,
             "No matching owner-bound native export phase")
    core_phase = {"probed": "probed", "capturing": "probed",
                  "awaiting_export": "rendered", "complete": "complete"}
    _require(state["core"]._phase == core_phase[state["phase"]],
             "Native facade and retained state phases differ")
    proof, reference = _qualification(io)
    _require(proof == state["proof"] and reference == state["reference"],
             "Owner reference or source qualification changed")
    _require(state["binding"]["deadline"] == io.deadline.isoformat()
             and state["binding"]["candidate_image"] == io.plan["candidate_image"],
             "Native export binding changed")
    verify_reader_mode(state["mode"])
    _require(getattr(io, "contract_publication_mode", None) == state["mode"],
             "Bound API publication mode changed")
    return state


def preflight_native_export(io, owner, identity):
    """Exactly one early probe, only after source/owner/runtime qualification."""
    import copy
    import secrets

    from contract_publication_queries import prepare_fixed_readers

    _guard(io, owner, identity)
    _require(getattr(io, "contract_input_phase", None) == "preflight", "Native preflight phase required")
    _require(id(io) not in _STATES, "Native export probe cannot be replayed")
    proof, reference = _qualification(io)
    prepare_fixed_readers(proof["bridge_root"], proof["bridge_modules"])
    mode = _bind_reader_mode(io, owner)
    _require_registered_dependencies()
    modules = _load_bridge(proof)
    binding = {"nonce": secrets.token_hex(32), "client_source_hash": proof["client_source_hash"],
               "run_id": identity.run_id, "rebuild_id": identity.rebuild_id,
               "candidate_image": io.plan["candidate_image"], "org_id": identity.org_id,
               "project_id": "S0047", "protocol": "costflow.native_export_duplex.live.v1",
               "deadline": io.deadline.isoformat()}
    state = {"io": io, "owner": owner, "identity": identity, "phase": "probing", "mode": mode,
             "proof": copy.deepcopy(proof), "reference": copy.deepcopy(reference),
             "binding": binding, "modules": modules, "writer": _ProtocolWriter(io, owner)}
    state["core"] = _NativeExportState(io, owner, binding, reference, modules, state["writer"])
    _STATES[id(io)] = state  # Retain failed/partial probe state; never retry.
    try:
        state["core"].probe(io, owner)
        state["phase"] = "probed"
        _state(io, owner, identity, {"probed"})
        return _public_result(state, "contract_native_export_preflight.v1")
    except BaseException:
        state["phase"] = "failed"
        raise


def validate_native_export_preflight(io, owner, identity, previous):
    """Re-read bound sources/reference only; no second stdin probe or output."""
    state = _state(io, owner, identity, {"probed"})
    expected = _public_result(state, "contract_native_export_preflight.v1")
    _require(previous == expected, "Original preflight proof changed")
    state["core"].validate_probe(io, owner, state["binding"])
    return expected


def _database_inputs(io, identity, api, receipt):
    import asyncio

    from contract_production_sessions import ExistingPsqlSession

    runtime = io.active_contract_sessions[1]
    _require(type(runtime) is ExistingPsqlSession, "Original fixed runtime session required")
    bound = {key: getattr(identity, key) for key in ("org_id", "user_id", "run_id", "rebuild_id")}
    # Controller entry is synchronous. Never nest an event loop or reuse a
    # transaction across HTTP. The async reader returns only after ROLLBACK.
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(runtime.read_contract_export_inputs(bound, receipt, api.auth_me_user))
    raise ValueError("Native controller requires its independent synchronous owner")


def _bind_capture(state):
    from dataclasses import asdict

    from costflow.services.cloud_runtime import canonical_snapshot_content_hash

    before, after, captured = state["before"], state["after"], state["captured"]
    identity = state["identity"]
    _require(before["scope"] == after["scope"] == "contract_original_db_inputs_not_http_or_export",
             "Original contract database input scope required")
    for key in ("receipt", "publication", "input_status", "target_key", "facts", "stored_gzip", "auth_me_user", "api_publication_mode"):
        _require(before[key] == after[key], "Original publication changed across actual HTTP capture")
    _require(before["receipt"] == state["business"]["receipt"]
             and before["auth_me_user"] == state["auth_me_user"], "Original receipt/user changed")
    _require(set(captured) == {"project_facts", "cost_summary"}, "Fixed capture views required")
    row = before["publication"]
    facts_manifest, facts = captured["project_facts"]
    summary_manifest, summary = captured["cost_summary"]
    facts_proof = state["modules"]["facts_wire_link"].verify_facts_wire_from_stored(
        stored_gzip=before["stored_gzip"], stored_hash=row["stored_facts_hash"],
        stored_revision=row["facts_revision"], payload=facts, manifest=json.loads(json.dumps(asdict(facts_manifest))),
        account_id=identity.user_id, stored_row_count=row["snapshot_manifest"]["total_count"])
    manifest = json.loads(json.dumps(asdict(summary_manifest)))
    _require(manifest["scope"] == {"account_id": identity.user_id, "org_id": "local", "project_id": "S0047",
                                    "view_key": "cost_summary", "project_ids": []}, "Summary capture scope differs")
    _require(manifest["revision"] == summary["projection_revision"] == "cost_summary:" + str(row["output_revision"])
             and manifest["state"] == "ready" and not manifest.get("next_cursor")
             and not manifest.get("missing_requirements"), "Summary capture revision differs")
    def content(value):
        return json.dumps({k: v for k, v in value.items() if k not in {"preferences", "generated_at"}},
                          sort_keys=True, ensure_ascii=False, allow_nan=False)
    _require(content(before["summary"]) == content(after["summary"]) == content(summary),
             "Actual summary differs from original database transformation")
    summary_hash = canonical_snapshot_content_hash(summary)
    _require(summary_hash == canonical_snapshot_content_hash(before["summary"])
             == canonical_snapshot_content_hash(after["summary"]) == manifest["content_hash"],
             "Summary canonical content hash differs")
    return {"facts": facts_proof, "summary_content_hash": summary_hash,
            "summary_content_independently_read": True, "preferences_verified": False}


def verify_live_native_export(io, owner, identity, api, business):
    import copy

    from contract_transition_transport import CandidateAPI

    state = _state(io, owner, identity, {"probed"})
    _require(io.contract_input_phase == "export", "Verified archive phase must precede capture")
    _require(type(api) is CandidateAPI and api.io is io and api.owner is owner and api.identity is identity,
             "Original authenticated candidate API required")
    _require(type(business) is dict and business.get("scope") == "database_only_not_export_qualification",
             "Original completed contract readback required")
    state["phase"] = "capturing"
    try:
        api.authenticate()
        state["auth_me_user"] = copy.deepcopy(api.auth_me_user)
        state["business"] = copy.deepcopy(business)
        state["before"] = _database_inputs(io, identity, api, business["receipt"])
        state["captured"] = state["modules"]["capture_current"].capture_current(api)
        _require(api.auth_me_user == state["auth_me_user"], "Actual authenticated user changed during capture")
        state["after"] = _database_inputs(io, identity, api, business["receipt"])
        state["capture_proof"] = _bind_capture(state)
        protocol = state["modules"]["export_capture_protocol"]
        packet = protocol.packet_from_capture(state["captured"], state["binding"], scope="live_post_transition")
        canonical = protocol.canonical(packet)
        _require(not any(secret.encode() in canonical for secret in
                         (identity.bearer, identity.actor_session_id, identity.preview_token)),
                 "Private identity must not enter native capture output")
        state["packet"], state["packet_hash"] = packet, _sha(canonical)
        _state(io, owner, identity, {"capturing"})
        state["phase"] = "awaiting_export"
        rendered = state["core"].receive(io, owner, packet)
        state["rendered"] = rendered
        _state(io, owner, identity, {"awaiting_export"})
        state["core"].finish_input(io, owner)
        state["phase"] = "complete"
        result = _public_result(state, "contract_native_export_verified.v1")
        result.update({"scope": "current_native_artifact_and_original_contract_db_readback",
            "facts_revision": str(state["captured"]["project_facts"][0].revision),
            "summary_revision": str(state["captured"]["cost_summary"][0].revision),
            "facts_content_hash": state["captured"]["project_facts"][0].content_hash,
            "summary_content_hash": state["captured"]["cost_summary"][0].content_hash,
            "xlsx_sha256": rendered["xlsx_sha256"], "readback_content_hash": rendered["readback_content_hash"],
            "capture_sha256": state["packet_hash"], "normalized_input_sha256": rendered["normalized_input_sha256"],
            "reference_sha256": state["proof"]["reference"]["sha256"], "cell_checks": rendered["cell_checks"],
            "preferences_verified": False})
        state["result"] = copy.deepcopy(result)
        return result
    except BaseException:
        state["phase"] = "failed"
        raise


def validate_native_export_result(io, owner, identity, business, result):
    state = _state(io, owner, identity, {"complete"})
    _require(io.contract_input_phase == "complete" and business == state["business"]
             and result == state["result"], "Caller result is not the retained actual artifact proof")
    _require(_sha(state["modules"]["export_capture_protocol"].canonical(state["packet"])) == state["packet_hash"],
             "Retained capture bytes changed")
    _bind_capture(state)
    rendered = state["core"].validate_result(io, owner, state["packet"], state["rendered"])
    _require(all(rendered[key] == result[key] for key in
                 ("xlsx_sha256", "readback_content_hash", "normalized_input_sha256", "cell_checks")),
             "Retained actual XLSX readback changed")
    return dict(result)


# Fixed query family only. Values are never accepted as caller-supplied SQL.
PUBLICATION_MODE_SQL = "select request_scope from public.business_compute_jobs\nwhere job_id=%s and job_type='recalculate_project_rollups'"
PUBLICATION_LINK_SQL = "select j.job_id,j.audit_id,j.operation_id,j.diagnostics_id,j.status,j.job_type,\n j.output_revision as job_revision,j.request_scope,\n o.output_revision,o.job_id as output_job_id,o.content_hash as financial_output_hash,\n o.storage_schema,o.content_hash_schema,\n (select max(output_revision) from public.business_project_rollup_outputs) as latest_revision,\n (select revision from public.business_projection_revisions where projection_key='project_rollup') as pointer_revision,\n p.financial_revision,p.input_hash,p.presentation_hash,\n v.content_hash as financial_version_hash,v.values->>'financial_output_revision' as values_revision,\n fh.financial_revision as financial_head_revision,\n h.revision as facts_revision,h.manifest as analysis_manifest,\n s.content_hash as stored_facts_hash,s.manifest as snapshot_manifest,s.contract_version,\n octet_length(s.payload_gzip) as stored_bytes\n from public.business_compute_jobs j\n join public.business_project_rollup_outputs o on o.job_id=j.job_id and o.output_revision=j.output_revision\n join public.business_project_financial_publications p on p.output_revision=o.output_revision and p.org_id=%s and p.project_id='S0047'\n join public.business_project_financial_versions v on v.org_id=p.org_id and v.project_id=p.project_id and v.financial_revision=p.financial_revision\n join public.business_project_financial_heads fh on fh.org_id=p.org_id and fh.project_id=p.project_id\n join public.business_project_analysis_heads h on h.org_id=p.org_id and h.project_id=p.project_id\n join public.business_project_runtime_snapshots s on s.org_id=h.org_id and s.project_id=h.project_id\n and s.revision=h.revision and s.content_hash=h.manifest#>>'{facts,content_hash}' and s.view_key='project_facts'\n where j.job_id=%s"
PUBLICATION_STORED_SQL = "select encode(s.payload_gzip,'base64') as payload_base64,s.content_hash,s.manifest,\n s.revision,octet_length(s.payload_gzip) as stored_bytes\n from public.business_compute_jobs j\n join public.business_project_rollup_outputs o on o.job_id=j.job_id and o.output_revision=j.output_revision\n join public.business_project_analysis_heads h on h.org_id=%s and h.project_id='S0047'\n join public.business_project_runtime_snapshots s on s.org_id=h.org_id and s.project_id=h.project_id\n and s.revision=h.revision and s.content_hash=h.manifest#>>'{facts,content_hash}'\n where j.job_id=%s and j.job_type='recalculate_project_rollups' and j.status='succeeded'\n and s.view_key='project_facts'"
PUBLICATION_QUERIES = (PUBLICATION_MODE_SQL, PUBLICATION_LINK_SQL, PUBLICATION_STORED_SQL)


def publication_pairs(identity, receipt):
    """Only after the session itself re-reads the original completed receipt.

    This helper does not authenticate receipt provenance; the runtime session
    must establish that in its own fresh RO/RR transaction before registration.
    No revision/target SQL family or summary capability is claimed by these pairs.
    """
    from contract_transition_readback import validate_identity

    validate_identity(identity)
    _require(receipt["run_id"] == identity["run_id"]
             and receipt["rebuild_id"] == identity["rebuild_id"], "Publication receipt identity differs")
    _require(type(receipt.get("source_hash")) is str
             and re.fullmatch("[0-9a-f]{64}", receipt["source_hash"]), "Original source hash invalid")
    jobs = [job for job in receipt["jobs"] if job["job_type"] == "recalculate_project_rollups"]
    _require(len(jobs) == 1 and jobs[0]["status"] == "succeeded", "Original terminal rollup job required")
    job = jobs[0]["job_id"]
    _require(type(job) is str and re.fullmatch("[A-Za-z0-9_.:-]{1,128}", job), "Original job ID invalid")
    return ((PUBLICATION_MODE_SQL, (job,)),
            (PUBLICATION_LINK_SQL, (identity["org_id"], job)),
            (PUBLICATION_STORED_SQL, (identity["org_id"], job)))


def _packaged_bridge_root(value):
    root = Path(value)
    expected = Path(__file__).resolve().parent / 'native_export_bridge'
    _require(root.is_absolute() and root.is_dir() and not root.is_symlink()
             and root.resolve() == expected.resolve(),
             'Native export bridge must use the reviewed packaged directory')
    return root
