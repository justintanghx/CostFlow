"""Read-only original-name buckets alongside the standard project directory.

``raw:`` is the existing ProjectResolution.key namespace, not a master ID.
Recognition and manual split fields remain untouched.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from costflow.constants import EMPTY_PROJECT_BUCKET_ID
from costflow.cost_logic import participates_in_cost_summary


def project_group_sql(alias: str = "leaf") -> str:
    """Group by the persisted canonical name when the leaf has no standard ID."""
    if not alias.isidentifier():
        raise ValueError("project grouping alias must be an identifier")
    return (f"coalesce(nullif(btrim({alias}.recognized_project_id),''),"
            f"case when coalesce({alias}.recognized_project_state,'')<>'ignored' "
            f"then case when nullif(btrim({alias}.recognized_project_name),'') is null "
            f"then 'raw:{EMPTY_PROJECT_BUCKET_ID}' else 'raw:' || btrim({alias}.recognized_project_name) end end)")


def project_profile_participates(row: Mapping, *, original_name_group: bool = False) -> bool:
    """Interpret the persisted profile identically for mutations, attribution and reads."""
    return participates_in_cost_summary(row.get("show_in_cost_summary"), row.get("cost_owner"),
                                        original_name_group=original_name_group)


def cost_project_directory_sql() -> str:
    """Projects whose financial publications must be kept current, including original-name scopes."""
    return f"""(
        select project.* from {project_directory_sql()} project
        left join cloud_project_profile profile on (profile.org_id,profile.project_id)=(project.org_id,project.project_id)
          and coalesce(profile.is_deleted,0)=0
        where coalesce(project.is_deleted,0)=0 and case
          when lower(btrim(profile.show_in_cost_summary)) in ('yes','y','true','1','是','有') then true
          when lower(btrim(profile.show_in_cost_summary)) in ('no','n','false','0','否','无') then false
          else nullif(btrim(profile.cost_owner),'') is not null
            or coalesce(project.raw_json::jsonb->'original_name_group','false'::jsonb)='true'::jsonb end
    )"""


def project_directory_sql() -> str:
    """Expose virtual financial buckets without inserting project master rows.

    Each branch carries org_id for the caller's normal scope and permission
    filters. Source tombstones cannot keep an obsolete raw bucket active.
    The reserved raw: namespace keeps raw labels distinct from resolved IDs.
    """
    return f"""(
      select org_id,project_id,project_number,project_name,raw_json,revision,is_deleted
        from cloud_project_master
      union all
      select groups.org_id,groups.project_id,'' as project_number,
        substring(groups.project_id from 5) as project_name,
        '{{"original_name_group":true}}' as raw_json,0 as revision,0 as is_deleted
      from (
        select leaf.org_id,{project_group_sql()} as project_id
          from business_flow_projection_leaf_rows leaf
          where leaf.is_leaf=true and (nullif(btrim(leaf.recognized_project_id),'') is null
            or left(leaf.recognized_project_id,4)='raw:')
            and exists(select 1 from source_transactions source
              where source.org_id=leaf.org_id and source.source_key=leaf.source_key
                and source.record_key=leaf.record_key and coalesce(source.is_deleted,0)=0)
        union select org_id,project_id from cloud_contract_ledger
          where project_id like 'raw:%%' and coalesce(is_deleted,0)=0
        union select line.org_id,line.project_id from cloud_contract_ledger_lines line
          join cloud_contract_ledger head on head.org_id=line.org_id and head.id=line.contract_id
          where line.project_id like 'raw:%%' and coalesce(line.is_deleted,0)=0
            and coalesce(head.is_deleted,0)=0
      ) groups where groups.project_id is not null
        and not exists(select 1 from cloud_project_master master
          where master.org_id=groups.org_id and master.project_id=groups.project_id)
    )"""


@dataclass(frozen=True)
class TransactionProjectDirectory:
    """Exact directory rows owned only by the caller's guarded transaction.

    No global cache or persistence. Preserve duplicates, orgs and tombstones;
    consumers keep their normal SQL filters. Raw JSON stays PostgreSQL text.
    """

    rows_json: str
    column_types: tuple[str, ...]
    retained_bytes: int

    def query_parts(self):
        columns = ("org_id", "project_id", "project_number", "project_name",
                   "raw_json", "revision", "is_deleted")
        allowed = {"text", "bigint", "integer", "smallint", "jsonb", "json", "numeric", "character varying"}
        if len(self.column_types) != len(columns) or not all(t in allowed for t in self.column_types):
            raise ValueError("invalid transaction directory column types")
        definition = ",".join(name + " " + kind for name, kind in zip(columns, self.column_types, strict=True))
        prefix = ("with transaction_project_directory as materialized "
                  "(select * from jsonb_to_recordset(%s::jsonb) as directory(" + definition + ")) ")
        return prefix, "transaction_project_directory", (self.rows_json,)


async def capture_transaction_project_directory(cur, *, max_bytes):
    """Called after the global input lock; never reused outside that transaction."""
    columns = ("org_id", "project_id", "project_number", "project_name",
               "raw_json", "revision", "is_deleted")
    directory = project_directory_sql()
    await cur.execute("select " + ",".join(f"pg_typeof(project.{k})::text as {k}" for k in columns)
                      + f" from {directory} project limit 1")
    row = await cur.fetchone()
    if row is None:
        raise ValueError("cannot bind empty transaction directory types")
    types = tuple(row[k] for k in columns)
    TransactionProjectDirectory("[]", types, 2).query_parts()
    await cur.execute(f"select to_jsonb(project)::text as row_json from {directory} project")
    parts, size = [], 2
    while (row := await cur.fetchone()) is not None:
        text = row["row_json"]
        size += len(text.encode("utf-8")) + bool(parts)
        # Joining briefly retains both the parts and the complete representation.
        if size * 2 > max_bytes:
            raise ValueError("transaction directory exceeds prepared-data capacity")
        parts.append(text)
    return TransactionProjectDirectory("[" + ",".join(parts) + "]", types, size)
