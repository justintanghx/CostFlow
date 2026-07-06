import os
import tempfile
import unittest

from costflow.db import Database
from costflow.services import business_api_read_models as read_models
from costflow.services.cache_coordinator import CacheCoordinator, CacheKey


class CacheCoordinatorTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = Database(self.db_path)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        try:
            self.db.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + suffix)
                except FileNotFoundError:
                    pass

    def test_get_caches_builder_result_in_memory(self):
        coordinator = CacheCoordinator(self.db)
        calls = {"n": 0}

        def builder():
            calls["n"] += 1
            return {"value": 1}

        key = CacheKey("test", "a")
        first = coordinator.get(key, builder)
        second = coordinator.get(key, builder)
        self.assertEqual(first, {"value": 1})
        self.assertEqual(second, {"value": 1})
        self.assertEqual(calls["n"], 1)

    def test_invalidate_forces_rebuild(self):
        coordinator = CacheCoordinator(self.db)
        calls = {"n": 0}

        def builder():
            calls["n"] += 1
            return calls["n"]

        key = CacheKey("test", "b")
        coordinator.get(key, builder)
        coordinator.invalidate("test")
        again = coordinator.get(key, builder)
        self.assertEqual(again, 2)

    def test_invalidate_cost_summary_clears_business_api_read_model_cache(self):
        coordinator = CacheCoordinator(self.db)
        scope = {
            "user_id": "tester",
            "project_ids": ["P-1"],
            "project_types": [],
            "cost_owners": [],
            "include_unconfirmed": False,
            "cached_only": False,
        }
        read_models.cache_read_model_envelope(
            self.db,
            "cost_summary",
            {
                "read_model": "cost_summary",
                "scope": scope,
                "payload": {"view_key": "cost_summary", "rows": []},
            },
            scope=scope,
        )

        coordinator.invalidate("cost_summary")

        self.assertIsNone(
            read_models.load_cached_read_model_envelope(
                self.db,
                "cost_summary",
                scope=scope,
            )
        )


if __name__ == "__main__":
    unittest.main()
