-- CostFlow 源数据整批同步表 (Phase 4 M4.3) — 在服务器 db 容器内以 postgres 跑一次。
--
-- Where: OrcaTerm →
--   sudo docker exec -i supabase-db psql -U postgres -d postgres -f - < admin_service/source_sync.sql
--   (或把本文件内容粘进 Supabase Studio → SQL Editor)。幂等, 可重跑。
--
-- 作用: 让「一人导入 Speed/Payment/Ramp 源数据、全员自动同步」(目标 D10)。客户端把每个源的整批
--       原始流水打包(JSON→gzip→base64)放进本表(每个源一行, 客户端 hash/CAS 防旧批次覆盖); 别机拉到、内容变了就整批
--       替换本地该源并重拆。配套客户端见 costflow/services/source_sync.py + sync_engine.py M4.3 块。
--
-- 安全: 与其余 13 张 cloud_* 镜像表同款 —— RLS 开 + 策略限 {authenticated} USING(true)(单组织
--       ≤10 信任同事, 细粒度由客户端闸把控); anon(未登录)无策略=默认拒。
--
-- ⚠ 体积注意: payload_json 是 base64(gzip(JSON)), 一个大源(~2.6 万行)约 1.5–4 MB。若客户端推送
--   报「请求体过大/413」, 在 Kong/PostgREST 放宽请求体上限(Kong 的 nginx client_max_body_size /
--   PostgREST 无硬限, 主要看 Kong)。Postgres 的 text 列本身可达 1GB, 不是瓶颈。

create table if not exists public.cloud_source_batches (
    org_id       text not null,
    source_key   text not null,          -- 'speed_lark' / 'payment_lark' / 'ramp' / ...
    version_id   text default '',
    content_hash text default '',         -- sha256(原始 JSON), 跨机一致, 用来判「内容变没变」
    row_count    integer default 0,
    payload_json text default '',         -- base64(gzip(JSON of 该源全部基础源列))
    imported_by  text default '',
    imported_at  text default '',
    created_at   text default '',
    updated_at   text default '',         -- 由 cf_stamp_server_time 触发器盖服务器时间(A2)
    revision     integer not null default 1,
    is_deleted   integer not null default 0,
    deleted_at   text,
    primary key (org_id, source_key)
);

create index if not exists idx_source_batches_updated
    on public.cloud_source_batches (updated_at);

-- RLS: 登录用户可读写, 未登录拒(与其余镜像表一致)。幂等(策略已存在则先删再建)。
alter table public.cloud_source_batches enable row level security;
drop policy if exists cloud_source_batches_rw on public.cloud_source_batches;
drop policy if exists cloud_source_batches_ro on public.cloud_source_batches;
create policy cloud_source_batches_ro on public.cloud_source_batches
    for select to authenticated using (true);
revoke all privileges on table public.cloud_source_batches from anon, authenticated;
grant select on table public.cloud_source_batches to authenticated;
grant all privileges on table public.cloud_source_batches to service_role;

-- A2 服务器统一盖时间戳: 让本表 updated_at 也走服务器时钟(与 LWW/水位线一致)。
-- 依赖 sync_hardening.sql 已建好的 public.cf_stamp_server_time() 函数(先跑那个)。
do $do$
begin
  if to_regprocedure('public.cf_stamp_server_time()') is not null then
    drop trigger if exists cf_stamp_server_time on public.cloud_source_batches;
    create trigger cf_stamp_server_time before insert or update
      on public.cloud_source_batches
      for each row execute function public.cf_stamp_server_time();
    raise notice 'OK  源数据表已挂服务器时间戳触发器';
  else
    raise notice 'SKIP cf_stamp_server_time() 不存在 — 请先跑 sync_hardening.sql';
  end if;
end
$do$;

-- 验证:
--   select count(*) from public.cloud_source_batches;            -- 应为 0(刚建)
--   select tablename, rowsecurity from pg_tables where tablename='cloud_source_batches';  -- rowsecurity=t
-- Cloud-ready source row delta table. This is the 2.2+ replacement path for
-- whole-source client cache publishing. Clients write only explicit user import
-- deltas with base_row_hash; stale updates are rejected by the server.
create table if not exists public.cloud_source_rows (
    org_id            text not null,
    source_key        text not null,
    record_key        text not null,
    row_hash          text not null default '',
    base_row_hash     text default '',
    payload_json      text default '',
    source_row        integer,
    source_updated_at text,
    import_batch_id   text default '',
    created_at        text default '',
    updated_at        text default '',
    revision          integer not null default 1,
    updated_by        text default '',
    is_deleted        integer not null default 0,
    deleted_at        text,
    client_request_id text default '',
    raw_json          text default '',
    primary key (org_id, source_key, record_key)
);

create index if not exists idx_source_rows_updated
    on public.cloud_source_rows (updated_at);
create index if not exists idx_source_rows_source
    on public.cloud_source_rows (org_id, source_key, is_deleted);

alter table public.cloud_source_rows enable row level security;
drop policy if exists cloud_source_rows_rw on public.cloud_source_rows;
create policy cloud_source_rows_rw on public.cloud_source_rows
    for all to authenticated using (true) with check (true);

create or replace function public.cf_reject_stale_source_row()
returns trigger
language plpgsql
as $$
begin
  if TG_OP = 'UPDATE'
     and OLD.row_hash is not null
     and coalesce(NEW.base_row_hash, '') <> coalesce(OLD.row_hash, '') then
    raise exception 'stale write (occ): table=% source_key=% record_key=% base_hash=% current_hash=%',
      TG_TABLE_NAME, OLD.source_key, OLD.record_key, NEW.base_row_hash, OLD.row_hash;
  end if;
  return NEW;
end;
$$;

drop trigger if exists cf_reject_stale_source_row on public.cloud_source_rows;
create trigger cf_reject_stale_source_row before update
    on public.cloud_source_rows
    for each row execute function public.cf_reject_stale_source_row();

do $do$
begin
  if to_regprocedure('public.cf_stamp_server_time()') is not null then
    drop trigger if exists cf_stamp_server_time on public.cloud_source_rows;
    create trigger cf_stamp_server_time before insert or update
      on public.cloud_source_rows
      for each row execute function public.cf_stamp_server_time();
    raise notice 'OK cloud_source_rows server timestamp trigger installed';
  else
    raise notice 'SKIP cf_stamp_server_time() missing; run sync_hardening.sql first';
  end if;
end
$do$;
