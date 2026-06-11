"""大改造III 第二验收批 item3: 导入科目释义等本地操作触发的「副作用同步」绝不弹登录窗。

根因: ``_v2_import_scope_file`` 结尾调 ``_cloud_sync_action(direction="sync.upload")`` → 未登录就弹
``CloudLoginDialog``。修法: 加 ``silent_if_logged_out`` —— 未登录直接静默返回, 只有工具栏「上传/下载」
按钮才提示登录。本测试用替身 CloudClient/CloudLoginDialog 证实: 静默模式未登录时**绝不实例化登录窗**。
"""

import unittest

import costflow.services.cloud as cloud_mod
import costflow.views.cloud_login_dialog as login_mod
from costflow.app.controllers.persistence import PersistenceMixin


class _Win(PersistenceMixin):
    def __init__(self, db):
        self._costflow_db = db


class _LoggedOutClient:
    def __init__(self, db):
        self.is_logged_in = False

    def restore_user_from_settings(self):
        return None


class _BoomLogin:
    def __init__(self, *a, **k):
        raise AssertionError("本地导入触发的静默同步绝不应弹登录窗(item3)")


class CloudSyncSilentTest(unittest.TestCase):
    def setUp(self):
        self._orig_client = cloud_mod.CloudClient
        self._orig_login = login_mod.CloudLoginDialog
        cloud_mod.CloudClient = _LoggedOutClient
        login_mod.CloudLoginDialog = _BoomLogin

    def tearDown(self):
        cloud_mod.CloudClient = self._orig_client
        login_mod.CloudLoginDialog = self._orig_login

    def test_silent_sync_never_prompts_login_when_logged_out(self):
        win = _Win(db=object())
        # 静默模式 + 未登录 → 直接返回, 不实例化 _BoomLogin(否则会 AssertionError)。
        win._cloud_sync_action(direction="upload", silent_if_logged_out=True)


if __name__ == "__main__":
    unittest.main()
