-- Synthetic migration-086 fixture declarations only; no business rows or secrets.
-- Retained source: d726eac55418417c1bb49b72d84fdc9dfc723ea9:admin_service/source_sync.sql
-- Source SHA256: 66a7bf4b932fd405c74e36d78c7a42f853acca55c4002042a5f977e93fb7f61a
-- These exact legacy CREATE TABLE declarations complete the capture inventory.
-- They do not restore production ACLs, backup provenance or a legacy oracle tag.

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
