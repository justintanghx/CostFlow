-- CostFlow 同步硬护栏 (sync hardening) — 在服务器 db 容器内以 postgres 跑一次。
--
-- Where: OrcaTerm → `sudo docker exec -i supabase-db psql -U postgres -d postgres -f -`
--        (或把本文件内容粘进 Supabase Studio → SQL Editor)。幂等, 可重跑。
--
-- 配套客户端硬化见分支提交 B4/B5/B6/A3/A4 与 memory costflow-sync-correctness-audit。
-- 本文件随服务器侧逐块加固增长; 每块标注对应硬化编号。

-- ===========================================================================
-- A2 — 服务器统一盖时间戳 (消除各机钟差对 LWW 的影响)
-- ---------------------------------------------------------------------------
-- 问题: 客户端各自用本地时钟写 updated_at(str(time.time()))。快钟的机器写的值永远"最新",
--       慢钟的机器改动总被判旧而吞掉(墙钟 LWW, 审计问题 #7)。
-- 修法: BEFORE INSERT/UPDATE 触发器把 updated_at 一律盖成**服务器**时钟的 epoch 秒。
--       updated_at 列是 text, 存 epoch 字符串, 与客户端 str(time.time()) 同格式; 客户端拉取后
--       的 LWW/水位线因此都以服务器时间为准, 跨机一致。
-- 注: clock_timestamp() 取每行写入瞬间的真实时间(同批多行也各异, 减少并列, 配合客户端 .gte)。
-- ===========================================================================

create or replace function public.cf_stamp_server_time()
returns trigger language plpgsql as $fn$
begin
  new.updated_at := extract(epoch from clock_timestamp())::text;
  return new;
end;
$fn$;

-- 挂到 12 张镜像表 + 单元格表 cell_state(存在且有 updated_at 才挂)。幂等。
do $do$
declare t text;
declare tbls text[] := array[
  'cloud_project_profile','cloud_project_cost_overrides','cloud_project_mapping',
  'cloud_project_master','cloud_vendor_master','cloud_vendor_mapping',
  'cloud_cost_code_dict','cloud_custom_cell_values','cloud_contract_ledger',
  'cloud_contract_ledger_lines','cloud_worker_master','cloud_permission_rules',
  'cloud_cost_code_overrides',
  'cell_state'
];
begin
  foreach t in array tbls loop
    if to_regclass('public.'||t) is not null
       and exists (select 1 from information_schema.columns
                   where table_schema='public' and table_name=t and column_name='updated_at') then
      execute format('drop trigger if exists cf_stamp_server_time on public.%I', t);
      execute format('create trigger cf_stamp_server_time before insert or update on public.%I
                      for each row execute function public.cf_stamp_server_time()', t);
      raise notice 'OK  挂上: %', t;
    else
      raise notice 'SKIP 跳过(表不存在或无 updated_at): %', t;
    end if;
  end loop;
end
$do$;

-- 验证:
--   select event_object_table, trigger_name from information_schema.triggers
--    where trigger_schema='public' and trigger_name='cf_stamp_server_time'
--    order by event_object_table;

-- ===========================================================================
-- A1 — 版本号单调护栏 (OCC, 拒旧盖新)  ✅ 同步根治 第3层(2026-06-21)
-- ---------------------------------------------------------------------------
-- 作用: 服务器当唯一裁判。一条 UPDATE 的 NEW.revision 必须严格大于库里 OLD.revision 才接受,
--   否则 RAISE 拒掉。比 revision 不比 updated_at —— A2 把 updated_at 盖成服务器时间后, 按它判倒退
--   永不触发(每条都"最新"); revision 是客户端内容版本(每次内容变更 +1), push 原样带上、pull 原样写回,
--   故同一逻辑版本两边相等, 是干净的并发裁判键。只挂 BEFORE **UPDATE**(新行 INSERT 永远放行)。
--
-- ⚠ 必须与客户端「云端权威+冲突草稿」处理**同批**上, 不可单独上服务器:
--   单上拒写会误伤"还没拉到最新就编辑"的正常用户(本地 revision 落后服务器)→ 合法修改被拒丢失。
--   客户端 sync_engine.push 收到 'stale write (occ)' 后执行: 重拉服务器当前行 → 采用云端当前行作为本地
--   显示版本 → 把本地旧写存进 conflict_log 草稿 → 销账原 pending。只有用户在冲突箱显式选择
--   "用我的覆盖云端"时, 客户端才基于服务器 revision + 1 生成新的写入。见 sync_engine._handle_occ_reject。
--
-- 覆盖: public 里**所有带 revision 列的镜像表**(自动含将来新表), 但**排除 split_rows**
--   (它的 revision 被本地重算重置, 不是稳定裁判键, 仍走 updated_at LWW)。幂等, 可重跑。

create or replace function public.cf_reject_stale_write()
returns trigger language plpgsql as $fn$
begin
  if NEW.revision is not null and OLD.revision is not null
     and NEW.revision <= OLD.revision then
    raise exception 'stale write (occ): table=% key has revision %, incoming %',
      TG_TABLE_NAME, OLD.revision, NEW.revision
      using errcode = 'check_violation';
  end if;
  return NEW;
end;
$fn$;

-- ⚠ 修正(2026-06-21 审计 H3): **只挂走客户端「捕获-提版-重推」握手的镜像表(MIRROR_ENTITIES 白名单)**。
--   旧版"所有带 revision 的 cloud_*"会误挂到 append-only / 后写赢通道 —— retired_source_batch_tables(源流水整批,
--   push 写死 revision=1)、cloud_audit_log(审计 append-only, revision=1): 它们不走握手, 改过的源再推就成
--   UPDATE(NEW.revision=1 <= OLD.revision=1)被 OCC 静默拒 → 源数据/审计跨机同步断。故用显式白名单。
--   本块先从所有 cloud_* 卸掉 cf_reject_stale_write(纠正旧误挂), 再只在白名单建。幂等可重跑。
do $do$
declare t text;
declare handshake_tbls text[] := array[
  'cloud_project_profile','cloud_project_cost_overrides','cloud_project_mapping',
  'cloud_project_master','cloud_vendor_master','cloud_vendor_mapping','cloud_cost_code_dict',
  'cloud_custom_cell_values','cloud_contract_ledger','cloud_contract_ledger_lines',
  'cloud_worker_master','cloud_off_process_cost','cloud_permission_rules',
  'cloud_project_budget_versions','cloud_project_budget_tabs','cloud_budget_import_batches',
  'cloud_budget_rows','cloud_cost_snapshots','cloud_report_versions',
  'cloud_contract_row_overrides','cloud_custom_columns','cloud_user_column_preferences',
  'cloud_filter_synonyms','cloud_user_project_permissions','cloud_rescue_requests',
  'cloud_cost_code_overrides',
  -- AI 造价分析结果(本地/远端表名 ai_cost_analysis, 无 cloud_ 前缀; revision 稳定走握手)。
  'ai_cost_analysis'
];
begin
  -- 先全卸(含旧误挂的 source_batches/audit_log)。注: 下面只扫 cloud_% 前缀;
  -- 无前缀的握手表(ai_cost_analysis)单独 drop 一次, 保证本块整体幂等可重跑。
  execute 'drop trigger if exists cf_reject_stale_write on public.ai_cost_analysis';
  for t in
    select table_name from information_schema.columns
     where table_schema='public' and column_name='revision' and table_name like 'cloud_%'
     group by table_name
  loop
    execute format('drop trigger if exists cf_reject_stale_write on public.%I', t);
  end loop;
  -- 只在握手镜像表建
  foreach t in array handshake_tbls loop
    if to_regclass('public.'||t) is not null then
      execute format('create trigger cf_reject_stale_write before update on public.%I
                      for each row execute function public.cf_reject_stale_write()', t);
      raise notice 'OCC 挂上(握手镜像表): %', t;
    else
      raise notice 'SKIP(表不存在): %', t;
    end if;
  end loop;
end
$do$;

-- 验证:
--   select event_object_table, trigger_name from information_schema.triggers
--    where trigger_schema='public' and trigger_name='cf_reject_stale_write'
--    order by event_object_table;

-- ===========================================================================
-- D(RLS) — 行级权限  ✅ 已验证到位(无需改动), 2026-06-15
-- ---------------------------------------------------------------------------
-- 实测: 12 张 cloud_* + cell_state 均 rls_on=true, 策略限定 {authenticated} USING(true)。
--   anon(没登录)读 cloud_project_master → 0 行(被拒); authenticated → 真实行数。
--   → 审计 #4「扒出 anon key 直接读写全部财务数据」的洞建表那次已堵上(anon 无策略=默认拒)。
--   cloud_account_requests 无策略 = 仅 service_role(管理服务)可碰。
--   cloud_sessions 由 service_role 管理创建/删除；costflow_business 仅可 SELECT/UPDATE
--   以便 Business API 校验/撤销会话，无 INSERT/DELETE 权限。
-- 当前模型: 任意登录用户在 DB 层可读写全部(单组织 ≤10 信任同事, 细粒度权限由客户端闸把控)。
--
-- 可选更严一层(防内部低权账号绕过软件直接调 API 写) — 留作后续谨慎一轮(要核对 JWT 角色 + 真机测):
--   create policy <t>_read on public.<t> for select to authenticated using (true);
--   create policy <t>_write on public.<t> for all to authenticated
--     using ((auth.jwt() -> 'app_metadata' ->> 'role') in
--            ('super_admin','admin','special_editor','editor'))
--     with check ((auth.jwt() -> 'app_metadata' ->> 'role') in
--            ('super_admin','admin','special_editor','editor'));
--   (设错会挡住正常写入, 故必须配客户端同步实测 + 备份兜底再上。)

-- ===========================================================================
-- A4(服务器侧) — 拒收过旧客户端的写入  —— 待 COS 发布 manifest 后
-- ===========================================================================
-- updated_by 列(B4「谁覆盖了你」) — 待客户端 SQLite schema + push/pull 一并接入后再 ALTER。

-- ===========================================================================
-- D(异地备份) — owner 侧作业(需第二人留凭证): rclone/网盘客户端把 /opt/costflow/backups
-- 同步到**非腾讯**云盘。见 admin_service/backup.sh 顶部注释。
-- ===========================================================================
