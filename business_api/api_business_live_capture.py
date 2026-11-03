"""Complete live four-role capture for the existing source-only publisher.

The patched shared LarkNightlyCollector supplies the registered, unfiltered
source traversal and shared sheet selection. This module seals every observed
raw Base page or sheet range before returning a packet. It never writes a
financial candidate or turns a failed qualification into source deletion.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import uuid
from dataclasses import asdict
from pathlib import Path

from costflow.integrations.lark_api_registry import registered_sources
from costflow.integrations.lark_nightly_collector import LarkNightlyCollector

from .api_business_source_capture import ROLES, packet_from_verified_capture
from .api_business_source_nightly_binding import required_directories
from .api_lark_business_qualifier import ApiLarkBusinessQualifier
from .api_source_staging import digest, encoded

MAX_CAPTURE_BYTES = 250 * 1024 * 1024


def _private_directory(path: Path) -> None:
    if (not path.is_absolute() or path.resolve() != path
            or path.is_symlink() or not path.is_dir()
            or path.stat().st_uid != os.geteuid()
            or stat.S_IMODE(path.stat().st_mode) & 0o077):
        raise ValueError("api_business_live_store_not_private")


class SealedLiveStore:
    """Exclusive, fsynced files under a provisioned private server directory."""

    def __init__(self, root: Path, run_id: str, source_id: str):
        _private_directory(root)
        uuid.UUID(run_id)
        if source_id not in ROLES:
            raise ValueError("api_business_live_source_invalid")
        self.path = root / run_id
        self.path.mkdir(mode=0o700, exist_ok=False)
        _private_directory(self.path)
        self.source_id = source_id
        self.run_id = run_id
        self.files = []
        self.member_files = []
        self.byte_count = 0
        self.sealed = False
        self.sealed_sha = None

    def write(self, kind: str, body, *, member_page=False) -> str:
        if self.sealed or kind not in {"raw-base", "sheet-range", "source-plan",
                                       "member-page"}:
            raise ValueError("api_business_live_store_closed")
        data = encoded(body) + b"\n"
        self.byte_count += len(data)
        if len(data) > 16 * 1024 * 1024 or self.byte_count > MAX_CAPTURE_BYTES:
            raise ValueError("api_business_live_store_byte_bound")
        name = f"{len(self.files) + 1:05d}-{kind}.json"
        target = self.path / name
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(target, flags, 0o600)
        try:
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        finally:
            os.close(fd)
        sha = hashlib.sha256(data).hexdigest()
        self.files.append({"name": name, "sha256": sha, "bytes": len(data)})
        if member_page:
            self.member_files.append(name)
        return sha

    def seal(self, *, source_version: str, master_versions: dict,
             source_receipt: dict) -> str:
        if self.sealed or not self.member_files:
            raise ValueError("api_business_live_capture_incomplete")
        manifest = {"run_id": self.run_id, "source_id": self.source_id,
                    "source_version": source_version,
                    "master_versions": master_versions,
                    "source_receipt": source_receipt,
                    "files": self.files,
                    "member_files": self.member_files}
        data = encoded(manifest) + b"\n"
        target = self.path / "sealed-manifest.json"
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                     getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        finally:
            os.close(fd)
        folder = os.open(self.path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
        self.sealed = True
        self.sealed_sha = hashlib.sha256(data).hexdigest()
        return self.sealed_sha

    def capture_hash(self, source_version: str) -> str:
        """Identity of captured input, independent of the claim and seal path.

        The immutable manifest includes the claim ID, so its SHA changes on
        every retry. Qualification fencing must instead compare the actual
        captured pages and selection plan across those retries.
        """
        if not self.sealed:
            raise ValueError("api_business_live_capture_unsealed")
        return digest([self.source_id, source_version, self.files])

    def member_pages(self):
        if not self.sealed:
            raise ValueError("api_business_live_capture_unsealed")
        manifest = self.path / "sealed-manifest.json"
        if (manifest.is_symlink() or not manifest.is_file()
                or hashlib.sha256(manifest.read_bytes()).hexdigest()
                != self.sealed_sha):
            raise ValueError("api_business_live_capture_changed")
        for entry in self.files:
            path = self.path / entry["name"]
            if (path.is_symlink() or not path.is_file()
                    or path.stat().st_uid != os.geteuid()
                    or stat.S_IMODE(path.stat().st_mode) & 0o077):
                raise ValueError("api_business_live_capture_changed")
            data = path.read_bytes()
            if (len(data) != entry["bytes"]
                    or hashlib.sha256(data).hexdigest() != entry["sha256"]):
                raise ValueError("api_business_live_capture_changed")
            if entry["name"] in self.member_files:
                yield json.loads(data)


def _contract_hold(reason: str) -> str:
    return {
        "api_contract_financial_grain_duplicate": "duplicate_financial_grain",
        "api_contract_financial_grain_unqualified": "financial_grain_unqualified",
        "api_contract_name_identity_unqualified": "vendor_identity_unqualified",
        "contract_bid_unreadable": "source_parse_unqualified",
        "contract_amount_unreadable": "source_parse_unqualified",
    }.get(reason, "source_parse_unqualified")


def _budget_hold(reason: str, source: str) -> str:
    if "project" in reason:
        return "project_identity_unqualified"
    if "amount" in reason:
        return "amount_unreadable"
    if source == "sfh_budget" and ("summary" in reason or "total" in reason):
        return "summary_total_unproved"
    if source == "budget_directory" and ("sheet" in reason or "selection" in reason):
        return "formal_sheet_unreviewed"
    return "financial_profile_unqualified"


class LiveRolePacketSink:
    def __init__(self, repository, *, source_id, store, qualifier,
                 dependency_versions, org_id):
        self.repo, self.source_id, self.store = repository, source_id, store
        self.qualifier = qualifier
        self.dependencies, self.org_id = dependency_versions, org_id
        self.master_versions = {}
        self.master_candidates_hash = {}
        self.schemas = {}
        self.raw_seen = {}
        self.contract_raw_identities = set()
        self.decisions = {}
        self.pending_ranges = {}
        self.budget_sheet_ids = set()
        self.linked_project_ids = set()
        self.member_count = 0
        self.base_page_count = 0
        self.base_capture = None
        self.contract_target = None
        self.directory_records = {}
        self.plan = None

    async def master_candidates(self, source, candidates):
        self.qualifier.observe_master_candidates(source, candidates)
        self.master_candidates_hash[source] = digest(candidates)

    async def master_complete(self, source, receipt):
        version = digest([receipt.document_token, receipt.sheet_id,
                          receipt.semantic_hash, receipt.revision,
                          self.master_candidates_hash[source]])
        self.master_versions[source] = version
        if source in required_directories(self.source_id):
            # Directory heads use complete_directory scope. The live master
            # observation must equal that already published source version.
            async with self.repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "select revision,source_version,candidate_hash,batch_id "
                        "from business_api_scoped_source_heads where org_id=%s "
                        "and source_id=%s and scope_key=%s",
                        (self.org_id, source, digest([source, "complete_directory"])))
                    row = await cur.fetchone()
            if row is None:
                raise ValueError("api_business_live_directory_unready")
            from .api_business_source_capture import _head
            head = _head(row)
            if (head["source_version"] != version
                    or digest(head) != self.dependencies[source]):
                raise ValueError("api_business_live_directory_changed")
        if source == "vendor_master":
            await self.qualifier.bind_supplier_aliases(
                self.repo._pool, org_id=self.org_id,
                source_capture_hash=version)

    async def base_schema(self, source, schema):
        if source == self.source_id:
            self.schemas[source] = digest(schema)

    async def raw_base_page(self, source, page_no, cursor, envelope, receipt, target):
        if source != self.source_id:
            return
        self.base_page_count += 1
        self.store.write("raw-base", {"page_no": page_no, "cursor": cursor,
                                      "envelope": envelope,
                                      "receipt": asdict(receipt)})
        if source == "budget_directory":
            registration = next(row for row in registered_sources()
                                if row.source_id == source)
            items = []
            for record in envelope["data"]["items"]:
                record_id = record["record_id"]
                identity = [registration.tenant, "international", source,
                            registration.document_token, registration.table_id,
                            record_id]
                key, raw_hash = digest(identity), digest(record)
                previous = self.directory_records.get(record_id)
                if previous is not None:
                    if previous[1] != raw_hash:
                        raise ValueError("api_business_live_duplicate_changed")
                    continue
                self.directory_records[record_id] = (key, raw_hash)
                items.append({"provider_identity": identity, "raw_record": record})
            self.store.write("member-page", {"page_no": page_no, "items": items},
                             member_page=True)
            self.member_count += len(items)
            return
        if target is None or (self.contract_target is not None
                              and self.contract_target != target):
            raise ValueError("api_business_live_contract_target_changed")
        self.contract_target = target
        items = []
        for record in envelope["data"]["items"]:
            identity = list(target.record_identity(record["record_id"]))
            key, raw_hash = digest(identity), digest(record)
            old = self.raw_seen.get(key)
            if old is not None:
                if old != raw_hash:
                    raise ValueError("api_business_live_duplicate_changed")
                continue
            self.raw_seen[key] = raw_hash
            self.contract_raw_identities.add(tuple(identity))
            items.append({"provider_identity": identity, "raw_record": record})
        self.store.write("member-page", {"page_no": page_no, "items": items},
                         member_page=True)
        self.member_count += len(items)

    async def base_page(self, *_args):
        pass  # Raw pages are sealed before the shared candidate projection.

    async def source_observation_page(self, source, _page, records):
        if source != self.source_id:
            return
        for record_id, observation in records:
            if observation["outcome"] not in {"issue", "known_fields_empty"}:
                continue
            key = digest(list(self.contract_target.record_identity(record_id)))
            if key not in self.raw_seen:
                raise ValueError("api_business_live_observation_not_captured")
            reason = ("empty_template" if observation["outcome"] == "known_fields_empty"
                      and observation["unselected_present_count"] == 0
                      else "source_parse_unqualified")
            self.decisions[key] = {"state": "excluded" if reason == "empty_template"
                                   else "unresolved", "reason": reason,
                                   "candidate_hash": None}

    async def contract_observations(self, source, _page, _cursor,
                                    observations, _issues, _placeholders):
        if source != self.source_id:
            return
        for observation in observations:
            key = digest(list(observation.identity))
            if key not in self.raw_seen or key in self.decisions:
                raise ValueError("api_business_live_observation_not_captured")
            try:
                decision, = self.qualifier.contract_decisions(source, (observation,))
                if decision["candidate"] is None:
                    reason = decision["disposition"]
                    state = "excluded" if reason == "not_awarded" else "unresolved"
                    candidate_hash = None
                else:
                    state, reason = "qualified", "qualified"
                    candidate_hash = digest(decision["candidate"])
            except ValueError as exc:
                reason = _contract_hold(str(exc))
                if str(exc) == "api_contract_name_identity_unqualified":
                    # Reuse the same shared lookup for a precise unresolved
                    # reason; never substitute a fuzzy supplier or project.
                    project = self.qualifier.project(observation.project_name)
                    if project.state not in {"confirmed", "provisional"}:
                        reason = "project_unassigned"
                    else:
                        bidder = (observation.award_pair.bidder
                                  if source == "sfh_contracts" and observation.award_pair
                                  else observation.groups[0].bidder
                                  if observation.groups else "")
                        reason = ("vendor_identity_unqualified"
                                  if self.qualifier.vendor(bidder).state != "confirmed"
                                  else "financial_grain_unqualified")
                state, candidate_hash = "unresolved", None
            self.decisions[key] = {"state": state, "reason": reason,
                                   "candidate_hash": candidate_hash}

    def contract_currency(self, source):
        from costflow.services.currency import BASE_CURRENCY
        if source != self.source_id:
            raise ValueError("api_business_live_source_changed")
        return BASE_CURRENCY

    async def base_complete(self, source, result, _schema_hash):
        if source != self.source_id:
            return
        self.base_capture = result
        self.schemas[source] = _schema_hash
        if self.base_page_count != len(result.pages):
            raise ValueError("api_business_live_base_pages_incomplete")
        if source == "budget_directory" and len(self.directory_records) != result.unique_count:
            raise ValueError("api_business_live_directory_members_incomplete")
        if source.endswith("contracts"):
            if (self.member_count != result.unique_count
                    or set(self.decisions) != set(self.raw_seen)):
                raise ValueError("api_business_live_contract_decisions_incomplete")
            self.qualifier.verify_contract_capture(
                source, observed_identities=self.contract_raw_identities)

    async def source_plan(self, source, plan):
        if source == self.source_id:
            self.plan = plan
            self.store.write("source-plan", plan)
            if source == "budget_directory":
                observed = set()
                for row in plan:
                    record_id = row["record_id"]
                    if record_id in observed or record_id not in self.directory_records:
                        raise ValueError("api_business_live_directory_plan_changed")
                    observed.add(record_id)
                    key = self.directory_records[record_id][0]
                    self.decisions[key] = (
                        {"state": "excluded", "reason": "source_index_record",
                         "candidate_hash": None}
                        if row["state"] == "ready" else
                        {"state": "unresolved", "reason": "formal_sheet_unreviewed",
                         "candidate_hash": None})
                for record_id, (key, _hash) in self.directory_records.items():
                    if record_id not in observed:
                        # budget_links verifies observations plus records
                        # outside its ADU/Community project-type filter equal
                        # the full unique Base count.
                        self.decisions[key] = {
                            "state": "excluded", "reason": "excluded_alternate",
                            "candidate_hash": None}

    async def sheet_page(self, source, token, sheet_id, proof,
                         region, values, formulas):
        if source != self.source_id:
            return
        sha = self.store.write("sheet-range", {
            "token": token, "sheet_id": sheet_id, "proof": proof,
            "region": region, "values": values, "formulas": formulas})
        self.pending_ranges.setdefault((token, sheet_id), []).append(sha)

    async def budget_grid(self, source, token, sheet_id, proof, grid, receipt):
        if source != self.source_id:
            return
        await self.qualifier.bind_cost_code_index(self.repo._pool, org_id=self.org_id)
        registration = next(row for row in registered_sources()
                            if row.source_id == source)
        identity = [registration.tenant, "international", source, token, sheet_id]
        key = digest(identity)
        if key in self.decisions:
            raise ValueError("api_business_live_budget_identity_duplicate")
        self.budget_sheet_ids.add((token, sheet_id))
        if source == "budget_directory":
            self.linked_project_ids.update(proof.get("linked_projects", ()))
        ranges = self.pending_ranges.pop((token, sheet_id), None)
        if not ranges or len(ranges) != receipt.pages:
            raise ValueError("api_business_live_sheet_ranges_incomplete")
        try:
            decision = self.qualifier.budget_decision(
                source, token, sheet_id, proof, grid, receipt)
            candidate = decision["candidate"]
            if candidate is None:
                state, reason, candidate_hash = ("excluded",
                    decision["disposition"], None)
            else:
                state, reason, candidate_hash = "qualified", "qualified", digest(candidate)
        except ValueError as exc:
            state, reason, candidate_hash = ("unresolved",
                _budget_hold(str(exc), source), None)
        self.decisions[key] = {"state": state, "reason": reason,
                               "candidate_hash": candidate_hash}
        self.store.write("member-page", {"page_no": len(self.store.member_files) + 1,
            "items": [{"provider_identity": identity,
                       "raw_record": {"proof": proof, "ranges": ranges,
                                      "receipt": asdict(receipt)}}]},
            member_page=True)
        self.member_count += 1

    async def budget_unselected(self, source, token, sheet_id, proof, receipt):
        if source != self.source_id or source != "sfh_budget":
            raise ValueError("api_business_live_source_changed")
        from costflow.integrations.lark_budget_selection import (
            paused_sfh_sheet_ids,
            sfh_sheet_selection,
        )
        registration = next(row for row in registered_sources()
                            if row.source_id == source)
        identity = [registration.tenant, "international", source, token, sheet_id]
        key = digest(identity)
        if key in self.decisions:
            raise ValueError("api_business_live_budget_identity_duplicate")
        self.budget_sheet_ids.add((token, sheet_id))
        ranges = self.pending_ranges.pop((token, sheet_id), None)
        paused = sheet_id in paused_sfh_sheet_ids()
        if (receipt is None and not paused
                or receipt is not None and (not ranges or len(ranges) != receipt.pages)):
            raise ValueError("api_business_live_sheet_ranges_incomplete")
        alternates = {alternate for choice in sfh_sheet_selection().values()
                      for alternate in choice.get("excluded_alternate_sheet_ids", ())}
        if paused:
            state, reason = "excluded", "paused"
        elif sheet_id in alternates:
            state, reason = "excluded", "excluded_alternate"
        else:
            state, reason = "unresolved", "summary_total_unproved"
        self.decisions[key] = {"state": state, "reason": reason,
                               "candidate_hash": None}
        self.store.write("member-page", {
            "page_no": len(self.store.member_files) + 1,
            "items": [{"provider_identity": identity,
                       "raw_record": {"proof": proof, "ranges": ranges,
                                      "receipt": None if receipt is None
                                      else asdict(receipt)}}]},
            member_page=True)
        self.member_count += 1

    def packet(self, *, claim, snapshots, expected_head):
        if (set(snapshots) != set(required_directories(self.source_id)) | {self.source_id}
                or self.pending_ranges or self.member_count != len(self.decisions)):
            raise ValueError("api_business_live_capture_incomplete")
        if (self.source_id == "sfh_budget" and
                (not isinstance(self.plan, dict)
                 or not isinstance(self.plan.get("inventory"), dict)
                 or not isinstance(self.plan.get("selected"), dict)
                 or len(self.plan["inventory"]) != self.member_count
                 or {sheet_id for _, sheet_id in self.budget_sheet_ids}
                 != set(self.plan["inventory"]))):
            raise ValueError("api_business_live_sheet_plan_changed")
        if self.source_id == "budget_directory" and self.base_capture is None:
            raise ValueError("api_business_live_directory_base_missing")
        if self.source_id == "budget_directory" and (
                not isinstance(self.plan, list)
                or len(self.directory_records) != self.base_capture.unique_count
                or {row["record_id"] for row in self.plan
                    if row["state"] == "ready"}
                   - self.linked_project_ids):
            raise ValueError("api_business_live_directory_plan_changed")
        version = snapshots[self.source_id]
        for source in required_directories(self.source_id):
            if snapshots[source] != self.master_versions[source]:
                raise ValueError("api_business_live_directory_changed")
        if not self.store.member_files:
            if expected_head is not None:
                raise ValueError("api_business_live_empty_refresh_unproven")
            self.store.write("member-page", {"page_no": 1, "items": []},
                             member_page=True)
        base = self.base_capture
        receipt = ({} if base is None else {
            "unique_count": base.unique_count,
            "duplicate_count": base.duplicate_count,
            "provider_total": base.provider_total,
            "semantic_hash": base.semantic_hash,
            "pages": [asdict(page) for page in base.pages]})
        sealed_sha = self.store.seal(source_version=version,
                                     master_versions=self.master_versions,
                                     source_receipt=receipt)
        return packet_from_verified_capture(
            run_id=claim.claim_id, source_id=self.source_id,
            sealed_run_id=claim.claim_id, sealed_sha256=sealed_sha,
            source_version=version,
            capture_hash=self.store.capture_hash(version),
            schema_hash=self.schemas.get(self.source_id, version),
            expected_pages=len(self.store.member_files),
            expected_members=self.member_count,
            pages=self.store.member_pages(), decisions=self.decisions,
            expected_head=expected_head)


class LiveFourRolePacketFetcher:
    """Inject into the existing nightly binding, one source claim at a time."""

    def __init__(self, repository, *, sealed_root: Path,
                 collector_factory=LarkNightlyCollector):
        self.repo = repository
        self.sealed_root = sealed_root
        self.collector_factory = collector_factory

    async def __call__(self, claim, *, source_id, expected_head,
                       dependency_versions):
        if (source_id not in ROLES or claim.source_id != source_id
                or not isinstance(dependency_versions, dict)
                or set(dependency_versions) != set(required_directories(source_id))):
            raise ValueError("api_business_live_claim_changed")
        store = SealedLiveStore(self.sealed_root, claim.claim_id, source_id)
        sink = LiveRolePacketSink(
            self.repo, source_id=source_id, store=store,
            qualifier=ApiLarkBusinessQualifier(),
            dependency_versions=dependency_versions, org_id="local")
        result = await self.collector_factory(
            sink=sink, capture_unit=f"business:{source_id}")(claim)
        if (not isinstance(result, dict) or result.get("capture_only") is not True
                or result.get("capture_unit") != f"business:{source_id}"):
            raise ValueError("api_business_live_capture_incomplete")
        return sink.packet(claim=claim, snapshots=result["snapshots"],
                           expected_head=expected_head)


def live_four_role_fetchers(repository, *, sealed_root: Path,
                            collector_factory=LarkNightlyCollector):
    """Supply the existing nightly worker's four per-source callbacks."""
    fetcher = LiveFourRolePacketFetcher(
        repository, sealed_root=sealed_root,
        collector_factory=collector_factory)
    return {source_id: fetcher for source_id in sorted(ROLES)}
