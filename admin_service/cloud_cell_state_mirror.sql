-- S5: cell_state 迁镜像(Lane A → Lane B changes-feed)的【服务器侧准备】。
--
-- 背景: cell_state(单元格覆盖, 同步键 record_id+column)原走 Lane A —— CloudClient.push_local_changes /
-- pull_remote_changes 的 updated_at 时间戳差量推拉(~110 行专用代码, cloud.py:664-)。S5 把它迁成标准
-- 镜像表走 outbox/changes-feed, 从而可退役 Lane A。客户端侧已做(flag COSTFLOW_CELL_STATE_MIRROR, 默认关;
-- 开时 cell_state 进 sync_engine.MIRROR_ENTITIES、挂 outbox 触发器只对手改格 is_user_modified=1 开火)。
--
-- ★只有在【确认要启用客户端 flag】时才跑本 SQL(默认关时不需要; Lane A 仍正常)。幂等可重跑。
-- 跑法(OrcaTerm): echo '<base64>' | base64 -d | sudo docker exec -i supabase-db psql -U postgres -d postgres -f -
--
-- 前置: sync_hardening.sql 已跑(cf_stamp_server_time() 已定义)。

-- 1) 给服务器 cell_state 表补同步元数据列(客户端 _canonical_row 推全列, 服务器缺列会被 PostgREST 拒)。
alter table public.cell_state add column if not exists org_id text not null default 'local';
alter table public.cell_state add column if not exists revision integer not null default 1;
alter table public.cell_state add column if not exists is_deleted integer not null default 0;
alter table public.cell_state add column if not exists content_hash text;

-- 2) 盖服务器写入时间(与其它镜像表同款; 客户端永不用本机钟判新旧, 防时钟偏移)。cf_stamp_server_time
--    在 sync_hardening.sql 定义(盖 updated_at = 服务器时间)。cell_state 走「后写赢」LWW, 不挂 OCC
--    cf_reject_stale_write(它不在 sync_hardening.sql 的 handshake_tbls 白名单, 保持不变)。
drop trigger if exists cf_stamp_server_time on public.cell_state;
create trigger cf_stamp_server_time before insert or update on public.cell_state
  for each row execute function public.cf_stamp_server_time();

-- 3) ★验证主键: 变更摄取按 (record_id, column) 全序分页拉取, 服务器 cell_state 主键须含这两列。
--    若当前主键不同, 调整后再启用 flag(否则跨页可能跳/重)。下面只读核对:
--    select conname, pg_get_constraintdef(oid) from pg_constraint
--     where conrelid='public.cell_state'::regclass and contype='p';

notify pgrst, 'reload schema';
