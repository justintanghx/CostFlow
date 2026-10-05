"""Explicit disposable real-provider session rehearsal; unresolved manifests fail closed.

The protocol component is testable with explicit contract doubles. Those tests
are NOT provider acceptance. The adapter uses cached images only; never pulls.
"""
from __future__ import annotations

import argparse
import json
import re
import secrets
import sys
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from costflow import __version__ as CLIENT_VERSION  # noqa: E402

MANIFEST = ROOT / "docs/rehearsal/real-auth-images.json"
BASE = "fd3e1b43c22283a01a2cd1c451cd15c25db88563"
CONTAINER_INVALID_TOKEN_CONTRACT = "kong_3_9_1_gotrue_2_189_0_403_bad_jwt"
TAGS = {
    "gotrue": "supabase/gotrue:v2.189.0",
    "kong": "kong/kong:3.9.1",
    "postgrest": "postgrest/postgrest:v14.12",
    "postgres": "postgres:15.8",
}
READINESS = {
    "immutable_image_readback", "postgres_auth_stack_compatibility",
    "isolated_internal_network", "owned_ephemeral_configuration",
    "loopback_only_gateway", "source_and_lock_identity",
    "real_provider_and_persistent_session_backends", "gateway_routes_and_api_keys",
    "scoped_cleanup_on_failure_and_signal",
}


class RehearsalBlocked(RuntimeError):
    """Sanitized failure: never include HTTP bodies, credentials or DSNs."""


def blockers(manifest: dict) -> list[str]:
    result = []
    if manifest.get("schema_version") != 1 or manifest.get("source_base_commit") != BASE:
        result.append("manifest_identity")
    if manifest.get("platform") != "linux/amd64":
        result.append("platform")
    images = manifest.get("images", {})
    if not isinstance(images, dict) or set(images) != set(TAGS):
        return result + ["required_images"]
    for service, tag in TAGS.items():
        image = images[service]
        if not isinstance(image, dict) or image.get("tag") != tag:
            result.append(f"{service}:owner_version")
            continue
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", str(image.get("digest", ""))):
            result.append(f"{service}:immutable_digest")
    pg = images["postgres"]
    if not isinstance(pg, dict) or pg.get("auth_stack_compatibility") != "verified":
        result.append("postgres:auth_stack_compatibility")
    readiness = manifest.get("readiness", {})
    if not isinstance(readiness, dict) or set(readiness) != READINESS:
        result.append("readiness_schema")
    else:
        result.extend(f"readiness:{name}" for name in sorted(READINESS)
                      if readiness[name] is not True)
    return result


@dataclass(frozen=True)
class SyntheticIdentity:
    username: str = field(default_factory=lambda: "rehearsal_" + uuid4().hex)
    password: str = field(default_factory=lambda: "Aa9!" + secrets.token_urlsafe(32), repr=False)
    session_id: str = field(default_factory=lambda: str(uuid4()))

    @property
    def email(self) -> str:
        return self.username + "@costflow.local"


async def protocol(client: httpx.AsyncClient, *, anon_key: str, service_key: str,
                   identity: SyntheticIdentity, read_session,
                   business_client: httpx.AsyncClient | None = None,
                   admin_client: httpx.AsyncClient | None = None,
                   invalid_token_contract: str = "gateway_401", on_active_session=None) -> dict:
    """Exercise an ephemeral stack through its caller-qualified provider gateway.

    read_session(user_id, session_id) must independently read PostgreSQL and
    return {'user_id': UUID string, 'revoked': bool}, or None. Never seed a
    session directly: heartbeat must create it through the actual REST service.
    This component performs synthetic writes but does not own/provision/clean
    infrastructure. Callers must first qualify ownership, isolation and cleanup.
    """
    if invalid_token_contract not in {"gateway_401", "native_gotrue_403_bad_jwt", CONTAINER_INVALID_TOKEN_CONTRACT}:
        raise RehearsalBlocked("protocol:invalid_token_contract")
    container_contract = invalid_token_contract == CONTAINER_INVALID_TOKEN_CONTRACT
    if on_active_session is not None and not container_contract:
        raise RehearsalBlocked("recovery:container_contract_required")
    for target in (client, business_client, admin_client):
        if target is None:
            continue
        base = target.base_url
        if (base.scheme != "http" or base.host != "127.0.0.1" or base.port is None
                or base.username or base.password or base.query or base.fragment):
            raise RehearsalBlocked("protocol:loopback_gateway_required")
    if not re.fullmatch(r"rehearsal_[0-9a-f]{32}", identity.username):
        raise RehearsalBlocked("protocol:synthetic_identity_required")
    try:
        UUID(identity.session_id)
    except (ValueError, TypeError, AttributeError):
        raise RehearsalBlocked("protocol:synthetic_session_required") from None
    checks = []

    async def session_row(stage, uid):
        try:
            return await read_session(uid, identity.session_id)
        except Exception:
            raise RehearsalBlocked(f"{stage}:sql_readback_failed") from None

    async def request(step, method, path, expected=200, code=None, list_body=False, record_check=True, **kwargs):
        if path.startswith("/business/"):
            kwargs["headers"] = {**kwargs.get("headers", {}),
                                 "X-CostFlow-Client-Version": CLIENT_VERSION}
        target, route = client, path
        if path.startswith("/business/") and business_client is not None:
            target, route = business_client, path.removeprefix("/business")
        elif path.startswith("/admin/") and admin_client is not None:
            target, route = admin_client, path.removeprefix("/admin")
        try:
            response = await target.request(method, route, follow_redirects=False, **kwargs)
        except httpx.HTTPError:
            raise RehearsalBlocked(f"{step}:transport_failure") from None
        if step == "invalid_token" and container_contract:
            # Preserve only status and a fixed error-code classification before
            # throwing, including unexpected statuses. Never retain vendor text.
            try:
                rejected = response.json()
            except ValueError:
                rejected = None
            observed = rejected.get("error_code") if isinstance(rejected, dict) else None
            safe_code = observed if isinstance(observed, str) and observed in {"bad_jwt", "no_authorization", "user_not_found",
                "session_not_found", "not_admin", "unexpected_failure", "unknown"} else "unrecognized_or_missing"
            if response.status_code != expected or observed != "bad_jwt":
                raise RehearsalBlocked(f"invalid_token:status_{response.status_code}_provider_{safe_code}")
        if response.status_code != expected:
            raise RehearsalBlocked(f"{step}:unexpected_status_{response.status_code}")
        try:
            body = response.json() if response.content else {}
        except ValueError:
            raise RehearsalBlocked(f"{step}:invalid_json") from None
        if not isinstance(body, list if list_body else dict):
            raise RehearsalBlocked(f"{step}:invalid_json_shape")
        if code is not None:
            error = body if path.startswith("/business/") else body.get("detail")
            if not isinstance(error, dict) or error.get("code") != code:
                raise RehearsalBlocked(f"{step}:unexpected_error_code")
        if record_check:
            checks.append(step)
        return body

    service = {"apikey": service_key, "Authorization": "Bearer " + service_key}
    created = await request("synthetic_user", "POST", "/auth/v1/admin/users",
                            headers=service, json={"email": identity.email,
                            "password": identity.password, "email_confirm": True,
                            "user_metadata": {"username": identity.username}})
    try:
        user_id = str(UUID(created["id"]))
    except (KeyError, ValueError, TypeError, AttributeError):
        raise RehearsalBlocked("synthetic_user:invalid_identity") from None
    await request("rejected_password", "POST", "/business/auth/login", expected=401,
                  code="login_rejected", json={"username": identity.username,
                                               "password": identity.password + "wrong"})
    login = await request("login", "POST", "/business/auth/login",
                          json={"username": identity.username, "password": identity.password})
    token = login.get("access_token")
    if not isinstance(token, str) or not token or login.get("user_id") != user_id:
        raise RehearsalBlocked("login:identity_or_token_missing")
    bearer = {"apikey": anon_key, "Authorization": "Bearer " + token}
    verified = await request("provider_token_validation", "GET", "/auth/v1/user", headers=bearer)
    if verified.get("id") != user_id:
        raise RehearsalBlocked("provider_token_validation:identity_mismatch")
    if container_contract and await session_row("invalid_token_before", user_id) is not None:
        raise RehearsalBlocked("invalid_token:unexpected_existing_session")
    invalid = await request("invalid_token", "GET", "/auth/v1/user",
                  expected=401 if invalid_token_contract == "gateway_401" else 403,
                  headers={"apikey": anon_key, "Authorization": "Bearer invalid"})
    if invalid_token_contract == "native_gotrue_403_bad_jwt" and invalid.get("error_code") != "bad_jwt":
        raise RehearsalBlocked("invalid_token:unexpected_provider_error_code")
    rejection = None
    if container_contract:
        identity_fields = {"id", "user_id", "user", "session", "access_token", "refresh_token",
                           "email", "sub", "token", "identity", "identities", "claims",
                           "session_id", "jwt", "bearer_token"}
        def identity_present(value, stage):
            pending, seen = [(value, 0)], 0
            while pending:
                item, depth = pending.pop()
                seen += 1
                if seen > 256 or depth > 8 or isinstance(item, (dict, list)) and len(item) > 256:
                    raise RehearsalBlocked(stage + ":denial_body_structure_limit")
                if isinstance(item, (dict, list)) and seen + len(pending) + len(item) > 256:
                    raise RehearsalBlocked(stage + ":denial_body_structure_limit")
                if isinstance(item, dict):
                    if identity_fields.intersection(item):
                        return True
                    pending.extend((child, depth + 1) for child in item.values())
                elif isinstance(item, list):
                    pending.extend((child, depth + 1) for child in item)
            return False
        if identity_present(invalid, "invalid_token"):
            raise RehearsalBlocked("invalid_token:status_403_provider_bad_jwt_identity_or_token_present")
        denied = await request("invalid_token_business", "GET", "/business/auth/me", expected=401,
            code="invalid_token", record_check=False, headers={"apikey": anon_key,
                "Authorization": "Bearer invalid", "X-CostFlow-Actor-Session-Id": identity.session_id})
        if identity_present(denied, "invalid_token_business"):
            raise RehearsalBlocked("invalid_token_business:identity_or_token_present")
        if await session_row("invalid_token_after", user_id) is not None:
            raise RehearsalBlocked("invalid_token:session_side_effect")
        rejection = {"contract": CONTAINER_INVALID_TOKEN_CONTRACT, "provider_status": 403,
            "provider_error_code": "bad_jwt", "business_status": 401, "business_error_code": "invalid_token",
            "identity_and_token_absent": True, "independent_session_absent_before_and_after": True}
    await request("missing_session", "GET", "/business/auth/me", expected=401,
                  code="actor_session_id_required", headers=bearer)
    actor = {**bearer, "X-CostFlow-Actor-Session-Id": identity.session_id}
    await request("unknown_session", "GET", "/business/auth/me", expected=401,
                  code="session_unknown", headers=actor)
    if await session_row("session", user_id) is not None:
        raise RehearsalBlocked("session:unexpected_existing_row")
    heartbeat = await request("heartbeat", "POST", "/admin/sessions/heartbeat",
                              headers=bearer, json={"session_id": identity.session_id,
                              "device_name": "synthetic-rehearsal",
                              "machine_id": "synthetic-" + identity.session_id,
                              "app_version": "rehearsal"})
    if (heartbeat.get("ok") is not True or heartbeat.get("active") is not True
            or heartbeat.get("user_id") != user_id):
        raise RehearsalBlocked("heartbeat:identity_mismatch")
    rest = await request("postgrest_session_readback", "GET", "/rest/v1/cloud_sessions",
                         list_body=True, headers=service, params={"select": "session_id,user_id,revoked_at",
                         "session_id": "eq." + identity.session_id, "user_id": "eq." + user_id})
    if (not isinstance(rest, list) or len(rest) != 1 or not isinstance(rest[0], dict)
            or rest[0].get("session_id") != identity.session_id
            or rest[0].get("user_id") != user_id or rest[0].get("revoked_at") is not None):
        raise RehearsalBlocked("postgrest_session_readback:row_mismatch")
    if await session_row("postgres_session_readback", user_id) != {"user_id": user_id, "revoked": False}:
        raise RehearsalBlocked("postgres_session_readback:row_mismatch")
    checks.append("postgres_session_readback")
    protected = await request("protected_api", "GET", "/business/auth/me", headers=actor)
    if protected.get("user_id") != user_id:
        raise RehearsalBlocked("protected_api:identity_mismatch")
    if on_active_session is not None:
        # Explicit synthetic recovery hook; credentials stay in memory. Resume
        # the retained logout/revocation checks only on verified loopback TLS.
        business_client, admin_client = await on_active_session(user_id, identity, token)
        for target in (business_client, admin_client):
            base = target.base_url
            if (base.scheme != "https" or base.host != "127.0.0.1" or base.port is None
                    or base.username or base.password or base.query or base.fragment):
                raise RehearsalBlocked("recovery:loopback_tls_required")
    logout = await request("logout", "POST", "/business/auth/logout", headers=actor)
    if logout.get("ok") is not True:
        raise RehearsalBlocked("logout:not_confirmed")
    if await session_row("postgres_revocation_readback", user_id) != {"user_id": user_id, "revoked": True}:
        raise RehearsalBlocked("postgres_revocation_readback:row_mismatch")
    checks.append("postgres_revocation_readback")
    await request("revoked_session", "GET", "/business/auth/me", headers=actor,
                  expected=401, code="session_revoked")
    await request("revoked_heartbeat", "POST", "/admin/sessions/heartbeat", headers=bearer,
                  expected=403, code="session_revoked", json={"session_id": identity.session_id})
    result = {"protocol_checks": checks, "real_auth_accepted": False,
              "scope": "protocol_only_requires_independent_runtime_qualification"}
    if rejection is not None:
        result["invalid_token_rejection"] = rejection
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--compatibility-probe", action="store_true")
    parser.add_argument("--diagnose-kong-startup", action="store_true")
    parser.add_argument("--synthetic-restore-tls", action="store_true")
    parser.add_argument("--synthetic-fresh-cluster", action="store_true")
    parser.add_argument("--output", type=Path)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from scripts import real_auth_stack
    args = parser.parse_args()
    if args.synthetic_fresh_cluster and (not args.run or args.compatibility_probe
            or args.diagnose_kong_startup or args.synthetic_restore_tls):
        print(json.dumps({"status": "blocked", "reason": "fresh_cluster_explicit_full_run_required"}))
        return 2
    if args.synthetic_restore_tls and (not args.run or args.compatibility_probe or args.diagnose_kong_startup):
        print(json.dumps({"status": "blocked", "reason": "recovery_explicit_full_run_required"}))
        return 2
    if args.diagnose_kong_startup and not (args.run and args.compatibility_probe):
        print(json.dumps({"status": "blocked", "reason": "startup_explicit_run_probe_required"}))
        return 2
    try:
        manifest = json.loads(args.manifest.read_text())
        pending = real_auth_stack.manifest_blockers(manifest, compatibility_probe=args.compatibility_probe)
    except (OSError, ValueError, TypeError, AttributeError):
        print(json.dumps({"status": "blocked", "reason": "invalid_manifest"}))
        return 2
    if args.run and not pending:
        if args.output is None:
            print(json.dumps({"status": "blocked", "reason": "fresh_evidence_output_required"}))
            return 2
        try:
            options = {"compatibility_probe": args.compatibility_probe}
            if args.diagnose_kong_startup:
                options["diagnose_kong_startup"] = True
            if args.synthetic_restore_tls:
                options["synthetic_restore_tls"] = True
            if args.synthetic_fresh_cluster:
                options["synthetic_fresh_cluster"] = True
            result = real_auth_stack.execute(manifest, args.output, **options)
        except Exception:
            print(json.dumps({"status": "blocked", "reason": "preflight_failed", "real_auth_accepted": False}))
            return 2
        print(json.dumps(result, indent=2))
        return 0 if result["status"] in {
            "protocol_passed", "compatibility_probe_passed", "startup_diagnostic_complete"} else 2
    print(json.dumps({"status": "blocked" if args.run else "offline_preparation",
                      "blockers": pending, "real_auth_accepted": False}, indent=2))
    return 2 if args.run else 0


if __name__ == "__main__":
    raise SystemExit(main())
