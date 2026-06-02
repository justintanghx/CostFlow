import os
import tempfile
import unittest

from costflow.db import Database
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


if __name__ == "__main__":
    unittest.main()
