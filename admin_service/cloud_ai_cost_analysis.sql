-- 云端 AI 造价分析结果 镜像表 (P3b, schema v29)。在服务器 db 容器以 postgres 跑一次。幂等可重跑。
-- 首次跑出现 NOTICE does-not-exist-skipping = 正常。
--   sudo docker exec -i supabase-db psql -U postgres -d postgres -f - < admin_service/cloud_ai_cost_analysis.sql
--
-- 说明: 本地表名就叫 ai_cost_analysis(无 cloud_ 前缀, 与 split_rows 一样, 通用同步引擎本地/远端同名),
-- 故服务器表也叫 ai_cost_analysis。「AI 分析流程造价」对一条流程(record_id)产出一份拆分建议 + 造价建议
-- + 警告(status ∈ pending/applied/discarded)。多机同步让 A 机分析、B 机能看; 汇总窗误关后可由
-- list_pending 重开。同步主键 = (org_id, id); 删除走软删 is_deleted=1(tombstone)。

create table if not exists public.ai_cost_analysis (
    id             text primary key,
    org_id         text,
    record_id      bigint,
    project_id     text,
    status         text,
    reported_total double precision,
    rows_json      text,
    advice         text,
    warnings_json  text,
    created_by     text,
    created_at     text,
    updated_at     text,
    revision       integer not null default 1,
    is_deleted     integer not null default 0,
    deleted_at     text,
    raw_json       text
);
create index if not exists idx_ai_cost_analysis_updated on public.ai_cost_analysis (updated_at);
create index if not exists idx_ai_cost_analysis_org on public.ai_cost_analysis (org_id);
create index if not exists idx_ai_cost_analysis_status on public.ai_cost_analysis (org_id, status);
create index if not exists idx_ai_cost_analysis_record on public.ai_cost_analysis (record_id);

-- RLS: 登录用户可读写(单组织信任模型, 与其余 cloud_* / split_rows 一致); 未登录拒。
alter table public.ai_cost_analysis enable row level security;
drop policy if exists ai_cost_analysis_rw on public.ai_cost_analysis;
create policy ai_cost_analysis_rw on public.ai_cost_analysis for all to authenticated using (true) with check (true);

-- 服务器统一盖时间戳(消钟差; 依赖 sync_hardening.sql 已建的 cf_stamp_server_time())。
do $do$
begin
  if to_regprocedure('public.cf_stamp_server_time()') is not null then
    drop trigger if exists cf_stamp_server_time on public.ai_cost_analysis;
    create trigger cf_stamp_server_time before insert or update on public.ai_cost_analysis
      for each row execute function public.cf_stamp_server_time();
  end if;
end
$do$;

-- OCC: 本表 revision 是稳定内容版本(每写 +1, 编辑回原 id 不重置), 走客户端「捕获-提版-重推」握手
-- (sync_engine._handle_occ_reject)。故挂 cf_reject_stale_write 拒陈旧写。sync_hardening.sql 的批量挂载
-- 只覆盖 cloud_% 前缀表(本表无前缀), 故此处显式挂。依赖 sync_hardening.sql 已建该函数。
do $do$
begin
  if to_regprocedure('public.cf_reject_stale_write()') is not null then
    drop trigger if exists cf_reject_stale_write on public.ai_cost_analysis;
    create trigger cf_reject_stale_write before update on public.ai_cost_analysis
      for each row execute function public.cf_reject_stale_write();
  end if;
end
$do$;
