# 同步一致性实施交接文档（2026-07-02）

> **已废止 / SUPERSEDED — 不得用于 CostFlow 2.2.2 执行**
>
> 本文仅保留旧版同步架构的历史记录。2.2.2 禁止本地共享业务
> SQLite、fallback、SyncEngine、sync_queue、冲突收件箱和“本地覆盖云端”。
> 唯一执行依据为
> [`docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md`](plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md)。
> 不得运行下文的生产、同步、修复、打包或门禁命令，也不得将下文证据改绑至
> 2.2.2。

## 交接目标
该版本将“本地后改赢”改为“云端权威显示 + 显式冲突处理”，并形成可用于发布前交接的技术说明与验证链路，便于下一窗口按既定流程完成打包发布。

## 已完成变更（同步相关）
- 本地数据库与同步元数据：
  - `costflow/db.py`
    - 增加/完善 `cell_state.sync_dirty` 与 `cell_state.server_updated_at`。
    - 调整 `CellStateDAO.upsert` 的入库语义：人工改动标记 `is_user_modified`，同步脏标记 `sync_dirty`。
- 云端写入与拉取流程：
  - `costflow/services/cloud.py`
    - `push_local_changes` 与 `pull_remote_changes` 改为云端权威显示。
    - 冲突场景下本地脏值写入冲突日志并保留草稿。
- 冲突处理引擎：
  - `costflow/services/sync_engine.py`
    - OCC stale write 处理改为“取云端当前版本 + 记录冲突草稿”。
    - pull 阶段检测远端更新时，默认应用远端并保留本地 pending 为冲突草稿。
    - 新增冲突落库辅助逻辑。
- 冲突动作能力：
  - 新增 `costflow/services/conflict_resolution.py`
    - 提供 `adopt_cloud` 与 `force_local_over_cloud`（显式覆盖）闭环。
  - `costflow/views/conflict_inbox_dialog.py`
    - 墹“采用云端 / 用我的覆盖云端 / 复制本地值”三动作。
  - `costflow/app/main_window.py`
    - 冲突窗体接入 `ACTION_EDIT_BUSINESS` 权限控制。
- 云端数据库 OCC 闭环：
  - `admin_service/production_occ_cloud_cost_code_overrides_patch.sql`
  - `admin_service/production_occ_verify.sql`
  - 已对生产表 `cloud_cost_code_overrides` 补齐 `cf_reject_stale_write`。
- 生产数据库（当前窗口）前后状态复验：
  - 备份已生成：`/home/ubuntu/costflow_backups/costflow_pre_occ_20260702_132556.dump`（7.2M）
  - 复验结果：
    - patch 前：`occ_missing = cloud_cost_code_overrides`
    - patch 后：`occ_missing = NONE`，`occ_function_missing=NONE`，`stamp_missing=NONE`，`occ_unexpected_excluded=NONE`，RLS 正常

## 已有问题与注意项（已知）
- `powershell -File scripts/check.ps1` 全量门禁在 `tests/test_recognition_edit.py` 上偶发退出码异常（单测本身可过），需要与现有测试环境一起处理。
- 当前仓库还有不少非本次同步范围外改动（`costflow/views/grid.py` 等），本次提交刻意未全部包含，仅保留同步链路变更以降低风险。

## 交接指令（给打包窗口）
- 使用提交后的 `main` 分支进行 019f206e-e218-7a92-8369-402121a30420 窗口继续执行 Velopack 打包与发布。
- 发布前建议补跑：
  - `py -X utf8 -m pytest tests/test_sync_engine.py tests/test_sync_entity_flow.py tests/test_occ_multimachine_drill.py tests/test_multimachine_sync_drill.py tests/test_cell_state_mirror_drill.py tests/test_conflict_inbox.py -q`
  - `py -X utf8 scripts\gen_docs.py --check`
