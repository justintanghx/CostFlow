-- CostFlow P1 空转预检 RPC (server-side) — owner 在服务器 db 容器内跑一次。
--
-- Where: OrcaTerm → `sudo docker exec -i supabase-db psql -U postgres -d postgres -f -`
--        (或把本文件内容粘进 Supabase Studio → SQL Editor)。幂等, 可重跑。
--
-- 配套客户端: cloud.py `any_changes_since` + sync_engine.py `_idle_precheck_says_no_changes`
--   + flag `COSTFLOW_SYNC_IDLE_PRECHECK`(默认关; 本 SQL 跑完 + owner 真机验空转降幅后翻默认开)。
--   ★客户端 fail-safe: 本 RPC 没建/出错/返回非 bool → 客户端照常全量 pull(绝不因预检漏拉)。
--
-- 作用: 一次 RPC 替「每 ~20 秒逐表轮询 27 张镜像表」。客户端每 tick 传 `{表名: 本表水位线}`(jsonb),
--   服务器逐表查 `exists(updated_at > 该表水位线)`, 任一表有新行 → 返 true(客户端照常 pull),
--   全部无 → 返 false(客户端跳过 27 表逐表 pull)。实测空转 tick 27 round-trip ≈1.4s → 一次 RPC ≈ms。
--
-- 正确性(不遗漏): 服务器逐表 exists 判定与客户端逐表 pull(updated_at>=wm)同口径; 空表无行→exists
--   false 不误报; 慢表(水位线卡低)→exists 查得到→返 true 不漏报。SECURITY INVOKER(默认)→ exists 走
--   调用者 RLS(authenticated USING(true) 能读全行), 不绕权限。

create or replace function public.cf_any_changes(wms jsonb)
returns boolean language plpgsql stable as $fn$
declare
  k text;
  v double precision;
  hasrow boolean;
begin
  for k, v in
    select key, (value #>> '{}')::double precision from jsonb_each(wms)
  loop
    -- 表名必须是 public 里真实存在且有 updated_at 列的(防 SQL 注入 + 跳过无效表名)。
    if exists (
      select 1 from information_schema.columns
      where table_schema = 'public' and table_name = k and column_name = 'updated_at'
    ) then
      -- updated_at 是 text(epoch 字符串)。只比数值串(正则挡非数值串, 防 cast 报错)。任一表有新行即返 true。
      execute format(
        'select exists(select 1 from public.%I '
        'where updated_at ~ ''^[0-9]+(\.[0-9]+)?$'' and updated_at::double precision > $1)',
        k
      ) into hasrow using v;
      if hasrow then
        return true;
      end if;
    end if;
  end loop;
  return false;
end;
$fn$;

grant execute on function public.cf_any_changes(jsonb) to authenticated;

-- 验证:
--   select public.cf_any_changes('{"cloud_project_master": 0}'::jsonb);            -- 有行 → true
--   select public.cf_any_changes('{"cloud_project_master": 99999999999}'::jsonb);  -- 水位线超高 → false
--   select public.cf_any_changes('{"no_such_table": 0}'::jsonb);                   -- 无效表名跳过 → false
