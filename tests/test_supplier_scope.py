"""动态成本大改造 II — M5: 供应商承包范围(R3)存取(改名不丢、可清空)。"""

import os
import tempfile
import unittest

from costflow.db import MasterDataMirrorDAO, open_db
from costflow.master_data_sync import LOCAL_ORG_ID


class VendorScopeTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = open_db(self.db_path)
        self.dao = MasterDataMirrorDAO(self.db)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.db.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + suffix)
                except FileNotFoundError:
                    pass

    def test_set_read_rename_clear(self):
        self.dao.upsert_vendor(LOCAL_ORG_ID, "V1", "Acme")
        self.assertEqual(self.dao.vendor_scope_map(LOCAL_ORG_ID), {})
        self.dao.set_vendor_scope(LOCAL_ORG_ID, "V1", "木工 + 油漆")
        self.assertEqual(self.dao.vendor_scope_map(LOCAL_ORG_ID), {"V1": "木工 + 油漆"})
        # 改名不丢承包范围(upsert_vendor 不覆盖 scope_of_work)
        self.dao.upsert_vendor(LOCAL_ORG_ID, "V1", "Acme Inc")
        self.assertEqual(self.dao.vendor_scope_map(LOCAL_ORG_ID)["V1"], "木工 + 油漆")
        # 清空 → 不再出现在 map
        self.dao.set_vendor_scope(LOCAL_ORG_ID, "V1", "")
        self.assertEqual(self.dao.vendor_scope_map(LOCAL_ORG_ID), {})


if __name__ == "__main__":
    unittest.main()
