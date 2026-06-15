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
-- A1 — 版本号单调护栏 (OCC, 拒旧盖新)  —— 待后续单独一轮
-- ---------------------------------------------------------------------------
-- 为什么不和 A2 一起上: A2 盖完服务器时间后, 每条写入的 updated_at 都是"最新", 按 updated_at 的
--   倒退判断永不触发; 改按 revision 判倒退又会误伤"还没拉到最新就编辑"的正常用户(本地 revision
--   落后服务器)、把其合法修改直接拒掉丢失。真·OCC 必须配客户端"被服务器拒 → 先 pull → 重读 →
--   重推"的重试循环 + 真机反复测, 故留作 v2。届时在此追加 BEFORE UPDATE 触发器:
--     if NEW.revision <= OLD.revision then raise exception 'stale write (occ)'; end if;
--   并同步改 sync_engine.push 处理该异常。

-- ===========================================================================
-- D(RLS) — 行级权限  ✅ 已验证到位(无需改动), 2026-06-15
-- ---------------------------------------------------------------------------
-- 实测: 12 张 cloud_* + cell_state 均 rls_on=true, 策略限定 {authenticated} USING(true)。
--   anon(没登录)读 cloud_project_master → 0 行(被拒); authenticated → 真实行数。
--   → 审计 #4「扒出 anon key 直接读写全部财务数据」的洞建表那次已堵上(anon 无策略=默认拒)。
--   cloud_account_requests / cloud_sessions 无策略 = 仅 service_role(管理服务)可碰, 正确。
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
