"""已退休的本地 SQLite outbox/CDC 生成器，仅供迁移和历史测试。

CostFlow 2.2.2 shipping runtime 不得安装或触发这些业务 outbox：
``sync_queue`` 与共享业务 SQLite 的运行时计数必须为零。以下内容描述旧架构。

# 旧架构说明
以前每个写镜像表(`cloud_*` / `split_rows`)的地方都得**手动**再调一句 `_v2_enqueue_sync(...)`
把改动排进 `sync_queue` 等同步——漏调一处 = 这条改动永远不上云、静默丢(dual-write 反模式)。
本模块由**单一注册表** `MIRROR_ENTITIES` 自动生成 SQLite `AFTER INSERT/UPDATE` 触发器:
**写镜像表这个动作本身**就在同一个事务里落一条 `sync_queue`。于是「忘记入队」在结构上不可能。

# 设计要点(每条都对应一个真实坑, 见根治计划)
- **只生成 AFTER INSERT + AFTER UPDATE, 不生成 AFTER DELETE**: 本仓删除一律软删(`UPDATE is_deleted=1`),
  真正的硬 `DELETE` 只出现在 pull 落地(`_write_remote` 删旧再插)和 split 自动行 prune——这两处都被
  「抑制开关」挡住。生成 AFTER DELETE 会在 split prune 时触发 4 万次、还可能把刚拉下来的行又推回去。
  删除经 AFTER UPDATE 检测 `is_deleted 0→1` 落 `action='delete'`。
- **抑制开关短路放 WHEN 第一项**: `(SELECT v FROM sync_runtime WHERE k='suppress_outbox')='0'`。pull 落地 /
  split 重算 / 去重迁移 这些「应用云端 or 重算派生」的写**不该入队**, 由 `Database.transaction(suppress_outbox=True)`
  把开关置 1, 触发器命中即跳出。放第一项让 4 万自动行只付一次「1 行表主键查」(纳秒级)。
- **入队折叠(coalescing)**: `ON CONFLICT(entity_type, entity_key) WHERE status='pending' DO UPDATE`——
  同一行待推的永远只留最新一条, 队列有界、不卡。依赖 `idx_sync_queue_pending_dedup` 部分唯一索引。
- **payload 只放 `org_id` + 主键列**: 同步引擎 `_canonical_row` 抽干时按这些主键从本地重读权威整行再推,
  故 payload 不必带业务字段(也避免触发器里塞一大坨列)。`entity_key` 用 `':'` 拼主键, 与手动入队完全一致。
- **时间戳** `(julianday('now')-2440587.5)*86400.0` = 真 unix epoch 浮点, 与 `time.time()` 同量纲(队列只用于
  排序/清理, 非 LWW 比较, 不是要害)。

本模块是**纯函数、零副作用**(不 import db/sync_engine, 规避循环依赖); 由 `db.Database._ensure_outbox_triggers()`
传入注册表投影、拿到 SQL 后执行。
"""

from __future__ import annotations

from typing import Iterable, List, Sequence, Tuple

#: 触发器只在「本机已接入云同步」时才入队。单机/未配置/测试默认**不武装**(outbox_enabled='0')→
#: 触发器空转、队列不积压(等价于旧 `_v2_enqueue_sync` 的 `if not cloud.is_configured: return` 闸)。
#: 由 workbook 在云端配置好时 `db.set_outbox_enabled(True)` 武装(持久化); 守卫/性能测试显式武装。
ENABLED_GUARD = "(SELECT v FROM sync_runtime WHERE k='outbox_enabled')='1'"

#: 抑制开关为 '0'(未抑制)才入队。pull 落地 / 重算派生等「非用户改」的写把它置 1 临时抑制(防乒乓)。
SUPPRESS_GUARD = "(SELECT v FROM sync_runtime WHERE k='suppress_outbox')='0'"

#: **不**生成 outbox 触发器的实体(由 db._ensure_outbox_triggers 与守卫测试共用, 单一真相)。**现为空**:
#: ``split_row`` 曾在此(怕 ~4 万自动行入队 churn + revision 抖动), 但审计 H5(owner 2026-06-26)证实写
#: split_rows 与手动入队 ``persistence._v2_enqueue_split_rows`` 是**非原子 dual-write** —— 崩溃/强杀/入队
#: 抛异常致手改行的**删除/编辑永久不入队、永不上云、别机复活**, 且删除半无任何自动恢复。改为**给
#: split_rows 挂触发器但只对手动行(``is_user_modified=1``)开火**(见 ``EXTRA_FIRE_WHEN``): 自动派生行
#: (=0)在 WHEN 第一项即短路、零 churn 零 revision 抖动; 手改/墓碑写库即在**同一事务原子入队**, 结构上
#: 不可能再漏。(``cell_state`` 不在 MIRROR_ENTITIES, 走自己的差量通道, 本就不进这里。)
OUTBOX_SKIP_ENTITIES: set[str] = set()

#: 个别实体的额外触发条件(entity_type → WHEN 追加谓词, 放 WHEN **最前**: 廉价列判先短路, 省 subquery)。
#: ``split_row``: 只对**用户手改行**(is_user_modified=1)入队 —— 自动派生行(=0)立即短路、不进队列。
#: ``cell_state``(S5 迁镜像, flag 开时才在 MIRROR_ENTITIES): 只推本机仍 dirty 的用户手改格。
#: 云端拉下来的人工覆盖也会保留 is_user_modified=1, 但 sync_dirty=0, 不应回推。
EXTRA_FIRE_WHEN: dict[str, str] = {
    "split_row": "NEW.is_user_modified=1",
    "cell_state": "NEW.is_user_modified=1 AND NEW.sync_dirty=1",
}

#: 触发器名前缀。`cf` = CostFlow, 与服务器端 `cf_stamp_server_time` 同族。
_PREFIX = "cf_outbox"


def _entity_key_expr(key_cols: Sequence[str]) -> str:
    """`entity_key` 表达式: 各主键列 CAST 成 TEXT 用 ':' 拼接(与手动 `":".join(...)` 完全一致)。"""
    parts = [f"CAST(NEW.{c} AS TEXT)" for c in key_cols]
    return " || ':' || ".join(parts) if len(parts) > 1 else parts[0]


def _payload_expr(key_cols: Sequence[str]) -> str:
    """`payload_json` 表达式: json_object('org_id', NEW.org_id, '<k>', NEW.<k>, ...)。"""
    args = ["'org_id'", "NEW.org_id"]
    for c in key_cols:
        args.append(f"'{c}'")
        args.append(f"NEW.{c}")
    return f"json_object({', '.join(args)})"


# 真 unix epoch 浮点(与 time.time() 同量纲)。
_TS = "(julianday('now') - 2440587.5) * 86400.0"


def _insert_body(entity_type: str, key_cols: Sequence[str], action_expr: str) -> str:
    """触发器体: 折叠式 upsert 进 sync_queue(同键待推只留最新一条)。"""
    return (
        "INSERT INTO sync_queue("
        "entity_type, entity_key, action, payload_json, status, attempts, created_at, updated_at) "
        f"VALUES('{entity_type}', {_entity_key_expr(key_cols)}, {action_expr}, "
        f"{_payload_expr(key_cols)}, 'pending', 0, {_TS}, {_TS}) "
        "ON CONFLICT(entity_type, entity_key) WHERE status='pending' "
        "DO UPDATE SET action=excluded.action, payload_json=excluded.payload_json, "
        # 折叠进来的是一条**新**用户改动(push 时按键重读本地最新整行)→ 重置重试预算, 否则它会继承
        # 老失败条累计的 attempts、再失败一次就被判 dead 静默丢掉(评审 REAL#1)。
        "updated_at=excluded.updated_at, attempts=0, last_error=NULL;"
    )


def trigger_statements(entity_type: str, table: str, key_cols: Sequence[str]) -> List[str]:
    """某实体的 4 条 DDL: drop+create(AFTER INSERT) + drop+create(AFTER UPDATE)。

    每次开库 DROP IF EXISTS + CREATE 重刷, 故注册表/列变更自动跟上(无陈旧触发器残留)。
    """
    ins_name = f"{_PREFIX}_{table}_ins"
    upd_name = f"{_PREFIX}_{table}_upd"
    extra = EXTRA_FIRE_WHEN.get(entity_type)
    # 武装 + 未抑制 两闸都过才入队。**额外谓词(如 split_row 的 is_user_modified=1)放最前**: 它是廉价列判,
    # 自动派生行立即短路、连 sync_runtime subquery 都不查(~4 万自动行零开销); 无额外谓词的表武装闸仍在前。
    when = (f"{extra} AND " if extra else "") + f"{ENABLED_GUARD} AND {SUPPRESS_GUARD}"

    # INSERT: is_deleted=1(罕见, 通常软删走 UPDATE)→ delete, 否则 upsert。
    ins_action = "CASE WHEN NEW.is_deleted=1 THEN 'delete' ELSE 'upsert' END"
    # UPDATE: is_deleted 0→1 = 软删 → delete; 其余(编辑/恢复 1→0)→ upsert。
    upd_action = (
        "CASE WHEN COALESCE(OLD.is_deleted,0)=0 AND NEW.is_deleted=1 "
        "THEN 'delete' ELSE 'upsert' END"
    )

    return [
        f"DROP TRIGGER IF EXISTS {ins_name};",
        (
            f"CREATE TRIGGER {ins_name} AFTER INSERT ON {table} "
            f"WHEN {when} BEGIN {_insert_body(entity_type, key_cols, ins_action)} END;"
        ),
        f"DROP TRIGGER IF EXISTS {upd_name};",
        (
            f"CREATE TRIGGER {upd_name} AFTER UPDATE ON {table} "
            f"WHEN {when} BEGIN {_insert_body(entity_type, key_cols, upd_action)} END;"
        ),
    ]


def trigger_names(table: str) -> Tuple[str, str]:
    """该表两个触发器名(给守卫测试核对「每镜像表都装齐」用)。"""
    return f"{_PREFIX}_{table}_ins", f"{_PREFIX}_{table}_upd"


def build_all(specs: Iterable[Tuple[str, str, Sequence[str]]]) -> List[str]:
    """传入 (entity_type, table, key_cols) 序列, 返回全部 DDL 语句(已含 drop+create)。

    自动跳过 ``OUTBOX_SKIP_ENTITIES`` 里的实体。"""
    out: List[str] = []
    for entity_type, table, key_cols in specs:
        if entity_type in OUTBOX_SKIP_ENTITIES:
            continue
        out.extend(trigger_statements(entity_type, table, tuple(key_cols)))
    return out


__all__ = [
    "ENABLED_GUARD",
    "SUPPRESS_GUARD",
    "OUTBOX_SKIP_ENTITIES",
    "EXTRA_FIRE_WHEN",
    "trigger_statements",
    "trigger_names",
    "build_all",
]
