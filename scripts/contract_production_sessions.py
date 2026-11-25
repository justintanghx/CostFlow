"""Bounded existing-container psql sessions for the fixed contract executor.

No process starts on import. Both clients live in the pinned DB container, so
draining the API/worker does not kill them. Runtime uses the existing API's DSN
decoded into validated private stdin fields, never argv/logs/files. No SET ROLE or authentication
fallback is offered. This module does not grant production migration authority.
"""

from __future__ import annotations

import hashlib
import json
import queue
import re
import subprocess
import threading
import time
import uuid
from contextlib import ExitStack, closing, contextmanager
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit


class SessionOutcomeUnknown(RuntimeError):
    """The response is missing; never resend or infer rollback from a timeout."""


def runtime_endpoint(dsn):
    """Validate, but do not rewrite, the original libpq URI or its TLS policy."""
    if (
        not isinstance(dsn, str)
        or len(dsn.encode()) > 8192
        or any(c in dsn for c in ("\n", "\r", "\x00"))
    ):
        raise ValueError("Invalid private runtime connection input")
    value = urlsplit(dsn)
    if value.scheme not in {"postgresql", "postgres"} or not value.hostname:
        raise ValueError("This provider requires the observed original URI form")
    options = parse_qs(value.query)
    if "connect_timeout" in options and (
        len(options["connect_timeout"]) != 1
        or not options["connect_timeout"][0].isdigit()
        or not 0 < int(options["connect_timeout"][0]) <= 5
    ):
        raise ValueError("Original runtime connection timeout is outside this provider bound")
    # File-based TLS/client-service configuration cannot silently change meaning
    # when executed in a different existing container. Such transports need a
    # separately verified path, not a fallback that drops these options.
    if set(options) & {
        "service",
        "passfile",
        "sslcert",
        "sslkey",
        "sslrootcert",
        "sslcrl",
        "sslcrldir",
        "host",
        "hostaddr",
        "port",
        "dbname",
        "user",
        "password",
    }:
        raise ValueError("Runtime URI has unqualified indirect connection settings")
    if unquote(value.username or "") != "costflow_business":
        raise ValueError("Runtime connection identity differs")
    return dict(
        host=value.hostname, port=value.port or 5432, dbname=unquote(value.path.lstrip("/"))
    )


def runtime_pgoptions(value):
    """Only the observed public JIT switch, not arbitrary libpq options."""
    if value not in ("", "-c jit=off"):
        raise ValueError("Runtime PGOPTIONS is not the fixed reviewed setting")
    return value


def runtime_private_fields(dsn, sslmode, options):
    """Decode only supported URI fields into private stdin, never a dbname URI."""
    endpoint = runtime_endpoint(dsn)
    value = urlsplit(dsn)
    query = parse_qs(value.query, keep_blank_values=True)
    if set(query) - {"sslmode", "connect_timeout"} or any(len(v) != 1 for v in query.values()):
        raise ValueError("URI contains unsupported or duplicate runtime parameters")
    if query.get("sslmode", [sslmode]) != [sslmode]:
        raise ValueError("Runtime SSL policy differs")
    if query.get("connect_timeout") and (not query["connect_timeout"][0].isdigit() or not 0 < int(query["connect_timeout"][0]) <= 5):
        raise ValueError("Runtime timeout outside bound")
    if value.password is None:
        raise ValueError("Existing explicit runtime password is required")
    fields = [endpoint["host"], str(endpoint["port"]), endpoint["dbname"],
              unquote(value.username or "", errors="strict"),
              unquote(value.password, errors="strict"), sslmode,
              runtime_pgoptions(options), query.get("connect_timeout", ["5"])[0]]
    if any(not isinstance(v, str) or any(c in v for c in "\r\n\x00") for v in fields):
        raise ValueError("Runtime field cannot be safely framed")
    return ("\n".join(fields) + "\n").encode("utf-8")


def quote_parameter(value):
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("Only reviewed string parameters are supported")
    # Explicit escape strings do not depend on standard_conforming_strings.
    return "E'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


class ExistingPsqlSession:
    """Small fixed-statement adapter; missing replies permanently poison it."""

    def __init__(
        self,
        process,
        *,
        endpoint,
        guard,
        deadline,
        allowed,
        parameters,
        read_only=True,
        clock=time.monotonic,
    ):
        self.process, self.guard, self.deadline, self.clock = process, guard, deadline, clock
        self.allowed = frozenset(hashlib.sha256(s.encode()).hexdigest() for s in allowed)
        self.parameters = frozenset(tuple(row) for row in parameters)
        self._publication_identity = None
        self._publication_mode = None
        self._publication_pairs = frozenset()
        self.read_only = read_only
        self.info = SimpleNamespace(**endpoint, transaction_status=0)
        self.unknown = self.closed = False
        self._writers = []
        self.sender_sealed = False
        self.lines = queue.Queue(maxsize=4)
        self.stderr_bytes = 0
        self.stderr_categories = set()
        self.sqlstates = set()
        self.protocol_phase = "created"
        self.failure_category = None
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._errors = threading.Thread(target=self._read_errors, daemon=True)
        self._reader.start()
        self._errors.start()

    def _read(self):
        try:
            while True:
                line = self.process.stdout.readline(16 * 1024 * 1024 + 1)
                if len(line) > 16 * 1024 * 1024:
                    self.lines.put(ValueError("Response exceeds fixed bound"))
                    return
                self.lines.put(line)
                if not line:
                    return
        except BaseException:
            self.lines.put(RuntimeError("Response pipe failed"))

    def _read_errors(self):
        # Inspect transient bounded bytes, retain only fixed categories/SQLSTATE.
        tail = b""
        categories = {
            b"password authentication failed": "password_authentication_failed",
            b"could not translate host name": "hostname_resolution_failed",
            b"connection refused": "connection_refused",
            b"no pg_hba.conf entry": "hba_rejected",
            b"database ": "database_diagnostic",
            b"does not exist": "object_does_not_exist",
            b"invalid uri": "invalid_uri",
            b"permission denied": "permission_denied",
            b"fatal:": "fatal",
            b"error:": "error",
        }
        while chunk := self.process.stderr.read(4096):
            self.stderr_bytes = min(65536, self.stderr_bytes + len(chunk))
            combined = tail + chunk
            lower = combined.lower()
            self.stderr_categories.update(tag for token, tag in categories.items() if token in lower)
            self.sqlstates.update(x.decode() for x in re.findall(rb"(?:ERROR|FATAL):\s+([0-9A-Z]{5})(?:\s|:|$)", combined) if x.decode() in {"28P01", "28000", "3D000", "42501", "42601", "08001", "08006", "57014", "42704"})
            tail = combined[-256:]

    def diagnostic(self):
        return {
            "phase": self.protocol_phase,
            "failure_category": self.failure_category,
            "process_exit": self.process.poll(),
            "stderr_bytes": self.stderr_bytes,
            "stderr_categories": sorted(self.stderr_categories),
            "sqlstates": sorted(self.sqlstates),
            "unknown": self.unknown,
            "sender_sealed": self.sender_sealed,
            "response_lines": getattr(self, "response_lines", 0),
            "response_failure": getattr(self, "response_failure", None),
            "fixed_read_site": getattr(self, "fixed_read_site", None),
        }

    def _remaining(self):
        self.guard()
        remaining = min(35, self.deadline - self.clock())
        if remaining <= 0:
            raise SessionOutcomeUnknown("Existing session deadline exhausted")
        return remaining

    def _request(self, sql, *, rows=False):
        if self.unknown or self.closed:
            raise SessionOutcomeUnknown("Existing session cannot be reused")
        self.response_lines = 0
        self.response_failure = None
        marker = "__contract_" + uuid.uuid4().hex
        packet = sql.rstrip(";") + ";\n\\echo " + marker + "\n"
        try:
            self.protocol_phase = "write_packet"
            self._write_bytes(packet.encode())
            self.protocol_phase = "read_response"
            output = []
            while True:
                line = self.lines.get(timeout=self._remaining())
                if isinstance(line, BaseException) or not line:
                    self.response_failure = "pipe_or_bound_failure"
                    raise SessionOutcomeUnknown("Existing session exited without response")
                text = line.decode().rstrip("\r\n")
                if text == marker:
                    break
                output.append(text)
                self.response_lines = len(output)
                if len(output) > 1:
                    self.response_failure = "multiple_physical_response_lines"
                    raise SessionOutcomeUnknown("Unexpected response shape")
            if rows:
                if len(output) != 1:
                    self.response_failure = "missing_query_response"
                    raise SessionOutcomeUnknown("Missing query response")
                result = json.loads(output[0], parse_float=Decimal)
                if not isinstance(result, list):
                    self.response_failure = "non_array_query_response"
                    raise SessionOutcomeUnknown("Invalid query response")
                return result
            if output:
                self.response_failure = "unexpected_command_output"
                raise SessionOutcomeUnknown("Unexpected command response")
            return []
        except BaseException as exc:
            if isinstance(exc, queue.Empty):
                self.response_failure = "deadline_or_response_timeout"
            self.failure_category = type(exc).__name__
            self.unknown = True
            self.info.transaction_status = 4
            raise SessionOutcomeUnknown(
                "Existing session response requires independent readback"
            ) from None

    def _write_bytes(self, raw):
        self._remaining()
        written = queue.Queue(maxsize=1)

        def write():
            try:
                self.process.stdin.write(raw)
                self.process.stdin.flush()
                written.put(True)
            except BaseException:
                written.put(False)

        writer = threading.Thread(target=write, daemon=True)
        self._writers.append(writer)
        writer.start()
        if written.get(timeout=self._remaining()) is not True:
            raise SessionOutcomeUnknown("Existing session write failed")

    def register_contract_publication(self, identity, expected_receipt):
        """Derive exact query/parameter PAIRS from our actual original receipt.

        Only the production provider's runtime session has a bound identity.
        Maintenance and recovery sessions cannot acquire this query family.
        """
        from contract_publication_queries import parameter_keys
        from contract_transition_export import publication_pairs
        from contract_transition_readback import SET_REPEATABLE_READ, TRANSACTION, read_receipt

        if not self.read_only or self._publication_identity is None or identity != self._publication_identity:
            raise ValueError("Original runtime publication identity required")
        self.guard()
        expected = {**expected_receipt["receipt"], "source_hash": expected_receipt["source_hash"]}
        with self.transaction(read_only=True):
            self.execute(SET_REPEATABLE_READ)
            if self.execute(TRANSACTION).fetchall() != [{"readonly": "on", "isolation": "repeatable read"}]:
                raise ValueError("Publication registration requires fresh RO/RR")
            actual = read_receipt(self, identity, expected, require_completed=True)
            if actual != expected_receipt:
                raise ValueError("Original publication receipt differs")
            pairs = frozenset((hashlib.sha256(sql.encode()).hexdigest(), parameter_keys(params))
                              for sql, params in publication_pairs(identity, actual))
        if self._publication_pairs and self._publication_pairs != pairs:
            raise ValueError("Publication registration cannot change original jobs")
        self._publication_pairs = pairs
        return len(pairs)

    async def read_contract_export_inputs(self, identity, expected_receipt, auth_me_user):
        """Fixed original receipt -> publication -> original summary operation.

        Runtime only; no SQL, callback, provider, alternate identity or capability
        is accepted. Every operation owns a NEW independent read-only snapshot.
        """
        import copy

        from contract_publication_queries import _read_contract_inputs, verify_original_sources
        from contract_transition_readback import SET_REPEATABLE_READ, TRANSACTION, read_receipt

        if (not self.read_only or self._publication_identity is None
                or self._publication_identity != identity or self.info.transaction_status != 0):
            raise ValueError("Original idle runtime session required")
        verify_original_sources()
        from contract_publication_queries import verify_reader_mode

        verify_reader_mode(self._publication_mode)
        identity, expected_receipt, auth_me_user = copy.deepcopy((identity, expected_receipt, auth_me_user))
        self.register_contract_publication(identity, expected_receipt)
        with self.transaction(read_only=True):
            self.execute(SET_REPEATABLE_READ)
            if self.execute(TRANSACTION).fetchall() != [{"readonly": "on", "isolation": "repeatable read"}]:
                raise ValueError("Fixed publication operation requires fresh RO/RR")
            expected = {**expected_receipt["receipt"], "source_hash": expected_receipt["source_hash"]}
            actual = read_receipt(self, identity, expected, require_completed=True)
            if actual != expected_receipt:
                raise ValueError("Original receipt changed before fixed publication operation")
            return await _read_contract_inputs(self, identity, actual, auth_me_user)

    def read_contract_source_preview(self, identity, capture_reference):
        """One fixed runtime-only preview query and exact original identity tuple."""
        import base64
        import binascii

        from contract_publication_queries import _render_read, verify_original_sources
        from contract_source_preflight import (
            SOURCE_CHUNK_BYTES,
            SOURCE_CHUNK_SQL,
            SOURCE_PREVIEW_SQL,
            _json,
            durable_source_limit,
        )
        from contract_transition_readback import SET_REPEATABLE_READ, TRANSACTION

        from business_api.file_imports import MAX_IMPORT_FILE_BYTES

        if (not self.read_only or self._publication_identity is None
                or identity != self._publication_identity or self.info.transaction_status != 0):
            raise ValueError('Original idle runtime source identity required')
        self.guard()
        verify_original_sources()
        params = tuple(self._publication_identity[k] for k in ('org_id', 'user_id', 'run_id'))
        with self.transaction(read_only=True):
            self.execute(SET_REPEATABLE_READ)
            if self.execute(TRANSACTION).fetchall() != [{'readonly': 'on', 'isolation': 'repeatable read'}]:
                raise ValueError('Source preview requires fresh RO/RR')
            header = self._request(_render_read(SOURCE_PREVIEW_SQL, params), rows=True)
            if len(header) != 1:
                raise ValueError('Source preview row missing or ambiguous')
            row = dict(header[0])
            length = row.pop('body_length', None)
            # jsonb rendering/escaping and durable metadata can expand the
            # original upload. Keep the original upload cap and a separate
            # conservative expansion bound, without changing global line size.
            if (type(row.get('file_bytes')) is not int or not 0 < row['file_bytes'] <= MAX_IMPORT_FILE_BYTES
                    or type(length) is not int or not 0 < length <= durable_source_limit(capture_reference, row.get('filename'))):
                raise ValueError('Source preview durable size rejected')
            body = bytearray()
            for offset in range(0, length, SOURCE_CHUNK_BYTES):
                size = min(SOURCE_CHUNK_BYTES, length - offset)
                pieces = self._request(_render_read(SOURCE_CHUNK_SQL, (offset + 1, size, *params)), rows=True)
                if len(pieces) != 1 or set(pieces[0]) != {'chunk'} or type(pieces[0]['chunk']) is not str:
                    raise ValueError('Source preview chunk shape rejected')
                try:
                    chunk = base64.b64decode(pieces[0]['chunk'], validate=True)
                except (ValueError, binascii.Error):
                    raise ValueError('Source preview chunk encoding rejected') from None
                if len(chunk) != size:
                    raise ValueError('Source preview chunk length changed')
                body.extend(chunk)
            if len(body) != length:
                raise ValueError('Source preview total length changed')
            decoded = _json(body.decode('utf-8'))
            if type(decoded) is not dict or row.pop('request_bound', None) is not True:
                raise ValueError('Source preview durable body rejected')
            fingerprint = row.pop('parsed_fingerprint', None)
            if type(fingerprint) is not str or not re.fullmatch('[0-9a-f]{64}', fingerprint):
                raise ValueError('Source preview fingerprint rejected')
            row['parsed_state'] = json.dumps(decoded, ensure_ascii=False, allow_nan=False)
            row['preview_metadata'] = json.dumps({'parsed_fingerprint': fingerprint, 'request': {
                'org_id': row['org_id'], 'import_type': row['import_type'], 'base_revision': row['base_revision']}})
            return [row]

    def execute(self, sql, params=None):
        from contract_publication_queries import encode_parameter, parameter_keys
        from contract_transition_export import PUBLICATION_QUERIES

        publication = sql in PUBLICATION_QUERIES
        if publication:
            pair = (hashlib.sha256(sql.encode()).hexdigest(), parameter_keys(params) if params is not None else None)
            if (not self.read_only or self.info.transaction_status != 2
                    or pair not in self._publication_pairs):
                raise ValueError("Publication SQL/parameter pair is not registered")
        timeout = re.fullmatch(
            r"set local (?:statement_timeout|lock_timeout)='([0-9]+)(ms|s)'", sql
        )
        if timeout:
            milliseconds = int(timeout[1]) * (1000 if timeout[2] == "s" else 1)
            if not 0 < milliseconds <= 30000:
                raise ValueError("SQL timeout outside fixed bound")
        elif not publication and hashlib.sha256(sql.encode()).hexdigest() not in self.allowed:
            raise ValueError("Statement is not in the fixed reviewed package")
        if self.read_only and not (sql.lstrip().lower().startswith(("select ", "with ", "set "))):
            raise ValueError("Read-only session cannot execute a mutation")
        query = sql.lstrip().lower().startswith(("select ", "with "))
        if params is not None:
            params = tuple(params)
            if (not publication and params not in self.parameters) or sql.count("%s") != len(params):
                raise ValueError("Parameters are not in the fixed reviewed package")
            parts = sql.split("%s")
            sql = (
                "".join(a + (encode_parameter(b) if publication else quote_parameter(b))
                        for a, b in zip(parts, params, strict=False))
                + parts[-1]
            )
        if query:
            sql = (
                "select coalesce(jsonb_agg(__contract_row),'[]'::jsonb) from ("
                + sql.rstrip(";")
                + ") __contract_row"
            )
        result = self._request(sql, rows=query)
        return SimpleNamespace(
            fetchall=lambda: result, fetchone=lambda: result[0] if result else None
        )

    @contextmanager
    def transaction(self, *, read_only=None):
        if self.info.transaction_status != 0:
            raise ValueError("Idle independent session required")
        readonly = self.read_only if read_only is None else read_only
        if type(readonly) is not bool or (self.read_only and not readonly):
            raise ValueError("Read-only session cannot be upgraded")
        remaining_ms = max(1, int(self._remaining() * 1000))
        idle_ms = min(30000, remaining_ms)
        self._request(
            ("BEGIN READ ONLY" if readonly else "BEGIN")
            + f"; SET LOCAL idle_in_transaction_session_timeout='{idle_ms}ms'"
            + f"; SET LOCAL statement_timeout='{idle_ms}ms'"
        )
        self.info.transaction_status = 2
        try:
            yield
            self._remaining()
        except BaseException:
            if not self.unknown:
                self._request("ROLLBACK")
                self.info.transaction_status = 0
            raise
        else:
            self._request("ROLLBACK" if readonly else "COMMIT")
            self.info.transaction_status = 0

    def seal_sender(self):
        """Stop only our local transport; backend disappearance is proved separately.

        Never close a buffered pipe while its writer may hold its lock. A failed
        kill/wait/join remains unknown and cannot authorize ledger reconciliation.
        """
        self.unknown = True
        if self.sender_sealed:
            return
        try:
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait(timeout=3)
            if self.process.poll() is None:
                raise SessionOutcomeUnknown("Local sender exit is unconfirmed")
            until = time.monotonic() + 3
            for writer in self._writers:
                writer.join(timeout=max(0, until - time.monotonic()))
                if writer.is_alive():
                    raise SessionOutcomeUnknown("Pending sender has not exited")
            self.process.stdin.close()
        except BaseException:
            raise SessionOutcomeUnknown("Sender closure is unconfirmed") from None
        self.sender_sealed = True

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.unknown:
            self.seal_sender()
        # Closing the pipe does not assert rollback. A missing process exit must
        # remain unknown; no second SQL/COMMIT/ROLLBACK is sent after uncertainty.
        try:
            if self.unknown and self.process.poll() is None:
                self.process.kill()
                self.process.wait(timeout=3)
            self.process.stdin.close()
        finally:
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
                raise SessionOutcomeUnknown("Session close needs backend readback") from None
        if self.process.returncode != 0:
            raise SessionOutcomeUnknown("Session exit requires backend readback")


def launch_existing_session(
    *,
    container_id,
    maintenance,
    maintenance_role="postgres",
    runtime_dsn=None,
    runtime_sslmode=None,
    runtime_options="",
    endpoint,
    guard,
    deadline,
    allowed,
    parameters,
    read_only=True,
    popen=subprocess.Popen,
):
    """Explicit launcher, never called by imports or a standalone CLI."""
    guard()
    if not re.fullmatch("[0-9a-f]{64}", container_id):
        raise ValueError("Exact existing database container ID required")
    args = ["docker", "exec", "-i", "-u", "postgres", "-e", "PGCONNECT_TIMEOUT=5", container_id]
    if maintenance_role not in {"postgres", "supabase_admin"} or (
        not maintenance and maintenance_role != "postgres"
    ):
        raise ValueError("Unsupported explicit maintenance role")
    if maintenance:
        if runtime_dsn is not None or endpoint != dict(host=None, port=None, dbname="postgres"):
            raise ValueError("Original maintenance socket identity required")
        if maintenance_role == "supabase_admin":
            # Original phase9 owner channel, not SET ROLE or runtime escalation.
            # Use existing container authentication; never fetch credentials or retry
            # a different identity. Explicit socket prevents inherited PGHOST routing.
            args = ["docker", "exec", "-i", "-e", "PGCONNECT_TIMEOUT=5", container_id,
                    "psql", "-X", "-w", "-qAt", "-v", "ON_ERROR_STOP=1",
                    "-h", "/var/run/postgresql", "-U", "supabase_admin", "-d", "postgres"]
        else:
            args += ["psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "postgres"]
    else:
        if runtime_endpoint(runtime_dsn) != endpoint:
            raise ValueError("Original runtime endpoint differs from reviewed identity")
        uri_mode = parse_qs(urlsplit(runtime_dsn).query).get("sslmode", [])
        mode = (
            runtime_sslmode
            if runtime_sslmode is not None
            else (uri_mode[0] if len(uri_mode) == 1 else None)
        )
        if mode not in {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}:
            raise ValueError("Original runtime SSL policy is not bound")
        if uri_mode and uri_mode != [mode]:
            raise ValueError("Original URI SSL policy differs")
        private_fields = runtime_private_fields(runtime_dsn, mode, runtime_options)
        args += [
            "sh",
            "-c",
            "IFS= read -r PGHOST && IFS= read -r PGPORT && IFS= read -r PGDATABASE && "
            "IFS= read -r PGUSER && IFS= read -r PGPASSWORD && IFS= read -r PGSSLMODE && "
            "IFS= read -r PGOPTIONS && IFS= read -r PGCONNECT_TIMEOUT || exit 1; "
            "export PGHOST PGPORT PGDATABASE PGUSER PGPASSWORD PGSSLMODE PGOPTIONS PGCONNECT_TIMEOUT; "
            "exec psql -X -w -qAt -v ON_ERROR_STOP=1",
        ]
    process = popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    session = ExistingPsqlSession(
        process,
        endpoint=endpoint,
        guard=guard,
        deadline=deadline,
        allowed=allowed,
        parameters=parameters,
        read_only=read_only,
    )
    try:
        if not maintenance:
            session._write_bytes(private_fields)
        return session
    except BaseException:
        session.unknown = True
        session.close()
        raise


def fixed_statement_package(root, org_ids, *, transition_identity=None):
    """Only existing fixed executor statements and the reviewed snapshot scope."""
    from contract_schema_executor import (
        BASELINE_ABSENT,
        FIXED_DDL_PRIVILEGES,
        LEDGER,
        RECLAIMED_ROLE_SQL,
    )
    from contract_schema_metadata import metadata_sql

    from business_api import source_contract_schema as schema
    from business_api.source_contract_rebuild import TABLES

    pair = schema.migration_contracts(root)
    statements = [
        LEDGER,
        "select current_setting('jit') as jit",
        BASELINE_ABSENT,
        FIXED_DDL_PRIVILEGES,
        RECLAIMED_ROLE_SQL,
        metadata_sql(),
        schema.schema_readback_sql(),
        "set transaction read only",
        "select current_database() as database,host(inet_server_addr()) as host,inet_server_port() as port",
        "select system_identifier::text from pg_control_system()",
        "select current_user as role,rolsuper,rolbypassrls from pg_roles where rolname=current_user",
        "select current_user as role,session_user",
        "select ssl from pg_stat_ssl where pid=pg_backend_pid()",
        "select pg_backend_pid() as backend_pid,backend_start::text as backend_start from pg_stat_activity where pid=pg_backend_pid()",
        "select prosrc from pg_proc where oid=to_regprocedure('public.protect_source_contract_recovery()')",
        "insert into public.phase9_shadow_migrations (migration_version,filename,sha256) values (%s,%s,%s)",
        "lock table " + ",".join("public." + t for t in TABLES) + " in share mode",
        *(row["sql"] for row in pair),
    ]
    statements.extend(
        f"select to_jsonb(t) as row_data from public.{table} t "
        f"where org_id=%s and ({predicate.replace('{alias}', 't')}) order by {order}"
        for table, (order, predicate) in TABLES.items()
    )
    parameters = [(org_id,) for org_id in org_ids]
    parameters.extend((row["version"], row["filename"], row["ledger_sha256"]) for row in pair)
    if transition_identity is not None:
        from contract_transition_identity import ContractTransitionIdentity
        from contract_transition_readback import snapshot_statement_package

        if type(transition_identity) is not ContractTransitionIdentity:
            raise ValueError("Exact bound contract transition identity required")
        if transition_identity.org_id not in org_ids:
            raise ValueError("Transition identity is outside admitted business scope")
        # Explicit public fields only. Never serialize the identity dataclass:
        # bearer, preview token and actor session must not enter SQL parameters.
        public_identity = {key: getattr(transition_identity, key)
                           for key in ("org_id", "user_id", "run_id", "rebuild_id")}
        readback_statements, readback_parameters = snapshot_statement_package(public_identity)
        statements.extend(readback_statements)
        parameters.extend(readback_parameters)
    return statements, parameters


@contextmanager
def open_schedule_sessions(root, *, container_id, system_identifier, runtime_dsn,
                           runtime_endpoint_proof, runtime_server_ip, sslmode, pgoptions, guard, deadline):
    """Open the existing maintenance and runtime channels for the checksum-pinned 093 only."""
    from business_api.source_schedule_schema import schema_readback_sql
    from contract_schema_executor import (
        LEDGER, SCHEDULE_LOCK, SCHEDULE_OWNER, SCHEDULE_RECORD, SCHEDULE_ROWS, fixed_schedule_sql,
    )
    from phase9_shadow_gate import MIGRATION_LOCK_KEY

    system_sql = "select system_identifier::text as id from pg_control_system()"
    runtime_sql = ("select current_user as role,session_user as login,current_database() as db,"
                   "host(inet_server_addr()) as ip,inet_server_port() as port")
    if not re.fullmatch(r"[0-9]+", system_identifier) or runtime_endpoint(runtime_dsn) != runtime_endpoint_proof:
        raise ValueError("Schedule database identity differs from the reviewed target")
    with ExitStack() as stack:
        common = dict(container_id=container_id, guard=guard, deadline=deadline, parameters=())
        owner = stack.enter_context(closing(launch_existing_session(
            **common, maintenance=True, maintenance_role="postgres", read_only=False,
            endpoint=dict(host=None, port=None, dbname="postgres"),
            allowed=(system_sql, LEDGER, SCHEDULE_OWNER, SCHEDULE_LOCK, SCHEDULE_ROWS, SCHEDULE_RECORD,
                     fixed_schedule_sql(root), f"select pg_advisory_xact_lock({MIGRATION_LOCK_KEY}) as migration_lock"),
        )))
        runtime = stack.enter_context(closing(launch_existing_session(
            **common, maintenance=False, read_only=True, endpoint=runtime_endpoint_proof,
            runtime_dsn=runtime_dsn, runtime_sslmode=sslmode, runtime_options=pgoptions,
            allowed=(runtime_sql, "set transaction read only", schema_readback_sql()),
        )))
        with owner.transaction(read_only=True):
            if owner.execute(system_sql).fetchone() != {"id": system_identifier}:
                raise ValueError("Schedule maintenance connection reached a different PostgreSQL system")
        with runtime.transaction(read_only=True):
            actual = runtime.execute(runtime_sql).fetchone()
            expected = dict(role="costflow_business", login="costflow_business", db="postgres",
                            ip=runtime_server_ip, port=runtime_endpoint_proof["port"])
            if actual != expected:
                raise ValueError("Schedule runtime connection reached a different role or endpoint")
        guard()
        yield owner, runtime


def open_contract_sessions(owner, release_io):
    """Concrete provider called only by the original admitted single-lock entry.

    This opens no network or new container. The one existing runtime credential
    is used only for its original database/account and never enters a tool/log
    argument. No credentials are written to disk or retained in the adapter.
    """
    from contract_production_admission import ContractProductionAdmission
    from contract_schema_metadata import metadata_sql

    admission = release_io.contract_admission
    if type(admission) is not ContractProductionAdmission:
        raise ValueError("Exact contract admission required")
    admission.guard(release_io, owner)
    target = admission.target(release_io, owner)
    proof = admission.qualification
    origin = proof["runtime_origin"]
    api = release_io.inspect(release_io.cfg["managed_names"][0])
    if (
        api["Id"] != origin["container_id"]
        or api["Image"] != origin["image"]
        or api["Image"] != release_io.plan["current_image"]
        or not api["State"]["Running"]
        or api["Config"]["Labels"].get("com.costflow.source.commit") != origin["source_commit"]
    ):
        raise ValueError("Existing runtime credential origin changed")
    values = [
        row.split("=", 1)[1]
        for row in api["Config"].get("Env", [])
        if row.startswith("BUSINESS_DB_DSN=")
    ]
    if len(values) != 1:
        raise ValueError("Original runtime connection input is ambiguous")
    environment = dict(row.split("=", 1) for row in api["Config"].get("Env", []) if "=" in row)
    if any(
        environment.get(name)
        for name in (
            "PGSSLROOTCERT",
            "PGSSLCERT",
            "PGSSLKEY",
            "PGSSLCRL",
            "PGSSLCRLDIR",
            "PGSERVICE",
            "PGSERVICEFILE",
            "PGPASSFILE",
        )
    ):
        raise ValueError("Original runtime has unqualified file or indirect libpq settings")
    options = runtime_pgoptions(environment.get("PGOPTIONS", ""))
    if options != proof["connection_channels"]["runtime"]["pgoptions"]:
        raise ValueError("Original runtime PGOPTIONS changed")
    modes = parse_qs(urlsplit(values[0]).query).get("sslmode", [])
    sslmode = modes[0] if len(modes) == 1 else environment.get("PGSSLMODE", "prefer")
    if sslmode != proof["connection_channels"]["runtime"]["sslmode"]:
        raise ValueError("Original runtime SSL policy changed")
    statements, parameters = fixed_statement_package(
        admission.root, proof["business_fence"]["org_ids"]
    )
    runtime_statements, runtime_parameters = fixed_statement_package(
        admission.root, proof["business_fence"]["org_ids"],
        transition_identity=getattr(release_io, "contract_transition_identity", None),
    )
    deadline = time.monotonic() + (release_io.deadline - release_io.clock()).total_seconds() - 1

    def guard():
        admission.guard(release_io, owner)

    sessions = []
    try:
        for maintenance in (True, False):
            connection = launch_existing_session(
                container_id=target["container_id"],
                maintenance=maintenance,
                maintenance_role=admission.maintenance_role() if maintenance else "postgres",
                runtime_dsn=None if maintenance else values[0],
                runtime_sslmode=None if maintenance else sslmode,
                runtime_options="" if maintenance else options,
                endpoint=admission.session_endpoint(maintenance=maintenance),
                guard=guard,
                deadline=deadline,
                allowed=statements if maintenance else runtime_statements,
                parameters=parameters if maintenance else runtime_parameters,
                read_only=not maintenance,
            )
            sessions.append(connection)
            if not maintenance:
                from contract_transition_identity import ContractTransitionIdentity

                identity = getattr(release_io, "contract_transition_identity", None)
                if type(identity) is ContractTransitionIdentity:
                    connection._publication_mode = getattr(release_io, "contract_publication_mode", None)
                    connection._publication_identity = {key: getattr(identity, key)
                        for key in ("org_id", "user_id", "run_id", "rebuild_id")}
            with connection.transaction(read_only=True):
                admission.sql_budget(connection)
                connection.backend_identity = connection.execute(
                    "select pg_backend_pid() as backend_pid,backend_start::text as backend_start from pg_stat_activity where pid=pg_backend_pid()"
                ).fetchone()
                row = connection.execute(
                    "select current_database() as database,host(inet_server_addr()) as host,"
                    "inet_server_port() as port"
                ).fetchone()
                if row != admission.server_endpoint(maintenance=maintenance):
                    raise ValueError("Actual production session endpoint differs")
                proxy = SimpleNamespace(_execute=lambda c, sql: c.execute(sql))
                admission.verify_session(proxy, connection, maintenance=maintenance)
                if maintenance:
                    system = connection.execute(
                        "select system_identifier::text from pg_control_system()"
                    ).fetchone()
                    if system != {"system_identifier": target["system_identifier"]}:
                        raise ValueError("Actual maintenance system differs")
                    metadata = connection.execute(metadata_sql()).fetchone()["json_build_object"]
                    if metadata != proof["creator_metadata"]:
                        raise ValueError("Current creator metadata differs from independent review")
                if not maintenance and options:
                    if connection.execute("select current_setting('jit') as jit").fetchone() != {"jit": "off"}:
                        raise ValueError("Runtime JIT setting differs")
                admission.sql_budget(connection)
        return sessions[0], sessions[1], metadata
    except BaseException:
        errors = []
        for connection in sessions:
            try:
                connection.close()
            except BaseException as exc:
                errors.append(type(exc).__name__)
        if errors:
            raise SessionOutcomeUnknown(
                "Failed provider setup also needs session close readback"
            ) from None
        raise
    finally:
        values.clear()


RECONCILE_BACKEND = (
    "select state,xact_start::text as xact_start from pg_stat_activity "
    "where pid=%s::integer and backend_start::text=%s"
)


def open_reconciliation_session(database):
    """Fresh READ ONLY channel, only after proving the uncertain writer quiescent.

    A baseline observation while the original transaction is still active is not
    proof of rollback. No CANCEL/terminate, writer retry, or new write session.
    """
    old = database.maintenance
    identity = getattr(old, "backend_identity", None)
    if not getattr(old, "unknown", False) or not identity:
        raise SessionOutcomeUnknown("Original writer identity is not available for reconciliation")
    old.seal_sender()
    if not old.sender_sealed:
        raise SessionOutcomeUnknown("Sender closure is unconfirmed")
    admission, release_io, owner = database.admission, database.release_io, database.owner
    admission.guard(release_io, owner)
    target = admission.target(release_io, owner)
    # This maintenance reader only reconciles the uncertain schema writer. It
    # must not inherit runtime business-transition queries or identity tuples.
    statements, parameters = fixed_statement_package(
        admission.root, admission.qualification["business_fence"]["org_ids"]
    )
    statements.append(RECONCILE_BACKEND)
    identity_params = (str(identity["backend_pid"]), identity["backend_start"])
    parameters.append(identity_params)
    reader = launch_existing_session(
        container_id=target["container_id"],
        maintenance=True,
        maintenance_role=admission.maintenance_role(),
        endpoint=admission.session_endpoint(maintenance=True),
        guard=lambda: admission.guard(release_io, owner),
        deadline=time.monotonic() + (release_io.deadline - release_io.clock()).total_seconds() - 1,
        allowed=statements,
        parameters=parameters,
        read_only=True,
    )
    try:
        with reader.transaction():
            admission.sql_budget(reader)
            system = reader.execute(
                "select system_identifier::text from pg_control_system()"
            ).fetchone()
            if system != {"system_identifier": target["system_identifier"]}:
                raise ValueError("Reconciliation database identity changed")
            rows = reader.execute(RECONCILE_BACKEND, identity_params).fetchall()
            if rows:
                raise SessionOutcomeUnknown("Original writer backend is not proven gone")
        release_io.active_contract_sessions = (*release_io.active_contract_sessions, reader)
        return reader
    except BaseException:
        reader.close()
        raise
