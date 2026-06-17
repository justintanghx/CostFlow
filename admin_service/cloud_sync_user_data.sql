-- 全量数据上云 Part 1 — 11 张用户数据云端镜像表 (与本地 cloud_* 同款列)。
-- 在服务器 db 容器以 postgres 跑一次。幂等可重跑。首次跑出现 NOTICE does-not-exist-skipping = 正常。
--   sudo docker exec -i supabase-db psql -U postgres -d postgres -f - < admin_service/cloud_sync_user_data.sql
--
-- 这 11 张表本地已存在(schema v27), 这里建服务器端同款表 + RLS + 时间戳触发器, 让客户端镜像同步
-- (与 cloud_off_process_cost / cloud_worker_master 等同一套机制) 把它们也带上云端、多机共享。

-- ① 项目预算工作簿 — 版本
create table if not exists public.cloud_project_budget_versions (
    org_id                text not null,
    project_id            text not null,
    version_id            text not null,
    imported_at           text,
    imported_by           text,
    budget_amount         double precision,
    source_file_name      text,
    source_sheet_name     text,
    header_row_number     integer,
    summary_row_index     integer not null default -1,
    summary_row_manual    integer not null default 0,
    original_columns_json text,
    snapshot_json         text,
    column_label_map_json text,
    recognized_json       text,
    is_current            integer not null default 1,
    created_at            text,
    updated_at            text,
    revision              integer not null default 1,
    is_deleted            integer not null default 0,
    deleted_at            text,
    raw_json              text,
    primary key (org_id, project_id, version_id)
);
create index if not exists idx_cloud_pbudget_versions_current
    on public.cloud_project_budget_versions (org_id, project_id, is_current, is_deleted);
create index if not exists idx_cloud_pbudget_versions_updated
    on public.cloud_project_budget_versions (updated_at);

-- ② 项目预算工作簿 — 标签(每项目一行)
create table if not exists public.cloud_project_budget_tabs (
    org_id      text not null,
    project_id  text not null,
    tab_alias   text,
    tab_order   integer not null default 0,
    is_deleted  integer not null default 0,
    deleted_at  text,
    created_at  text,
    updated_at  text,
    revision    integer not null default 1,
    primary key (org_id, project_id)
);
create index if not exists idx_cloud_pbudget_tabs_updated
    on public.cloud_project_budget_tabs (updated_at);

-- ③ 预算导入批次
create table if not exists public.cloud_budget_import_batches (
    id                 text primary key,
    org_id             text not null,
    file_name          text,
    file_hash          text,
    imported_by        text,
    imported_at        text,
    project_match_json text,
    column_match_json  text,
    header_row_number  integer,
    created_at         text,
    updated_at         text,
    revision           integer not null default 1,
    is_deleted         integer not null default 0,
    deleted_at         text,
    raw_json           text
);
create index if not exists idx_cloud_budget_import_batches_org
    on public.cloud_budget_import_batches (org_id);
create index if not exists idx_cloud_budget_import_batches_updated
    on public.cloud_budget_import_batches (updated_at);

-- ④ 预算逐行
create table if not exists public.cloud_budget_rows (
    id              text primary key,
    org_id          text not null,
    project_id      text not null,
    scope_cost_code text not null,
    item            text,
    description     text,
    quantity        double precision,
    unit            text,
    unit_price      double precision,
    budget_amount   double precision,
    remark          text,
    import_batch_id text,
    created_at      text,
    updated_at      text,
    revision        integer not null default 1,
    is_deleted      integer not null default 0,
    deleted_at      text,
    raw_json        text
);
create index if not exists idx_cloud_budget_rows_project
    on public.cloud_budget_rows (org_id, project_id, scope_cost_code, import_batch_id);
create index if not exists idx_cloud_budget_rows_updated
    on public.cloud_budget_rows (updated_at);

-- ⑤ 动态成本拍照(快照)
create table if not exists public.cloud_cost_snapshots (
    id                text primary key,
    org_id            text not null,
    project_id        text,
    label             text,
    snapshot_json     text,
    budget_version_id text,
    author            text,
    total_budget      double precision,
    total_dynamic     double precision,
    created_at        text,
    updated_at        text,
    revision          integer not null default 1,
    is_deleted        integer not null default 0,
    deleted_at        text,
    raw_json          text
);
create index if not exists idx_cloud_cost_snapshots_proj
    on public.cloud_cost_snapshots (org_id, project_id, is_deleted);
create index if not exists idx_cloud_cost_snapshots_updated
    on public.cloud_cost_snapshots (updated_at);

-- ⑥ 成本报告版本(整份 HTML 存 raw_json)
create table if not exists public.cloud_report_versions (
    id           text primary key,
    org_id       text not null,
    report_type  text,
    scope_type   text,
    scope_key    text,
    period_key   text,
    generated_by text,
    generated_at text,
    created_at   text,
    updated_at   text,
    revision     integer not null default 1,
    is_deleted   integer not null default 0,
    deleted_at   text,
    raw_json     text
);
create index if not exists idx_cloud_report_versions_org
    on public.cloud_report_versions (org_id, report_type);
create index if not exists idx_cloud_report_versions_updated
    on public.cloud_report_versions (updated_at);

-- ⑦ 合同人工归属覆盖
create table if not exists public.cloud_contract_row_overrides (
    org_id            text not null,
    row_id            text not null,
    contract_ids_json text,
    created_at        text,
    updated_at        text,
    revision          integer not null default 1,
    is_deleted        integer not null default 0,
    deleted_at        text,
    raw_json          text,
    primary key (org_id, row_id)
);
create index if not exists idx_cloud_contract_row_overrides_updated
    on public.cloud_contract_row_overrides (updated_at);

-- ⑧ 自定义列(列定义)
create table if not exists public.cloud_custom_columns (
    org_id      text not null,
    view_key    text not null,
    column_key  text not null,
    label       text,
    value_type  text,
    order_index integer,
    created_by  text,
    is_fixed    integer not null default 0,
    created_at  text,
    updated_at  text,
    revision    integer not null default 1,
    is_deleted  integer not null default 0,
    deleted_at  text,
    raw_json    text,
    primary key (org_id, view_key, column_key)
);
create index if not exists idx_cloud_custom_columns_updated
    on public.cloud_custom_columns (updated_at);

-- ⑨ 用户列偏好(每用户每视角)
create table if not exists public.cloud_user_column_preferences (
    org_id           text not null,
    user_id          text not null,
    view_key         text not null,
    preferences_json text,
    created_at       text,
    updated_at       text,
    revision         integer not null default 1,
    is_deleted       integer not null default 0,
    deleted_at       text,
    raw_json         text,
    primary key (org_id, user_id, view_key)
);
create index if not exists idx_cloud_user_col_prefs_updated
    on public.cloud_user_column_preferences (updated_at);

-- ⑩ 筛选同义词
create table if not exists public.cloud_filter_synonyms (
    id          text primary key,
    org_id      text not null,
    zh          text not null,
    en          text not null,
    weight      double precision not null default 1.0,
    source      text,
    created_at  text,
    updated_at  text,
    revision    integer not null default 1,
    is_deleted  integer not null default 0,
    deleted_at  text,
    raw_json    text
);
create index if not exists idx_cloud_filter_synonyms_zh
    on public.cloud_filter_synonyms (org_id, zh, is_deleted);
create index if not exists idx_cloud_filter_synonyms_updated
    on public.cloud_filter_synonyms (updated_at);

-- ⑪ 用户·项目权限(编辑者按项目控权)
create table if not exists public.cloud_user_project_permissions (
    user_id              text not null,
    org_id               text not null,
    project_id           text not null,
    can_view             integer not null default 0,
    can_edit_profile     integer not null default 0,
    can_edit_mapping     integer not null default 0,
    can_import_budget    integer not null default 0,
    can_edit_contracts   integer not null default 0,
    can_generate_reports integer not null default 0,
    created_at           text,
    updated_at           text,
    revision             integer not null default 1,
    is_deleted           integer not null default 0,
    deleted_at           text,
    raw_json             text,
    primary key (user_id, org_id, project_id)
);
create index if not exists idx_cloud_user_proj_perms_updated
    on public.cloud_user_project_permissions (updated_at);

-- RLS + 服务器时间戳触发器(逐表, 与其余 cloud_* 一致: 登录用户可读写; 未登录拒)。
do $do$
declare
    t text;
    tables text[] := array[
        'cloud_project_budget_versions',
        'cloud_project_budget_tabs',
        'cloud_budget_import_batches',
        'cloud_budget_rows',
        'cloud_cost_snapshots',
        'cloud_report_versions',
        'cloud_contract_row_overrides',
        'cloud_custom_columns',
        'cloud_user_column_preferences',
        'cloud_filter_synonyms',
        'cloud_user_project_permissions'
    ];
begin
    foreach t in array tables loop
        execute format('alter table public.%I enable row level security', t);
        execute format('drop policy if exists %I on public.%I', t || '_rw', t);
        execute format(
            'create policy %I on public.%I for all to authenticated using (true) with check (true)',
            t || '_rw', t
        );
        if to_regprocedure('public.cf_stamp_server_time()') is not null then
            execute format('drop trigger if exists cf_stamp_server_time on public.%I', t);
            execute format(
                'create trigger cf_stamp_server_time before insert or update on public.%I '
                'for each row execute function public.cf_stamp_server_time()',
                t
            );
        end if;
    end loop;
end
$do$;
