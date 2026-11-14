"""Read-only original-name buckets alongside the standard project directory.

``raw:`` is the existing ProjectResolution.key namespace, not a master ID.
Recognition and manual split fields remain untouched.
"""

from __future__ import annotations


def project_group_sql(alias: str = "leaf") -> str:
    """Use each leaf's own project name when it has no standard identity."""
    if not alias.isidentifier():
        raise ValueError("project grouping alias must be an identifier")
    return (f"coalesce(nullif(btrim({alias}.recognized_project_id),''),"
            f"case when coalesce({alias}.recognized_project_state,'')<>'ignored' "
            f"and nullif(btrim({alias}.project_name),'') is not null "
            f"then 'raw:' || btrim({alias}.project_name) end)")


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
        '{{"original_name_group":true}}'::jsonb as raw_json,0 as revision,0 as is_deleted
      from (
        select leaf.org_id,{project_group_sql()} as project_id
          from business_flow_projection_leaf_rows leaf
          where leaf.is_leaf=true and nullif(btrim(leaf.recognized_project_id),'') is null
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
