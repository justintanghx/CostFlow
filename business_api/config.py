"""Configuration for the CostFlow business API.

The business API is the cloud authority for business writes and computed
read-model invalidation. Secrets are read from the server environment only.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import urlsplit


def _reviewed_lot_bundle_path():
    """Fixed private image data layer; no request/environment path override."""
    from pathlib import Path

    return Path("/app/deployment/reviewed_lots/manifest.json")


def _reviewed_lot_bundle_values():
    """Content consistency only. Release-owner authorization is external."""
    import json
    import re

    path = _reviewed_lot_bundle_path()
    # Reject links (including dangling links/junctions), not silently absent.
    for part in (path, *path.parents):
        if part.is_symlink() or part.is_junction():
            raise ValueError("reviewed_lot_bundle_path_invalid")
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return None
    if not path.is_file() or not 0 < size <= 16384:
        raise ValueError("reviewed_lot_bundle_manifest_invalid")

    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("reviewed_lot_bundle_manifest_invalid")
            result[key] = value
        return result

    with path.open("rb") as stream:
        raw = stream.read(16385)
    if len(raw) > 16384:
        raise ValueError("reviewed_lot_bundle_manifest_invalid")
    try:
        data = json.loads(raw, object_pairs_hook=unique_keys)
    except (ValueError, UnicodeError):
        raise ValueError("reviewed_lot_bundle_manifest_invalid") from None
    if (type(data) is not dict or set(data) != {"schema", "registry", "document"}
            or data["schema"] != "costflow.reviewed-lot-private-bundle.v1"):
        raise ValueError("reviewed_lot_bundle_manifest_invalid")
    values = []
    for key in ("registry", "document"):
        entry = data[key]
        if type(entry) is not dict or set(entry) != {"basename", "sha256"}:
            raise ValueError("reviewed_lot_bundle_manifest_invalid")
        name, pin = entry["basename"], entry["sha256"]
        if (type(name) is not str or len(name) > 128
                or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name) is None
                or name in {".", "..", "manifest.json"}
                or type(pin) is not str or re.fullmatch("[a-f0-9]{64}", pin) is None):
            raise ValueError("reviewed_lot_bundle_manifest_invalid")
        item = path.parent / name
        if (item.is_symlink() or item.is_junction() or not item.is_file()
                or item.resolve().parent != path.parent.resolve()):
            raise ValueError("reviewed_lot_bundle_path_invalid")
        values.extend((str(item.resolve()), pin))
    if values[0] == values[2]:
        raise ValueError("reviewed_lot_bundle_path_invalid")
    return tuple(values)


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _int(name: str, default: int) -> int:
    raw = _env(name, str(default))
    try:
        return int(raw)
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    raw = _env(name, "1" if default else "0").lower()
    return raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    api_version: str = "0.1.0"
    min_client_version: str = "2.2.1"
    service_name: str = "costflow-business-api"
    supabase_url: str = "http://kong:8000"
    supabase_anon_key: str = ""
    gotrue_internal_url: str = ""
    source_identity_read_url: str = ""
    source_identity_read_token_file: str = ""
    reviewed_lot_registry_path: str = ""
    reviewed_lot_registry_sha256: str = ""
    reviewed_lot_document_path: str = ""
    reviewed_lot_document_sha256: str = ""
    sfh_identity_read_url: str = ""
    sfh_identity_peer_origin: str = ""
    sfh_identity_read_token_file: str = ""
    sfh_identity_actor_id: str = ""
    business_db_dsn: str = ""
    business_read_db_path: str = ""
    internal_email_domain: str = "costflow.local"
    verify_tls: bool = True
    request_timeout_seconds: int = 10
    postgres_read_pool_min_size: int = 1
    postgres_read_pool_max_size: int = 8
    postgres_read_pool_timeout_seconds: int = 5
    postgres_async_pool_min_size: int = 1
    postgres_async_pool_max_size: int = 8
    postgres_async_pool_timeout_seconds: int = 5
    diagnostics_retention_days: int = 180
    audit_retention_days: int = 3650
    max_worker_count: int = 2
    max_inline_compute_ms: int = 1500
    default_queue_timeout_seconds: int = 30
    enable_docs: bool = False
    max_request_body_bytes: int = 1024 * 1024
    login_lockout_enabled: bool = True
    login_failure_limit: int = 5
    login_lockout_seconds: int = 15 * 60
    login_lockout_escalation_seconds: int = 60 * 60
    login_lockout_escalation_after_locks: int = 2
    login_failure_window_seconds: int = 15 * 60
    active_session_enforcement_enabled: bool = True
    lark_login_enabled: bool = False
    lark_refresh_generations_enabled: bool = False
    runtime_environment: str = "development"
    trusted_proxy_ips: tuple[str, ...] = ()
    features: tuple[str, ...] = field(
        default_factory=lambda: (
            "cloud_authoritative_writes",
            "read_only_offline_clients",
            "revision_conflict_guard",
            "impact_manifest",
            "operation_diagnostics",
        )
    )

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            api_version=_env("BUSINESS_API_VERSION", cls.api_version),
            min_client_version=_env("MIN_CLIENT_VERSION", cls.min_client_version),
            service_name=_env("BUSINESS_API_SERVICE_NAME", cls.service_name),
            supabase_url=_env("SUPABASE_URL", cls.supabase_url).rstrip("/"),
            supabase_anon_key=_env("SUPABASE_ANON_KEY", cls.supabase_anon_key),
            gotrue_internal_url=_env("BUSINESS_API_GOTRUE_INTERNAL_URL", cls.gotrue_internal_url),
            source_identity_read_url=_env("BUSINESS_API_SOURCE_IDENTITY_READ_URL", cls.source_identity_read_url),
            source_identity_read_token_file=_env("BUSINESS_API_SOURCE_IDENTITY_READ_TOKEN_FILE", cls.source_identity_read_token_file),
            reviewed_lot_registry_path=_env("BUSINESS_API_REVIEWED_LOT_REGISTRY_PATH"),
            reviewed_lot_registry_sha256=_env("BUSINESS_API_REVIEWED_LOT_REGISTRY_SHA256"),
            reviewed_lot_document_path=_env("BUSINESS_API_REVIEWED_LOT_DOCUMENT_PATH"),
            reviewed_lot_document_sha256=_env("BUSINESS_API_REVIEWED_LOT_DOCUMENT_SHA256"),
            sfh_identity_read_url=_env("BUSINESS_API_SFH_IDENTITY_READ_URL"),
            sfh_identity_peer_origin=_env("BUSINESS_API_SFH_IDENTITY_PEER_ORIGIN"),
            sfh_identity_read_token_file=_env("BUSINESS_API_SFH_IDENTITY_READ_TOKEN_FILE"),
            sfh_identity_actor_id=_env("BUSINESS_API_SFH_IDENTITY_ACTOR_ID"),
            business_db_dsn=_env("BUSINESS_DB_DSN", cls.business_db_dsn),
            business_read_db_path=_env("BUSINESS_READ_DB_PATH", cls.business_read_db_path),
            internal_email_domain=_env("INTERNAL_EMAIL_DOMAIN", cls.internal_email_domain),
            verify_tls=_bool("VERIFY_TLS", cls.verify_tls),
            request_timeout_seconds=_int("REQUEST_TIMEOUT_SECONDS", cls.request_timeout_seconds),
            postgres_read_pool_min_size=max(
                1,
                _int(
                    "BUSINESS_API_POSTGRES_READ_POOL_MIN_SIZE",
                    cls.postgres_read_pool_min_size,
                ),
            ),
            postgres_read_pool_max_size=max(
                1,
                _int(
                    "BUSINESS_API_POSTGRES_READ_POOL_MAX_SIZE",
                    cls.postgres_read_pool_max_size,
                ),
            ),
            postgres_read_pool_timeout_seconds=max(
                1,
                _int(
                    "BUSINESS_API_POSTGRES_READ_POOL_TIMEOUT_SECONDS",
                    cls.postgres_read_pool_timeout_seconds,
                ),
            ),
            postgres_async_pool_min_size=max(
                1,
                _int(
                    "BUSINESS_API_POSTGRES_ASYNC_POOL_MIN_SIZE",
                    cls.postgres_async_pool_min_size,
                ),
            ),
            postgres_async_pool_max_size=max(
                1,
                _int(
                    "BUSINESS_API_POSTGRES_ASYNC_POOL_MAX_SIZE",
                    cls.postgres_async_pool_max_size,
                ),
            ),
            postgres_async_pool_timeout_seconds=max(
                1,
                _int(
                    "BUSINESS_API_POSTGRES_ASYNC_POOL_TIMEOUT_SECONDS",
                    cls.postgres_async_pool_timeout_seconds,
                ),
            ),
            diagnostics_retention_days=_int(
                "DIAGNOSTICS_RETENTION_DAYS", cls.diagnostics_retention_days
            ),
            audit_retention_days=_int("AUDIT_RETENTION_DAYS", cls.audit_retention_days),
            max_worker_count=max(1, _int("MAX_WORKER_COUNT", cls.max_worker_count)),
            max_inline_compute_ms=max(
                100, _int("MAX_INLINE_COMPUTE_MS", cls.max_inline_compute_ms)
            ),
            default_queue_timeout_seconds=max(
                1, _int("DEFAULT_QUEUE_TIMEOUT_SECONDS", cls.default_queue_timeout_seconds)
            ),
            enable_docs=_bool("BUSINESS_API_ENABLE_DOCS", cls.enable_docs),
            max_request_body_bytes=max(
                1024, _int("BUSINESS_API_MAX_REQUEST_BODY_BYTES", cls.max_request_body_bytes)
            ),
            login_lockout_enabled=_bool(
                "BUSINESS_API_LOGIN_LOCKOUT_ENABLED", cls.login_lockout_enabled
            ),
            login_failure_limit=max(
                1, _int("BUSINESS_API_LOGIN_FAILURE_LIMIT", cls.login_failure_limit)
            ),
            login_lockout_seconds=max(
                1, _int("BUSINESS_API_LOGIN_LOCKOUT_SECONDS", cls.login_lockout_seconds)
            ),
            login_lockout_escalation_seconds=max(
                1,
                _int(
                    "BUSINESS_API_LOGIN_LOCKOUT_ESCALATION_SECONDS",
                    cls.login_lockout_escalation_seconds,
                ),
            ),
            login_lockout_escalation_after_locks=max(
                1,
                _int(
                    "BUSINESS_API_LOGIN_LOCKOUT_ESCALATION_AFTER_LOCKS",
                    cls.login_lockout_escalation_after_locks,
                ),
            ),
            login_failure_window_seconds=max(
                1,
                _int(
                    "BUSINESS_API_LOGIN_FAILURE_WINDOW_SECONDS",
                    cls.login_failure_window_seconds,
                ),
            ),
            active_session_enforcement_enabled=_bool(
                "BUSINESS_API_ACTIVE_SESSION_ENFORCEMENT_ENABLED",
                cls.active_session_enforcement_enabled,
            ),
            lark_login_enabled=_bool("BUSINESS_API_LARK_LOGIN_ENABLED", cls.lark_login_enabled),
            lark_refresh_generations_enabled=_bool("BUSINESS_API_LARK_REFRESH_GENERATIONS_ENABLED",
                                                  cls.lark_refresh_generations_enabled),
            runtime_environment=_env("BUSINESS_API_ENVIRONMENT", cls.runtime_environment).lower(),
            trusted_proxy_ips=tuple(
                item.strip()
                for item in _env("BUSINESS_API_TRUSTED_PROXY_IPS").split(",")
                if item.strip()
            ),
        )

    def reviewed_lot_registry(self):
        """Pinned server deployment inputs, never request-supplied authorization.

        The release owner independently reviews hashes and installs files
        read-only. This does not grant a user permission to confirm imports.
        """
        import re
        from pathlib import Path

        values = (self.reviewed_lot_registry_path, self.reviewed_lot_registry_sha256,
                  self.reviewed_lot_document_path, self.reviewed_lot_document_sha256)
        bundle = _reviewed_lot_bundle_values()
        if bundle is not None:
            if any(values):
                raise ValueError("reviewed_lot_deployment_bundle_conflict")
            values = bundle
        if not any(values):
            return None
        if not all(type(value) is str and value and value == value.strip() for value in values):
            raise ValueError("reviewed_lot_deployment_configuration_incomplete")
        if any(re.fullmatch("[a-f0-9]{64}", value) is None for value in (values[1], values[3])):
            raise ValueError("reviewed_lot_deployment_digest_invalid")
        registry_path, document_path = Path(values[0]), Path(values[2])
        if (not registry_path.is_absolute() or not document_path.is_absolute()
                or not registry_path.is_file() or not document_path.is_file()
                or registry_path.resolve() == document_path.resolve()):
            raise ValueError("reviewed_lot_deployment_files_invalid")
        from costflow.services.reviewed_contract_lots import ReviewedLotRegistry

        registry = ReviewedLotRegistry(registry_path, values[1], document_path, values[3])
        registry.read()
        return registry

    @property
    def is_production(self) -> bool:
        return self.runtime_environment == "production"

    @property
    def gotrue_url(self) -> str:
        # Explicit deployment configuration only, never a request-supplied URL.
        # Direct GoTrue routing keeps online identity checks available while the
        # public gateway is drained; it does not bypass authentication.
        if self.gotrue_internal_url:
            value = self.gotrue_internal_url
            try:
                parsed = urlsplit(value)
                port = parsed.port
            except ValueError:
                raise ValueError("Invalid internal GoTrue origin") from None
            if (value != value.strip() or any(c.isspace() for c in value)
                    or parsed.scheme not in {"http", "https"} or not parsed.hostname
                    or parsed.username is not None or parsed.password is not None
                    or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
                    or "?" in value or "#" in value or port == 0):
                raise ValueError("Invalid internal GoTrue origin")
            return value.rstrip("/")
        return f"{self.supabase_url.rstrip('/')}/auth/v1"
