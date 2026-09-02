-- 科目码级覆盖云端镜像表历史迁移定义。
-- 生产环境禁止手工执行；仅允许通过 storage gate、备份和 rollback 检查的
-- 受控迁移事务应用。SQL 保留用于迁移源审计与隔离环境验证。
--
-- 替代旧的 settings.analysis_overrides JSON blob (按 cc-{code} 索引, 无 project_id, 跨项目串错)。
-- 每行 = (项目 × 科目码 × 字段) 的用户手改值。field_key ∈ {'unincurred','incurred','unincurred_remark'};
-- cost_code 可为叶子码、父级码、或 '*' 表项目级整体(过渡期承载旧 summary_pending_cost 语义)。
-- 父级写入时由客户端 CostCodeOverrideService 级联软删后代叶子(三态切换)。LWW + revision + soft-delete。

create table if not exists public.cloud_cost_code_overrides (
    org_id                 text not null,
    project_id             text not null,
    cost_code              text not null,
    field_key              text not null,
    override_value         text,
    default_value_at_edit  text,
    reason                 text,
    created_at             text,
    updated_at             text,
    revision               integer not null default 1,
    is_deleted             integer not null default 0,
    deleted_at             text,
    raw_json               text,
    primary key (org_id, project_id, cost_code, field_key)
);
create index if not exists idx_cloud_cost_code_overrides_proj
    on public.cloud_cost_code_overrides (org_id, project_id);
create index if not exists idx_cloud_cost_code_overrides_updated
    on public.cloud_cost_code_overrides (updated_at);

-- RLS: 登录用户可读写(单组织信任模型, 与其余 cloud_* 一致); 未登录拒。
alter table public.cloud_cost_code_overrides enable row level security;
drop policy if exists cloud_cost_code_overrides_rw on public.cloud_cost_code_overrides;
create policy cloud_cost_code_overrides_rw on public.cloud_cost_code_overrides
    for all to authenticated using (true) with check (true);

-- 服务器统一盖时间戳(消钟差; 依赖 sync_hardening.sql 已建的 cf_stamp_server_time())。
do $do$
begin
  if to_regprocedure('public.cf_stamp_server_time()') is not null then
    drop trigger if exists cf_stamp_server_time on public.cloud_cost_code_overrides;
    create trigger cf_stamp_server_time before insert or update on public.cloud_cost_code_overrides
      for each row execute function public.cf_stamp_server_time();
  end if;
end
$do$;
