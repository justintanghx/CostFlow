-- 拆分行（用户手动改过的）云端镜像表 — 全量上云 Part 2 (v28)。在服务器 db 容器以 postgres 跑一次。幂等可重跑。
-- 首次跑出现 NOTICE does-not-exist-skipping = 正常。
--   sudo docker exec -i supabase-db psql -U postgres -d postgres -f - < admin_service/split_rows.sql
--
-- 说明: 本地表名就叫 split_rows, 通用同步引擎本地/远端同名 → 服务器表也叫 split_rows。
-- 它**只会收到用户手动改过的行**(is_user_modified=1; 客户端只把这些入队)。自动拆分行不上云(各机由
-- 同源数据重算)。同步主键 = (org_id, row_id); 删除走软删 is_deleted=1(tombstone)。

create table if not exists public.split_rows (
    org_id                     text not null,
    row_id                     text not null,
    record_id                  bigint,
    parent_row_id              text,
    level                      integer,
    sort_order                 integer,
    project_name               text,
    cost_code                  text,
    split_amount               double precision,
    split_basis                text,
    warning_flags              text,
    is_user_modified           integer not null default 0,
    record_key                 text,
    recognized_project_id      text,
    recognized_project_state   text,
    recognized_project_name    text,
    recognized_cost_code       text,
    recognized_cost_code_state text,
    recognized_cost_code_desc  text,
    updated_at                 text,
    revision                   integer not null default 1,
    is_deleted                 integer not null default 0,
    deleted_at                 text,
    primary key (org_id, row_id)
);
create index if not exists idx_split_rows_updated on public.split_rows (updated_at);
create index if not exists idx_split_rows_org on public.split_rows (org_id);
create index if not exists idx_split_rows_record on public.split_rows (org_id, record_id);

-- RLS: 登录用户可读写(单组织信任模型, 与其余 cloud_* 一致); 未登录拒。
alter table public.split_rows enable row level security;
drop policy if exists split_rows_rw on public.split_rows;
create policy split_rows_rw on public.split_rows for all to authenticated using (true) with check (true);

-- 服务器统一盖时间戳(消钟差; 依赖 sync_hardening.sql 已建的 cf_stamp_server_time())。
do $do$
begin
  if to_regprocedure('public.cf_stamp_server_time()') is not null then
    drop trigger if exists cf_stamp_server_time on public.split_rows;
    create trigger cf_stamp_server_time before insert or update on public.split_rows
      for each row execute function public.cf_stamp_server_time();
  end if;
end
$do$;
