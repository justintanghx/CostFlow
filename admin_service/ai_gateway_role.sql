-- CostFlow AI 网关 —— 受限数据库角色 + 专属 schema (在服务器 db 容器内以 postgres 跑一次)。
--
-- Where: OrcaTerm →
--   sudo docker exec -i supabase-db psql -U postgres -d postgres -f - < admin_service/ai_gateway_role.sql
--   (或粘进 Supabase Studio → SQL Editor)。幂等, 可重跑。
--
-- 作用: 给 AI 网关(ai_gateway/, 见 clever-hermann 窗口该目录 README)一个**只能碰自己那一小块**的
--       数据库身份: 角色 ai_gw 只拥有 ai_gateway schema(放它的用量表 + 缓存表), **碰不到 public 里
--       任何财务镜像表 / cell_state**。即使网关被攻破, 数据库层面也读不到你的钱数据。
--
-- ⚠ 你必须做的一步: 把下面的 'CHANGE_ME_STRONG_PASSWORD' 改成一个**强密码**(≥20 位随机), 并且
--   这同一个密码要原样填进网关 env_file 的 `AI_GW_DSN`:
--       AI_GW_DSN=postgresql://ai_gw:<同一个强密码>@db:5432/postgres?options=-c%20search_path%3Dai_gateway
--   两处必须一致, 网关才连得上。密码只在服务器(SQL + env_file), 绝不进客户端 / 仓库 / 聊天。

-- 1) 受限登录角色 ai_gw(NOINHERIT: 不继承任何组权限, 只有显式授予的能用)。幂等。
do $do$
begin
  if not exists (select 1 from pg_roles where rolname = 'ai_gw') then
    create role ai_gw login password 'CHANGE_ME_STRONG_PASSWORD' noinherit;
    raise notice 'OK  已建角色 ai_gw —— 记得把密码同步到 env_file 的 AI_GW_DSN';
  else
    raise notice 'SKIP 角色 ai_gw 已存在(改密码用: ALTER ROLE ai_gw PASSWORD ''新密码'';)';
  end if;
end
$do$;

-- 2) 专属 schema + 授权 ai_gw 在里面建表/读写 → 网关首启 store.init() 能自建 usage_daily +
--    result_cache 两表。
--    ⚠ 不用 `AUTHORIZATION ai_gw`: 自建 Supabase 的 postgres **不是超级用户**, CREATE SCHEMA
--    AUTHORIZATION 会报 "must be member of role ai_gw"。改成 schema 归 postgres 所有 + grant
--    ai_gw 在其中 CREATE/USAGE, 等效(ai_gw 仍只能碰这一个 schema, 建的表归 ai_gw)且更稳。
create schema if not exists ai_gateway;
grant usage, create on schema ai_gateway to ai_gw;

-- 3) 把 ai_gw 挡在 public 之外(双保险: PG15 默认也不让新角色在 public 建表/读未授权表)。
revoke all on schema public from ai_gw;

-- 4) 让 ai_gw 默认就在自己的 schema 里干活(与 AI_GW_DSN 的 search_path 一致)。
alter role ai_gw set search_path = ai_gateway;

-- 验证(应只看到 ai_gateway 是 ai_gw 的; 且 ai_gw 在 public 无任何表权限):
--   \dn+ ai_gateway
--   select has_schema_privilege('ai_gw','public','CREATE') as can_create_in_public;  -- 期望 f
--   select has_table_privilege('ai_gw','public.cloud_project_master','SELECT') as can_read_money;  -- 期望 f
