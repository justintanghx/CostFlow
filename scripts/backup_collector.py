"""Import-safe, target-local selected-content reader. No deployment acceptance.

Caller owns independently hash-bound scope/spec approval and the deployment lock.
No shell, SQL restore, scratch archive, credentials, or diagnostic output is used.
Docker-client termination cannot prove a server-side query stopped; SQL timeouts
bound that residual risk. This module has no automatic execution entry point.
"""

import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import threading
import time

from copy_extract import Extractor


class CollectionError(RuntimeError):
    pass


def projection_extractor(spec):
    # One 494-project publication added 494**2 rows. The reviewed nine-table
    # projection can spend up to 32 MiB of its existing 64 MiB digest allowance
    # on this table. Unrelated projections retain the ordinary per-table bound.
    if canonical_hash(spec) == "4c1cbada4a9d53ab1d027878ef9c14419d92033aab0202fe10d0db0c89fe7239":
        return Extractor(spec, table_row_limits={"business_project_financial_publications": 32 * 1024**2 // 32})
    return Extractor(spec)


def canonical_hash(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class StreamRunner:
    """Synchronous bounded subprocess runner; stderr is discarded, never echoed."""

    def stream(self, argv, feed, *, input=None, timeout=600, producer=None):
        children = []
        done = threading.Event()
        errors = []
        deadline = time.monotonic() + timeout

        def launch(args, stdin):
            p = subprocess.Popen(
                args,
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                shell=False,
                start_new_session=(os.name == "posix"),
            )
            children.append(p)
            return p

        try:
            upstream = launch(producer, subprocess.DEVNULL) if producer else None
            p = launch(argv, upstream.stdout if upstream else subprocess.PIPE)

            def consume():
                try:
                    if input is not None:
                        p.stdin.write(input)
                        p.stdin.close()
                    elif not upstream:
                        p.stdin.close()
                    while True:
                        line = p.stdout.readline(32 * 1024 * 1024 + 1)
                        if not line:
                            break
                        feed(line)
                    p.wait()
                    # pg_restore may stop reading after the selected table. Keep
                    # our producer fd open and drain the remaining archive fully.
                    if upstream:
                        while upstream.stdout.read(65536):
                            pass
                        upstream.wait()
                except BaseException:
                    errors.append(True)
                finally:
                    done.set()

            worker = threading.Thread(target=consume, daemon=True)
            worker.start()
            if not done.wait(max(0, deadline - time.monotonic())):
                raise CollectionError("stream_timeout")
            if errors:
                raise CollectionError("stream_parse_or_io_failed")
            if any(c.returncode != 0 for c in children):
                raise CollectionError("stream_child_nonzero")
        except CollectionError:
            raise
        except BaseException:
            raise CollectionError("stream_start_or_io_failed") from None
        finally:
            for child in children:
                if child.poll() is None:
                    try:
                        if os.name == "posix":
                            os.killpg(child.pid, signal.SIGKILL)
                        else:
                            child.kill()
                    except ProcessLookupError:
                        pass
            for child in children:
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
                for pipe in (child.stdin, child.stdout):
                    if pipe and not pipe.closed:
                        pipe.close()

    def run(self, argv, *, input=None, timeout=60):
        chunks = []
        size = 0

        def feed(line):
            nonlocal size
            size += len(line)
            if size > 1024 * 1024:
                raise CollectionError("command_output_limit")
            chunks.append(line)

        self.stream(argv, feed, input=input, timeout=timeout)
        return b"".join(chunks)


class BackupCollector:
    def __init__(self, config, runner=None):
        self.config = dict(config)
        for key in ("container", "user", "database"):
            value = self.config.get(key)
            if not isinstance(value, str) or not re.fullmatch(
                r"[A-Za-z0-9_][A-Za-z0-9_.-]*", value
            ):
                raise CollectionError("invalid_target_config")
        self.timeout = self.config.get("timeout_seconds", 600)
        self.statement_timeout = self.config.get("statement_timeout_seconds", 90)
        if (
            type(self.timeout) not in (int, float)
            or not 0 < self.timeout <= 1800
            or type(self.statement_timeout) is not int
            or not 1 <= self.statement_timeout <= 90
        ):
            raise CollectionError("invalid_timeout")
        self.runner = runner or StreamRunner()
        # A runner implementing only run can be used for identity reads. Streaming
        # must be explicitly supported; never fall back to silently buffered data.

    def _exe(self, name):
        value = self.config.get(name + "_executable", name)
        if not isinstance(value, str) or not value or "\x00" in value:
            raise CollectionError("invalid_executable")
        return value

    def _docker(self, name):
        return [
            self._exe("docker"),
            "exec",
            "-i",
            "-u",
            self.config["user"],
            self.config["container"],
            self._exe(name),
        ]

    def _psql(self):
        return self._docker("psql") + [
            "-U",
            self.config["user"],
            "-d",
            self.config["database"],
            "-X",
            "-q",
            "-A",
            "-t",
            "-v",
            "ON_ERROR_STOP=1",
        ]

    @staticmethod
    def _spec(spec):
        if not isinstance(spec, dict) or not spec or len(spec) > 100:
            raise CollectionError("invalid_spec")
        out = {}
        for table, cols in spec.items():
            if (
                not isinstance(table, str)
                or not re.fullmatch("[a-z_][a-z0-9_]*", table)
                or not isinstance(cols, list)
                or not cols
                or len(cols) > 200
                or any(
                    not isinstance(c, str) or not re.fullmatch("[a-z_][a-z0-9_]*", c) for c in cols
                )
                or len(set(cols)) != len(cols)
            ):
                raise CollectionError("invalid_spec")
            out[table] = list(cols)
        return out

    def _begin(self):
        return [
            "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;",
            f"SET LOCAL statement_timeout='{self.statement_timeout}s';",
            "SET LOCAL lock_timeout='2s';",
            "SET LOCAL idle_in_transaction_session_timeout='60s';",
            "SET LOCAL client_encoding='UTF8';",
            "SET LOCAL DateStyle='ISO';",
            "SET LOCAL IntervalStyle='postgres';",
            "SET LOCAL extra_float_digits=3;",
            "SET LOCAL bytea_output='hex';",
        ]

    @staticmethod
    def _identity_sql():
        return "SELECT json_build_object('database',current_database(),'server_version',current_setting('server_version'),'system_identifier',system_identifier::text) FROM pg_control_system();"

    @staticmethod
    def _facts(raw):
        try:
            facts = json.loads(raw)
            if (
                set(facts) != {"database", "server_version", "system_identifier"}
                or not all(isinstance(v, str) and v for v in facts.values())
                or not re.fullmatch("[0-9]+", facts["system_identifier"])
            ):
                raise ValueError()
            return facts
        except Exception:
            raise CollectionError("invalid_database_identity") from None

    def read_database_identity(self):
        sql = "\n".join(self._begin() + [self._identity_sql(), "ROLLBACK;"])
        try:
            return self._facts(
                self.runner.run(self._psql(), input=sql.encode(), timeout=self.timeout)
            )
        except Exception:
            raise CollectionError("identity_read_failed") from None

    def read_contract_schema_metadata(self):
        """Fixed metadata on this same configured maintenance identity, read-only.

        No role switching or new connection target. Raw command errors are not
        exposed because a runner may include private connection details.
        """
        from contract_schema_metadata import metadata_sql, validate_metadata_shape

        sql = "\n".join(self._begin() + [metadata_sql(), "ROLLBACK;"])
        try:
            raw = self.runner.run(self._psql(), input=sql.encode(), timeout=self.timeout)
            return validate_metadata_shape(json.loads(raw))
        except Exception:
            raise CollectionError("contract_schema_metadata_read_failed") from None

    def live_projection(self, spec):
        spec = self._spec(spec)
        sql = self._begin() + [self._identity_sql()]
        for table, cols in spec.items():
            header = "COPY public." + table + " (" + ", ".join(cols) + ") FROM stdin;"
            sql += [
                "SELECT '" + header + "';",
                "COPY (SELECT "
                + ",".join('"' + c + '"' for c in cols)
                + ' FROM public."'
                + table
                + '") TO STDOUT;',
                "SELECT chr(92)||'.';",
            ]
        sql += ["ROLLBACK;", "SELECT '-- PostgreSQL database dump complete';"]
        extractor = projection_extractor(spec)
        facts = []

        def feed(line):
            if not facts:
                facts.append(self._facts(line))
            else:
                extractor.feed(line)

        try:
            self.runner.stream(
                self._psql(), feed, input=("\n".join(sql) + "\n").encode(), timeout=self.timeout
            )
            projection = extractor.finish()
            if len(facts) != 1:
                raise CollectionError("missing_identity")
            return {
                "projection": projection,
                "database": facts[0],
                "selected_state_sha256": canonical_hash({"spec": spec, "tables": projection}),
            }
        except Exception:
            raise CollectionError("live_projection_failed") from None

    @staticmethod
    def _file_identity(path, deadline):
        with open(path, "rb") as handle:
            before = os.fstat(handle.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise CollectionError("archive_not_regular")
            digest = hashlib.sha256()
            while True:
                if time.monotonic() >= deadline:
                    raise CollectionError("archive_hash_timeout")
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
            after = os.fstat(handle.fileno())

            def meta(st):
                return dict(
                    size=st.st_size,
                    inode=st.st_ino,
                    mtime_ns=st.st_mtime_ns,
                    ctime_ns=st.st_ctime_ns,
                    device=st.st_dev,
                )

            if meta(before) != meta(after):
                raise CollectionError("archive_changed")
            # Windows can give stat/fstat different ctime semantics. Compare
            # descriptors, retaining the original handle and every identity field.
            named_fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
            try:
                named = os.fstat(named_fd)
                if not stat.S_ISREG(named.st_mode) or meta(after) != meta(named):
                    raise CollectionError("archive_changed")
            finally:
                os.close(named_fd)
            return meta(after), digest.hexdigest()

    def verify_archive(self, path, expected_sha256, spec):
        spec = self._spec(spec)
        if not isinstance(expected_sha256, str) or not re.fullmatch(
            "[0-9a-f]{64}", expected_sha256
        ):
            raise CollectionError("invalid_archive_digest")
        deadline = time.monotonic() + self.timeout

        def remaining():
            value = deadline - time.monotonic()
            if value <= 0:
                raise CollectionError("archive_timeout")
            return value

        try:
            path = os.path.abspath(os.fspath(path))
            before, sha_before = self._file_identity(path, deadline)
            if sha_before != expected_sha256:
                raise CollectionError("archive_hash_mismatch")
            self.runner.run(
                [self._exe("zstd"), "-q", "--test", "--long=27", "--", path], timeout=remaining()
            )
            args = self._docker("pg_restore") + ["--data-only", "--schema=public", "--file=-"]
            args += ["--table=" + t for t in spec]
            extractor = projection_extractor(spec)
            self.runner.stream(
                args,
                extractor.feed,
                timeout=remaining(),
                producer=[self._exe("zstd"), "-q", "-d", "-c", "--long=27", "--", path],
            )
            projection = extractor.finish()
            after, sha_after = self._file_identity(path, deadline)
            if before != after or sha_before != sha_after:
                raise CollectionError("archive_changed")
            return {
                "metadata_before": before,
                "metadata_after": after,
                "sha256": sha_after,
                "projection": projection,
                "selected_state_sha256": canonical_hash({"spec": spec, "tables": projection}),
                "zstd_integrity_exit": 0,
                "zstd_decode_exit": 0,
                "pg_restore_exit": 0,
            }
        except CollectionError:
            raise
        except Exception:
            raise CollectionError("archive_read_failed") from None
