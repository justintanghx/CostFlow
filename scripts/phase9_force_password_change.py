"""Mark legacy Supabase Auth users for mandatory Phase 9A password change.

This script intentionally changes only ``user_metadata``. It does not reset
passwords, delete users, or alter roles. Default targeting is conservative:
users already carrying the current password policy version are skipped unless
``--all-users`` is supplied.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import ssl
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if str(Path(__file__).resolve().parents[1] / "scripts") not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from phase9_auth_seed import _list_users, _request
from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env

from costflow.services.cloud import PASSWORD_POLICY_VERSION, _cloud_ssl_context

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class PasswordChangeTarget:
    user_ref: str
    email_redacted: str
    username: str
    status: str
    reason: str


def _metadata(user: dict[str, Any]) -> dict[str, Any]:
    meta = user.get("user_metadata") or {}
    return dict(meta) if isinstance(meta, dict) else {}


def _username(user: dict[str, Any]) -> str:
    meta = _metadata(user)
    raw = str(meta.get("username") or "").strip()
    if raw:
        return raw
    email = str(user.get("email") or "").strip()
    if "@" in email:
        return email.split("@", 1)[0]
    return email


def _stable_ref(value: object) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _redact_email(value: object) -> str:
    email = str(value or "").strip()
    if not email:
        return ""
    if "@" not in email:
        return f"{email[:1]}***"
    local, domain = email.split("@", 1)
    visible = local[:1] if local else ""
    return f"{visible}***@{domain}"


def _target_reason(user: dict[str, Any], *, all_users: bool = False) -> str:
    meta = _metadata(user)
    if all_users:
        return "all_users"
    if bool(meta.get("force_password_change")):
        return ""
    policy = str(meta.get("password_policy_version") or "").strip()
    if policy != PASSWORD_POLICY_VERSION:
        return "missing_current_password_policy"
    return ""


def _forced_metadata(user: dict[str, Any]) -> dict[str, Any]:
    updated = _metadata(user)
    updated["force_password_change"] = True
    updated["password_policy_version"] = PASSWORD_POLICY_VERSION
    return updated


def plan_targets(users: list[dict[str, Any]], *, all_users: bool = False) -> list[PasswordChangeTarget]:
    targets: list[PasswordChangeTarget] = []
    for user in users:
        reason = _target_reason(user, all_users=all_users)
        if not reason:
            continue
        targets.append(
            PasswordChangeTarget(
                user_ref=_stable_ref(user.get("id")),
                email_redacted=_redact_email(user.get("email")),
                username=_username(user),
                status="planned",
                reason=reason,
            )
        )
    return targets


def apply_targets(
    base_url: str,
    *,
    service_key: str,
    users: list[dict[str, Any]],
    ssl_context: ssl.SSLContext | None,
    all_users: bool = False,
) -> list[PasswordChangeTarget]:
    results: list[PasswordChangeTarget] = []
    for user in users:
        reason = _target_reason(user, all_users=all_users)
        if not reason:
            continue
        user_id = str(user.get("id") or "")
        if not user_id:
            results.append(
                PasswordChangeTarget(
                    user_ref="",
                    email_redacted=_redact_email(user.get("email")),
                    username=_username(user),
                    status="skipped_missing_user_id",
                    reason=reason,
                )
            )
            continue
        status, payload = _request(
            "PUT",
            f"{base_url}/auth/v1/admin/users/{user_id}",
            service_key=service_key,
            body={"user_metadata": _forced_metadata(user)},
            ssl_context=ssl_context,
        )
        if status not in {200, 204}:
            message = str(payload.get("message") or payload.get("error") or f"HTTP {status}")
            raise RuntimeError(f"force password change failed for {user_id}: {message}")
        results.append(
            PasswordChangeTarget(
                user_ref=_stable_ref(user_id),
                email_redacted=_redact_email(user.get("email")),
                username=_username(user),
                status="updated",
                reason=reason,
            )
        )
    return results


def _backup_payload(users: list[dict[str, Any]]) -> dict[str, Any]:
    out: list[dict[str, Any]] = []
    for user in users:
        out.append(
            {
                "id": str(user.get("id") or ""),
                "email": str(user.get("email") or ""),
                "created_at": user.get("created_at"),
                "updated_at": user.get("updated_at"),
                "last_sign_in_at": user.get("last_sign_in_at"),
                "app_metadata": user.get("app_metadata") or {},
                "user_metadata": user.get("user_metadata") or {},
            }
        )
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "purpose": "phase9_force_password_change_auth_metadata_backup",
        "user_count": len(out),
        "users": out,
    }


def _status_summary(users: list[dict[str, Any]]) -> dict[str, int]:
    total = len(users)
    forced = 0
    current_policy = 0
    legacy_clear = 0
    for user in users:
        meta = _metadata(user)
        is_forced = bool(meta.get("force_password_change"))
        has_current_policy = str(meta.get("password_policy_version") or "").strip() == PASSWORD_POLICY_VERSION
        if is_forced:
            forced += 1
        if has_current_policy:
            current_policy += 1
        if not is_forced and not has_current_policy:
            legacy_clear += 1
    return {
        "total_users": total,
        "force_password_change_true": forced,
        "current_password_policy_version": current_policy,
        "legacy_clear_without_force_change": legacy_clear,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--all-users", action="store_true")
    parser.add_argument("--backup-json-out", type=Path, default=None)
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    values = _parse_env(args.path)
    base_url = str(values.get("PHASE9_SUPABASE_URL") or "").strip().rstrip("/")
    service_key = str(values.get("PHASE9_SERVICE_ROLE_KEY") or "").strip()
    if not base_url or not service_key:
        raise RuntimeError("PHASE9_SUPABASE_URL and PHASE9_SERVICE_ROLE_KEY are required")

    context = _cloud_ssl_context()
    users = _list_users(base_url, service_key=service_key, ssl_context=context)
    if args.backup_json_out:
        args.backup_json_out.parent.mkdir(parents=True, exist_ok=True)
        args.backup_json_out.write_text(
            json.dumps(_backup_payload(users), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    if args.apply:
        results = apply_targets(
            base_url,
            service_key=service_key,
            users=users,
            ssl_context=context,
            all_users=args.all_users,
        )
        report_users = _list_users(base_url, service_key=service_key, ssl_context=context)
    else:
        results = plan_targets(users, all_users=args.all_users)
        report_users = users
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "apply" if args.apply else "dry-run",
        "password_policy_version": PASSWORD_POLICY_VERSION,
        "all_users": bool(args.all_users),
        "backup_json_out": str(args.backup_json_out) if args.backup_json_out else "",
        "status_summary": _status_summary(report_users),
        "target_count": len(results),
        "targets": [asdict(item) for item in results],
    }
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
