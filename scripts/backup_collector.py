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
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path

from copy_extract import DigestSpoolError, Extractor, SpillExtractor


class CollectionError(RuntimeError):
    pass


def canonical_hash(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class ProjectionSpill:
    """Require independent tmpfs, and keep its actual memory cost bounded."""

    MIN_RESERVE = 512 * 1024**2
    MAX_SPILL = 512 * 1024**2

    def __init__(self, directory, max_bytes, memory_reserve_bytes):
        self.directory = Path(directory)
        if (
            os.name != "posix" or not self.directory.is_absolute()
            or self.directory.resolve() != self.directory
            or type(max_bytes) is not int or not 0 < max_bytes <= self.MAX_SPILL
            or type(memory_reserve_bytes) is not int or memory_reserve_bytes < self.MIN_RESERVE
        ):
            raise CollectionError("invalid_projection_scratch_budget")
        path = str(self.directory)
        mounts = Path("/proc/self/mountinfo").read_text().splitlines()
        if not any(line.split(" - ")[0].split()[4] == path
                   and line.split(" - ")[1].split()[0] == "tmpfs" for line in mounts):
            raise CollectionError("projection_scratch_not_independent_tmpfs")
        self.device = self.directory.stat().st_dev
        if self.device == Path("/").stat().st_dev:
            raise CollectionError("projection_scratch_shares_production_disk")
        self.max_bytes = max_bytes
        self.reserve_bytes = memory_reserve_bytes
        self.minimum_mem_available = None
        self.minimum_tmpfs_available = None

    def check(self, count):
        if self.directory.stat().st_dev != self.device:
            raise DigestSpoolError("projection_scratch_device_changed")
        fs = os.statvfs(self.directory)
        available = fs.f_bavail * fs.f_frsize
        with open("/proc/meminfo", encoding="ascii") as info:
            memory = next(int(line.split()[1]) * 1024 for line in info if line.startswith("MemAvailable:"))
        cgroup = Path("/sys/fs/cgroup/memory.max")
        if cgroup.exists() and (limit := cgroup.read_text().strip()) != "max":
            memory = min(memory, int(limit) - int(cgroup.with_name("memory.current").read_text()))
        self.minimum_mem_available = min(self.minimum_mem_available or memory, memory)
        self.minimum_tmpfs_available = min(self.minimum_tmpfs_available or available, available)
        if available < count or memory - count < self.reserve_bytes:
            raise DigestSpoolError("projection_scratch_reserve")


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
                except DigestSpoolError as exc:
                    errors.append(str(exc))
                except BaseException:
                    errors.append("stream_parse_or_io_failed")
                finally:
                    done.set()

            worker = threading.Thread(target=consume, daemon=True)
            worker.start()
            if not done.wait(max(0, deadline - time.monotonic())):
                raise CollectionError("stream_timeout")
            if errors:
                raise CollectionError(errors[0])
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
    def __init__(self, config, runner=None, *, spill=None):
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
        self.spill = spill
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

    def _extractor(self, spec, deadline):
        if self.spill is None:
            return nullcontext(Extractor(spec))
        self.spill.check(0)
        return SpillExtractor(
            spec, directory=self.spill.directory, max_spill_bytes=self.spill.max_bytes,
            check_space=self.spill.check, deadline=deadline,
        )

    def _projection_metrics(self, extractor, started):
        if self.spill is None:
            return {}
        from resource import RUSAGE_SELF, getrusage

        return {"collection_resources": {
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "process_peak_rss_bytes": getrusage(RUSAGE_SELF).ru_maxrss * 1024,
            "peak_spill_bytes": extractor.peak_spill_bytes,
            "peak_sorted_runs": extractor.peak_run_count,
            "scratch_device": self.spill.device,
            "minimum_mem_available_bytes": self.spill.minimum_mem_available,
            "minimum_tmpfs_available_bytes": self.spill.minimum_tmpfs_available,
        }}

    def _live_sql(self, spec):
        sql = self._begin()
        if self.spill is not None:
            names = [f'public."{table}"' for table in spec]
            # Stabilize the heap layout for all sections before the first snapshot
            # read. These locks exclude truncation, rewrites and catalog changes.
            sql.append("LOCK TABLE " + ",".join(names) + " IN ACCESS SHARE MODE;")
        sql.append(self._identity_sql())
        if self.spill is not None:
            regclasses = ",".join(f"'{name}'::regclass" for name in names)
            # Silent success via psql's gset; a non-heap or inherited table must
            # fail rather than silently changing the original SELECT's coverage.
            sql.append(
                "SELECT 1 / ((count(*) = " + str(len(names))
                + ") AND current_setting('server_version_num')::int >= 140000)::int AS heap_guard"
                + " FROM pg_class c JOIN pg_am a ON a.oid=c.relam"
                + " WHERE c.oid IN (" + regclasses + ") AND c.relkind='r' AND a.amname='heap'"
                + " AND NOT EXISTS (SELECT 1 FROM pg_inherits WHERE inhparent=c.oid) \\gset"
            )
            sql.append("SET LOCAL enable_seqscan=off;")
        for table, cols in spec.items():
            header = "COPY public." + table + " (" + ", ".join(cols) + ") FROM stdin;"
            select = "SELECT " + ",".join('"' + c + '"' for c in cols) + ' FROM public."' + table + '"'
            sql.append("SELECT '" + header + "';")
            if self.spill is None:
                sql.append("COPY (" + select + ") TO STDOUT;")
            else:
                # Within the locked REPEATABLE READ snapshot, disjoint physical
                # half-open page ranges cover every visible heap tuple once.
                # pg_relation_size cannot shrink while our ACCESS SHARE is held.
                sql.append(
                    "SELECT format($sql$COPY (" + select
                    + " WHERE ctid >= %L::tid AND ctid < %L::tid) TO STDOUT$sql$,"
                    + " '(' || block || ',0)', '(' || (block + 4096) || ',0)')"
                    + " FROM generate_series(0, greatest(0, pg_relation_size('public.\""
                    + table + "\"') / current_setting('block_size')::bigint - 1), 4096) AS block \\gexec"
                )
            sql.append("SELECT chr(92)||'.';")
        return sql + ["ROLLBACK;", "SELECT '-- PostgreSQL database dump complete';"]

    def live_projection(self, spec):
        spec = self._spec(spec)
        started = time.monotonic()
        started_at = datetime.now(timezone.utc).isoformat()  # noqa: UP017 -- production Python 3.10
        sql = self._live_sql(spec)
        facts = []

        def feed(line):
            if not facts:
                facts.append(self._facts(line))
            else:
                extractor.feed(line)

        try:
            with self._extractor(spec, started + self.timeout) as extractor:
                self.runner.stream(
                    self._psql(), feed, input=("\n".join(sql) + "\n").encode(), timeout=self.timeout
                )
                projection = extractor.finish()
                metrics = self._projection_metrics(extractor, started)
            if len(facts) != 1:
                raise CollectionError("missing_identity")
            return {
                "projection": projection,
                "database": facts[0],
                "selected_state_sha256": canonical_hash({"spec": spec, "tables": projection}),
                **({"snapshot_started_at": started_at, **metrics} if metrics else {}),
            }
        except CollectionError:
            if self.spill is not None:
                raise
            raise CollectionError("live_projection_failed") from None
        except DigestSpoolError as error:
            raise CollectionError(str(error)) from None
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
        started = time.monotonic()
        deadline = started + self.timeout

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
            with self._extractor(spec, deadline) as extractor:
                self.runner.stream(
                    args,
                    extractor.feed,
                    timeout=remaining(),
                    producer=[self._exe("zstd"), "-q", "-d", "-c", "--long=27", "--", path],
                )
                projection = extractor.finish()
                metrics = self._projection_metrics(extractor, started)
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
                **metrics,
            }
        except CollectionError:
            raise
        except DigestSpoolError as error:
            raise CollectionError(str(error)) from None
        except Exception:
            raise CollectionError("archive_read_failed") from None
