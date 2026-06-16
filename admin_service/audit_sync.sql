-- CostFlow 审计账上云表 (审计重做 Step2) — 在服务器 db 容器内以 postgres 跑一次。
--
-- Where: OrcaTerm →
--   sudo docker exec -i supabase-db psql -U postgres -d postgres -f - < admin_service/audit_sync.sql
--   (或把本文件内容粘进 Supabase Studio → SQL Editor)。幂等, 可重跑。
--
-- 作用: 让各台机器**汇总全员**的改动记录(「修改记录」/「管理日志」/「单元格历史」)。客户端把本机新
--       产生的审计行追加推到本表(按 uid 去重 upsert); 别机拉到、按 uid 去重插入 → 各机看到所有人的
--       改动。配套客户端见 costflow/services/audit_sync.py + sync_engine.py「审计重做 Step2」块。
--
-- 模型: **追加型**(只增不改), 非 LWW 镜像。每条带写入时生成的全局唯一键 uid。唯一会被「更新」的是
--       一条删除记录在别机被「恢复」→ 客户端把它置 synced=0 再推, 本表 upsert 刷新其 restored_at。
--
-- 保留期(owner 2026-06-16 定): **云端只留最近 3 个月**(本地永久全量)。裁剪走本文件的
--       cloud_audit_prune() 函数 + 服务器定时调度(见文末「裁剪调度」)。客户端不删云端行。
--
-- 安全: 与其余 cloud_* 镜像表同款 RLS(单组织 ≤10 信任同事); 但审计表**只给 select/insert/update,
--       不给 delete**(完整性: 客户端删不掉审计行); 裁剪由 security definer 函数(绕 RLS)做。

create table if not exists public.cloud_audit_log (
    org_id        text not null,
    uid           text not null,            -- 全局唯一键(客户端写入时 uuid4), 跨机去重靠它
    entity_type   text default '',          -- project/vendor/cost_code/cell/... 或 管理: user_role/permission_rule/...
    entity_key    text default '',
    field_key     text default '',
    old_value     text default '',
    new_value     text default '',
    action        text default '',          -- insert/modify/delete/restore 或 set/approve/...
    source_window text default '',          -- 视角(流程视角/科目视角/...)
    created_by    text default '',          -- 显示名(客户端已把 UUID→显示名)
    created_at    double precision,         -- 事件发生 epoch 秒(裁剪按它算 3 个月)
    payload_json  text default '',          -- 删除行整行快照等
    project_id    text default '',
    project_name  text default '',
    restored_at   double precision,         -- 该删除记录被恢复的 epoch(NULL=未恢复)
    restored_by   text default '',
    updated_at    text default '',          -- 水位线列(服务器时间触发器盖, 客户端 .gte 拉取)
    revision      integer not null default 1,
    is_deleted    integer not null default 0,
    deleted_at    text,
    primary key (org_id, uid)               -- upsert 冲突键: 同 (org_id,uid) 更新(供 restore 再推)
);

create index if not exists idx_cloud_audit_updated on public.cloud_audit_log (updated_at);
create index if not exists idx_cloud_audit_created on public.cloud_audit_log (created_at);
create index if not exists idx_cloud_audit_project on public.cloud_audit_log (org_id, project_id);

-- RLS: 登录用户可读/插/改, **不可删**(审计完整性); 未登录拒。幂等(先删后建)。
alter table public.cloud_audit_log enable row level security;
drop policy if exists cloud_audit_log_select on public.cloud_audit_log;
drop policy if exists cloud_audit_log_insert on public.cloud_audit_log;
drop policy if exists cloud_audit_log_update on public.cloud_audit_log;
drop policy if exists cloud_audit_log_rw on public.cloud_audit_log;   -- 清掉早期可能建过的 for-all 策略
create policy cloud_audit_log_select on public.cloud_audit_log
    for select to authenticated using (true);
create policy cloud_audit_log_insert on public.cloud_audit_log
    for insert to authenticated with check (true);
create policy cloud_audit_log_update on public.cloud_audit_log
    for update to authenticated using (true) with check (true);
-- 注意: 故意不建 delete 策略 → authenticated 删不动审计行(裁剪由下面的 security definer 函数做)。

-- A2 服务器统一盖时间戳: updated_at 走服务器时钟(与水位线一致, 消钟差)。
-- 依赖 sync_hardening.sql 已建好的 public.cf_stamp_server_time()(先跑那个)。
do $do$
begin
  if to_regprocedure('public.cf_stamp_server_time()') is not null then
    drop trigger if exists cf_stamp_server_time on public.cloud_audit_log;
    create trigger cf_stamp_server_time before insert or update
      on public.cloud_audit_log
      for each row execute function public.cf_stamp_server_time();
    raise notice 'OK  审计表已挂服务器时间戳触发器';
  else
    raise notice 'SKIP cf_stamp_server_time() 不存在 — 请先跑 sync_hardening.sql';
  end if;
end
$do$;

-- 裁剪函数: 删掉云端早于 retention_days 天的审计行(默认 90 天=约 3 个月, owner 定)。
-- security definer = 以函数所有者(postgres)身份跑, 绕过「不给 delete」的 RLS。本地永久全量不受影响。
create or replace function public.cloud_audit_prune(retention_days integer default 90)
returns integer
language plpgsql
security definer
set search_path = public
as $$
declare n integer;
begin
  delete from public.cloud_audit_log
   where created_at is not null
     and created_at < extract(epoch from now()) - (retention_days::double precision * 86400);
  get diagnostics n = row_count;
  return n;
end
$$;

-- 裁剪调度(任选其一, owner 在 OrcaTerm 设一次):
--   A) pg_cron(若 Supabase 装了): 每天 03:00 跑一次
--      select cron.schedule('cloud_audit_prune_daily', '0 3 * * *',
--                           $$ select public.cloud_audit_prune(90) $$);
--   B) 系统 cron(没装 pg_cron 时): 在服务器 crontab 加一行
--      0 3 * * * sudo docker exec supabase-db psql -U postgres -d postgres -c "select public.cloud_audit_prune(90)"
--   想改保留期: 把 90 改成想要的天数(180=半年, 365=一年)。

-- 验证:
--   select count(*) from public.cloud_audit_log;                                   -- 应为 0(刚建)
--   select tablename, rowsecurity from pg_tables where tablename='cloud_audit_log'; -- rowsecurity=t
--   select public.cloud_audit_prune(90);                                            -- 手动跑一次, 返回删除条数
