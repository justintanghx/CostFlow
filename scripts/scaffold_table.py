"""加表脚手架 (owner 2026-06-16) —— 给「同步 + 审计 + 权限 + 云端」的新主数据表一键生成所有接线样板。

# 为什么
往软件加一张全新主数据表(像「工人名单」「合同台账」那种), 要在 ~13 处接线: 本地建表 / DAO /
同步登记 / 审计登记 / 权限动作 / 服务器建表+RLS / 界面。漏一处就出坑(比如忘了接审计 → 改动不进
「修改记录」)。本脚本从**一份表描述**生成全部样板 + 服务器 SQL 文件 + 检查清单, 把"记住13处+手写"
变成"跑一下、贴几段、跑个SQL"。**附加式: 只生成给你贴的东西, 不改任何现有代码。**

# 用法
    python scripts/scaffold_table.py spec.json        # 按 JSON 描述生成
    python scripts/scaffold_table.py                  # 无参 → 打印 DEMO(设备表)示范 + 不写文件

spec.json 例(只有 name/zh/columns 必填, 其余有默认):
    {
      "name": "equipment",                # 英文小写蛇形, 做 entity_type / DAO 名 / import 动作
      "zh": "设备",                       # 中文名(审计/界面显示)
      "key": "id",                        # 主键列(除 org_id 外), 默认 "id"(UUID)
      "per_project": false,               # 行是否属于某项目(true 则加 project_id 列 + 审计带项目)
      "columns": [
        {"name": "equipment_name", "type": "TEXT", "zh": "设备名称"},
        {"name": "daily_rate",     "type": "TEXT", "zh": "日租金"}
      ]
    }

生成的东西全部对齐现有约定: org_id+主键 / 软删(is_deleted) / revision / raw_json / 时间戳 TEXT(epoch) /
``str(time.time())`` / ``uuid.uuid4().hex`` / ON CONFLICT 保留 raw_json / RLS authenticated using(true) /
cf_stamp_server_time 触发器。生成 DAO 自带 list/get/upsert/soft_delete/restore。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# 每张主数据表的标准"元"列(业务列之外都一样)。
_META_TAIL = [
    ("created_at", "TEXT"),
    ("updated_at", "TEXT"),
    ("revision", "INTEGER NOT NULL DEFAULT 1"),
    ("is_deleted", "INTEGER NOT NULL DEFAULT 0"),
    ("deleted_at", "TEXT"),
    ("raw_json", "TEXT"),
]


def _pascal(name: str) -> str:
    return "".join(p.capitalize() for p in str(name).split("_") if p)


def _biz_columns(spec: dict) -> list[dict]:
    cols = [dict(c) for c in spec.get("columns") or []]
    if spec.get("per_project") and not any(c["name"] == "project_id" for c in cols):
        cols.append({"name": "project_id", "type": "TEXT", "zh": "所属项目"})
    return cols


def _all_columns(spec: dict) -> list[tuple[str, str]]:
    """完整列定义: 主键 + org_id + 业务列 + 元列。"""
    key = spec.get("key", "id")
    cols: list[tuple[str, str]] = [(key, "TEXT"), ("org_id", "TEXT")]
    cols += [(c["name"], c.get("type", "TEXT")) for c in _biz_columns(spec)]
    cols += _META_TAIL
    return cols


# --------------------------------------------------------------------------- #
# 各产物生成
# --------------------------------------------------------------------------- #
def gen_migration(spec: dict) -> str:
    table, key = spec["table"], spec.get("key", "id")
    lines = [f"            CREATE TABLE IF NOT EXISTS {table} ("]
    cols = _all_columns(spec)
    for i, (cname, ctype) in enumerate(cols):
        pk = " PRIMARY KEY" if cname == key else ""
        comma = "," if i < len(cols) - 1 else ""
        lines.append(f"                {cname:<14} {ctype}{pk}{comma}")
    lines.append("            );")
    body = "\n".join(lines)
    return (
        f"# ① 本地建表 —— 在 costflow/db.py 新增一个 `_apply_vN()`(N=下一个空号), 把它登记进\n"
        f"#    `_ensure_current_schema()`(每次开库幂等自愈), 并把 db.py 顶部 SCHEMA_VERSION 加 1。\n"
        f"    def _apply_vN(self) -> None:  # ← N 改成下一个空号\n"
        f'        """新增主数据表 {spec["zh"]}({table})。纯增量、CREATE IF NOT EXISTS, 幂等。"""\n'
        f"        self._conn.executescript(\n"
        f'            """\n{body}\n            """\n'
        f"        )"
    )


def gen_dao(spec: dict) -> str:
    table, key = spec["table"], spec.get("key", "id")
    pas = _pascal(spec["name"])
    biz = [c["name"] for c in _biz_columns(spec)]
    kwargs = ", ".join(f"{c}=None" for c in biz)
    insert_cols = [key, "org_id"] + biz + ["created_at", "updated_at", "revision", "is_deleted"]
    placeholders = ", ".join(["?"] * len(insert_cols))
    set_clause = ",\n                        ".join(
        [f"{c}=excluded.{c}" for c in biz]
        + [
            "updated_at=excluded.updated_at",
            f"revision={table}.revision+1",
            # raw_json 仅在显式传入时覆盖, 否则保留(与 WorkerRoster/ContractLedger 同口径)。
            f"raw_json=CASE WHEN excluded.raw_json IS NOT NULL THEN excluded.raw_json ELSE {table}.raw_json END",
        ]
    )
    values = (
        ["kid", "org_id"]
        + biz
        + ["now", "now", "1", "0"]
    )
    biz_set_args = ", ".join(biz)
    return f'''class {pas}DAO:
    """{spec["zh"]} 主数据 (scaffold 生成)。与其它 cloud_* 主数据同构:
    org_id + {key} 主键、软删(is_deleted)、revision、raw_json、时间戳 TEXT(epoch 串)。"""

    def __init__(self, db: "Database"):
        self.db = db

    def list(self, org_id: str, include_deleted: bool = False) -> list:
        sql = "SELECT * FROM {table} WHERE org_id=?"
        if not include_deleted:
            sql += " AND is_deleted=0"
        return self.db.fetchall(sql + " ORDER BY {key}", (org_id,))

    def get(self, org_id: str, {key}: str):
        return self.db.fetchone(
            "SELECT * FROM {table} WHERE org_id=? AND {key}=?", (org_id, {key})
        )

    def upsert(self, org_id: str, {key}: str = "", *, {kwargs}, raw_json=None) -> str:
        kid = {key} or uuid.uuid4().hex
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                """INSERT INTO {table} ({", ".join(insert_cols)}, raw_json)
                   VALUES ({placeholders}, ?)
                   ON CONFLICT({key}) DO UPDATE SET
                        {set_clause}""",
                ({", ".join(values)}, json.dumps(raw_json or {{}}, ensure_ascii=False)),
            )
        return kid

    def soft_delete(self, org_id: str, {key}: str) -> None:
        self.db.execute(
            "UPDATE {table} SET is_deleted=1, deleted_at=?, updated_at=?, revision=revision+1 "
            "WHERE org_id=? AND {key}=?",
            (str(time.time()), str(time.time()), org_id, {key}),
        )

    def restore(self, org_id: str, {key}: str) -> None:
        self.db.execute(
            "UPDATE {table} SET is_deleted=0, deleted_at=NULL, updated_at=?, revision=revision+1 "
            "WHERE org_id=? AND {key}=?",
            (str(time.time()), org_id, {key}),
        )
# 注: 业务列写入用关键字传参: dao.upsert(org_id, key_or_blank, {biz_set_args}=..., raw_json={{...}})。
# db.py 顶部已 import json, time, uuid —— 直接可用。'''


def gen_sync(spec: dict) -> str:
    name, table, key = spec["name"], spec["table"], spec.get("key", "id")
    return (
        f"# ③ 同步登记 —— 在 costflow/services/sync_engine.py 的 MIRROR_ENTITIES 字典里加一行:\n"
        f'    "{name}": _Mirror("{table}", ("{key}",)),\n'
        f"#    然后在保存该表的地方(控制器)入队(见 ⑦ 控制器片段里的 _v2_enqueue_sync 调用)。"
    )


def gen_audit(spec: dict) -> str:
    return (
        f"# ④ 审计登记 —— 在 costflow/db.py 的 DATA_AUDIT_ENTITY_TYPES 元组里加一项(让它进「修改记录」):\n"
        f'    "{spec["name"]}",\n'
        f"#    增删改时调 ChangeLogDAO.log_insert/log_modify/log_delete(见 ⑦), created_by=当前登录用户。"
    )


def gen_permission(spec: dict) -> str:
    upper = spec["name"].upper()
    return (
        f"# ⑤ 权限动作 —— 在 costflow/services/permissions.py:\n"
        f'    ACTION_IMPORT_{upper} = "import_{spec["name"]}"          # 加常量\n'
        f"#    并把 ACTION_IMPORT_{upper} 加进 IMPORT_ACTIONS frozenset。\n"
        f'#    导入入口先过闸: if not self._v2_guard_import(ACTION_IMPORT_{upper}, "{spec["zh"]}导入"): return'
    )


def gen_server_sql(spec: dict) -> str:
    table, key = spec["table"], spec.get("key", "id")
    lines = [
        f"-- {spec['zh']} 云端镜像表 (scaffold 生成) — 在服务器 db 容器以 postgres 跑一次。幂等可重跑。",
        "--   sudo docker exec -i supabase-db psql -U postgres -d postgres -f - < "
        f"admin_service/{table}.sql",
        "",
        f"create table if not exists public.{table} (",
    ]
    cols = _all_columns(spec)
    pg = {"TEXT": "text", "INTEGER NOT NULL DEFAULT 1": "integer not null default 1",
          "INTEGER NOT NULL DEFAULT 0": "integer not null default 0"}
    for i, (cname, ctype) in enumerate(cols):
        pgtype = pg.get(ctype, "text")
        pk = " primary key" if cname == key else ""
        comma = "," if i < len(cols) - 1 else ""
        lines.append(f"    {cname:<14} {pgtype}{pk}{comma}")
    lines += [
        ");",
        f"create index if not exists idx_{table}_updated on public.{table} (updated_at);",
        f"create index if not exists idx_{table}_org on public.{table} (org_id);",
        "",
        "-- RLS: 登录用户可读写(单组织信任模型, 与其余 cloud_* 一致); 未登录拒。",
        f"alter table public.{table} enable row level security;",
        f"drop policy if exists {table}_rw on public.{table};",
        f"create policy {table}_rw on public.{table} for all to authenticated using (true) with check (true);",
        "",
        "-- 服务器统一盖时间戳(消钟差; 依赖 sync_hardening.sql 已建的 cf_stamp_server_time())。",
        "do $do$",
        "begin",
        "  if to_regprocedure('public.cf_stamp_server_time()') is not null then",
        f"    drop trigger if exists cf_stamp_server_time on public.{table};",
        f"    create trigger cf_stamp_server_time before insert or update on public.{table}",
        "      for each row execute function public.cf_stamp_server_time();",
        "  end if;",
        "end",
        "$do$;",
    ]
    return "\n".join(lines)


def gen_controller_snippets(spec: dict) -> str:
    name, table, key, zh = spec["name"], spec["table"], spec.get("key", "id"), spec["zh"]
    pas = _pascal(name)
    proj = "rec_project_id" if spec.get("per_project") else '""'
    return (
        f"# ⑦ 控制器接线(照现有主数据视角的套路, 在编辑/导入处)：\n"
        f"#   — 保存一格后: 写 DAO + 入同步队列 + 记审计(三件一起, 别漏)\n"
        f"        {pas}DAO(self._costflow_db).upsert('local', {key}, <字段>=value)\n"
        f"        self._v2_enqueue_sync('{name}', {key}, {{'org_id': 'local', '{key}': {key}}})\n"
        f"        self._v2_log_master_change('modify', '{name}', {key}, project_id={proj},\n"
        f"                                   field_key=col, old_value=old, new_value=value, label='{zh}')\n"
        f"#   — 新增/删除行: _v2_log_master_change('insert'/'delete', '{name}', {key}, label=...)\n"
        f"#   — 导入入口: 先 _v2_guard_import(ACTION_IMPORT_{name.upper()}, '{zh}导入') 闸;\n"
        f"#     批量落地后 _v2_enqueue_master_table_full('{name}', '{table}', '{key}') 覆盖(含软删 tombstone)。"
    )


def gen_checklist(spec: dict) -> str:
    name, table = spec["name"], spec["table"]
    return (
        f"# ⑧ 界面(脚手架不自动生成, 看你这表怎么展示) —— 照现有主数据视角:\n"
        f"#   • costflow/views/grid_columns.py: ViewMode 加一项 {name.upper()} = \"{name}\";\n"
        f"#     加 GridGroup + 各 GridColumn(visible_modes={{ViewMode.{name.upper()}}})。\n"
        f"#   • costflow/app/controllers/editing.py: _v2_save_{name}_field(...) 内联编辑保存(调 ⑦)。\n"
        f"#   • 主数据工具条按钮文案/导入入口(照 worker_roster/contract_ledger)。\n"
        f"# ⑨ 部署: 把生成的 admin_service/{table}.sql 在服务器跑一次(建云端表+RLS)。\n"
        f"# ⑩ 测试 + CI 五步绿后提交。"
    )


_DEMO_SPEC = {
    "name": "equipment",
    "zh": "设备",
    "key": "id",
    "per_project": False,
    "columns": [
        {"name": "equipment_name", "type": "TEXT", "zh": "设备名称"},
        {"name": "daily_rate", "type": "TEXT", "zh": "日租金"},
    ],
}


def normalize_spec(spec: dict) -> dict:
    spec = dict(spec)
    spec.setdefault("key", "id")
    spec.setdefault("per_project", False)
    spec.setdefault("columns", [])
    spec.setdefault("table", f"cloud_{spec['name']}")
    return spec


def generate_artifacts(spec: dict) -> dict:
    """从表描述生成全部样板(纯函数, 便于单测)。返回 {段名: 文本}。"""
    spec = normalize_spec(spec)
    return {
        "migration": gen_migration(spec),
        "dao": gen_dao(spec),
        "sync": gen_sync(spec),
        "audit": gen_audit(spec),
        "permission": gen_permission(spec),
        "controller": gen_controller_snippets(spec),
        "server_sql": gen_server_sql(spec),
        "checklist": gen_checklist(spec),
    }


_ORDER = [
    ("① 本地建表 (db.py 新增 _apply_vN + 登记 + SCHEMA_VERSION+1)", "migration"),
    ("② 本地 DAO (db.py 新增)", "dao"),
    ("③ 同步登记 (sync_engine.py MIRROR_ENTITIES)", "sync"),
    ("④ 审计登记 (db.py DATA_AUDIT_ENTITY_TYPES)", "audit"),
    ("⑤ 权限动作 (permissions.py)", "permission"),
    ("⑦ 控制器接线 (保存/导入处)", "controller"),
    ("⑥+⑨ 服务器建表+RLS SQL (已写到文件, 服务器跑一次)", "server_sql"),
    ("⑧⑩ 界面 + 部署 + 测试 检查清单", "checklist"),
]


def main(argv: list[str]) -> int:
    if len(argv) > 1:
        spec = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        write_sql = True
    else:
        print("（无 spec 参数 → 打印 DEMO「设备表」示范；不写文件。真用时: python scripts/scaffold_table.py spec.json）\n")
        spec = _DEMO_SPEC
        write_sql = False
    spec = normalize_spec(spec)
    arts = generate_artifacts(spec)
    print(f"==== 加表脚手架: {spec['zh']}（{spec['table']}） ====\n")
    for title, key in _ORDER:
        print(f"\n----- {title} -----\n{arts[key]}\n")
    if write_sql:
        out = Path("admin_service") / f"{spec['table']}.sql"
        out.write_text(arts["server_sql"] + "\n", encoding="utf-8")
        print(f"\n✅ 服务器 SQL 已写到 {out}（在服务器 OrcaTerm 跑一次）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
