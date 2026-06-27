-- CostFlow — 合同台账「预览链接 / 下载链接」两列 (server-side ALTER)
--
-- Where: OrcaTerm → `sudo docker exec -i supabase-db psql -U postgres -d postgres -f -`
--        (或把本文件内容粘进 Supabase Studio → SQL Editor)。幂等, 可重跑。
--
-- 配套客户端: db.py `_ensure_contract_ledger_link_columns`(守卫式 ALTER 本地 SQLite,
--   不升 SCHEMA_VERSION)+ `upsert_contract` 有值更新/空白保留 (commit 4283ead / 1371deb)。
--
-- ★状态: owner 已于 2026-06-27 在腾讯云 Supabase 执行此 ALTER。本文件为「留档 + 可重核」工件,
--   以后任何窗口想确认服务器是否已补两列, 跑文末验证查询即可, 不必再问 owner。
--   (没补两列时, 带新列的合同整行 push 会被 PostgREST「列不存在」打回 → 进 dead 队列。)

alter table public.cloud_contract_ledger add column if not exists preview_url text;
alter table public.cloud_contract_ledger add column if not exists download_url text;

-- 验证(应返回 preview_url / download_url 两行):
--   select column_name from information_schema.columns
--    where table_schema='public' and table_name='cloud_contract_ledger'
--      and column_name in ('preview_url','download_url')
--    order by column_name;
