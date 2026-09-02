-- CostFlow 发布前：清空云端用户数据，让发布后的 EXE 从空开始第一次录入。
-- ⚠ 不可逆。仅清 public 架构下的 cloud_* 数据镜像表（同步用户数据：项目/流程/合同/预算/
--    工人/拍照/报告/审计/权限/列偏好…），RESTART IDENTITY + CASCADE 连带清依赖。
-- ★ 保留 auth 架构（登录账号不动）→ 你和成员清空后仍能正常登录，只是数据为空。
--   若你连账号也要清，另说（那要单独清 auth.users，需谨慎）。
-- 受控数据清理输入：禁止在生产 shell/SQL 编辑器手工执行。
-- 必须先通过备份、回滚和统一存储门禁，再由可审计的迁移任务执行。

DO $$
DECLARE r RECORD;
BEGIN
  FOR r IN
    SELECT tablename FROM pg_tables
    WHERE schemaname = 'public' AND tablename LIKE 'cloud\_%'
    ORDER BY tablename
  LOOP
    EXECUTE 'TRUNCATE TABLE public.' || quote_ident(r.tablename) || ' RESTART IDENTITY CASCADE';
    RAISE NOTICE 'wiped %', r.tablename;
  END LOOP;
END $$;
