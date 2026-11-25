"""Organization-bound saved reports for release and incremental desktop reads."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime


def index_report_history(source, db, org):
    """Keep public report fields and establish the owner of older organization-less rows."""
    from psycopg.rows import dict_row, tuple_row

    from business_api.project_grouping import project_directory_sql

    with source.cursor(row_factory=tuple_row) as reader:
        for (
            version,
            kind,
            scope_type,
            scope_key,
            author,
            generated,
            revision,
            created,
            raw,
        ) in reader.execute(
            """SELECT id,report_type,scope_type,scope_key,generated_by,generated_at,revision,created_at,raw_json
               FROM cloud_report_versions WHERE org_id=%s AND coalesce(is_deleted,0)=0""",
            (org,),
        ):
            record = json.loads(raw or "{}")
            binding = record.get("business_report_snapshot") or {}
            identifier = binding.get("report_id") or "archived-version:" + str(version)
            summary = dict(
                report_id=identifier,
                report_type=kind,
                scope_type=scope_type,
                scope_key=scope_key,
                title=record.get("title", ""),
                generated_by=author,
                generated_at=generated,
                snapshot_version=str(revision),
                project_ids=binding.get("project_ids")
                or ([scope_key] if scope_type == "project" and scope_key else []),
                source_snapshot_versions=binding.get("source_snapshot_versions") or {},
            )
            try:
                timestamp = float(created or generated or 0)
            except ValueError:
                timestamp = datetime.fromisoformat(str(created or generated)).timestamp()
            db.execute(
                "INSERT INTO desktop_reports VALUES (?,?,?,?) ON CONFLICT(report_id) DO UPDATE "
                "SET created_at=excluded.created_at,metadata=excluded.metadata,payload=excluded.payload "
                "WHERE excluded.created_at>desktop_reports.created_at",
                (
                    identifier,
                    timestamp,
                    json.dumps(summary, default=str, ensure_ascii=False),
                    json.dumps({"archived_html": record.get("html", "")}),
                ),
            )
        if not reader.execute("SELECT EXISTS (SELECT 1 FROM business_report_snapshots)").fetchone()[
            0
        ]:
            return
        owners = {}
        for project, owner in reader.execute(
            f"SELECT project_id,org_id FROM {project_directory_sql()} directory", ()
        ):
            owners.setdefault(project, set()).add(owner)
        links = {}
        for (
            report,
            owner,
        ) in reader.execute("""SELECT raw_json::jsonb #>> '{business_report_snapshot,report_id}',org_id
            FROM cloud_report_versions WHERE nullif(raw_json,'')::jsonb #>> '{business_report_snapshot,report_id}' IS NOT NULL"""):
            links.setdefault(report, set()).add(owner)
    with source.cursor(name="edition_report_history", row_factory=dict_row) as cur:
        cur.execute("""SELECT report_id,report_type,title,scope_type,scope_key,project_ids,generated_by,generated_at,
                       snapshot_version,source_snapshot_versions,payload,created_at FROM business_report_snapshots""")
        for item in cur:
            linked = links.get(item["report_id"], set())
            project_owners = [owners[pid] for pid in item["project_ids"] if pid in owners]
            if linked:
                location = linked.intersection(*project_owners)
            elif len(project_owners) == len(item["project_ids"]) and project_owners:
                location = set.intersection(*project_owners)
            else:
                location = set()
            if len(location) != 1:
                raise ValueError("a historical report has no unambiguous organization binding")
            if org not in location:
                continue
            created = item.pop("created_at").timestamp()
            body = item.pop("payload")
            db.execute(
                "INSERT OR REPLACE INTO desktop_reports VALUES (?,?,?,?)",
                (
                    item["report_id"],
                    created,
                    json.dumps(item, ensure_ascii=False),
                    json.dumps(body, ensure_ascii=False),
                ),
            )


def current_reports(source, org):
    """Read the same public report history and bodies as an installed edition."""
    with closing(sqlite3.connect("")) as db:
        db.execute(
            "CREATE TABLE desktop_reports(report_id TEXT PRIMARY KEY,created_at REAL,metadata TEXT,payload TEXT)"
        )
        index_report_history(source, db, org)
        history = []
        reports = {}
        for report_id, metadata, payload in db.execute(
            "SELECT report_id,metadata,payload FROM desktop_reports ORDER BY created_at DESC,report_id DESC"
        ):
            history.append(json.loads(metadata))
            reports[report_id] = json.loads(payload)
        return {"history": history, "reports": reports}
