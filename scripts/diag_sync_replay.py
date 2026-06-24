"""修 #4 验证夹具 (卡顿·窄化重拆安全性·2026-06-24): 证明「窄化重拆 == 全量重拆」。

# 背景
后台同步只改了某几个数据源时, 软件走「窄化重拆」(workbook._v2_scope_resplit_to_synced_sources +
_maybe_start_split_precompute): 只对变化来源的记录重新 ``engine.auto_split``, 其余记录的拆分行
**从缓存直接 hydrate 不重拆**, 用户手改行(is_user_modified=1)始终冻结保留。这要求一个不变量:
**对一条记录单独重拆, 与把它放进全量重拆里一起算, 拆出来的行逐字节相同** —— 否则窄化会让被重拆的
记录算错。owner #1 红线: 同步永不破。

# 本夹具证什么(诚实口径)
1. **逐记录拆分上下文无关(硬断言, 必过)**: ``auto_split`` 只看记录自身 + 全局 项目/科目, 不看别的
   记录的拆分状态。本夹具对真实库的每条记录: 全量重拆得到它的行 vs 把它单独(或放进各种子集)重拆得到
   的行, **逐 row_id 的 (cost_code, split_amount, project) 必须完全相同**。这正是窄化安全的根: 被窄化
   重拆的记录, 算出来与全量一致; 没被重拆的记录保持缓存不动。覆盖单条/多条/每7取1/全量等子集。
2. **缓存健康度(只报告, 不判失败)**: 真实库**当前缓存**的拆分(用户实际看到的) vs **当前算法全量
   重拆**的结果。差异来源 = (a)用户手改行(is_user_modified, 本就该不同, 全量重拆也冻结保留) +
   (b)缓存比当前 auto_split 版本旧的「漂移」。这是 SWR 指纹该处理的事(版本变即全量重拆), 与窄化安全
   正交; 这里只打印差异条数/量级给 owner 参考, **不**作为夹具失败(否则会把「用户手改」误判成 bug)。

# 用法
    python scripts/diag_sync_replay.py [可选: DB 路径]
缺省自动找 %APPDATA%/CostFlow/costflow.db 或 <repo>/data/costflow.db。只读拷副本, 绝不碰线上库。
配套 tests/test_sync_replay_oracle.py 在 CI 里跑(无库则 skip)。
"""

from __future__ import annotations

import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# Windows 控制台默认 GBK, 打印非 GBK 字符会崩 → 强制 stdout/stderr UTF-8(可用时)。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass

OK = "[OK]"
XX = "[XX]"
WARN = "[..]"


def candidate_db_paths() -> list[str]:
    """与 diag_view_consistency 同款 DB 探测: 线上用户库 → 仓库测试库。"""
    out: list[str] = []
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        out.append(os.path.join(appdata, "CostFlow", "costflow.db"))
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        out.append(os.path.join(local, "CostFlow", "costflow.db"))
    out.append(os.path.join(_REPO_ROOT, "data", "costflow.db"))
    seen, uniq = set(), []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def resolve_db_path(explicit: str | None = None) -> str | None:
    if explicit:
        return explicit if os.path.isfile(explicit) else None
    for p in candidate_db_paths():
        if os.path.isfile(p):
            return p
    return None


def _split_rows_for(engine, records) -> dict:
    """对一组记录逐条 auto_split, 收成 {record_id: {row_id: (cost_code, split_amount, project)}}。

    返回纯数据指纹(不依赖引擎共享状态), 供「子集重拆 vs 全量重拆」逐 row 比对。
    """
    out: dict = {}
    for rec in records:
        rid = int(getattr(rec, "record_id", 0) or 0)
        rows = engine.auto_split(rec)  # 逐记录纯函数; 返回该记录的 SplitRow 列表
        out[rid] = {
            str(r.row_id): (
                str(getattr(r, "recognized_cost_code", "") or getattr(r, "cost_code", "") or ""),
                round(float(getattr(r, "split_amount", 0.0) or 0.0), 4),
                str(getattr(r, "recognized_project_name", "") or ""),
            )
            for r in rows
        }
    return out


def _new_engine(ctx):
    from costflow.split_engine import SplitEngine

    return SplitEngine(ctx.projects, ctx.cost_codes)


def run(db_path: str | None = None) -> int:
    """返回退出码: 0 全过, 1 硬断言失败, 2 无库。"""
    from costflow.services.correctness_oracle import (
        load_headless,
        snapshot_equal,
        view_snapshot,
    )

    path = resolve_db_path(db_path)
    if path is None:
        print(f"[sync-replay] {WARN} 找不到可用 DB → 跳过(无库, CI 上正常)")
        return 2
    print(f"[sync-replay] 加载真实库(只读副本): {path}")
    ctx = load_headless(path)
    if ctx is None:
        print(f"[sync-replay] {WARN} load_headless 返回 None → 跳过")
        return 2
    records = ctx.records
    print(f"[sync-replay] 记录数: {len(records):,}")

    # ---- 检查1(硬断言): 逐记录拆分上下文无关 → 子集重拆 == 全量重拆(逐 row) ----
    full = _split_rows_for(_new_engine(ctx), records)
    full_rows = sum(len(v) for v in full.values())
    print(f"[sync-replay] 全量重拆: {len(full):,} 记录 / {full_rows:,} 拆分行")

    failures = 0
    n = len(records)
    scenarios = [
        ("单条-首", records[:1]),
        ("单条-末", records[-1:]),
        ("前100", records[:100]),
        ("每7取1", records[::7]),
        ("后半", records[n // 2 :]),
        ("全量自比", records),
    ]
    for name, subset in scenarios:
        sub = _split_rows_for(_new_engine(ctx), subset)
        bad = 0
        examples = []
        for rec in subset:
            rid = int(getattr(rec, "record_id", 0) or 0)
            if sub.get(rid) != full.get(rid):
                bad += 1
                if len(examples) < 3:
                    examples.append(rid)
        if bad == 0:
            print(f"[sync-replay] {OK} 检查1[{name}] {len(subset):,} 条: 子集重拆逐 row == 全量重拆")
        else:
            failures += 1
            print(
                f"[sync-replay] {XX} 检查1[{name}] {bad} 条记录子集重拆 != 全量重拆! 例: {examples}"
            )

    # ---- 检查2(只报告, 不判失败): 当前缓存 vs 当前算法全量重拆 ----
    # 差异 = 用户手改行(本该不同) + 缓存版本漂移(SWR 指纹该处理)。与窄化安全正交, 仅供 owner 参考。
    try:
        from costflow.services.correctness_oracle import OracleContext, _build_contracts_by_row

        cached_snap = view_snapshot(ctx)
        feng = _new_engine(ctx)
        for rec in records:
            feng.auto_split(rec)
        fcon = _build_contracts_by_row(ctx.db, records, feng, ctx.project_resolver)
        fresh_snap = view_snapshot(
            OracleContext(
                db=ctx.db,
                records=records,
                engine=feng,
                cost_codes=ctx.cost_codes,
                projects=ctx.projects,
                vendors=ctx.vendors,
                project_resolver=ctx.project_resolver,
                contracts_by_row=fcon,
            )
        )
        eq, diffs = snapshot_equal(cached_snap, fresh_snap)
        if eq:
            print(f"[sync-replay] {OK} 检查2 当前缓存 == 当前算法全量重拆(缓存新鲜, 无手改差异)")
        else:
            try:
                from costflow.services.split_cache import SplitCacheService

                nmod = len(SplitCacheService(ctx.db).user_modified_record_ids())
            except Exception:
                nmod = "?"
            print(
                f"[sync-replay] {WARN} 检查2(仅报告) 当前缓存与全量重拆有 {len(diffs)} 处差异"
                f"(含 {nmod} 条用户手改记录, 属正常; 其余=缓存漂移, 建议 owner 强制一次完整重算)。"
            )
            for d in diffs[:5]:
                print(f"      {d}")
    except Exception as e:  # noqa: BLE001 — 报告型检查失败不影响硬断言结论
        print(f"[sync-replay] {WARN} 检查2 报告生成失败(不影响检查1结论): {e}")

    if failures == 0:
        print("[sync-replay] [PASS] 检查1 全过: 逐记录拆分上下文无关 → 窄化重拆 == 全量重拆(行级证明)")
        return 0
    print(f"[sync-replay] {XX} {failures} 个子集场景拆分不一致 —— 窄化重拆不安全, 需排查")
    return 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
