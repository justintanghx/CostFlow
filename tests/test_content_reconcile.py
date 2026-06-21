"""同步根治 第2层 内容对账测试 —— 证明「同数不同内容」抓得出、条数对账抓不出。

owner 原话:「只比条数, 某用户没改条数改了内容又没上云=万万不能接受」。本测试坐实:
- 造「两边有效条数相同, 但某行 revision 本地高/云端低(= 改了没推)」→ content_reconcile 标 rev_mismatch(红),
  而旧的 reconcile(只数条数)报 MATCH —— 黑纸白字证明只数数是瞎的。
- local_only(推漏/缺触发器) / remote_only(拉漏)各一例。
- 分页: cloud.pull_rows_columns 跨多个 range 把 >page_size 的行拼回完整集合(守住 PostgREST 静默截断)。
"""

from __future__ import annotations

from costflow.db import open_db
from costflow.services.reconcile import content_reconcile, reconcile


class _FakeCloud:
    """按表存远端行; pull_rows_columns 只回所需列, remote_count 数条数(可排软删)。"""

    is_configured = True
    is_logged_in = True

    def __init__(self, remote):
        self.remote = remote  # table -> list[dict]

    def pull_rows_columns(self, table, since=0.0, columns=("*",), page_size=1000, order_by=()):
        rows = self.remote.get(table, [])
        if tuple(columns) == ("*",):
            return [dict(r) for r in rows]
        return [{c: r.get(c) for c in columns} for r in rows]

    def remote_count(self, table, *, exclude_deleted=False, user_modified_only=False):
        rows = self.remote.get(table, [])
        if exclude_deleted:
            rows = [r for r in rows if int(r.get("is_deleted") or 0) == 0]
        if user_modified_only:
            rows = [r for r in rows if int(r.get("is_user_modified") or 0) == 1]
        return len(rows)


def _add_worker(db, wid, name, rev, *, is_deleted=0):
    db.execute(
        "INSERT INTO cloud_worker_master(id, org_id, worker_name, updated_at, revision, is_deleted) "
        "VALUES(?,?,?,?,?,?)",
        (wid, "local", name, "100.0", rev, is_deleted),
    )


def _rworker(wid, name, rev, is_deleted=0):
    return {
        "id": wid,
        "org_id": "local",
        "worker_name": name,
        "updated_at": "100.0",
        "revision": rev,
        "is_deleted": is_deleted,
    }


def _result(results, table="cloud_worker_master"):
    return next(r for r in results if r.table == table)


def test_same_count_different_content_is_caught_red(tmp_path):
    """两边各 2 条(条数相等), 但 w1 本地 rev3 / 云端 rev2(改了没推)→ content 抓红, 条数对账却绿。"""
    db = open_db(str(tmp_path / "t.db"))
    _add_worker(db, "w1", "张三-改过", 3)
    _add_worker(db, "w2", "李四", 1)
    cloud = _FakeCloud(
        {"cloud_worker_master": [_rworker("w1", "张三", 2), _rworker("w2", "李四", 1)]}
    )

    # 旧条数对账: 2 == 2 → 报一致(瞎了)
    cnt = next(r for r in reconcile(cloud, db) if r.table == "cloud_worker_master")
    assert cnt.local == 2 and cnt.remote == 2 and cnt.match is True

    # 内容对账: 抓到 w1 版本不一致
    res = _result(content_reconcile(cloud, db))
    assert res.rev_mismatch == ["w1"], res
    assert res.local_only == [] and res.remote_only == []
    assert res.match is False
    db.close()


def test_local_only_detected(tmp_path):
    """本地有 w3、云端没有(推漏/缺触发器)→ local_only。"""
    db = open_db(str(tmp_path / "t.db"))
    _add_worker(db, "w1", "a", 1)
    _add_worker(db, "w3", "c", 1)
    cloud = _FakeCloud({"cloud_worker_master": [_rworker("w1", "a", 1)]})
    res = _result(content_reconcile(cloud, db))
    assert res.local_only == ["w3"] and res.remote_only == [] and res.rev_mismatch == []
    assert res.match is False
    db.close()


def test_remote_only_detected(tmp_path):
    """云端有 w4、本地没有(拉漏/水位线)→ remote_only。"""
    db = open_db(str(tmp_path / "t.db"))
    _add_worker(db, "w1", "a", 1)
    cloud = _FakeCloud({"cloud_worker_master": [_rworker("w1", "a", 1), _rworker("w4", "d", 1)]})
    res = _result(content_reconcile(cloud, db))
    assert res.remote_only == ["w4"] and res.local_only == [] and res.rev_mismatch == []
    db.close()


def test_soft_deleted_remote_excluded(tmp_path):
    """云端软删行(is_deleted=1)不计入 → 不误报 remote_only。"""
    db = open_db(str(tmp_path / "t.db"))
    _add_worker(db, "w1", "a", 1)
    cloud = _FakeCloud(
        {"cloud_worker_master": [_rworker("w1", "a", 1), _rworker("wX", "x", 1, is_deleted=1)]}
    )
    res = _result(content_reconcile(cloud, db))
    assert res.match is True, res
    db.close()


def test_all_match_when_identical(tmp_path):
    """两边逐行相同 → 整表一致(集合哈希短路也走得通)。"""
    db = open_db(str(tmp_path / "t.db"))
    _add_worker(db, "w1", "a", 5)
    _add_worker(db, "w2", "b", 2)
    cloud = _FakeCloud({"cloud_worker_master": [_rworker("w1", "a", 5), _rworker("w2", "b", 2)]})
    res = _result(content_reconcile(cloud, db))
    assert res.match is True and res.diverged == 0
    db.close()


def test_pull_rows_columns_pages_reassembles_full_set(monkeypatch, tmp_path):
    """守住静默截断: 2500 行跨 3 个 range(1000/1000/500)被分页拼回完整集合。"""
    from costflow.services.cloud import CloudClient

    db = open_db(str(tmp_path / "t.db"))
    cc = CloudClient(db)
    monkeypatch.setattr(type(cc), "is_logged_in", property(lambda self: True))

    backing = [{"id": f"r{i}", "revision": 1} for i in range(2500)]

    class _FakeQ:
        def __init__(self, rows):
            self.rows = rows
            self._s = 0
            self._e = None
            self._ordered = []

        def select(self, sel):
            return self

        def gte(self, col, val):
            return self

        def order(self, col):
            self._ordered.append(col)
            return self

        def range(self, start, end):
            self._s, self._e = start, end
            return self

        def execute(self):
            class _R:
                pass

            r = _R()
            data = self.rows
            if self._ordered:  # 模拟稳定全序后再切片(REAL#3 修复后必走此路)
                data = sorted(data, key=lambda x: tuple(str(x.get(c)) for c in self._ordered))
            r.data = data[self._s : self._e + 1]
            return r

    class _FakeClient:
        def __init__(self, rows):
            self.rows = rows

        def table(self, t):
            return _FakeQ(self.rows)

    monkeypatch.setattr(cc, "_ensure_client", lambda: _FakeClient(backing))

    # 传 order_by=主键 → 稳定全序分页; 断言 2500 行无跳/无重拼回。
    got = cc.pull_rows_columns("whatever", 0.0, ["id", "revision"], page_size=1000, order_by=["id"])
    assert len(got) == 2500, f"分页漏行: got {len(got)}"
    assert {g["id"] for g in got} == {f"r{i}" for i in range(2500)}
    db.close()


def test_pull_rows_pages_large_mirror_table(monkeypatch, tmp_path):
    """必修2(owner 2026-06-21 同步验收): pull_rows(真正落数据/补齐用)也分页。2500 行的 cloud_worker_master
    跨多个 range 拼回完整集合, 不被 PostgREST ~1000 默认上限静默截断(否则大表落数据/一键补齐永久漏尾巴)。
    order_by 由 pull_rows 内部从 MIRROR_ENTITIES 取该表主键(id)构成全序, 跨页不跳/不重。"""
    from costflow.services.cloud import CloudClient

    db = open_db(str(tmp_path / "t.db"))
    cc = CloudClient(db)
    monkeypatch.setattr(type(cc), "is_logged_in", property(lambda self: True))

    backing = [{"id": f"r{i}", "revision": 1, "updated_at": 5.0} for i in range(2500)]

    class _FakeQ:
        def __init__(self, rows):
            self.rows = rows
            self._s = 0
            self._e = None
            self._ordered = []

        def select(self, sel):
            return self

        def gte(self, col, val):
            return self

        def order(self, col):
            self._ordered.append(col)
            return self

        def range(self, start, end):
            self._s, self._e = start, end
            return self

        def execute(self):
            class _R:
                pass

            r = _R()
            data = self.rows
            if self._ordered:  # pull_rows 应传该表主键 → 稳定全序切片
                data = sorted(data, key=lambda x: tuple(str(x.get(c)) for c in self._ordered))
            r.data = data[self._s : self._e + 1]
            return r

    class _FakeClient:
        def __init__(self, rows):
            self.rows = rows

        def table(self, t):
            return _FakeQ(self.rows)

    monkeypatch.setattr(cc, "_ensure_client", lambda: _FakeClient(backing))

    got = cc.pull_rows("cloud_worker_master", 0.0)  # 主键 id 自 MIRROR_ENTITIES 取, 内部分页
    assert len(got) == 2500, f"pull_rows 未分页/漏行: got {len(got)}"
    assert {g["id"] for g in got} == {f"r{i}" for i in range(2500)}
    db.close()
