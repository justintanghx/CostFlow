import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts import contract_production_admission as admission
from scripts import contract_production_sessions as sessions


class OwnerChannelTests(unittest.TestCase):
    def args(self, role="postgres", **extra):
        launcher = Mock(return_value=object())
        constructor = Mock(return_value=object())
        kwargs = dict(
            container_id="a" * 64,
            maintenance=True,
            maintenance_role=role,
            endpoint={"host": None, "port": None, "dbname": "postgres"},
            guard=Mock(),
            deadline=99,
            allowed=[],
            parameters=[],
            popen=launcher,
        )
        kwargs.update(extra)
        with patch.object(sessions, "ExistingPsqlSession", constructor):
            sessions.launch_existing_session(**kwargs)
        return launcher.call_args.args[0]

    def test_owner_original_default_os_socket(self):
        args = self.args("supabase_admin")
        self.assertNotIn("-u", args)
        self.assertNotIn("sh", args)
        self.assertIn("-w", args)
        self.assertEqual(args[args.index("-U") + 1], "supabase_admin")
        self.assertEqual(args[args.index("-h") + 1], "/var/run/postgresql")
        self.assertFalse(any("PASSWORD" in a or "SET ROLE" in a for a in args))

    def test_legacy_role_unchanged(self):
        args = self.args()
        self.assertEqual(args[args.index("-u") + 1], "postgres")
        self.assertEqual(args[args.index("-U") + 1], "postgres")

    def test_unknown_role_rejected(self):
        for role in ("root", "costflow_business", "supabase_admin;anything"):
            with self.subTest(role=role), self.assertRaises(ValueError):
                self.args(role)

    def test_no_tcp_or_dsn_owner(self):
        with self.assertRaises(ValueError):
            self.args(
                "supabase_admin", endpoint={"host": "127.0.0.1", "port": 5432, "dbname": "postgres"}
            )
        with self.assertRaises(ValueError):
            self.args("supabase_admin", runtime_dsn="not-permitted")

    def test_no_runtime_owner_selection(self):
        with self.assertRaises(ValueError):
            self.args("supabase_admin", maintenance=False)

    def adm(self, role):
        a = admission.ContractProductionAdmission.__new__(admission.ContractProductionAdmission)
        a.qualification = {
            "connection_channels": {
                "maintenance": {
                    "kind": "existing-container-unix-socket",
                    "role": role,
                    "database": "postgres",
                }
            },
            "database_target": {"database": "postgres"},
        }
        return a

    def test_admission_explicit_roles_and_identity(self):
        for role in ("postgres", "supabase_admin"):
            a = self.adm(role)
            self.assertEqual(a.maintenance_role(), role)
            self.assertEqual(
                a.session_endpoint(maintenance=True),
                {"host": None, "port": None, "dbname": "postgres"},
            )
            db = SimpleNamespace(
                _execute=lambda *args, role=role: SimpleNamespace(
                    fetchone=lambda: {"role": role, "session_user": role}
                )
            )
            a.verify_session(db, object(), maintenance=True)
            wrong = SimpleNamespace(
                _execute=lambda *args, role=role: SimpleNamespace(
                    fetchone=lambda: {"role": role, "session_user": "other"}
                )
            )
            with self.assertRaises(ValueError):
                a.verify_session(wrong, object(), maintenance=True)

    def test_admission_extra_channel_field_rejected(self):
        a = self.adm("supabase_admin")
        a.qualification["connection_channels"]["maintenance"]["fallback"] = "tcp"
        with self.assertRaises(ValueError):
            a.maintenance_role()
        with self.assertRaises(ValueError):
            self.adm("root").maintenance_role()

    def test_shared_contract_in_closure(self):
        self.assertEqual(admission.SHARED_MODULES, ("business_api/contract_maintenance_acl.py",))


if __name__ == "__main__":
    unittest.main()
