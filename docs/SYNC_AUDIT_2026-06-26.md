# CostFlow 同步子系统 — 安全审计 + 代码地图 + 数据恢复方案 (2026-06-26)

> **本文件用途**: 36 个 agent / 3.2M token 的多代理深挖(workflow wfs42bft0)成果**全量留档**。
> 任何后续对话窗口先读本文件, 就能拿到「同步子系统每个关键点在哪一行、怎么工作、有哪些已证实漏洞/
> 已证伪误报、能从哪恢复数据」——**不必再花 token 重新深挖**。代码引用均为 `C:\Users\thuai\Code_project\
> CostFlow-sync`(==origin/main)下的 `file:line`(行号随并行窗口改动可能±几行, 以函数名为准)。
> 方法论: 5 维对抗审计(每条发现由独立怀疑者读真码证伪)+ 完整性批判 + 恢复来源全盘点。27 发现→证实 13。

---

## 0. 同步模型一页纸(先看这个)

- **两条同步车道**:
  - **Lane B(镜像表 changes-feed)**: 27 张 `cloud_*` + `split_rows` 走 `sync_queue`(outbox)。写镜像表→
    触发器同事务入队→push 抽干队列上传→别机按 `updated_at` 水位线 `.gte` 拉取→LWW 落地。
  - **Lane A(cell_state 专用差量)**: `cell_state`(单格覆盖, 含"是否计入动态")**不在** Lane B, 走
    `cloud.py push_local_changes`/`pull_remote_changes`, 按 `updated_at > last_push` 时间戳差量推。
  - **源流水整批**: `cloud_source_batches`(Lark/Ramp 流水)走 `source_sync.py`, 整批 content_hash 比对, "后写赢"。
- **服务器盖时间**: PG 触发器 `cf_stamp_server_time` 写入时盖 `updated_at`(理想标尺)。
- **冲突**: LWW(服务器时间最新者赢)。**Realtime 未做**(仍 ~20s 轮询, `sync_driver.py`)。
- **删除**: 一律软删 `is_deleted=1` 墓碑(除 `SplitRowDAO.delete` 硬删 + pull 落地 `_write_remote` 删旧再插)。
- **写入闸(S2)**: `mirror_write.gated_upsert` 写库前比内容, 没变就不写/不入队/不重盖时间(治 churn)。

---

## 1. 同步子系统代码地图(★最省 token 的部分 —— 哪个机制在哪)

### 1.1 写入 → 入队(outbox)
| 机制 | 位置 |
|---|---|
| outbox 触发器生成器(纯函数) | `services/outbox_triggers.py`(`trigger_statements`/`build_all`/`EXTRA_FIRE_WHEN`/`OUTBOX_SKIP_ENTITIES`) |
| 触发器安装(开库幂等) | `db.py:1377` `_ensure_outbox_triggers`(读 MIRROR_ENTITIES, 跳过 SKIP 集) |
| 抑制开关(pull落地/重算不入队) | `db.py:194-211` `transaction(suppress_outbox=True)` + `sync_runtime` 表 |
| 武装开关(仅云同步机入队) | `db.py:240` `set_outbox_enabled`; `workbook.py:118` 配好云端时武装 |
| 队列折叠(同键留一条) | `db.py:1407` `idx_sync_queue_pending_dedup` 部分唯一索引 |
| CellStateDAO(单格覆盖) | `db.py:2443-2496`(`upsert@2449` 写本机`time.time()`; `all_overrides@2478`) |
| SplitRowDAO(拆分行) | `db.py:2589-2690`(`replace_for_record@2593` 只删`is_user_modified=0`; `delete@2673` 硬删; `for_record@2678`) |
| FlowTransactionDAO(流水) | `db.py:2874+`(`replace_source@2929` 无条件 DELETE+批插; `identity_rows_for_source` R1/R2 用) |
| ContractLedgerDAO | `db.py:3851`(首建用 stable_id)/`3896` ON CONFLICT 覆盖; `upsert_line@3963` |
| OffProcessCostDAO | `db.py:4316-4363`(upsert ON CONFLICT 覆盖); `list@4282` |
| SyncQueueDAO | `db.py:5383+`(`enqueue@5389`/`pending@5423`/`mark_failed@5435`/`mark_dead@5453`/`dead_count@5463`/`retry_dead`新/`dead_items`新/`purge_terminal@5468`) |
| 手动入队(冗余路径) | `persistence.py:752-766` `_v2_persist_split_records`+`831-856` `_v2_enqueue_split_rows`(except print); `editing.py:3208-3216` 软删; `main_window.py:380` `_v2_enqueue_sync`(except print) |

### 1.2 推送 / 拉取
| 机制 | 位置 |
|---|---|
| Lane B push | `sync_engine.py:150-230`(抽干 sync_queue; `mark_dead@163-166`; `purge_terminal@229`; `result['dead']@230`) |
| Lane B pull | `sync_engine.py:407-455`(逐表 `pull_rows(wm)`; 水位线只在 `if not had_failure` 推进@438; 批量推进@444-454 静默) |
| `_apply_remote` / LWW | `sync_engine.py:624-678`(`remote_newer=rts>lts@624`; protected_local(pending)@628-646; `applied`只`split_rows`才`split_applied`) |
| `_write_remote`(落地·抑制) | `sync_engine.py:696-705`(suppress_outbox 裸 SQL, 不 bump `_v2_db_generation`/不清缓存) |
| 水位线 | `sync_engine.py:751` `_pull_watermark`/`755` `_set_pull_watermark`; `sync_state.pull_wm:*` |
| MIRROR_ENTITIES 注册表 | `sync_engine.py:78-114`(27 实体; `split_row@114`=`split_rows,(row_id,)`) |
| `_WALL_CLOCK_ONLY_TABLES` | `sync_engine.py:568`(`split_rows` 不用 revision 作 OCC) |
| Lane A push(cell_state) | `cloud.py:649-678`(`WHERE updated_at>last_push AND is_user_modified=1@654-657`; `max_pushed@676-677` 用本机钟) |
| Lane A pull + 钟差容差 | `cloud.py:680-758`(`is_user_modified=0` 守卫@724/747; `_CELL_CLOCK_SKEW_TOLERANCE_S=120@181/732`) |
| 通用拉行(分页·闭区间) | `cloud.py:787-836` `pull_rows`/`pull_rows_columns`(`.gte("updated_at",since)@834`; order_by 主键全序) |
| 通用推行 | `cloud.py:760-772` `push_rows`(纯 PostgREST upsert, 无条件成功) |
| 源流水整批 | `source_sync.py:62-99` push(只比本地指纹, `revision=1@91`)/`105-161` pull(`content_hash`等值判@134→`replace_source@150`) |
| 同步驱动(~20s 轮询) | `sync_driver.py:24/43-44`; `workbook.py:147` 开机 `sync_async`(S3 已删 converge) |

### 1.3 服务器侧 / 冲突 / 时间
| 机制 | 位置 |
|---|---|
| 服务器盖时间触发器 | `admin_service/sync_hardening.sql:20-26` `cf_stamp_server_time`; `source_sync.sql:48-52`(源批**只**盖时间, 无 stale 拒绝) |
| OCC 握手(revision) | `sync_hardening.sql:95-109` `handshake_tbls`(★不含 `cloud_source_batches`); `sync_engine` `_handle_occ_reject` |
| 冲突箱 | `db.py:5741+` `ConflictLogDAO`(`append/unresolved/has_unresolved/resolve_all`); `views/conflict_inbox_dialog.py`(R2/R3 复用) |
| 死队列面板(新, S4) | `views/dead_queue_dialog.py`; `main_window.py` 账户▾⚠角标接 `dead_count` |
| 对账(只读) | `services/reconcile.py:8-11`(只比**有效行数**; 内容指纹对账"需服务器函数, 未实现"); `reconcile_dialog.py:212` 一键全量补齐 |
| 漏行补推 | `sync_engine.py:773-807` `enqueue_missing_local_rows`(只补"云端缺失键"@798, **跳过云端仍活的键**=补不出墓碑) |

### 1.4 身份 / 去重(MDM)
| 机制 | 位置 |
|---|---|
| 流水 record_id | `schema.py:108` `record_id_for_key`(sha1(record_key)) |
| 确定性 hex id | `schema.py:167` `stable_hex_id`(`\x1f`分隔) |
| 合同 stable_id | `schema.py:174-183` `contract_stable_id`=(project,name,vendor,amount) **不含 contract_no/signed_date** |
| 无流程成本 stable_id | `schema.py:203-212` `off_process_stable_id`=(project,cost_code,amount,pay_date,payee) **payee 可空, 不含 cost_item/cost_desc** |
| 金额/文本归一 | `schema.py:153` `_norm_amount`/`73` `_record_key_part` |
| 存量去重迁移 | `db.py:2151-2158` 用 stable_id 作 collision key; `db.py:2407-2425` `_backup_before_dedup`(`.bak_before_dedup_*`) |
| R1 重导身份迁移 | `services/flow_identity.py`(`align_identities`权重@30-37/`similarity`@83-101/`migrate_identities`@245); `integrations/source_ingestion.py:122-166` 接入 |
| R2 重导冲突分诊 | `services/reimport_conflicts.py`(`diagnose_conflicts`/`record_conflicts`) |
| 写入闸 | `services/mirror_write.py`(`gated_upsert`/`evaluate_upsert`/`is_noop`/`_val_eq`/`row_hash`) |

### 1.5 数据恢复来源(详见 §4)
| 来源 | 位置 |
|---|---|
| 自动缓存整库快照 | `services/cache.py:50-264`(`snapshot@125`/`_copy_db@159` SQLite backup/`KEEP_LAST=30@39`/每10分钟仅`_dirty`才拍@127/`offer_recovery@241` 只打开文件夹); 落 `data/state/auto_cache/`(`paths.py:156`) |
| 修改记录(逐格历史) | `db.py:2499-2586` `AdjustmentLogDAO`(`append@2505` 锁原值/`for_cell@2564`) **纯本地不跨机** |
| 审计+删除整行快照 | `db.py:5487-5741` `AuditLogDAO`/`ChangeLogDAO`(`log_delete@5642` 存整行/`deleted_restorable@5728`); 恢复落地 `analysis.py:2007-2101`; **跨机**(uid+synced) |
| 软删墓碑 | `db.py` `restore_project@3425`/`restore_vendor@3493`/... (`include_deleted=True` 可读已删) |
| 重导回滚行 | `services/source_versioning.py:175-259`(`rollback_rows@199`/`rollback_plan@243`) **仅返回计划无自动应用UI** |
| 预算版本史 | `db.py:4924-5024` `ProjectBudgetVersionDAO`(`history_for_project@5012`) |
| 源工作簿写回备份 | `services/local_save.py:71-195`(`.bak_<ts>.xlsm@129-136`) |
| 服务器 Postgres PITR | owner 自建腾讯云(仓内无证据是否开启, **待 owner 确认**) |

---

## 2. 13 条证实发现(对抗证伪后成立 · 全量)

> 标注: **现状**=当前已合代码就存在(✓)还是仅 S5 删安全网后(✗) · **修复**=已修(commit)/待修(task#)。

### 丢失(loss)
1. **HIGH · cell_state(Lane A)时钟回拨永久不上推**(同 #8 从 stale 维度) · 现状✓ · **✅已修 99cacef(task#61)**
   - 场景: 本机钟回拨(NTP步退/手改/VM恢复)后改格, `CellStateDAO.upsert` 写 `updated_at=time.time()`(`db.py:2475`)无单调钳制; push `WHERE updated_at>last_push`(`cloud.py:654-657`)永选不到→永不上推, B 端一直旧值, 墙钟爬回才自愈。护栏均不覆盖(pull 端 max_ts/钟差容差只作用 pull; 行数对账查不出值层丢失)。
   - 修: `CellStateDAO.upsert` 用户写 `updated_at=max(time.time(), MAX(cell_state.updated_at)+0.001)` 全局单调钳制→严格递增、与本机钟解耦, push 选取永选得到; 云端 cf_stamp_server_time 重盖不影响 LWW。`test_cell_state_clock` 守卫(回拨>水位线/连写严格递增/钟正常≈墙钟)。
2. **HIGH · 拆分行删除非原子崩溃永久丢** · 现状✓ · **✅已修 f4f0172(task#64)**
   - `split_row` 曾在 `OUTBOX_SKIP_ENTITIES`→豁免触发器; 写库(`editing.py:3208`软删/`persistence.py:763`)与手动入队两步非原子→崩溃/强杀/入队抛异常致删除/编辑永不入队、跨机复活; 删除半 `enqueue_missing_local_rows` 跳过云端仍活键=无恢复。
   - 修: 移出 SKIP + `EXTRA_FIRE_WHEN['split_row']='NEW.is_user_modified=1'`, 给 split_rows 挂触发器但只对手改行开火(自动行短路零churn), 写库即同事务原子入队。
3. **MEDIUM · 手动入队失败只 print 不报警** · 现状✓ · **✅已修 f3d6a53(task#67)**
   - `main_window.py`/`persistence.py`/`editing.py` 均 except→print(打包版 stdout 不可见)。**仅 split_row 真受影响**(cloud_* 有触发器冗余覆盖); split_row 现已加触发器(#2修)后此项基本消解, 残留=打包版无可查日志。
   - 修: 新增统一助手 `_v2_log_sync_warning(context, exc)` 走既有 `error_guard.log_exception`(写 APPDATA/logs/`error_<date>.log`)。6 处入队/同步写失败点(`_v2_enqueue_sync`/`_v2_enqueue_contract_sync`/`_v2_enqueue_master_table_full`/`_v2_enqueue_split_rows`/split 软删/识别收款单位 cell_state)全改走它。绝不连累本地写入; 记日志再失败也吞掉仅兜底 print。`test_sync_enqueue_log` +4 守卫。

### 遗漏(omission · "A改了B收不到")
4. **HIGH · 死队列吞改动无任何 UI 出口** · 现状✓ · **✅已修 caea80d/67fd908(task#60/S4)**
   - 连推5次失败→`mark_dead`(`sync_engine.py:163`)→永不再试, `purge_terminal` 7天清掉痕迹; `result['dead']` 全 `costflow/app` 零消费=A 自己都不知道没传出去。
   - 修: SyncQueueDAO `retry_dead()`/`dead_items()`; purge 改只清 done; 新「同步失败」面板+账户▾⚠角标。
5. **MEDIUM · 本地 pending 编辑推到 dead → 既丢自身又不回拉远端 → 静默分叉** · 现状✓(条件苛刻) · 随 #4 缓解
   - protected_local 跳过远端行但水位线无条件越过(`sync_engine.py:426-427/628-646`); dead 后不再 protected。**但 `.gte` 闭区间已自愈最常见子情形**(A的K若批内ts最大→下轮仍拉到); 仅"A的K非批内最大ts且此后永不再改"才真漏。需 #4 前置。
6. **LOW · 水位线批量推进失败无日志/计数** · 现状✓ · 纯可观测性(不踩红线)
   - `sync_engine.py:444-454` 批量事务失败退逐条 `try/except pass` 全静默。后果=安全方向(整表重拉不漏行), 唯一危害=运维误判"同步慢"。修: 计 `result['watermark_advance_failed']`+日志。

### 旧数据(stale · 陈旧覆盖)
7. **HIGH · 源流水整批零陈旧守卫, 慢机旧源无条件盖新源** · 现状✓ · **✅已修 41158fe(task#62)**
   - `source_sync.py:62-99` push 只比本地两道指纹(`sig@69`/`content_hash@75`)**不读云端现值**, `revision=1@91` 恒定; `source_sync.sql:48-52` 无 `cf_reject_stale_write`; OCC 白名单不含本表; pull `content_hash` 等值判(变没变非新不新)→`replace_source` 无条件整批替换(`db.py:2929` DELETE+批插)。四道防线全缺。慢同步/离线后上线机重导旧 Excel→别人新流水被整批抹掉+动态成本回退。
   - 修(客户端 CAS 兜底): push 前 `_cloud_current_hash` 读云端该源现值(`fetch_one` 加 `columns=("content_hash","is_deleted")` 只取两列不下大 blob); 仅云端为空(首推)/已软删/或云端==我方上次同步态(`srcsync_hash`)才推进; 云端已被他人推进=分叉→跳过本轮 push + `_log_stale_block` 落冲突(去重 `entity_type=source_batch`)告知不静默覆盖, 让 pull 收敛; 取不到现值(网络/未建表)保守跳过不盲推。`test_source_sync` +5 测。**服务器侧 `cf_reject_stale_write`(BEFORE UPDATE 拒倒退)归 owner, 发版前不碰服务器。**
8. **MEDIUM · cell_state 本机钟回拨致 push 跳过真编辑**(同 #1, stale 视角) · 现状✓ · **✅已修 99cacef(task#61, 同 #1)**
   - `cloud.py:727-731` A8 注释自认"彻底修需 push 后回读服务器时间归一本地 updated_at"。本机端已由 #1 单调钳制根治(push 永选得到真编辑); pull 方向 120s 容差+冲突箱保持。(注: DST 不是真触发, `time.time()` 返 UTC epoch 不受夏令时。)
9. **MEDIUM · B 端 pull 应用 off_process/cost_code_override 后不刷视图, 屏显旧动态成本** · 现状✓ · **✅已修 bdf5136(task#66)**
   - `_write_remote` 裸 SQL 不 bump `_v2_db_generation`/不清缓存; `_v2_on_background_sync_finished` 纯 applied 情形只刷角标+状态栏+清导航名缓存; `_V2_MASTER_TABLES` 不含 off_process/cost_code_overrides/custom_cell_value→不触发 refresh/不清 `_v2_cost_summary_cache`。底层正确但 B 端科目/成本汇总/报告显示层持续陈旧到手动切视角/重启。
   - 修: sync_engine pull 结果新增 `applied_entities`(set), `_apply_remote` 落地一行即记其 etype; `_v2_on_background_sync_finished` 在主数据传播探测后加一段——`applied_entities` 命中 `{off_process_cost, cost_code_override, custom_cell_value}` 且本 tick 不走源重导(`source_applied`/`split_applied` 那是超集刷新)、且未暂停重算 → 调 `_v2_recalc_and_refresh`(纯聚合重算, **绝不重拆**)即时刷新各视图。cost_code_override 经 presenter 当 `analysis_overrides` 用、重算即生效。`test_reload_fingerprint` +5 守卫(命中补刷/无关不刷/源重导不双刷/暂停不刷)。

### 错乱(corruption · 张冠李戴)
10. **MEDIUM · 合同确定性 ID 元组过窄, 同四元组两份合并成一行** · 现状✓ · **⏸ 待 owner 拍板(实库取证后暂不照原方案改)**
    - `contract_stable_id`(`schema.py:174`)只取(项目,名,供应商,金额)。**仅 Excel 批量导入路径**(`upsert_contract` 首建走 `contract_stable_id`, `db.py:3864-3868` `ON CONFLICT(id)`)触发: 同项目+同范围文本+同供应商+同额两份(基础+同额变更单)→同 id→覆盖→台账少一行+承诺少计一半。手动新建走 uuid4 不中招。
    - **★实库取证(`scripts/diag_contract_quad.py`, 2026-06-26)→ 原方案"加 contract_no/signed_date"既无效又危险, 故暂停**: ①**770 份活跃合同 `contract_no` 全空(0/770)**→纳入 contract_no 对 owner 数据**毫无区分作用**(全空, 算同一笔); ②**当前 0 个同四元组冲突**(`HAVING cnt>1` 为空)→该 bug 在 owner 现有数据上**尚未发生**; ③改 `contract_stable_id` 公式会让 **770 份现存合同**重导时算出**新 id ≠ 库里旧公式 id → `ON CONFLICT(id)` 不命中 → 插入重复行 → 承诺翻倍(=数据错乱)**, 除非配套一次性 **770 行重 key 迁移**(级联 lines.parent / 同步键)。signed_date 仅 152/770 有, 且两份同 signed_date 仍撞。
    - **结论**: 纯前向 bug, 0 现网暴露; 原方案对 owner 无效 + 改公式不带迁移=财务数据错乱风险。**需 owner 拍板**: (a) 两份同(项目/名/供应商/金额)的合同靠什么区分?(签订日期? 备注? 还是录入时本就该填不同合同编号?) (b) 是否值得为此跑 770 行重 key 迁移。在此之前**不擅改 `contract_stable_id`**(铁律: 财务 bug 先实库取证 + 有疑问先确认 + 不能数据错乱)。
11. **HIGH · 无流程成本 ID 收款方可选, 两笔同额并一笔** · 现状✓ · 待修 task#63
    - `off_process_stable_id`(`schema.py:203-212`)不含 cost_item/cost_desc, payee 可空(`analysis.py:2923` 无 required)。同项目+同码+同额+同付款日+均空收款方、仅"许可费vs检验费"不同两笔→同 id→第二笔覆盖(`db.py:4340` evaluate_upsert 见差异照写=覆盖)→`list` 1 条→动态成本少计。去重迁移(`db.py:2151`)同 key 再合并加剧。修: stable_id 纳入 cost_item/cost_desc 或 payee 空退 uuid; 导入 payee 必填/重复告警。
12. **HIGH · R1 重导身份迁移可把手改安到另一笔真流程(财务张冠李戴)** · 现状✓ · **✅已修 c5ebd57(task#65)**
    - `flow_identity.py` 原权重和=1.0, 空 reason/details 也判等计分(`schema.py:73` 空串归""), 金额 ±5% 内 +0.10。同 payee+payer+project + reason/details 都空 + 金额≤5% → score=1.0≥HIGH(0.85)→自动 `migrate_identities` 把 A 手改(cell_state+手改拆分行含 row_id 前缀+adjustment_log)整体搬到 B。多笔近额(`_bucket` 仅按 payee)全交叉 score=1.0, 配对仅靠 DB 行序破平。唯一护栏只挡不同收款方。**财务 oracle 假安心**: 只验 split_amount 总额守恒, 错配只改 record_id 指针不动金额=隐形。
    - 修(自动迁移四道硬闸): ①`_field_eq` 空字段不计分(两侧均非空且相等才算) ②`_amount_exact` 取代 `_amount_close`——金额必须精确相等才给分, 一变即封顶 REVIEW(去掉 ±5% 自动容差, 近额/改额只进复核) ③收款方非"均非空且相等"(含两侧皆空)→ 封顶 REVIEW ④`align_identities` 歧义检测: 某流程有两个分差 < `_AMBIGUITY_MARGIN`(0.15)的候选 → 降复核绝不盲选。**实库取证: 27065 流水全 request-keyed、fingerprint=0 → R1 在 owner 当前数据从不触发, 纯前向安全网零现网变化(`scripts/diag_fp_count.py`)。** 旧"金额改→自动"测改为"金额改→复核"+端到端迁移改详情变场景+4 新守卫。
13. **HIGH · 删 Lane A 将令 include_in_dynamic+全部单格覆盖只存本地永不跨机** · 现状✗(仅 S5 删后) · S5 前必治
    - cell_state 是**活路径**(`editing.py:2157` include_in_dynamic / `2467` EDITABLE_KEYS / `right_click_actions.py:268`, 均 `is_user_modified=1`), 唯一跨机载体=Lane A(`MIRROR_ENTITIES` 无 cell_state; 无 outbox 触发器)。`custom_cell_value`≠cell_state。`include_in_dynamic` 定金额口径(`dynamic_cost.py:77-95`)。现 0 行≠通道死。S5 删 Lane A 前**必须先把 cell_state 迁成镜像实体**。

---

## 3. 已证伪 ~14 条(查过 = 不是问题, 别再投 token 重查)

- **分页竞态永久跳行**: `.gte` 闭区间(`cloud.py:834`, 注释 787-798 特意防边界)+ order_by 主键全序 → 不跳不重。
- **off_process 的 is_noop 比较盲区**: S2 写入闸检测到差异照写, 无"误判没变"。
- **删 OCC 后服务器 cf_reject_stale_write 误拒合法写**: 该表本不在握手白名单。
- **cloud_* 镜像表手动入队失败丢同步**: 触发器在同事务已入队(冗余覆盖), 仅 split_row 例外(已修 #2)。
- **watermark 推进失败破坏正确性**: 实为安全方向(整表重拉), 仅缺可观测性(→#6 low)。
- 其余: MDM 跨机 id 不一致(已用确定性 hex 治)、墓碑不传播、R1 row_id 前缀漏改(已带前缀改写)、_dedup 误并普通行、ON CONFLICT 丢字段(各 DAO 用 excluded.* 全列)等——逐一读码排除, 不构成真漏洞。

> 含义: 这些是"看着像问题、深查后无害"的, 后续窗口**不需要**再调查。

---

## 4. 数据恢复来源全清单(13 源 + 缺口)

来源逐条(名/颗粒度/回溯/可信/位置)见 §1.5 代码地图。要点:
- **整库级**: auto_cache zip(每10分钟有改动拍, 留30份, SQLite backup 一致快照; **缺一键还原入口**, 崩溃后只 `os.startfile` 打开文件夹 `workbook.py:86`) · `.bak_before_dedup_*`(去重前一次性) · 服务器 PITR(owner 控制, 存在性未证实)。
- **记录级**: audit_log/ChangeLogDAO(删除存整行快照, 跨机) · is_deleted 软删墓碑(restore_*) · 重导 rollback_rows · 预算版本史。
- **字段级**: adjustment_log(逐格全历史, **本机不跨机**) · cell_state(只当前值无历史) · local_save .bak.xlsm(仅 editable 列)。

**★恢复缺口(必须知道)**:
1. **字段值变更历史不跨机**: adjustment_log 纯本地 + 云镜像只存当前值 → "A 改错某格, B 想恢复 A 改前旧值"在 B 机**无任何源**(除非 PITR)。
2. **云镜像无值历史 = 陈旧覆盖不可逆**: 一旦旧值盖上云, 旧的正确值永久消失, 唯一兜底 PITR。
3. **快照只在本机无异地副本**: 磁盘损坏/重装全失。
4. **.premigrate.bak 仓内不存在**(全仓 grep 零命中); 普通 schema 迁移不留迁移前备份。
5. 派生/识别结果无独立恢复源(靠重算)。downloads_index 不备份附件内容。user_prefs JSON 删了即丢。

---

## 5. 数据恢复机制设计(救命功能 · owner 待拍板)

**推荐颗粒度**: 默认"**按项目 + 选时间点**"(细到记录/字段用既有"修改记录/单元格历史"); 整库还原仅离线灾备(关 app 换文件, 不进 app 入口)。理由: owner 目标"A 恢复 669 绝不动 1204"整库做不到。

**四步向导(全程只读预览, 末步才落地)**:
1. 选项目(仅有写权限者, 可多选)
2. 选时间点(本地 auto_cache 快照, `cache.list_snapshots`)
3. **预览将改哪些行**(关键安全核心): 解快照 zip 只读 attach, 经**项目作用域过滤器**抽该项目行与活库逐行 diff → 三组(将改值/将复活/将软删)+ 醒目标记"快照后被他人改过"+ "归属未定"。复用 `ConflictInboxDialog` 三列骨架。统计"将改 N 行, 其它项目零改动"。逐行可勾(被他人改过/将软删默认不勾)。
4. 确认落地 = 一次正常前向写(经 `mirror_write.gated_upsert` 集中闸, is_deleted/业务值/新服务器时间/rev+1)→ `_v2_enqueue_sync` 入队 → LWW 传播。每项目一个事务(全有或全无), 多项目逐项目独立。记 ChangeLogDAO 审计。

**项目作用域过滤器(把"按项目"做对的核心)**:
- 带 project_id 列的镜像表: `WHERE project_id=?`。
- contracts/budgets 用 project_key(项目名)。
- split_rows: 用 recognized_project_id + 经 record_id JOIN `flow_transactions.recognized_project_id` 双确认; 写回带 row_id/parent_row_id 前缀(同 R1 铁律)。
- **cell_state: 只有 (record_id,column), 无 project_id → 必须经 record_id JOIN flow_transactions.recognized_project_id 推项目**; 预览显式列 record_id→项目映射。

**多用户安全(逐条)**:
- 只动所选项目(过滤器从源头保证, 1204 不进差异集→不写不传播)。
- **不静默碾别人新改动**(最危险陷阱): 恢复语义=拨回某时刻; 若别人在快照后改过该行, 拨回会丢其新改。防线=预览标红"此行被 X 在快照后改过"**默认不勾**, A 手动勾才是知情前向覆盖。**默认跳过被他人改过的行**(建议, 待 owner 拍板)。
- 不绕过同步(普通前向写, 服务器盖新时间, 与日常编辑同路); 两机并发恢复不同项目=不相交行集不互覆盖。
- 权限闸 + 审计跨机可见。
- 只有真值变的行经集中闸写(没变早返不写), 故不给别项目/别人造同步流量。

**失败模式**: 陈旧覆盖(默认不勾被他人改的行) · 项目归属漏判(cell_state/split_rows JOIN, 归属不明默认不纳入单列) · row_id 前缀漏改(复用 split_engine 前缀+守卫) · 快照盲区(仅 dirty 拍/30 份/无异地) · 部分失败(单项目事务回滚) · 恢复与后台重拆竞态(落地前暂停后台) · 快照 schema 旧(按当前业务列投影)。

**★owner 必须拍板**:
1. 陈旧覆盖默认: 被他人改过的行**默认跳过**(建议)还是默认拨回?
2. 回溯深度: 现 30 份(几小时~两天)够不够? 不够须调参或上服务器版本历史。
3. 谁能恢复: 仅 admin? 还是有该项目写权限者?(建议后者 + admin 任意)
4. **是否上服务器 PITR/项目级版本历史**(决定"本机磁盘坏/在别人机器上还能否恢复")→ **第一步先确认腾讯云 Postgres 开没开 PITR、留多久**。
5. 是否需二次审批(高破坏力操作)。

---

## 6. 修复进度(2026-06-26)

| # | 发现 | 严重度 | 状态 |
|---|---|---|---|
| #60/S4 | 死队列可视化+重试 | high 遗漏 | ✅ 合 main `67fd908` |
| #64 | 拆分行删除原子入队 | high 丢失 | ✅ 合 main `f4f0172` |
| #63 | 无流程成本同额合并(ID) | high 错乱 | ✅ 合 main `18f50e8` |
| #61 | cell_state 时钟回拨 | high 遗漏/陈旧 | ✅ 合 main `99cacef` |
| #62 | 源流水陈旧覆盖 | high 旧数据 | ✅ 合 main `41158fe` |
| #65 | R1 重导张冠李戴 | high 错乱(触发窄) | ✅ 合 main `c5ebd57` |
| #66 | B端拉新不刷视图 | medium 显示层 | ✅ 合 main `bdf5136` |
| #67 | 入队失败写可查日志 | medium 可观测 | ✅ 合 main `f3d6a53` |
| #13 | 删 Lane A 同格双改分叉 | high(仅 S5 删后) | ⏳ S5 前置(冲突箱加采纳按钮) |
| #10 | 合同同四元组并 | medium 错乱 | ⏸ 待 owner 拍板(实库证原方案无效+改公式有重导重复风险) |
| #6 | 水位线推进失败无日志 | low 可观测 | ⏳ 低优(安全方向, 纯可观测性) |
| S5 前置 | cell_state 迁镜像 / 冲突箱加采纳按钮 / reconcile 保留 | — | ⏳ 删安全网前必做 |

> **✅ 自主可做的审计修复已全部完成(2026-06-26)**: 5 个"现在就有"high + R1 张冠李戴 + #9 B端刷视图 + #3 入队日志, 共 8 项合 origin/main(最新 `f3d6a53`)。**余项均需 owner 决策或属 S5 重构**: #13 删 Lane A 分叉(仅 S5 删安全网后才发生) · #10 合同同四元组并(待 owner 定区分字段+是否值得 770 行重 key 迁移) · #6 水位线日志(low) · S5 前置三件。

> **✅ 5 个"现在就有"high + R1 张冠李戴(触发窄) + #9 B端刷视图(medium)全部修复合 origin/main(最新 `bdf5136`, 2026-06-26)**。余项: #13 删 Lane A 分叉(仅 S5 删安全网后才发生)+ 两个 medium(合同同四元组并·仅导入路径 / 入队失败日志·可观测)。

**S5 删安全网逐个结论**: 🔴Lane A 绝不直接删(先迁 cell_state 成镜像) · 🔴冲突箱不删(R2/R3 已复用, 反加"采纳云端/本地"按钮) · 🟡reconcile/converge 保留(漏行自愈最后线) · 🟢OCC 可删但先做 S4。

---
*留档: 本文件 = workflow wfs42bft0(36 agents/3.2M token)全量成果。同步另存仓库 `docs/SYNC_AUDIT_2026-06-26.md`(版本化)。记忆索引见 `costflow-sync-safety-audit.md`。*
