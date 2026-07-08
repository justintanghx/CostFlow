from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from phase9_force_password_change import (  # noqa: E402
    _backup_payload,
    _forced_metadata,
    _status_summary,
    apply_targets,
    plan_targets,
)


def test_plan_targets_marks_only_users_missing_current_policy() -> None:
    users = [
        {
            "id": "u1",
            "email": "old@costflow.local",
            "user_metadata": {"username": "old"},
        },
        {
            "id": "u2",
            "email": "done@costflow.local",
            "user_metadata": {
                "username": "done",
                "force_password_change": False,
                "password_policy_version": "phase9a-strong-v1",
            },
        },
        {
            "id": "u3",
            "email": "pending@costflow.local",
            "user_metadata": {
                "username": "pending",
                "force_password_change": True,
            },
        },
    ]

    targets = plan_targets(users)

    assert [(item.username, item.reason) for item in targets] == [
        ("old", "missing_current_password_policy")
    ]
    assert targets[0].email_redacted == "o***@costflow.local"
    assert targets[0].user_ref
    assert targets[0].user_ref != "u1"


def test_plan_targets_all_users_marks_current_policy_users() -> None:
    users = [
        {
            "id": "u1",
            "email": "done@costflow.local",
            "user_metadata": {
                "username": "done",
                "force_password_change": False,
                "password_policy_version": "phase9a-strong-v1",
            },
        },
    ]

    targets = plan_targets(users, all_users=True)

    assert len(targets) == 1
    assert targets[0].reason == "all_users"


def test_forced_metadata_preserves_existing_metadata() -> None:
    user = {
        "user_metadata": {
            "username": "justin",
            "display_name": "Justin",
            "theme": "dark",
        }
    }

    updated = _forced_metadata(user)

    assert updated["username"] == "justin"
    assert updated["display_name"] == "Justin"
    assert updated["theme"] == "dark"
    assert updated["force_password_change"] is True
    assert updated["password_policy_version"] == "phase9a-strong-v1"


def test_apply_targets_updates_only_targeted_users(monkeypatch) -> None:
    calls = []

    def fake_request(method, url, *, service_key, body=None, ssl_context=None):
        calls.append(
            {
                "method": method,
                "url": url,
                "service_key": service_key,
                "body": body,
                "ssl_context": ssl_context,
            }
        )
        return 200, {"ok": True}

    monkeypatch.setattr("phase9_force_password_change._request", fake_request)
    users = [
        {
            "id": "u1",
            "email": "old@costflow.local",
            "user_metadata": {"username": "old"},
        },
        {
            "id": "u2",
            "email": "done@costflow.local",
            "user_metadata": {
                "username": "done",
                "force_password_change": False,
                "password_policy_version": "phase9a-strong-v1",
            },
        },
    ]

    results = apply_targets(
        "https://example.test",
        service_key="service",
        users=users,
        ssl_context=None,
    )

    assert [item.username for item in results] == ["old"]
    assert len(calls) == 1
    assert calls[0]["method"] == "PUT"
    assert calls[0]["url"] == "https://example.test/auth/v1/admin/users/u1"
    assert calls[0]["body"] == {
        "user_metadata": {
            "username": "old",
            "force_password_change": True,
            "password_policy_version": "phase9a-strong-v1",
        }
    }


def test_backup_payload_preserves_metadata_for_local_artifact_only() -> None:
    users = [
        {
            "id": "u1",
            "email": "old@costflow.local",
            "created_at": "2026-07-01T00:00:00Z",
            "updated_at": "2026-07-02T00:00:00Z",
            "last_sign_in_at": "2026-07-03T00:00:00Z",
            "app_metadata": {"role": "editor"},
            "user_metadata": {"username": "old", "theme": "dark"},
            "irrelevant": "not copied",
        }
    ]

    payload = _backup_payload(users)

    assert payload["purpose"] == "phase9_force_password_change_auth_metadata_backup"
    assert payload["user_count"] == 1
    assert payload["users"] == [
        {
            "id": "u1",
            "email": "old@costflow.local",
            "created_at": "2026-07-01T00:00:00Z",
            "updated_at": "2026-07-02T00:00:00Z",
            "last_sign_in_at": "2026-07-03T00:00:00Z",
            "app_metadata": {"role": "editor"},
            "user_metadata": {"username": "old", "theme": "dark"},
        }
    ]


def test_status_summary_counts_forced_and_legacy_clear_users() -> None:
    users = [
        {
            "user_metadata": {
                "force_password_change": True,
                "password_policy_version": "phase9a-strong-v1",
            }
        },
        {
            "user_metadata": {
                "force_password_change": False,
                "password_policy_version": "phase9a-strong-v1",
            }
        },
        {"user_metadata": {"force_password_change": False}},
    ]

    assert _status_summary(users) == {
        "total_users": 3,
        "force_password_change_true": 1,
        "current_password_policy_version": 2,
        "legacy_clear_without_force_change": 1,
    }
