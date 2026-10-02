"""Bounded Lighthouse reads for the owner's preapproved Shanghai instance.

Default execution is a credential-free, network-free plan. Only --live-read
executes the three queries. This standalone ops tool does not import the app.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.metadata
import json
import logging
import os
import re
import stat
import sys
import warnings
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

INSTANCE = "lhins-aj1j9uqu"
REGION = "ap-shanghai"
ENDPOINT = "lighthouse.tencentcloudapi.com"
SDK_VERSION = "3.1.177"
ACTIONS = (
    "DescribeDockerContainers",
    "DescribeFirewallRules",
    "DescribeInstancesTrafficPackages",
)
ENV_KEYS = ("TENCENTCLOUD_SECRET_ID", "TENCENTCLOUD_SECRET_KEY")
LIMIT = 100
MAX_PAGES = 10
MAX_ITEMS = LIMIT * MAX_PAGES
SYSTEM_CA = Path("/etc/ssl/certs/ca-certificates.crt")
CONTAINER_FIELDS = (
    "ContainerId",
    "ContainerName",
    "ContainerImage",
    "Status",
    "State",
    "CreatedTime",
)
PORT_FIELDS = ("HostPort", "ContainerPort", "Ip", "Protocol")
MOUNT_FIELDS = ("HostPath", "ContainerPath")
FIREWALL_FIELDS = ("Protocol", "Port", "CidrBlock", "Ipv6CidrBlock", "Action")
TRAFFIC_FIELDS = (
    "TrafficPackageTotal",
    "TrafficUsed",
    "TrafficPackageRemaining",
    "TrafficOverflow",
    "StartTime",
    "EndTime",
    "Status",
)
COLLECTIONS = {
    ACTIONS[0]: "DockerContainerSet",
    ACTIONS[1]: "FirewallRuleSet",
    ACTIONS[2]: "InstanceTrafficPackageSet",
}
LIMITATIONS = (
    "Successful reads do not prove exclusive effective permissions or account identity.",
    "Container results do not prove complete host coverage.",
    "Firewall rules and container port mappings do not prove public reachability.",
    "Traffic figures describe the reported cycle, not final billing charges.",
)


class ReadOnlyError(Exception):
    """Only constant, nonsecret local error codes belong in this exception."""


class _Discard:
    def write(self, text):
        return len(text)

    def flush(self):
        pass


@contextlib.contextmanager
def _quiet_sdk():
    """SDK diagnostics may contain signed requests; never forward or store them."""
    previous = logging.root.manager.disable
    logging.disable(sys.maxsize)
    try:
        with contextlib.redirect_stdout(_Discard()), contextlib.redirect_stderr(_Discard()):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                yield
    finally:
        logging.disable(previous)


def _utc():
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def payload_for(action, offset=0):
    if action not in ACTIONS:
        raise ReadOnlyError("ActionRejected")
    selector = "InstanceIds" if action == ACTIONS[2] else "InstanceId"
    payload = {
        selector: [INSTANCE] if selector == "InstanceIds" else INSTANCE,
        "Limit": LIMIT,
        "Offset": offset,
    }
    validate_payload(action, payload)
    return payload


def validate_payload(action, payload):
    if action not in ACTIONS:
        raise ReadOnlyError("ActionRejected")
    selector = "InstanceIds" if action == ACTIONS[2] else "InstanceId"
    expected = [INSTANCE] if selector == "InstanceIds" else INSTANCE
    if (
        not isinstance(payload, dict)
        or set(payload) != {selector, "Limit", "Offset"}
        or payload[selector] != expected
        or type(payload["Limit"]) is not int
        or payload["Limit"] != LIMIT
        or type(payload["Offset"]) is not int
        or not 0 <= payload["Offset"] <= MAX_ITEMS - LIMIT
    ):
        raise ReadOnlyError("ScopeRejected")


def guard_transport(prepared, options):
    """Validate the final signed request without displaying its headers or body."""
    try:
        url = urlsplit(prepared.url)
        if (
            url.scheme != "https"
            or url.hostname != ENDPOINT
            or (url.port or 443) != 443
            or url.netloc not in {ENDPOINT, ENDPOINT + ":443"}
            or url.path not in {"", "/"}
            or url.query
            or url.fragment
            or prepared.method != "POST"
            or prepared.headers.get("Host") != ENDPOINT
        ):
            raise ReadOnlyError("EndpointRejected")
        if (
            prepared.headers.get("X-TC-Region") != REGION
            or prepared.headers.get("X-TC-Version") != "2020-03-24"
        ):
            raise ReadOnlyError("ScopeRejected")
        validate_payload(prepared.headers.get("X-TC-Action"), json.loads(prepared.body))
        if options.get("allow_redirects") is not False:
            raise ReadOnlyError("RedirectRejected")
        import certifi

        verify = options.get("verify")
        allowed_bundles = {certifi.where()}
        if system_ca := trusted_system_ca():
            allowed_bundles.add(system_ca)
        if verify is not True and (type(verify) is not str or verify not in allowed_bundles):
            raise ReadOnlyError("TLSVerificationRequired")
    except ReadOnlyError:
        raise
    except Exception:
        raise ReadOnlyError("TransportRejected") from None


def trusted_system_ca():
    """Use only the existing fixed system bundle, never a supplied CA path."""
    try:
        info = SYSTEM_CA.stat()
        if stat.S_ISREG(info.st_mode) and not info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return str(SYSTEM_CA)
    except OSError:
        pass
    return None  # The SDK retains its normal certifi verification when unavailable.


def _sdk():
    try:
        for package in ("tencentcloud-sdk-python-common", "tencentcloud-sdk-python-lighthouse"):
            if importlib.metadata.version(package) != SDK_VERSION:
                raise ReadOnlyError("SDKVersionMismatch")
        from tencentcloud.common.credential import Credential
        from tencentcloud.common.profile.client_profile import ClientProfile
        from tencentcloud.common.profile.http_profile import HttpProfile
        from tencentcloud.lighthouse.v20200324 import lighthouse_client, models

        return Credential, ClientProfile, HttpProfile, lighthouse_client.LighthouseClient, models
    except ReadOnlyError:
        raise
    except Exception:
        raise ReadOnlyError("SDKUnavailable") from None


def make_client(secret_id, secret_key):
    """Explicit credentials only; callers/tests provide values, never a chain."""
    credential, client_profile, http_profile, client_type, _ = _sdk()
    profile = client_profile(
        httpProfile=http_profile(
            protocol="https",
            endpoint=ENDPOINT,
            reqMethod="POST",
            reqTimeout=25,
            keepAlive=False,
            certification=trusted_system_ca(),
        ),
        disable_region_breaker=True,
    )
    client = client_type(credential(secret_id, secret_key), REGION, profile)
    client.request.set_debug(False)
    session = client.request.conn._session

    # The SDK already retained its configured HTTPS proxy in conn.proxy. Avoid
    # requests rediscovering netrc, including preparation of an unfollowed redirect.
    session.trust_env = False
    original_request, original_send = session.request, session.send

    def restricted_request(*args, **kwargs):
        kwargs["allow_redirects"] = False
        return original_request(*args, **kwargs)

    def restricted_send(prepared, **kwargs):
        guard_transport(prepared, kwargs)
        return original_send(prepared, **kwargs)

    session.request, session.send = restricted_request, restricted_send
    return client


def _pick(obj, fields):
    result = {}
    for field in fields:
        value = getattr(obj, field, None)
        if value is not None and (
            type(value) not in (str, int) or isinstance(value, str) and len(value) > 4096
        ):
            raise ReadOnlyError("UnexpectedResponse")
        result[field] = value
    return result


def _items(value):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        raise ReadOnlyError("UnexpectedResponse")
    return value


def sanitize_response(action, response):
    if action not in ACTIONS:
        raise ReadOnlyError("ActionRejected")
    collection = _items(getattr(response, COLLECTIONS[action], None))
    if action == ACTIONS[0]:
        return [
            dict(
                _pick(c, CONTAINER_FIELDS),
                PublishPortSet=[_pick(p, PORT_FIELDS) for p in _items(c.PublishPortSet)],
                VolumeSet=[_pick(v, MOUNT_FIELDS) for v in _items(c.VolumeSet)],
            )
            for c in collection
        ]
    if action == ACTIONS[1]:
        return [_pick(rule, FIREWALL_FIELDS) for rule in collection]
    clean = []
    for instance in collection:
        if instance.InstanceId != INSTANCE:
            raise ReadOnlyError("UnexpectedInstance")
        clean.extend(
            _pick(package, TRAFFIC_FIELDS) for package in _items(instance.TrafficPackageSet)
        )
        if len(clean) > MAX_ITEMS:
            raise ReadOnlyError("UnexpectedResponse")
    return clean


def redact(value, secrets):
    """Remove known credential values even if a provider echoes one in a safe field."""
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, "[REDACTED]")
        return value
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if isinstance(value, dict):
        return {key: redact(item, secrets) for key, item in value.items()}
    return value


def _request_id(value, secrets=()):
    if (
        isinstance(value, str)
        and re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value)
        and not any(secret and secret in value for secret in secrets)
    ):
        return value
    return None


def safe_error(exc, secrets=()):
    code, request_id = "SanitizedClientError", None
    if isinstance(exc, ReadOnlyError):
        code = exc.args[0]
    else:
        try:
            candidate = exc.get_code()
            prefixes = (
                "Client",
                "AuthFailure",
                "UnauthorizedOperation",
                "Forbidden",
                "AccessDenied",
                "InvalidParameter",
                "Resource",
                "FailedOperation",
                "InternalError",
                "LimitExceeded",
                "RequestLimitExceeded",
                "Unsupported",
            )
            if (
                isinstance(candidate, str)
                and re.fullmatch(r"[A-Za-z0-9_.]{1,80}", candidate)
                and candidate.startswith(prefixes)
            ):
                code = candidate
            request_id = _request_id(exc.get_request_id(), secrets)
        except Exception:
            pass
    if not isinstance(code, str) or any(secret and secret in code for secret in secrets):
        code = "SanitizedClientError"
    return {"code": code, "RequestId": request_id}


def collect(client, models, secrets=()):
    """Bound pagination and fail closed on any error; no account/endpoint fallback."""
    results, audit = {}, []
    for action in ACTIONS:
        clean, offset, expected_total = [], 0, None
        try:
            for _ in range(MAX_PAGES):
                request = getattr(models, action + "Request")()
                request.from_json_string(json.dumps(payload_for(action, offset)))
                entry = {
                    "utc": _utc(),
                    "action": action,
                    "instance": INSTANCE,
                    "Limit": LIMIT,
                    "Offset": offset,
                }
                audit.append(entry)
                with _quiet_sdk():
                    response = getattr(client, action)(request)
                entry["RequestId"] = _request_id(response.RequestId, secrets)
                count = len(_items(getattr(response, COLLECTIONS[action], None)))
                total = response.TotalCount
                if (
                    type(total) is not int
                    or not 0 <= total <= MAX_ITEMS
                    or count > LIMIT
                    or offset + count > total
                    or expected_total is not None
                    and total != expected_total
                ):
                    raise ReadOnlyError("PaginationBoundsRejected")
                expected_total = total
                clean.extend(sanitize_response(action, response))
                if len(clean) > MAX_ITEMS:
                    raise ReadOnlyError("PaginationBoundsRejected")
                offset += count
                if offset == total:
                    entry["result"] = "success"
                    break
                if count != LIMIT:
                    raise ReadOnlyError("PaginationIncomplete")
                entry["result"] = "success"
            else:
                raise ReadOnlyError("PaginationBoundsRejected")
            results[action] = {
                "result": "success",
                "reported_total": expected_total,
                "pagination_complete_for_api": True,
                "items": clean,
            }
        except Exception as exc:
            error = safe_error(exc, secrets)
            if audit and audit[-1]["action"] == action:
                audit[-1].update(result="error", error=error)
            results[action] = {
                "result": "error",
                "error": error,
                "pagination_complete_for_api": False,
            }
            break
    for action in ACTIONS:
        results.setdefault(action, {"result": "not_attempted_after_stop"})
    return redact({"api_results": results, "audit": audit}, secrets)


def dry_run():
    return {
        "mode": "dry-run",
        "network_calls": 0,
        "credentials_accessed": False,
        "instance": INSTANCE,
        "region": REGION,
        "endpoint": "https://" + ENDPOINT + ":443",
        "queries": [
            {"action": action, "initial_payload": payload_for(action)} for action in ACTIONS
        ],
        "max_pages_per_action": MAX_PAGES,
        "max_items_per_action": MAX_ITEMS,
        "limitations": LIMITATIONS,
    }


def live_read(*, authorized=False):
    if authorized is not True:
        raise ReadOnlyError("LiveReadFlagRequired")
    # Check the optional SDK before accessing values. No environment access on import/dry-run.
    with _quiet_sdk():
        _, _, _, _, models = _sdk()
    presence = {key: bool(os.environ.get(key)) for key in ENV_KEYS}
    if not all(presence.values()):
        return {
            "mode": "live-read",
            "credential_presence": presence,
            "error": {"code": "CredentialsMissing", "RequestId": None},
        }
    secret_id, secret_key = (os.environ[key] for key in ENV_KEYS)
    secrets = (secret_id, secret_key)
    try:
        with _quiet_sdk():
            client = make_client(secret_id, secret_key)
        result = collect(client, models, secrets)
        result.update(
            mode="live-read",
            credential_presence=presence,
            instance=INSTANCE,
            region=REGION,
            endpoint="https://" + ENDPOINT + ":443",
            sdk_version=SDK_VERSION,
            system_ca_fallback=trusted_system_ca(),
            limitations=LIMITATIONS,
        )
        return redact(result, secrets)
    except Exception as exc:
        return {
            "mode": "live-read",
            "credential_presence": presence,
            "error": safe_error(exc, secrets),
        }


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ReadOnlyError("InvalidArguments")


def main(argv=None):
    try:
        parser = _Parser(description=__doc__)
        parser.add_argument(
            "--live-read",
            action="store_true",
            help="Execute only the three fixed preapproved read queries.",
        )
        args = parser.parse_args(argv)
        result = live_read(authorized=True) if args.live_read else dry_run()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(
            "error" in result
            or any(item["result"] != "success" for item in result.get("api_results", {}).values())
        )
    except SystemExit as exc:
        return int(exc.code)
    except BaseException:
        print(json.dumps({"error": {"code": "SanitizedToolFailure", "RequestId": None}}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
