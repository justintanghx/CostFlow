"""Disabled API sync configuration and approved source locations; no credentials."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

API_ROOT = "https://open.larksuite.com/open-apis"


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value):
        raise ValueError("invalid_source_identifier")
    return value


@dataclass(frozen=True)
class ApiSyncConfig:
    """Configuration only: M1 installs no scheduler or publication entry point."""

    enabled: bool = False
    dry_run: bool = True
    time_zone: str = "Asia/Shanghai"
    local_time: str = "02:00"

    def __post_init__(self):
        if type(self.enabled) is not bool or type(self.dry_run) is not bool:
            raise ValueError("invalid_sync_flag")
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", self.local_time):
            raise ValueError("invalid_schedule_time")
        if not self.time_zone or not isinstance(self.time_zone, str):
            raise ValueError("invalid_schedule_zone")


@dataclass(frozen=True)
class BitableTarget:
    """Provider identity excludes view, record contents and acquisition channel."""

    tenant: str
    app_token: str
    table_id: str
    region: str = "international"

    def __post_init__(self):
        for value in (self.tenant, self.app_token, self.table_id):
            _identifier(value)
        if self.region != "international":
            raise ValueError("unsupported_api_region")

    @property
    def search_url(self) -> str:
        return f"{API_ROOT}/bitable/v1/apps/{self.app_token}/tables/{self.table_id}/records/search"

    def record_identity(self, record_id: str) -> tuple[str, ...]:
        """Provider identity, not a replacement for FLOW's request-number key."""
        return self.tenant, self.region, self.app_token, self.table_id, _identifier(record_id)


@dataclass(frozen=True)
class SourceRegistration:
    source_id: str
    role: str
    document_kind: str
    document_token: str
    table_id: str = ""
    sheet_id: str = ""
    navigation_view_id: str = ""
    tenant: str = "z1wxnr4c1l"

    @property
    def registration_hash(self) -> str:
        """Bind captured files to the registered source, excluding navigation."""
        value = {key: getattr(self, key) for key in (
            "tenant", "source_id", "role", "document_kind", "document_token", "table_id", "sheet_id")}
        return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                         separators=(",", ":")).encode()).hexdigest()

    @property
    def capture_scope(self) -> str:
        return "entire_table" if self.table_id else "role_selected_sheets"

    def bitable_target(self) -> BitableTarget:
        if self.document_kind == "wiki":
            raise ValueError("wiki_resolution_required")
        if self.document_kind != "base" or not self.table_id:
            raise ValueError("not_bitable_source")
        return BitableTarget(self.tenant, self.document_token, self.table_id)


def registered_sources() -> tuple[SourceRegistration, ...]:
    """Eight user-approved roles; Speed retains all three existing tables.

    Navigation views are evidence only. Wiki tokens require API obj_type/obj_token
    validation; SFH sheet whitelist and Budget Link children require discovery.
    No registration asserts application permission or verified field mappings.
    """
    return (
        SourceRegistration(
            "speed_1", "speed", "base", "YqjGbwqxLabsmls8Ss3utAltsXd", table_id="tblmxpxYT6NkOeWa"
        ),
        SourceRegistration(
            "speed_2",
            "speed",
            "base",
            "YqjGbwqxLabsmls8Ss3utAltsXd",
            table_id="tblyRUpzKNAi4Iet",
            navigation_view_id="vewVCvgw7k",
        ),
        SourceRegistration(
            "speed_3", "speed", "base", "YqjGbwqxLabsmls8Ss3utAltsXd", table_id="tblnO1OxDv2LiT2W"
        ),
        SourceRegistration(
            "payment",
            "payment",
            "base",
            "AAlkbRmAFaemZ2sfHvJly5yrgNd",
            table_id="tblDSJaV6j73rCPv",
            navigation_view_id="vewgxpkyor",
        ),
        SourceRegistration(
            "budget_directory",
            "budget_directory",
            "wiki",
            "QYb2wbE04igkHhkplqrlpkp0gqg",
            table_id="tblgPRgxFv8UiQQe",
            navigation_view_id="vew3ukw5NP",
        ),
        SourceRegistration("sfh_budget", "sfh_budget", "sheets", "Qm6qsfHvbhUhR6tpHN8uBtlfsjf"),
        SourceRegistration(
            "sfh_contracts",
            "sfh_contracts",
            "base",
            "V58pbeYEaahd9HsGjKdu1ifgsCc",
            table_id="tblFzApsj6DGcpo0",
            navigation_view_id="vewAP59VzX",
        ),
        SourceRegistration(
            "adu_contracts",
            "adu_contracts",
            "wiki",
            "NmOjwbwJViL0SfkTMz2lqYZfgpd",
            table_id="tblVZcFpMHqpEIft",
            navigation_view_id="vewSdnM8O7",
        ),
        SourceRegistration(
            "project_master",
            "project_master",
            "wiki",
            "Bhc9wMy5iiiPZfk7C5pl0xeLgVh",
            sheet_id="7cfd0c",
        ),
        SourceRegistration(
            "vendor_master",
            "vendor_master",
            "wiki",
            "Bhc9wMy5iiiPZfk7C5pl0xeLgVh",
            sheet_id="7WJHtw",
        ),
    )
