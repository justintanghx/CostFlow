"""One fixed TAT command-settings read; offline by default, never execution.

This preparation guard is not a provider permission boundary. Live acceptance
requires the exact owner-approved grant and verified environment route first.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import stat
import sys
from pathlib import Path
from urllib.parse import urlsplit

# Load only the retained literal neighbor, including under python -I. Do not
# widen or monkeypatch its Lighthouse endpoint, action list or implementation.
_spec = importlib.util.spec_from_file_location(
    "costflow_retained_lighthouse_reader", Path(__file__).with_name("tencent_readonly.py")
)
_retained = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_retained)
ReadOnlyError = _retained.ReadOnlyError

COMMAND = "cmd-im4yg8hw"
REGION = "ap-shanghai"
ENDPOINT = "tat.tencentcloudapi.com"
ACTION = "DescribeCommands"
VERSION = "2020-10-28"
SYSTEM_CA = Path("/etc/ssl/certs/ca-certificates.crt")
TEMPLATE = Path(__file__).resolve().parents[1] / (
    "deployment/server-reference/ops.connection.template.json"
)
POLICY_HASH = "8aa5188bfdd338d3ee570c67aa31e006a8391e4805c96a54a5d41443725637e9"
BODY = (
    "exec /usr/bin/env -i LANG=C LC_ALL=C /usr/bin/timeout --signal=TERM "
    "--kill-after=2s 45s /usr/bin/python3.10 -I -S -B "
    "/usr/local/libexec/costflow/host-inventory.py"
).encode("ascii")
BODY_HASH = "5d1e40859ed3c4bef70117c0a9925b59c13a79268f8cc64de4b32c86ba3e0320"
MAX_RESPONSE_BYTES = 65536
MAX_CONTENT_BYTES = 4096
REQUEST_TIMEOUT = 25  # Connect/read timeout, not a total wall-clock deadline.
SDK_PINS = {"tencentcloud-sdk-python-common": "3.1.177", "tencentcloud-sdk-python-tat": "3.1.106"}
ENV_KEYS = ("TENCENTCLOUD_SECRET_ID", "TENCENTCLOUD_SECRET_KEY")
LOCAL_ERRORS = frozenset(
    {
        "ActionRejected",
        "ScopeRejected",
        "EndpointRejected",
        "TransportRejected",
        "RedirectRejected",
        "TLSVerificationRequired",
        "ExistingCAUnavailable",
        "SDKVersionMismatch",
        "SDKUnavailable",
        "ResponseBoundsRejected",
        "UnexpectedResponse",
        "UnexpectedCommand",
        "RequestBudgetExhausted",
        "LiveReadFlagRequired",
        "ReadActivationBlocked",
        "InvalidArguments",
        "CredentialsMissing",
    }
)
SDK_ERRORS = frozenset(
    {
        "ClientNetworkError",
        "ServerNetworkError",
        "AuthFailure",
        "AuthFailure.SecretIdNotFound",
        "AuthFailure.SignatureFailure",
        "AuthFailure.SignatureExpire",
        "UnauthorizedOperation",
        "UnauthorizedOperation.PermissionDenied",
        "Forbidden",
        "RequestLimitExceeded",
        "InternalError",
        "InvalidParameter",
        "InvalidParameterValue",
        "ResourceNotFound",
    }
)


def payload_for():
    return {"CommandIds": [COMMAND], "Limit": 1, "Offset": 0}


def validate_payload(action, payload):
    if action != ACTION:
        raise ReadOnlyError("ActionRejected")
    if (
        type(payload) is not dict
        or payload != payload_for()
        or type(payload.get("Limit")) is not int
        or type(payload.get("Offset")) is not int
    ):
        raise ReadOnlyError("ScopeRejected")


def trusted_system_ca():
    try:
        info = SYSTEM_CA.lstat()
        if stat.S_ISREG(info.st_mode) and not info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return str(SYSTEM_CA)
    except OSError:
        pass
    raise ReadOnlyError("ExistingCAUnavailable")


def guard_transport(prepared, options):
    """Check the final signed request without rendering its headers or body."""
    try:
        url = urlsplit(prepared.url)
        if (
            url.scheme != "https"
            or url.hostname != ENDPOINT
            or url.netloc not in {ENDPOINT, ENDPOINT + ":443"}
            or (url.port or 443) != 443
            or url.path not in {"", "/"}
            or url.query
            or url.fragment
            or prepared.method != "POST"
            or prepared.headers.get("Host") != ENDPOINT
        ):
            raise ReadOnlyError("EndpointRejected")
        if (
            prepared.headers.get("X-TC-Region") != REGION
            or prepared.headers.get("X-TC-Version") != VERSION
        ):
            raise ReadOnlyError("ScopeRejected")
        validate_payload(prepared.headers.get("X-TC-Action"), json.loads(prepared.body))
        if options.get("allow_redirects") is not False:
            raise ReadOnlyError("RedirectRejected")
        if type(options.get("verify")) is not str or options["verify"] != trusted_system_ca():
            raise ReadOnlyError("TLSVerificationRequired")
        if (
            options.get("stream") is not True
            or options.get("timeout") != REQUEST_TIMEOUT
            or options.get("cert") is not None
        ):
            raise ReadOnlyError("TransportRejected")
    except ReadOnlyError:
        raise
    except Exception:
        raise ReadOnlyError("TransportRejected") from None


def bound_response(response):
    """Bound decompressed bytes at the adapter, before Session/SDK consumption."""
    try:
        if 300 <= response.status_code < 400:
            raise ReadOnlyError("RedirectRejected")
        length = response.headers.get("Content-Length")
        if length is not None and (
            not length.isascii() or not length.isdecimal() or int(length) > MAX_RESPONSE_BYTES
        ):
            raise ReadOnlyError("ResponseBoundsRejected")
        data = bytearray()
        for chunk in response.iter_content(chunk_size=1024):
            if type(chunk) is not bytes or len(data) + len(chunk) > MAX_RESPONSE_BYTES:
                raise ReadOnlyError("ResponseBoundsRejected")
            data.extend(chunk)
        response._content = bytes(data)
        response._content_consumed = True
        return response
    finally:
        response.close()


def _sdk():
    try:
        for package, version in SDK_PINS.items():
            if importlib.metadata.version(package) != version:
                raise ReadOnlyError("SDKVersionMismatch")
        from tencentcloud.common.credential import Credential
        from tencentcloud.common.profile.client_profile import ClientProfile
        from tencentcloud.common.profile.http_profile import HttpProfile
        from tencentcloud.common.retry import NoopRetryer
        from tencentcloud.tat.v20201028 import models, tat_client

        return Credential, ClientProfile, HttpProfile, NoopRetryer, tat_client.TatClient, models
    except ReadOnlyError:
        raise
    except Exception:
        raise ReadOnlyError("SDKUnavailable") from None


def make_client(secret_id, secret_key):
    credential, profile_type, http_type, retry_type, client_type, _ = _sdk()
    profile = profile_type(
        httpProfile=http_type(
            protocol="https",
            endpoint=ENDPOINT,
            reqMethod="POST",
            reqTimeout=REQUEST_TIMEOUT,
            keepAlive=False,
            certification=trusted_system_ca(),
        ),
        disable_region_breaker=True,
        retryer=retry_type(),
    )
    client = client_type(credential(secret_id, secret_key), REGION, profile)
    client.request.set_debug(False)
    session = client.request.conn._session
    # Retain the SDK's already-captured existing proxy; prevent netrc discovery.
    session.trust_env = False
    original_request, original_send = session.request, session.send
    attempts = 0

    def restricted_request(*args, **kwargs):
        kwargs["allow_redirects"] = False
        kwargs["stream"] = True
        return original_request(*args, **kwargs)

    def restricted_send(prepared, **kwargs):
        nonlocal attempts
        guard_transport(prepared, kwargs)
        if attempts:
            raise ReadOnlyError("RequestBudgetExhausted")
        attempts += 1
        return original_send(prepared, **kwargs)

    def wrap_adapter(adapter):
        if adapter.max_retries.total != 0:
            raise ReadOnlyError("TransportRejected")
        original_adapter_send = adapter.send

        def bounded_send(prepared, **kwargs):
            guard_transport(prepared, {**kwargs, "allow_redirects": False})
            return bound_response(original_adapter_send(prepared, **kwargs))

        adapter.send = bounded_send

    for adapter in session.adapters.values():
        wrap_adapter(adapter)
    session.request, session.send = restricted_request, restricted_send
    return client


def require_activation():
    """Fixed operator receipt gate, not a substitute for actual CAM enforcement."""
    try:
        if TEMPLATE.stat().st_size > MAX_RESPONSE_BYTES:
            raise ValueError
        record = json.loads(TEMPLATE.read_text(encoding="utf-8"))
        proposal = record["next_permission_proposal"]
        activation = proposal["command_settings_read_activation"]
        policy = proposal["command_settings_read_only_policy"]
        actual_hash = hashlib.sha256(
            json.dumps(policy, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        if (
            record["target"]["command_id"] != COMMAND
            or record["target"]["region"] != REGION
            or record["target"]["owner_uin"] != "100049796149"
            or record["target"]["principal_id"] != "100053394717"
            or record["target"]["instance_id"] != "lhins-aj1j9uqu"
            or proposal["owner_uin"] != "100049796149"
            or proposal["principal_numeric_id"] != "100053394717"
            or proposal["command_id"] != COMMAND
            or proposal["instance_id"] != "lhins-aj1j9uqu"
            or proposal["policy_canonical_sha256"] != POLICY_HASH
            or actual_hash != POLICY_HASH
            or proposal["association_ready"] is not True
            or proposal["TAT_network_preflight"]["network_approval_received"] is not True
        ):
            raise ValueError
        for key in ("enabled", "grant_association_confirmed", "network_route_confirmed"):
            if activation[key] is not True:
                raise ValueError
        for key in ("grant_confirmation_reference", "network_confirmation_reference"):
            value = activation[key]
            if type(value) is not str or not 1 <= len(value.strip()) <= 256:
                raise ValueError
    except Exception:
        raise ReadOnlyError("ReadActivationBlocked") from None


def _match(value, expected):
    if value is None:
        return "unverified"
    return "match" if type(value) is type(expected) and value == expected else "mismatch"


def _empty_status(value, *, parameter_json=False, collection=False):
    if value is None:
        return "unverified"  # SDK does not distinguish absent from explicit null.
    if collection:
        return "empty" if type(value) is list and not value else "nonempty_or_invalid"
    if type(value) is not str or len(value) > MAX_CONTENT_BYTES:
        return "nonempty_or_invalid"
    if value == "":
        return "empty"
    if parameter_json:
        try:
            return "empty" if json.loads(value) == {} else "nonempty_or_invalid"
        except Exception:
            pass
    return "nonempty_or_invalid"


def sanitize_response(response):
    commands = response.CommandSet
    if (
        type(response.TotalCount) is not int
        or response.TotalCount != 1
        or type(commands) is not list
        or len(commands) != 1
    ):
        raise ReadOnlyError("UnexpectedResponse")
    command = commands[0]
    if command.CommandId != COMMAND:
        raise ReadOnlyError("UnexpectedCommand")
    content = command.Content
    if type(content) is not str or len(content) > ((MAX_CONTENT_BYTES + 2) // 3) * 4:
        raise ReadOnlyError("UnexpectedResponse")
    try:
        decoded = base64.b64decode(content, validate=True)
    except Exception:
        raise ReadOnlyError("UnexpectedResponse") from None
    if len(decoded) > MAX_CONTENT_BYTES:
        raise ReadOnlyError("UnexpectedResponse")
    body_matches = decoded == BODY
    statuses = {
        "CommandName": _match(command.CommandName, "costflow-host-report-v2"),
        "CommandType": _match(command.CommandType, "SHELL"),
        "Username": _match(command.Username, "root"),
        "WorkingDirectory": _match(command.WorkingDirectory, "/"),
        "Timeout": _match(command.Timeout, 50),
        "EnableParameter": _match(command.EnableParameter, False),
        "DefaultParameters": _empty_status(command.DefaultParameters, parameter_json=True),
        "DefaultParameterConfs": _empty_status(command.DefaultParameterConfs, collection=True),
        "OutputCOSBucketUrl": _empty_status(command.OutputCOSBucketUrl),
        "OutputCOSKeyPrefix": _empty_status(command.OutputCOSKeyPrefix),
    }
    return {
        "command_id": COMMAND,
        "body_matches": body_matches,
        "verified_body_sha256": BODY_HASH if body_matches else None,
        "setting_status": statuses,
        "settings_accepted": body_matches
        and all(v in {"match", "empty"} for v in statuses.values()),
    }


def safe_error(exc, secrets=()):
    code, request_id = "SanitizedClientError", None
    try:
        if isinstance(exc, ReadOnlyError):
            candidate = exc.args[0]
            if candidate in LOCAL_ERRORS:
                code = candidate
        else:
            candidate = exc.get_code()
            if candidate in SDK_ERRORS:
                code = candidate
            request_id = _retained._request_id(exc.get_request_id(), secrets)
    except Exception:
        pass
    if any(secret and secret in code for secret in secrets):
        code = "SanitizedClientError"
    return {"code": code, "RequestId": request_id}


def collect(client, models, secrets=()):
    try:
        with _retained._quiet_sdk():
            request = models.DescribeCommandsRequest()
            request.from_json_string(json.dumps(payload_for()))
            response = client.DescribeCommands(request)
            clean = sanitize_response(response)
        return {
            "result": "success",
            "action": ACTION,
            **clean,
            "RequestId": _retained._request_id(response.RequestId, secrets),
        }
    except Exception as exc:
        return {"result": "error", "action": ACTION, "error": safe_error(exc, secrets)}


def dry_run():
    return {
        "mode": "dry-run",
        "network_calls": 0,
        "credentials_accessed": False,
        "action": ACTION,
        "payload": payload_for(),
        "region": REGION,
        "endpoint": "https://" + ENDPOINT + ":443",
        "max_requests": 1,
        "tls_verification": "existing_fixed_CA_required",
        "redirects": False,
        "max_response_bytes": MAX_RESPONSE_BYTES,
        "read_activation": "disabled",
        "execution_supported": False,
    }


def live_read(*, authorized=False):
    if authorized is not True:
        raise ReadOnlyError("LiveReadFlagRequired")
    require_activation()  # Must precede SDK import and all credential value access.
    trusted_system_ca()
    with _retained._quiet_sdk():
        *_, models = _sdk()
    if not all(os.environ.get(key) for key in ENV_KEYS):
        raise ReadOnlyError("CredentialsMissing")
    secret_id, secret_key = (os.environ[key] for key in ENV_KEYS)
    secrets = (secret_id, secret_key)
    try:
        with _retained._quiet_sdk():
            client = make_client(secret_id, secret_key)
        return {"mode": "live-read", **collect(client, models, secrets)}
    except Exception as exc:
        return {"mode": "live-read", "result": "error", "error": safe_error(exc, secrets)}


def main(argv=None):
    try:
        # Two exact forms avoid argparse/gettext's locale environment reads.
        args = list(sys.argv[1:] if argv is None else argv)
        if args in (["--help"], ["-h"]):
            print(__doc__ + "\nUsage: tencent_tat_readonly.py [--live-read]")
            return 0
        if args not in ([], ["--live-read"]):
            raise ReadOnlyError("InvalidArguments")
        result = live_read(authorized=True) if args else dry_run()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(
            "error" in result
            or result.get("result") == "error"
            or result.get("settings_accepted") is False
        )
    except SystemExit as exc:
        return int(exc.code)
    except BaseException as exc:
        print(json.dumps({"error": safe_error(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
