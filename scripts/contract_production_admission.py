"""Fixed contract release qualification, not a second deployment entry point.

This object is installed by the existing controller under its original owner.
It does not create credentials, select an arbitrary SQL file, or grant authority.
Missing actual image/recovery evidence must remain an admission failure.
"""

from __future__ import annotations

import copy
import hashlib
import inspect
import json
from pathlib import Path

from business_api import source_contract_schema as schema

PROFILE = "contract-091092"
MODULES = (
    "contract_production_admission.py",
    "contract_schema_executor.py",
    "contract_schema_metadata.py",
    "phase9_shadow_gate.py",
    "contract_production_sessions.py",
    "contract_transition_identity.py",
    "contract_transition_transport.py",
    "contract_transition_readback.py",
    "contract_transition_callback.py",
    "contract_transition_export.py",
    "contract_publication_queries.py",
    "contract_source_preflight.py",
)


SHARED_MODULES = ("business_api/contract_maintenance_acl.py",)

def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def plan_binding(plan):
    # The outer independent review binds this reference. Exclude it from the
    # inner plan digest to avoid an impossible mutually recursive SHA pair.
    value = copy.deepcopy(plan)
    value["io"]["evidence"].pop("contract_qualification", None)
    return digest(value)


def require(value, message):
    if not value:
        raise ValueError(message)


class ContractProductionAdmission:
    """Exact plan, target and retained-schema compatibility qualification.

    The caller has already authenticated the independent review using the
    controller's existing hash-bound input mechanism. Hashes here bind facts;
    they are not a replacement for that independent review.
    """

    def __init__(self, plan, qualification, *, root):
        require(
            plan.get("operation") == PROFILE and plan.get("migration_free") is False,
            "Contract profile must be explicit; image-only is unchanged",
        )
        require(plan["io"].get("scope") == "production", "Production profile required")
        require(
            qualification.get("kind") == "contract-091092-real-qualification"
            and qualification.get("result") == "passed",
            "Real qualification missing",
        )
        mode = plan.get("contract_release_only", False)
        require(type(mode) is bool and qualification.get("contract_release_only", False) is mode,
                "Explicit contract release mode does not match qualification")
        self.release_only = mode
        from single_lock_release import verified_incumbent_binding

        incumbent = verified_incumbent_binding(plan)
        require(qualification.get("verified_incumbent_rollback") == incumbent,
                "Independent qualification does not bind the exact incumbent archive")
        self.plan = copy.deepcopy(plan)
        self.qualification = copy.deepcopy(qualification)
        self.root = Path(root)
        expected = [
            {k: row[k] for k in ("version", "filename", "ledger_sha256")}
            for row in schema.migration_contracts(root)
        ]
        require(qualification.get("migrations") == expected, "Fixed SQL qualification mismatch")
        require(
            qualification.get("plan_sha256") == plan_binding(plan), "Qualification plan mismatch"
        )
        for key in (
            "current_image",
            "candidate_image",
            "recovery_image",
            "source",
            "recovery_source",
            "artifact_sha256",
            "backup_target_sha256",
        ):
            require(qualification.get(key) == plan.get(key), "Qualification identity mismatch")
        require(
            qualification.get("old_image_retained_schema_compatible") is True,
            "Old image with retained 091/092 has not been qualified",
        )
        require(
            qualification.get("runtime_ready_verified") is True
            and (self.release_only or qualification.get("business_inputs_verified") is True),
            "Candidate runtime/business qualification missing",
        )
        for name in MODULES:
            require(
                qualification.get("operational_modules", {}).get(name)
                == hashlib.sha256((self.root / "scripts" / name).read_bytes()).hexdigest(),
                "Contract operational module drift",
            )
        for relative in SHARED_MODULES:
            require(
                qualification.get("operational_modules", {}).get(relative)
                == hashlib.sha256((self.root / relative).read_bytes()).hexdigest(),
                "Shared maintenance contract source drift",
            )
        require(
            qualification.get("schema_guard_sha256")
            == hashlib.sha256(
                (self.root / "business_api" / "source_contract_schema.py").read_bytes()
            ).hexdigest(),
            "Qualified schema guard changed",
        )
        require(
            qualification.get("rebuild_snapshot_sha256")
            == hashlib.sha256(
                (self.root / "business_api" / "source_contract_rebuild.py").read_bytes()
            ).hexdigest(),
            "Qualified business snapshot scope changed",
        )
        self.owner = self.io = None
        self.fence_observed = None
        self.business_transition_started = False
        self.candidate_write_exposure_started = False
        fence = qualification.get("business_fence", {})
        orgs = fence.get("org_ids", [])
        require(
            orgs and len(set(orgs)) == len(orgs) and set(orgs) == set(fence.get("snapshots", {})),
            "Exact business fence scope missing",
        )

    def bind(self, io, owner):
        owner.assert_owned()
        require(
            io.plan == self.plan and io.backend.lock_owner is owner,
            "Admission is not bound to the original controller owner",
        )
        require(self.owner is None, "Admission cannot be rebound")
        self.owner, self.io = owner, io

    def bind_transports(self, sessions, business_transition=None):
        """The explicit adapters must be source-bound in the independent review."""
        expected = self.qualification.get("transport_sources", {})
        callbacks = {"sessions": sessions}
        if self.release_only:
            require(business_transition is None, "Release-only must not bind a business write callback")
        else:
            callbacks["business_transition"] = business_transition
        require(
            set(expected) == set(callbacks),
            "Concrete transport source qualification missing",
        )
        for name, callback in callbacks.items():
            require(
                inspect.isfunction(callback), "An explicit reviewed transport function is required"
            )
            path = Path(inspect.getsourcefile(callback)).resolve()
            reference = expected[name]
            require(
                path == Path(reference["path"]).resolve()
                and hashlib.sha256(path.read_bytes()).hexdigest() == reference["sha256"],
                "Concrete transport source drift",
            )

    def maintenance_role(self):
        """Select only an original, independently qualified maintenance channel.

        postgres is the legacy observer. supabase_admin is the original phase9
        DDL owner. Neither selection changes authentication or runtime authority.
        """
        channel = self.qualification["connection_channels"]["maintenance"]
        role = channel.get("role")
        require(role in {"postgres", "supabase_admin"}, "Unsupported maintenance owner role")
        require(channel == {"kind": "existing-container-unix-socket", "role": role,
                            "database": self.qualification["database_target"]["database"]},
                "Original maintenance socket binding missing")
        return role

    def session_endpoint(self, *, maintenance):
        channels = self.qualification["connection_channels"]
        if maintenance:
            require(
                channels["maintenance"]
                == {
                    "kind": "existing-container-unix-socket",
                    "role": self.maintenance_role(),
                    "database": self.qualification["database_target"]["database"],
                },
                "Original maintenance socket binding missing",
            )
            return dict(host=None, port=None, dbname=channels["maintenance"]["database"])
        runtime = channels["runtime"]
        require(
            runtime["kind"] == "existing-dsn-tcp"
            and runtime["role"] == "costflow_business"
            and runtime["port"] == 5432
            and isinstance(runtime["host"], str)
            and runtime["host"]
            and type(runtime["ssl"]) is bool
            and runtime["database"] == self.qualification["database_target"]["database"],
            "Original runtime DNS/TLS binding missing",
        )
        return dict(host=runtime["host"], port=runtime["port"], dbname=runtime["database"])

    def server_endpoint(self, *, maintenance):
        endpoint = self.session_endpoint(maintenance=maintenance)
        return dict(
            database=endpoint["dbname"],
            host=None if maintenance else self.qualification["database_target"]["host"],
            port=None if maintenance else endpoint["port"],
        )

    def verify_session(self, database, connection, *, maintenance):
        role = database._execute(connection, "select current_user as role,session_user").fetchone()
        expected = self.maintenance_role() if maintenance else "costflow_business"
        require(
            role == {"role": expected, "session_user": expected}, "Actual session identity changed"
        )
        if not maintenance:
            ssl = database._execute(
                connection, "select ssl from pg_stat_ssl where pid=pg_backend_pid()"
            ).fetchone()
            require(
                ssl == {"ssl": self.qualification["connection_channels"]["runtime"]["ssl"]},
                "Original runtime transport encryption changed",
            )

    def guard(self, io, owner):
        owner.assert_owned()
        require(
            self.owner is owner and self.io is io and io.plan == self.plan,
            "Contract admission owner or plan changed",
        )
        io.guard(owner, seconds=1)

    def sql_budget(self, connection):
        """A shared release deadline, not a fresh 30-second allowance per query."""
        self.guard(self.io, self.owner)
        remaining_ms = int((self.io.deadline - self.io.clock()).total_seconds() * 1000) - 1000
        require(remaining_ms > 0, "Release SQL deadline exhausted")
        milliseconds = min(30000, remaining_ms)
        # Values are derived integers, never SQL or credentials from the plan.
        connection.execute(f"set local statement_timeout='{milliseconds}ms'")
        connection.execute(f"set local lock_timeout='{min(2000, milliseconds)}ms'")
        self.guard(self.io, self.owner)

    def target(self, io, owner):
        from release_io import docker_daemon_id

        self.guard(io, owner)
        approved = self.qualification["database_target"]
        require(
            docker_daemon_id(io.docker("info", "--format", "{{.ID}}")) == approved["daemon_id"],
            "Production database daemon changed",
        )
        require(
            io.cfg["database"]["container"] == approved["container"],
            "Production database container name changed",
        )
        actual = io.inspect(approved["container"])
        require(
            actual["Id"] == approved["container_id"]
            and actual["Image"] == approved["image"]
            and actual["State"]["Running"],
            "Production database container changed",
        )
        require(
            {key: actual["HostConfig"].get(key) for key in ("NetworkMode", "PortBindings", "Binds")}
            == approved["host_boundary"],
            "Production database host boundary changed",
        )
        identity = io.backup.read_database_identity()
        require(
            identity == io.target_binding["target"]["database"]
            and identity["system_identifier"] == approved["system_identifier"]
            and identity["database"] == approved["database"],
            "Production database identity changed",
        )
        networks = actual["NetworkSettings"]["Networks"]
        require(
            {
                key: {"NetworkID": row["NetworkID"], "IPAddress": row["IPAddress"]}
                for key, row in networks.items()
            }
            == approved["networks"],
            "Production database network boundary changed",
        )
        require(
            approved["host"] in {row["IPAddress"] for row in networks.values()}
            and approved["port"] == 5432,
            "Production database endpoint mismatch",
        )
        return {
            key: approved[key]
            for key in ("host", "port", "database", "system_identifier", "container_id", "image")
        }

    def latest_fence(self, database):
        """Read current protected edits after drain, under the migration transaction.

        SHARE locks cover the exact existing rebuild snapshot tables until the
        fixed SQL transaction ends. No edit is overwritten by this phase. The
        later business replacement must still use its own current OCC token.
        """
        from business_api.source_contract_rebuild import TABLES

        self.guard(database.release_io, database.owner)
        io = self.io
        for name in (*io.cfg["managed_names"], io.cfg["gateway_name"]):
            require(not io.inspect(name)["State"]["Running"], "Contract drain no longer holds")
        connection = database.maintenance
        database._execute(
            connection, "lock table " + ",".join("public." + t for t in TABLES) + " in share mode"
        )
        observed = {}
        for org_id in self.qualification["business_fence"]["org_ids"]:
            snapshot = {}
            for table, (order, predicate) in TABLES.items():
                predicate = predicate.replace("{alias}", "t")
                snapshot[table] = database._execute(
                    connection,
                    f"select to_jsonb(t) as row_data from public.{table} t "
                    f"where org_id=%s and ({predicate}) order by {order}",
                    (org_id,),
                ).fetchall()
            observed[org_id] = digest(snapshot)
        require(
            observed and observed == self.qualification["business_fence"]["snapshots"],
            "Latest protected business edits differ; refresh preview without overwriting",
        )
        self.fence_observed = observed

    def recovery(self, io, owner):
        self.guard(io, owner)
        require(
            not self.business_transition_started and not self.candidate_write_exposure_started,
            "Schema compatibility alone cannot restore old rules after business replacement",
        )
        require(
            self.qualification["old_image_retained_schema_compatible"] is True,
            "Retained-schema recovery not qualified",
        )
        self.target(io, owner)
