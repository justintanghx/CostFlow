# 加一张新表（加表说明书）

软件里"加表格"分两种，先对号入座：

## 情况 A：只给现有的表/视角加一列、或改现有表
权限、审计（修改记录）、同步**基本自动跟上**（走已建好的同一套机制）。不用脚手架，照现有视角加列即可。

## 情况 B：加一整张全新的主数据表（像「工人名单」「合同台账」那种）
要在 ~13 处接线（本地建表 / DAO / 同步 / 审计 / 权限 / 服务器表+RLS / 界面），漏一处就出坑
（最典型：忘了接审计 → 这张表的改动不进「修改记录」）。**用脚手架，别手记。**

---

## 用脚手架（情况 B）

### 1. 写一份表描述 `spec.json`
```json
{
  "name": "equipment",                 // 英文小写蛇形：做 entity_type / DAO 名 / import 动作名
  "zh": "设备",                        // 中文名（审计/界面显示用）
  "key": "id",                         // 主键列（除 org_id 外），默认 "id"（UUID）
  "per_project": false,                // 行是否属于某个项目（true 则加 project_id 列 + 审计带项目）
  "columns": [
    {"name": "equipment_name", "type": "TEXT", "zh": "设备名称"},
    {"name": "daily_rate",     "type": "TEXT", "zh": "日租金"}
  ]
}
```

### 2. 跑脚手架
```bash
python scripts/scaffold_table.py spec.json
```
它会**打印全部要贴的样板**（带①②③…编号 + 贴到哪个文件），并把**服务器建表 SQL** 写到
`admin_service/cloud_<name>.sql`。无参跑（`python scripts/scaffold_table.py`）会打印一个「设备表」DEMO 示范、不写文件。

### 3. 把生成的样板贴到对应文件
脚手架按编号给出每段贴哪里：
- **① 本地建表** → `costflow/db.py`：新增一个 `_apply_vN()`（N=下一个空号），登记进 `_ensure_current_schema()`，并把顶部 `SCHEMA_VERSION` 加 1。
- **② DAO** → `costflow/db.py`：贴生成的 `XxxDAO` 类（自带 list/get/upsert/soft_delete/restore，已对齐软删/revision/raw_json 约定）。
- **③ 同步** → `costflow/services/sync_engine.py`：`MIRROR_ENTITIES` 加一行。
- **④ 审计** → `costflow/db.py`：`DATA_AUDIT_ENTITY_TYPES` 加一项。
- **⑤ 权限** → `costflow/services/permissions.py`：加 `ACTION_IMPORT_XXX` 常量 + 进 `IMPORT_ACTIONS`。
- **⑦ 控制器接线**（保存/导入处）：保存一格要**三件一起**——写 DAO + `_v2_enqueue_sync(...)`（同步）+ `_v2_log_master_change(...)`（审计）。导入入口先 `_v2_guard_import(...)` 闸，批量落地后 `_v2_enqueue_master_table_full(...)` 覆盖（含软删 tombstone）。

### 4. 界面（脚手架只给清单，不自动写——因为每张表怎么展示不一样）
照现有主数据视角（`worker_roster` / `contract_ledger`）：在 `grid_columns.py` 加 `ViewMode` + 列定义；在 `editing.py` 加 `_v2_save_<name>_field(...)` 内联编辑（调 ⑦）。

### 5. 服务器建表
将生成的 `admin_service/cloud_<name>.sql` 纳入受控迁移，先在生产等价的 PostgreSQL
环境演练，再通过统一部署门禁执行。禁止在生产 shell 或 SQL 编辑器中手工粘贴执行。

### 6. 测试 + CI 五步绿后提交。

---

## ⚠ 铁律：让一个窗口统一管"加表 + 改 schema"
不管哪个对话窗口加表，都会动 `SCHEMA_VERSION` 和云端表。**多个窗口同时改最容易撞号/冲突**——比技术本身更易出乱子。所以加表/改 schema 集中在一个窗口做，别几路并发。

脚手架只**生成给你贴的样板 + 服务器 SQL + 清单，不改任何现有代码**——它降低"记住 13 处 + 手写"的负担，剩下"贴 + 把界面那部分按你这表的样子写出来"。
