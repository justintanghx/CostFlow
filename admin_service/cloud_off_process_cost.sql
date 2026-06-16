-- 无流程成本 云端镜像表 (scaffold 生成) — 在服务器 db 容器以 postgres 跑一次。幂等可重跑。
--   sudo docker exec -i supabase-db psql -U postgres -d postgres -f - < admin_service/cloud_off_process_cost.sql

create table if not exists public.cloud_off_process_cost (
    id             text primary key,
    org_id         text,
    project_name   text,
    cost_code      text,
    amount         text,
    cost_item      text,
    cost_desc      text,
    vendor_id      text,
    payee          text,
    pay_date       text,
    include_in_dynamic text,
    project_id     text,
    created_at     text,
    updated_at     text,
    revision       integer not null default 1,
    is_deleted     integer not null default 0,
    deleted_at     text,
    raw_json       text
);
create index if not exists idx_cloud_off_process_cost_updated on public.cloud_off_process_cost (updated_at);
create index if not exists idx_cloud_off_process_cost_org on public.cloud_off_process_cost (org_id);

-- RLS: 登录用户可读写(单组织信任模型, 与其余 cloud_* 一致); 未登录拒。
alter table public.cloud_off_process_cost enable row level security;
drop policy if exists cloud_off_process_cost_rw on public.cloud_off_process_cost;
create policy cloud_off_process_cost_rw on public.cloud_off_process_cost for all to authenticated using (true) with check (true);

-- 服务器统一盖时间戳(消钟差; 依赖 sync_hardening.sql 已建的 cf_stamp_server_time())。
do $do$
begin
  if to_regprocedure('public.cf_stamp_server_time()') is not null then
    drop trigger if exists cf_stamp_server_time on public.cloud_off_process_cost;
    create trigger cf_stamp_server_time before insert or update on public.cloud_off_process_cost
      for each row execute function public.cf_stamp_server_time();
  end if;
end
$do$;
