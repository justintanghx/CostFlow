"""Dependency SQL responses for domain cursor doubles; real locking is tested in PG."""

from types import SimpleNamespace


class DependencyCursor:
    def __init__(self):
        self.connection = SimpleNamespace()
        self.transaction_id = 1
        self.dependency_versions = {}
        self.dependency_projects = ()

    def dependency_rows(self, sql, params):
        sql = " ".join(str(sql).split()).lower()
        if sql == "select txid_current() as transaction_id":
            return [{"transaction_id": self.transaction_id}]
        if sql.startswith("select txid_current() as transaction_id,not exists("):
            keys, revisions, _org_id = params
            return [{"transaction_id": self.transaction_id,
                     "versions_match": all(self.dependency_versions.get(key, 0) == revision
                                           for key, revision in zip(keys, revisions, strict=True))}]
        if sql.startswith("insert into business_dependency_revisions"):
            for key in params[1]:
                self.dependency_versions[key] = self.dependency_versions.get(key, 0) + 1
            return []
        if sql.startswith("select scope_key,revision from business_dependency_revisions"):
            return [{"scope_key": key, "revision": self.dependency_versions[key]}
                    for key in params[1] if key in self.dependency_versions]
        if "pg_advisory_xact_lock" in sql:
            return []
        if sql.startswith("with selected(source_key,record_key) as"):
            return [{"project_id": project, "source_key": "speed_lark", "record_key": "row-1",
                     "request_no": ""} for project in self.dependency_projects]
        if sql.startswith("select source.request_no,source.source_key,source.record_key"):
            return []
        if sql.startswith("select ledger.project_id,ledger.ledger_lines from business_financial_ledgers"):
            return []
        return None
