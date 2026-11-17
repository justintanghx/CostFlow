"""Narrow transport values for fixed contract publication operations.

These helpers grant no SQL authority. A fixed operation must derive each value
from its original receipt or same-snapshot reads before using this encoding.
"""
from __future__ import annotations

import re

MAX_TEXT_BYTES = 65536
MAX_ARRAY_ITEMS = 10000
MAX_PARAMETERS_BYTES = 1024 * 1024
MAX_COMPRESSED_BYTES = 16 * 1024 * 1024


def _text(value):
    if (type(value) is not str or "\x00" in value
            or len(value.encode("utf-8")) > MAX_TEXT_BYTES):
        raise ValueError("Fixed publication text parameter invalid")
    return value


def parameter_key(value):
    """Typed immutable key; bool/int and empty/string-array cannot collide.

    Arrays preserve order and duplicate values. No coercion, nested arrays,
    arbitrary adapters, Decimal, float, None, bytes or caller objects.
    """
    if type(value) is str:
        return ("text", _text(value))
    if type(value) is bool:
        return ("boolean", value)
    if type(value) is int and 0 <= value <= 9223372036854775807:
        return ("revision", value)
    if type(value) is list and len(value) <= MAX_ARRAY_ITEMS:
        if value and all(type(item) is int and 0 <= item <= 9223372036854775807 for item in value):
            return ("revision_array", tuple(value))
        values = tuple(_text(item) for item in value)
        if sum(len(item.encode("utf-8")) for item in values) > MAX_PARAMETERS_BYTES:
            raise ValueError("Fixed publication array exceeds bound")
        return ("text_array", values)
    raise ValueError("Fixed publication parameter type invalid")


def parameter_keys(params):
    if type(params) not in (tuple, list) or len(params) > 32:
        raise ValueError("Fixed publication parameter sequence invalid")
    result = tuple(parameter_key(value) for value in params)
    # Bound encoded transport too, including SQL escape expansion.
    if sum(len(encode_parameter(value).encode("utf-8")) for value in params) > MAX_PARAMETERS_BYTES:
        raise ValueError("Fixed publication parameters exceed bound")
    return result


def encode_parameter(value):
    """PG-equivalent literal for approved values, never a generic SQL adapter."""
    kind, body = parameter_key(value)
    if kind == "text":
        return "E'" + body.replace("\\", "\\\\").replace("'", "''") + "'"
    if kind == "boolean":
        return "TRUE" if body else "FALSE"
    if kind == "revision":
        return str(body) + "::bigint"
    suffix = "::bigint[]" if kind == "revision_array" else "::text[]"
    return "ARRAY[" + ",".join(encode_parameter(item) for item in body) + "]" + suffix


def restore_published_bytea(rows):
    """Only the fixed published-target SELECT's payload_gzip column is bytea.

    json_agg encodes bytea as PostgreSQL hex. Do not recursively reinterpret
    arbitrary strings/columns. Content validation remains the original bounded
    gzip/decode_project_facts(expected_hash=...) operation, not this decoder.
    """
    if type(rows) is not list or len(rows) > 1:
        raise ValueError("Fixed published target cardinality invalid")
    result = []
    for row in rows:
        if type(row) is not dict or "payload_gzip" not in row:
            raise ValueError("Fixed published transfer column missing")
        raw = row["payload_gzip"]
        if (type(raw) is not str or not raw.startswith("\\x") or len(raw) <= 2
                or len(raw) > 2 + 2 * MAX_COMPRESSED_BYTES
                or not re.fullmatch(r"\\x(?:[0-9a-fA-F]{2})+", raw)):
            raise ValueError("Fixed published transfer hex invalid")
        result.append({**row, "payload_gzip": bytes.fromhex(raw[2:])})
    return result

# Original query-generating source tree. This is independent of the controller
# tools manifest, which binds this module itself. No downloaded/plugin SQL.
ORIGINAL_TREE_SHA256 = "fa47a0beaf1c84f2efe35806132cef540cf862813f6077ed0ad3d0805afce6ec"
# Exact audited read callsites, not all SELECTs in a module. The eager
# _published_rows branch and unpublished diagnostic queries are not admitted.
CALLS = {
    "deferred_project_publication.py": {"read_project_input_statuses": (88,)},
    "project_publication_inputs.py": {
        "global_financial_repair_required": (201,),
        "project_input_proofs_are_current": (493,),
    },
    "project_runtime_outputs.py": {"read_terminal_coverages": (74,), "_published_rows": (131,)},
    "empty_flow_coverage.py": {"proven_empty_sources": (102, 105, 108)},
    "postgres_read_models.py": {
        "active_project_ids": (3579,),
        "_project_financial_snapshot_rows": (1146,),
        "cost_summary": (991,),
        "_custom_columns": (3923,), "_custom_cell_values": (3945,),
        "_hidden_columns": (3964,), "_revision_map": (4059,),
        "project_input_coverage": (209, 219, 237, 273, 317, 333, 338, 376),
        "scope_status_flow_identity": (1807,), "_flow_scope_generation": (1942,),
    },
}


# These are JSON/JSONB result columns of the exact CALLS above, not SQL numeric
# columns. psycopg's default JSON loader uses json.loads (float, not Decimal).
JSON_COLUMNS = {
    ("_project_financial_snapshot_rows", 1146): frozenset({"values"}),
    ("read_project_input_statuses", 88): frozenset({"values", "input_proof"}),
    ("read_terminal_coverages", 74): frozenset({"job_ids"}),
    ("_published_rows", 131): frozenset({"payload"}),
    ("proven_empty_sources", 102): frozenset({"source_row"}),
    ("proven_empty_sources", 105): frozenset({"input_rows"}),
    ("proven_empty_sources", 108): frozenset({"proof"}),
    ("project_input_coverage", 237): frozenset({"source_row"}),
}


def restore_fixed_json_columns(rows, site, counts):
    """Restore ONLY audited JSON-valued columns; SQL numeric stays Decimal.

    Match the original JSON loader's numeric parsing, not an HTTP string/default
    fallback. JSON-looking text remains text. No SQL authority is granted here.
    counts contains only audited function/line/column and type counts, no keys or values.
    """
    import json
    import math
    from decimal import Decimal

    allowed_sites = {(fn, line) for families in CALLS.values()
                     for fn, lines in families.items() for line in lines}
    if site not in allowed_sites or type(rows) is not list:
        raise ValueError("Unreviewed fixed result family")
    columns = JSON_COLUMNS.get(site, frozenset())
    budget = [1000000]

    def native(value, path, depth=0):
        budget[0] -= 1
        if budget[0] < 0 or depth > 64:
            raise ValueError("Fixed JSON result exceeds traversal bound")
        if type(value) is Decimal:
            if not value.is_finite():
                raise ValueError("Nonfinite fixed JSON number")
            counts[path + "/<nested>:Decimal"] = counts.get(path + "/<nested>:Decimal", 0) + 1
            # This is exactly the original JSON loader numeric conversion.
            result = json.loads(str(value))
            if type(result) not in (int, float) or (type(result) is float and not math.isfinite(result)):
                raise ValueError("Fixed JSON number exceeds original loader range")
            return result
        if value is None or type(value) in (str, int, bool):
            return value
        if type(value) is float and math.isfinite(value):
            return value
        if type(value) is list:
            return [native(item, path, depth + 1) for item in value]
        if type(value) is dict and all(type(key) is str for key in value):
            return {key: native(item, path, depth + 1) for key, item in value.items()}
        raise ValueError("Unexpected fixed JSON value type")

    restored = []
    for row in rows:
        if type(row) is not dict:
            raise ValueError("Fixed result row must be an object")
        result = dict(row)
        for column, value in row.items():
            if column in columns:
                result[column] = native(value, site[0] + ":" + str(site[1]) + "/" + column)
            elif type(value) in (dict, list):
                raise ValueError("Unreviewed nested fixed result column")
        restored.append(result)
    return restored


def verify_original_sources():
    """Called before any query/probe, not after contract confirmation."""
    import hashlib
    import json
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    rows = {}
    for package in ("business_api", "costflow"):
        for path in sorted((root / package).rglob("*.py")):
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise ValueError("Original reader source path invalid")
            rows[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if digest != ORIGINAL_TREE_SHA256:
        raise ValueError("Original reader source tree changed")
    for name, module in tuple(sys.modules.items()):
        if name.split(".")[0] not in {"business_api", "costflow"} or module is None:
            continue
        path = getattr(module, "__file__", None)
        if not path or not Path(path).resolve().is_relative_to(root):
            raise ValueError("Original reader import escaped bound source tree")
    return root


def _pure_arguments(arguments):
    import ast

    constructors = {"_coalesced_dependency_sql", "_compute_job_dependency_order_sql",
                    "project_directory_sql", "list", "sorted", "set", "_candidate_query",
                    "_input_query", "_text"}
    for argument in arguments:
        for node in ast.walk(argument):
            if isinstance(node, (ast.Await, ast.Yield, ast.YieldFrom, ast.NamedExpr, ast.Lambda)):
                raise ValueError("Query argument is not a pure fixed construction")
            if isinstance(node, ast.Call) and (
                    not isinstance(node.func, ast.Name) or node.func.id not in constructors):
                raise ValueError("Query argument would repeat an unreviewed call")


def _compile_calls(root):
    """Compile original expressions, not caller SQL or arbitrary caller code."""
    import ast
    import types

    def codes(code):
        yield code
        for item in code.co_consts:
            if isinstance(item, types.CodeType):
                yield from codes(item)

    result = {}
    for filename, functions in CALLS.items():
        path = (root / "business_api" / filename).resolve()
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        originals = list(codes(compile(source, str(path), "exec", dont_inherit=True)))
        if filename == "postgres_read_models.py":
            result[(str(path), "_iter_rows", -1)] = (
                -1, next(c for c in originals if c.co_name == "_iter_rows"), None)
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef) or function.name not in functions:
                continue
            expected = set(functions[function.name])
            found = set()
            for call in ast.walk(function):
                if not isinstance(call, ast.Call) or call.lineno not in expected:
                    continue
                callee = call.func.id if isinstance(call.func, ast.Name) else (
                    call.func.attr if isinstance(call.func, ast.Attribute) else "")
                if callee not in {"fetchall", "_fetchall", "_fetchall_optional", "_iter_rows"}:
                    continue
                if call.lineno in found:
                    raise ValueError("Ambiguous fixed query callsite")
                _pure_arguments(call.args)
                found.add(call.lineno)
                # Preserve star expansion used by the original empty-source
                # readers. Expression evaluation only repeats pure construction.
                args = ast.Expression(ast.Tuple(elts=call.args, ctx=ast.Load()))
                ast.fix_missing_locations(args)
                original = next(c for c in originals if c.co_name == function.name
                                and c.co_firstlineno == function.lineno)
                result[(str(path), function.name, call.lineno)] = (
                    call.end_lineno, original, compile(args, str(path), "eval"))
            if found != expected:
                raise ValueError("Original fixed query callsite missing")
    if len(result) != 1 + sum(len(lines) for funcs in CALLS.values() for lines in funcs.values()):
        raise ValueError("Original fixed query catalog incomplete")
    return result


def _match_original_pair(catalog, frame, sql, params):
    """Bind full expanded SQL AND typed values to the executing original call.

    Only invoked by the private runner minted inside _read_contract_inputs.
    This function neither registers nor executes SQL, and cannot grant authority.
    Walk over the original provider's _iter_rows/_fetchall transport wrappers.
    """
    from pathlib import Path

    key = parameter_keys(params)
    lazy_frame = None
    for _ in range(16):
        if frame is None:
            break
        filename = str(Path(frame.f_code.co_filename).resolve())
        for (path, name, line), (end, original, expression) in catalog.items():
            if filename != path or frame.f_code.co_name != name:
                continue
            if line == -1:
                # This original generator executes after its construction site.
                # Only the one audited coverage _iter_rows call uses this path.
                if (frame.f_code == original and frame.f_locals.get("query") == sql
                        and parameter_keys(frame.f_locals.get("params")) == key):
                    lazy_frame = frame
                continue
            delayed_coverage = (lazy_frame is not None and name == "project_input_coverage" and line == 237
                                and getattr(frame.f_locals.get("rows"), "gi_frame", None) is lazy_frame)
            if not line <= frame.f_lineno <= end and not delayed_coverage:
                continue
            if frame.f_code != original:
                raise ValueError("Original query caller code changed")
            expected = eval(expression, frame.f_globals, frame.f_locals)
            if (len(expected) != 2 or expected[0] != sql
                    or parameter_keys(expected[1]) != key):
                raise ValueError("Original expanded SQL/parameter pair differs")
            return (name, line)
        frame = frame.f_back
    raise ValueError("Unregistered original query callsite")


def _render_read(sql, params):
    parameter_keys(params)
    if type(sql) is not str or not re.match(r"(?:select|with)\b|/\*", sql.lstrip(), re.IGNORECASE):
        raise ValueError("Fixed operation is read only")
    if sql.count("%s") != len(params):
        raise ValueError("Fixed query parameter count differs")
    parts = sql.split("%s")
    query = "".join(a + encode_parameter(b) for a, b in zip(parts, params, strict=False)) + parts[-1]
    return "select coalesce(jsonb_agg(__contract_row),'[]'::jsonb) from (" + query.rstrip(";") + ") __contract_row"

BRIDGE_VALIDATORS = {
    "publication_link": "08ab47833776071b317e75a88320d34d3c8a5393ed21c3c0ac0d1286972a8167",
    "publication_link_deferred": "a1e13c91649738b3e318e289d27d1a86d43cf2b7f39488676d3b55b063e44f05",
}


def _validator(name, function):
    import hashlib
    import sys
    from pathlib import Path

    module = sys.modules.get(name)
    path = getattr(module, "__file__", None)
    if (not path or Path(path).is_symlink()
            or hashlib.sha256(Path(path).read_bytes()).hexdigest() != BRIDGE_VALIDATORS[name]):
        raise ValueError("Reviewed publication validator is not loaded")
    return getattr(module, function)


def _actual_user(identity, values):
    from business_api.models import UserContext

    fields = {"user_id", "org_id", "role", "project_ids", "display_name", "force_password_change"}
    if (type(values) is not dict or set(values) != fields
            or values["user_id"] != identity["user_id"] or values["org_id"] != "local"
            or values["role"] not in {"admin", "super_admin"}
            or values["force_password_change"] is not False
            or type(values["display_name"]) is not str or type(values["project_ids"]) is not list
            or any(type(v) is not str or not v for v in values["project_ids"])):
        raise ValueError("Actual contract user context differs")
    return UserContext.model_validate(values)


async def _read_contract_inputs(session, identity, receipt, auth_me_user):
    """Private fixed operation, called only inside the session's fresh RO/RR.

    No SQL/function/runner argument is accepted. The runner dies when this
    operation returns; no allowed-pair accumulation survives a snapshot.
    """
    import base64
    import gzip
    import inspect
    import io

    from contract_transition_export import (
        PUBLICATION_LINK_SQL,
        PUBLICATION_MODE_SQL,
        PUBLICATION_STORED_SQL,
    )

    from business_api.deferred_project_publication import (
        read_project_input_status,
        target_for_status,
    )
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.project_runtime_outputs import read_project_runtime
    from business_api.runtime_snapshot_builder import (
        _compact_runtime_payload,
        _runtime_complete_snapshot_payload,
    )
    from business_api.runtime_snapshot_transfer import PAYLOAD_GZIP_KEY
    from costflow.services.project_facts import decode_project_facts
    from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION

    catalog = _compile_calls(verify_original_sources())
    user = _actual_user(identity, auth_me_user)
    mode = verify_reader_mode(session._publication_mode)
    active = True
    session.fixed_jsonb_type_counts = {}

    def runner(sql, params):
        if (not active or not session.read_only or session.info.transaction_status != 2
                or session._publication_identity != identity):
            raise ValueError("Fixed runtime snapshot context is no longer active")
        session.guard()
        verify_reader_mode(mode)
        site = _match_original_pair(catalog, inspect.currentframe().f_back, sql, params)
        session.fixed_read_site = {"function": site[0], "line": site[1]}
        rows = session._request(_render_read(sql, params), rows=True)
        session.guard()
        rows = restore_fixed_json_columns(rows, site, session.fixed_jsonb_type_counts)
        rows = restore_fixed_timestamp_column(rows, site)
        return restore_published_bytea(rows) if site == ("_published_rows", 131) else rows

    try:
        jobs = [job for job in receipt["jobs"] if job["job_type"] == "recalculate_project_rollups"]
        if len(jobs) != 1 or jobs[0]["status"] != "succeeded":
            raise ValueError("Original completed rollup required")
        job_id = jobs[0]["job_id"]
        modes = session.execute(PUBLICATION_MODE_SQL, (job_id,)).fetchall()
        linked = session.execute(PUBLICATION_LINK_SQL, ("local", job_id)).fetchall()
        if len(modes) != 1 or len(linked) != 1 or type(modes[0].get("request_scope")) is not dict:
            raise ValueError("Original publication rows unavailable")
        row = linked[0]
        scope = modes[0]["request_scope"]
        if row["request_scope"] != scope:
            raise ValueError("Same-snapshot publication mode differs")
        if scope.get("publication_mode") == "deferred_v1":
            status = read_project_input_status(runner, org_id="local", project_id="S0047")
            target = _validator("publication_link_deferred", "validate_deferred_row")(identity, receipt, row, status)
            if target != target_for_status(org_id="local", project_id="S0047", status=status):
                raise ValueError("Original sealed input target differs")
            metadata, stored_hash, revision, _ = read_project_runtime(
                runner, org_id="local", project_id="S0047", view_key="project_facts",
                metadata_only=False, encoded=True, expected_hash=row["stored_facts_hash"], input_target=target)
            compressed = metadata[PAYLOAD_GZIP_KEY]
            if stored_hash != row["stored_facts_hash"] or revision != str(row["facts_revision"]):
                raise ValueError("Original runtime target generation differs")
        elif "publication_mode" not in scope:
            _validator("publication_link", "validate_eager_row")(identity, receipt, row)
            stored = session.execute(PUBLICATION_STORED_SQL, ("local", job_id)).fetchall()
            if (len(stored) != 1 or stored[0]["content_hash"] != row["stored_facts_hash"]
                    or stored[0]["revision"] != row["facts_revision"]
                    or stored[0]["manifest"] != row["snapshot_manifest"]
                    or stored[0]["stored_bytes"] != row["stored_bytes"]):
                raise ValueError("Original stored publication generation differs")
            # PostgreSQL encode(base64) uses LF at its fixed wrap boundary.
            raw64 = stored[0]["payload_base64"]
            if type(raw64) is not str or len(raw64) > MAX_COMPRESSED_BYTES * 2:
                raise ValueError("Original stored transfer exceeds bound")
            compressed = base64.b64decode(raw64.replace("\n", ""), validate=True)
            status, target = None, None
        else:
            raise ValueError("Unrecognized persisted publication mode")
        if (type(compressed) is not bytes or not 0 < len(compressed) <= MAX_COMPRESSED_BYTES
                or len(compressed) != row["stored_bytes"]):
            raise ValueError("Original stored transfer length differs")
        with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
            raw = stream.read(64 * 1024 * 1024 + 1)
        if len(raw) > 64 * 1024 * 1024:
            raise ValueError("Original stored facts expansion exceeds bound")
        facts, _, _ = decode_project_facts(raw, expected_hash=row["stored_facts_hash"],
                                          expected_org_id="local", expected_project_id="S0047")
        if (facts["revision"] != str(row["facts_revision"])
                or facts["schema_version"] != row["snapshot_manifest"]["schema_version"]
                or len(facts["leaves"]) != row["snapshot_manifest"]["total_count"]):
            raise ValueError("Original facts content generation differs")
        financial_rows = facts["scope"]["project_financial_rows"]
        if (len(financial_rows) != 1 or financial_rows[0]["project_id"] != "S0047"
                or financial_rows[0]["values"]["financial_output_revision"] != row["financial_revision"]):
            raise ValueError("Original facts financial generation differs")
        provider = PostgresReadModelProvider("", org_id="local", query_runner=runner,
                                             query_runner_trust_jsonb=True)
        summary = _compact_runtime_payload("cost_summary", await _runtime_complete_snapshot_payload(
            provider, view_key="cost_summary", scope_key="S0047", user=user,
            project_ids=("S0047",), preferences={},
            presentation_contract_version=PRESENTATION_CONTRACT_VERSION))
        if (summary["state"] != "ready" or summary["complete"] is not True
                or summary["projection_revision"] != "cost_summary:" + str(row["output_revision"])
                or len(summary["rows"]) != 1
                or summary["rows"][0]["values"]["summary_project_id"] != "S0047"
                or summary["rows"][0]["values"]["financial_output_revision"] != row["financial_revision"]):
            raise ValueError("Original summary generation differs")
        verify_reader_mode(mode)
        return {"scope": "contract_original_db_inputs_not_http_or_export",
                "api_publication_mode": mode,
                "receipt": receipt, "publication": row, "input_status": status,
                "target_key": target, "facts": facts, "stored_gzip": compressed, "summary": summary,
                "auth_me_user": dict(auth_me_user), "preferences_verified": False}
    finally:
        active = False


def prepare_fixed_readers(bridge_root, reviewed_modules):
    """Load only the two exact reviewed validators after owner qualification.

    No runtime callback or SQL may be supplied; module bytes are pinned here as
    well as in the qualification's independently reviewed bridge manifest.
    """
    import hashlib
    import importlib.util
    import sys
    from pathlib import Path

    root = Path(bridge_root)
    if not root.is_absolute() or root.is_symlink():
        raise ValueError("Reviewed bridge root invalid")
    verify_original_sources()
    for name, digest in BRIDGE_VALIDATORS.items():
        path = root / (name + ".py")
        if (reviewed_modules.get(path.name) != digest or path.is_symlink()
                or hashlib.sha256(path.read_bytes()).hexdigest() != digest):
            raise ValueError("Reviewed fixed validator bytes differ")
        existing = sys.modules.get(name)
        if existing is not None:
            if Path(existing.__file__).resolve() != path.resolve():
                raise ValueError("Publication validator import collision")
        else:
            spec = importlib.util.spec_from_file_location(name, path)
            if spec is None or spec.loader is None:
                raise ValueError("Reviewed fixed validator cannot load")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            try:
                spec.loader.exec_module(module)
            except BaseException:
                if sys.modules.get(name) is module:
                    sys.modules.pop(name)
                raise
        _validator(name, "validate_eager_row" if name == "publication_link" else "validate_deferred_row")
    return len(_compile_calls(verify_original_sources())) - 1


def api_publication_mode(config):
    rows = config.get("Env") or []
    if type(rows) is not list or any(type(row) is not str or "=" not in row for row in rows):
        raise ValueError("API environment framing invalid")
    values = [row.split("=", 1)[1] for row in rows if row.startswith("BUSINESS_PROJECT_PUBLICATION_MODE=")]
    if len(values) > 1:
        raise ValueError("Duplicate API publication mode")
    mode = values[0] if values else "eager"
    if mode not in {"eager", "deferred_v1"}:
        raise ValueError("Invalid API publication mode")
    return mode


def verify_reader_mode(expected):
    from business_api.deferred_project_publication import deferred_publication_enabled

    if expected not in {"eager", "deferred_v1"}:
        raise ValueError("Bound API publication mode missing")
    actual = "deferred_v1" if deferred_publication_enabled() else "eager"
    if actual != expected:
        raise ValueError("Reader process mode differs from bound API mode")
    return actual


def restore_fixed_timestamp_column(rows, site):
    """Restore the one audited SQL timestamptz, never JSON/text date values.

    026_project_rollup_jobs.sql declares created_at timestamptz NOT NULL.
    The original provider converts psycopg datetime with isoformat(); PostgreSQL
    row JSON may shorten fractional seconds before this fixed transport sees it.
    Preserve its actual offset, then let the original provider render it.
    """
    import re
    from datetime import datetime

    if site != ('_project_financial_snapshot_rows', 1146):
        return rows
    result = []
    for row in rows:
        value = row.get('generated_at')
        if type(value) is not str or re.fullmatch(
                r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}'
                r'(?:\.[0-9]{1,6})?[+-][0-9]{2}:[0-9]{2}(?::[0-9]{2})?', value) is None:
            raise ValueError('Fixed SQL timestamptz encoding rejected')
        try:
            actual = datetime.fromisoformat(value)
        except ValueError:
            raise ValueError('Fixed SQL timestamptz encoding rejected') from None
        if actual.tzinfo is None or actual.utcoffset() is None:
            raise ValueError('Fixed SQL timestamptz timezone required')
        result.append({**row, 'generated_at': actual})
    return result
