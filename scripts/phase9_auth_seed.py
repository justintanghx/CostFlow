"""Create or reset temporary Phase 9 smoke-test users in Supabase Auth."""

from __future__ import annotations

import argparse
import json
import ssl
import sys
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if str(Path(__file__).resolve().parents[1] / "scripts") not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env, _render, _strong_password

from costflow.services.cloud import _cloud_ssl_context

ROOT = Path(__file__).resolve().parents[1]

INTERNAL_EMAIL_DOMAIN = "costflow.local"


@dataclass(frozen=True)
class SeedResult:
    username: str
    email: str
    role: str
    status: str
    user_id: str = ""


def _email(username: str) -> str:
    clean = str(username or "").strip().lower()
    if "@" in clean:
        return clean
    return f"{clean}@{INTERNAL_EMAIL_DOMAIN}"


def _request(
    method: str,
    url: str,
    *,
    service_key: str,
    body: dict[str, Any] | None = None,
    ssl_context: ssl.SSLContext | None,
) -> tuple[int, dict[str, Any]]:
    headers = {
        "Authorization": f"Bearer {service_key}",
        "apikey": service_key,
        "Content-Type": "application/json",
    }
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=payload, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, context=ssl_context, timeout=20) as response:
            text = response.read().decode("utf-8", errors="replace")
            return int(response.status), json.loads(text or "{}")
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", errors="replace")
        try:
            payload_obj = json.loads(text or "{}")
        except json.JSONDecodeError:
            payload_obj = {"message": text}
        return int(exc.code), payload_obj


def _list_users(base_url: str, *, service_key: str, ssl_context: ssl.SSLContext | None) -> list[dict[str, Any]]:
    status, payload = _request(
        "GET",
        f"{base_url}/auth/v1/admin/users?page=1&per_page=1000",
        service_key=service_key,
        ssl_context=ssl_context,
    )
    if status != 200:
        raise RuntimeError(f"list users failed: HTTP {status}")
    users = payload.get("users", payload)
    return users if isinstance(users, list) else []


def _seed_user(
    base_url: str,
    *,
    service_key: str,
    username: str,
    password: str,
    role: str,
    display_name: str,
    ssl_context: ssl.SSLContext | None,
) -> SeedResult:
    email = _email(username)
    users = _list_users(base_url, service_key=service_key, ssl_context=ssl_context)
    existing = next((user for user in users if str(user.get("email") or "").lower() == email), None)
    body = {
        "email": email,
        "password": password,
        "email_confirm": True,
        "user_metadata": {
            "username": username,
            "display_name": display_name,
            "force_password_change": False,
            "password_policy_version": "phase9a-strong-v1",
        },
        "app_metadata": {
            "role": role,
            "project_ids": [],
        },
    }
    if existing:
        user_id = str(existing.get("id") or "")
        status, _payload = _request(
            "PUT",
            f"{base_url}/auth/v1/admin/users/{user_id}",
            service_key=service_key,
            body=body,
            ssl_context=ssl_context,
        )
        if status not in {200, 204}:
            raise RuntimeError(f"update user {username} failed: HTTP {status}")
        return SeedResult(username=username, email=email, role=role, status="updated", user_id=user_id)
    status, payload = _request(
        "POST",
        f"{base_url}/auth/v1/admin/users",
        service_key=service_key,
        body=body,
        ssl_context=ssl_context,
    )
    if status not in {200, 201}:
        raise RuntimeError(f"create user {username} failed: HTTP {status}")
    return SeedResult(
        username=username,
        email=email,
        role=role,
        status="created",
        user_id=str(payload.get("id") or ""),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--admin-username", default="test-admin")
    parser.add_argument("--editor-username", default="test")
    parser.add_argument("--write-env", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    values = _parse_env(args.path)
    base_url = str(values.get("PHASE9_SUPABASE_URL") or "").strip().rstrip("/")
    service_key = str(values.get("PHASE9_SERVICE_ROLE_KEY") or "").strip()
    if not base_url or not service_key:
        raise RuntimeError("PHASE9_SUPABASE_URL and PHASE9_SERVICE_ROLE_KEY are required")

    updates = {
        "PHASE9_ADMIN_USERNAME": args.admin_username,
        "PHASE9_ADMIN_RESET_PASSWORD": values.get("PHASE9_ADMIN_RESET_PASSWORD") or _strong_password(20),
        "PHASE9_TEST_EDITOR_USERNAME": args.editor_username,
        "PHASE9_TEST_EDITOR_PASSWORD": values.get("PHASE9_TEST_EDITOR_PASSWORD") or _strong_password(20),
    }
    results: list[SeedResult] = []
    if args.apply:
        context = _cloud_ssl_context()
        results.append(
            _seed_user(
                base_url,
                service_key=service_key,
                username=updates["PHASE9_ADMIN_USERNAME"],
                password=updates["PHASE9_ADMIN_RESET_PASSWORD"],
                role="admin",
                display_name="Phase 9 Admin",
                ssl_context=context,
            )
        )
        results.append(
            _seed_user(
                base_url,
                service_key=service_key,
                username=updates["PHASE9_TEST_EDITOR_USERNAME"],
                password=updates["PHASE9_TEST_EDITOR_PASSWORD"],
                role="editor",
                display_name="Phase 9 Test",
                ssl_context=context,
            )
        )
    if args.write_env:
        values.update(updates)
        args.path.write_text(_render(values), encoding="utf-8")
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "apply" if args.apply else "dry-run",
        "env_written": bool(args.write_env),
        "users": [asdict(result) for result in results],
        "planned_usernames": {
            "admin": updates["PHASE9_ADMIN_USERNAME"],
            "editor": updates["PHASE9_TEST_EDITOR_USERNAME"],
        },
    }
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
