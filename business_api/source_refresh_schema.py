"""Read-only, fail-closed contract for the unshipped refresh migration."""

SCHEMA_MARKER = "costflow.lark-refresh.schema.v2"
_HEAD = "business_source_refresh_heads"
_RUN = "business_source_refresh_runs"
_COLUMNS = {
    _HEAD: {"org_id": ("text", True), "source_key": ("text", True),
            "issued_generation": ("bigint", True), "committed_generation": ("bigint", True),
            "active_run_id": ("uuid", False), "lease_until": ("double precision", True)},
    _RUN: {"run_id": ("uuid", True), "org_id": ("text", True), "source_key": ("text", True),
           "generation": ("bigint", True), "user_id": ("text", True), "begin_key": ("text", True),
           "state": ("jsonb", True), "created_at": ("timestamp with time zone", True)},
}
_KEYS = {
    _HEAD: {("p", ("org_id", "source_key"), "", ())},
    _RUN: {("p", ("run_id",), "", ()), ("u", ("org_id", "source_key", "generation"), "", ()),
           ("u", ("org_id", "user_id", "source_key", "begin_key"), "", ()),
           ("f", ("org_id", "source_key"), "public." + _HEAD, ("org_id", "source_key"))},
}


def _normalized(sql):
    return "".join(str(sql or "").lower().split()).translate(str.maketrans("", "", '()"'))


_CHECKS = {
    _HEAD: {_normalized("CHECK (source_key = ANY (ARRAY['speed_lark'::text, 'payment_lark'::text]))"),
            _normalized("CHECK (committed_generation <= issued_generation)")},
    _RUN: {_normalized("CHECK (generation > 0)"), _normalized("CHECK (length(begin_key) > 0)")},
}
_DEFAULTS = {_HEAD: {"issued_generation": "0", "committed_generation": "0", "lease_until": "0"},
             _RUN: {"created_at": "now"}}

# This reads catalogs only. The marker is not accepted without the structural,
# constraint, role, privilege and RLS contract. Drift suppresses capability.
_CATALOG = """
select c.relname as name,n.nspname as schema,obj_description(c.oid,'pg_class') as marker,
 c.relrowsecurity and (c.relowner<>r.oid or c.relforcerowsecurity)
   and not r.rolsuper and not r.rolbypassrls as rls,
 (select jsonb_object_agg(a.attname,jsonb_build_array(format_type(a.atttypid,a.atttypmod),a.attnotnull))
  from pg_attribute a where a.attrelid=c.oid and a.attnum>0 and not a.attisdropped) as columns,
 (select jsonb_object_agg(a.attname,pg_get_expr(d.adbin,d.adrelid)) from pg_attrdef d
  join pg_attribute a on a.attrelid=d.adrelid and a.attnum=d.adnum where d.adrelid=c.oid) as defaults,
 (select jsonb_agg(jsonb_build_object('kind',k.contype::text,
   'keys',array(select a.attname from unnest(k.conkey) with ordinality u(num,pos)
                join pg_attribute a on a.attrelid=k.conrelid and a.attnum=u.num order by u.pos),
   'reference',coalesce((select n.nspname||'.'||t.relname from pg_class t
                         join pg_namespace n on n.oid=t.relnamespace where t.oid=k.confrelid),''),
   'ref_keys',array(select a.attname from unnest(k.confkey) with ordinality u(num,pos)
                    join pg_attribute a on a.attrelid=k.confrelid and a.attnum=u.num order by u.pos),
   'validated',k.convalidated,'deferred',k.condeferrable,'definition',pg_get_constraintdef(k.oid)))
  from pg_constraint k where k.conrelid=c.oid and k.contype in ('p','u','f','c')) as constraints,
 (select jsonb_agg(jsonb_build_object('command',p.polcmd::text,'roles',p.polroles=array[r.oid],
   'permissive',p.polpermissive,'using',pg_get_expr(p.polqual,p.polrelid),
   'check',pg_get_expr(p.polwithcheck,p.polrelid))) from pg_policy p where p.polrelid=c.oid) as policies,
 (select bool_and(has_table_privilege(r.oid,c.oid,p))
  from unnest(array['SELECT','INSERT','UPDATE']) p)
  and not has_table_privilege(r.oid,c.oid,'DELETE,TRUNCATE,TRIGGER') as business_access,
 (select bool_and(not has_table_privilege(role_name,c.oid,p))
  from unnest(array['anon','authenticated']) role_name
  cross join unnest(array['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p)
   and not exists(select 1 from aclexplode(coalesce(c.relacl,acldefault('r',c.relowner))) acl
                  where acl.grantee=0) as private
from pg_class c join pg_namespace n on n.oid=c.relnamespace
join pg_roles r on r.rolname='costflow_business'
where n.nspname=current_schema() and c.relkind='r' and c.relname=any(%s::text[])
"""


async def ready(cur):
    await cur.execute(_CATALOG, ([_HEAD, _RUN],))
    rows = await cur.fetchall()
    if {row["name"] for row in rows} != {_HEAD, _RUN}:
        return False
    for row in rows:
        name = row["name"]
        columns = {key: tuple(value) for key, value in (row["columns"] or {}).items()}
        if (row["marker"] != SCHEMA_MARKER or columns != _COLUMNS[name]
                or not all(row[key] for key in ("rls", "business_access", "private"))):
            return False
        defaults = {key: _normalized(value).replace("'0'::doubleprecision", "0").replace("0::doubleprecision", "0")
                    for key, value in (row["defaults"] or {}).items()}
        if defaults != _DEFAULTS[name]:
            return False
        constraints = row["constraints"] or []
        if any(not item["validated"] or item["deferred"] for item in constraints):
            return False
        keys = {(item["kind"], tuple(item["keys"]), item["reference"], tuple(item["ref_keys"]))
                for item in constraints if item["kind"] != "c"}
        checks = {_normalized(item["definition"]) for item in constraints if item["kind"] == "c"}
        expected_keys = {(kind, columns, reference.replace("public.", row["schema"] + "."), refs)
                         for kind, columns, reference, refs in _KEYS[name]}
        if keys != expected_keys or checks != _CHECKS[name]:
            return False
        policies = row["policies"] or []
        if len(policies) != 1:
            return False
        policy = policies[0]
        if (policy["command"] != "*" or not policy["roles"] or not policy["permissive"]
                or any(_normalized(policy[key]) != "org_id='local'::text" for key in ("using", "check"))):
            return False
    return True
