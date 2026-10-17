-- Review-only PG15 inventory. No connection target, authentication or execution.
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '5s';
SET LOCAL lock_timeout = '1s';
SET LOCAL search_path = pg_catalog;

WITH
roles AS MATERIALIZED (
  SELECT oid::bigint AS oid, rolname AS name, rolsuper, rolinherit,
         rolcreaterole, rolcreatedb, rolcanlogin, rolreplication, rolbypassrls, rolconnlimit
  FROM pg_catalog.pg_roles ORDER BY oid LIMIT 129
),
databases AS MATERIALIZED (
  SELECT d.oid::bigint AS oid, d.datname AS name, pg_encoding_to_char(d.encoding) AS encoding,
         d.datcollate AS collate, d.datctype AS ctype, d.datlocprovider AS provider,
         d.daticulocale AS icu_locale, t.spcname AS tablespace, r.name AS owner,
         d.datacl IS NULL AS acl_is_null, coalesce(cardinality(d.datacl), 0) AS acl_entry_count,
         d.datacl IS NULL OR (cardinality(d.datacl) = cardinality(acldefault('d', d.datdba))
           AND d.datacl @> acldefault('d', d.datdba) AND d.datacl <@ acldefault('d', d.datdba)) AS acl_is_default,
         d.datname = 'template1' AND cardinality(d.datacl) = 2 AND (
           SELECT count(*) = 4
             AND count(*) FILTER (WHERE a.grantor = d.datdba AND a.grantee = 0
               AND a.privilege_type = 'CONNECT' AND NOT a.is_grantable) = 1
             AND count(*) FILTER (WHERE a.grantor = d.datdba AND a.grantee = d.datdba
               AND a.privilege_type IN ('CONNECT', 'CREATE', 'TEMPORARY') AND NOT a.is_grantable) = 3
           FROM aclexplode(d.datacl) a) AS acl_is_template1_initdb
  FROM pg_catalog.pg_database d
  LEFT JOIN roles r ON r.oid = d.datdba::bigint
  JOIN pg_catalog.pg_tablespace t ON t.oid = d.dattablespace
  ORDER BY d.oid LIMIT 17
),
extensions AS MATERIALIZED (
  SELECT e.extname AS name, e.extversion AS version, n.nspname AS schema,
         r.name AS owner, coalesce(cardinality(e.extconfig), 0) AS config_table_count
  FROM pg_catalog.pg_extension e
  JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
  LEFT JOIN roles r ON r.oid = e.extowner::bigint
  ORDER BY e.extname LIMIT 65
),
memberships AS MATERIALIZED (
  SELECT a.roleid::bigint AS role_oid, r.name AS role_name,
         a.member::bigint AS member_oid, m.name AS member_name,
         a.grantor::bigint AS grantor_oid, g.name AS grantor_name, a.admin_option
  FROM pg_catalog.pg_auth_members a
  LEFT JOIN roles r ON r.oid = a.roleid::bigint
  LEFT JOIN roles m ON m.oid = a.member::bigint
  LEFT JOIN roles g ON g.oid = a.grantor::bigint
  ORDER BY a.roleid, a.member, a.grantor LIMIT 513
),
db_settings AS MATERIALIZED (
  SELECT s.setdatabase::bigint AS database_oid, s.setrole::bigint AS role_oid,
         split_part(v.item, '=', 1) AS name, position('=' IN v.item) > 1 AS has_equals
  FROM pg_catalog.pg_db_role_setting s
  CROSS JOIN LATERAL unnest(s.setconfig) v(item)
  WHERE s.setdatabase <> 0
  ORDER BY s.setdatabase, s.setrole, split_part(v.item, '=', 1) LIMIT 257
),
preload AS MATERIALIZED (
  SELECT btrim(v.item) AS name
  FROM unnest(string_to_array(current_setting('shared_preload_libraries'), ',')) v(item)
  WHERE btrim(v.item) <> '' ORDER BY btrim(v.item) LIMIT 33
),
identifiers AS (
  SELECT name::text FROM roles UNION ALL SELECT name::text FROM databases
  UNION ALL SELECT owner::text FROM databases UNION ALL SELECT tablespace::text FROM databases
  UNION ALL SELECT schema::text FROM extensions UNION ALL SELECT owner::text FROM extensions
  UNION ALL SELECT role_name::text FROM memberships UNION ALL SELECT member_name::text FROM memberships
  UNION ALL SELECT grantor_name::text FROM memberships UNION ALL SELECT name FROM preload
  UNION ALL SELECT current_database()::text
),
inventory AS (
  SELECT json_build_object(
    'schema', 'costflow.restore_compatibility_inventory.v1', 'status', 'observed_not_admitted',
    'extension_database', current_database(),
    'databases', (SELECT coalesce(json_agg(d ORDER BY d.oid), '[]') FROM databases d),
    'extensions', (SELECT coalesce(json_agg(e ORDER BY e.name), '[]') FROM extensions e),
    'roles', (SELECT coalesce(json_agg(r ORDER BY r.oid), '[]') FROM roles r),
    'memberships', (SELECT coalesce(json_agg(m ORDER BY m.role_oid, m.member_oid, m.grantor_oid), '[]') FROM memberships m),
    'db_settings_count', (SELECT count(*) FROM db_settings),
    'db_settings', (SELECT coalesce(json_agg(json_build_object(
      'database_oid', s.database_oid, 'role_oid', s.role_oid, 'name', s.name)
      ORDER BY s.database_oid, s.role_oid, s.name), '[]') FROM db_settings s),
    'preload_modules', (SELECT coalesce(json_agg(p.name ORDER BY p.name), '[]') FROM preload p)
  ) AS value
),
bounded AS (
  SELECT (SELECT count(*) FROM databases) <= 16 AND (SELECT count(*) FROM roles) <= 128
    AND (SELECT count(*) FROM extensions) <= 64 AND (SELECT count(*) FROM memberships) <= 512
    AND (SELECT count(*) FROM db_settings) <= 256 AND (SELECT count(*) FROM preload) <= 32
    AND NOT EXISTS (SELECT 1 FROM identifiers WHERE name IS NULL OR name !~ '^[a-z_][a-z0-9_]{0,62}$')
    AND NOT EXISTS (SELECT 1 FROM extensions WHERE name !~ '^[a-z_][a-z0-9_-]{0,62}$'
      OR version !~ '^[0-9][A-Za-z0-9_.+-]{0,63}$')
    AND NOT EXISTS (SELECT 1 FROM databases WHERE encoding !~ '^[A-Z0-9_]{1,32}$'
      OR "collate" !~ '^[A-Za-z0-9_.@-]{1,128}$' OR ctype !~ '^[A-Za-z0-9_.@-]{1,128}$'
      OR provider NOT IN ('c', 'i') OR (icu_locale IS NOT NULL AND icu_locale !~ '^[A-Za-z0-9_.@-]{1,128}$'))
    AND NOT EXISTS (SELECT 1 FROM db_settings WHERE has_equals IS NOT TRUE OR name IS NULL
      OR name !~ '^[A-Za-z_][A-Za-z0-9_.]{0,127}$') AS valid
)
SELECT CASE
  WHEN NOT bounded.valid THEN json_build_object('schema', 'costflow.restore_compatibility_inventory.v1',
    'status', 'blocked', 'error', 'catalog_limit_or_identifier')
  WHEN octet_length(inventory.value::text) > 65535 THEN json_build_object('schema', 'costflow.restore_compatibility_inventory.v1',
    'status', 'blocked', 'error', 'output_limit')
  ELSE inventory.value END
FROM inventory CROSS JOIN bounded;
ROLLBACK;
