"""Synthetic bounded-client contracts. No real keys, network or server execution."""

import importlib
import io
import json
import logging
import socket
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from scripts import tencent_readonly as tool

REQUEST_ID = "00000000-0000-0000-0000-000000000001"
SYNTHETIC_ID = "SYNTHETIC_ID_NEVER_OWNER"
SYNTHETIC_KEY = "SYNTHETIC_KEY_NEVER_OWNER"

try:
    SDK_AVAILABLE = all(
        importlib.metadata.version(package) == tool.SDK_VERSION
        for package in ("tencentcloud-sdk-python-common", "tencentcloud-sdk-python-lighthouse")
    )
except importlib.metadata.PackageNotFoundError:
    SDK_AVAILABLE = False


class SyntheticRequest:
    """Only the JSON interface used by mock pagination; no SDK/signing claim."""

    def from_json_string(self, value):
        self.payload = json.loads(value)

    def to_json_string(self):
        return json.dumps(self.payload)


def container(index=0, **changes):
    values = {key: None for key in tool.CONTAINER_FIELDS}
    values.update(
        ContainerId=f"synthetic-{index}",
        ContainerName=f"fixture-{index}",
        ContainerImage="fixture/image:1",
        Status="running",
        State="running",
        Command="OMIT_COMMAND",
        Env={"password": "OMIT_ENV"},
        Unknown="OMIT_UNKNOWN",
        PublishPortSet=[
            SimpleNamespace(
                HostPort=8000,
                ContainerPort=8080,
                Ip="127.0.0.1",
                Protocol="tcp",
                Unknown="OMIT_PORT",
            )
        ],
        VolumeSet=[
            SimpleNamespace(HostPath="/fixture", ContainerPath="/app", Unknown="OMIT_VOLUME")
        ],
    )
    values.update(changes)
    return SimpleNamespace(**values)


def response(action, items=None, total=None):
    items = [] if items is None else items
    return SimpleNamespace(
        RequestId=REQUEST_ID,
        TotalCount=len(items) if total is None else total,
        **{tool.COLLECTIONS[action]: items},
    )


class SequenceClient:
    def __init__(self, sequences):
        self.sequences = {action: iter(items) for action, items in sequences.items()}
        self.calls = []

    def __getattr__(self, action):
        def call(request):
            self.calls.append((action, json.loads(request.to_json_string())))
            value = next(self.sequences[action]) if action in self.sequences else response(action)
            if isinstance(value, Exception):
                raise value
            return value

        return call


class PoisonEnvironment(dict):
    def get(self, key, default=None):
        if key in tool.ENV_KEYS:
            raise AssertionError("credentials accessed offline")
        return super().get(key, default)

    def __getitem__(self, key):
        if key in tool.ENV_KEYS:
            raise AssertionError("credentials accessed offline")
        return super().__getitem__(key)


class SyntheticSDKError(Exception):
    def __init__(self, code="ClientNetworkError", request_id=REQUEST_ID):
        self.code, self.request_id = code, request_id

    def get_code(self):
        return self.code

    def get_request_id(self):
        return self.request_id

    def __str__(self):
        raise AssertionError("exception message must never be inspected")


class ReadOnlyContracts(unittest.TestCase):
    def setUp(self):
        self.network_tripwire = patch.object(
            socket.socket, "connect", side_effect=AssertionError("network forbidden")
        )
        self.network_tripwire.start()
        self.addCleanup(self.network_tripwire.stop)
        self.models = SimpleNamespace(
            **{action + "Request": SyntheticRequest for action in tool.ACTIONS}
        )

    def prepared(self, action=tool.ACTIONS[0], **changes):
        import requests

        request = requests.Request(
            "POST",
            "https://" + tool.ENDPOINT,
            headers={
                "Host": tool.ENDPOINT,
                "X-TC-Action": action,
                "X-TC-Region": tool.REGION,
                "X-TC-Version": "2020-03-24",
            },
            data=json.dumps(tool.payload_for(action)),
        ).prepare()
        for name, value in changes.items():
            setattr(request, name, value)
        return request

    def test_import_and_default_plan_do_not_access_environment_or_sdk(self):
        with patch.object(tool.os, "environ", PoisonEnvironment()):
            importlib.reload(tool)
            with patch.object(tool, "_sdk", side_effect=AssertionError("SDK not needed")):
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(tool.main([]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["mode"], "dry-run")
        self.assertEqual(result["network_calls"], 0)
        self.assertFalse(result["credentials_accessed"])
        self.assertEqual([q["action"] for q in result["queries"]], list(tool.ACTIONS))

    def test_live_requires_explicit_flag_before_environment_or_sdk_access(self):
        with (
            patch.object(tool.os, "environ", PoisonEnvironment()),
            patch.object(tool, "_sdk", side_effect=AssertionError("SDK must not load")),
        ):
            with self.assertRaises(tool.ReadOnlyError):
                tool.live_read()

    def test_invalid_cli_arguments_never_echo_values(self):
        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            self.assertEqual(tool.main(["--endpoint", SYNTHETIC_KEY]), 1)
        self.assertNotIn(SYNTHETIC_KEY, output.getvalue() + error.getvalue())
        self.assertEqual(json.loads(output.getvalue())["error"]["RequestId"], None)

    def test_wrong_actions_rejected_before_request(self):
        for action in ("DeleteInstances", "DescribeInstances", "DescribeDockerContainers ", None):
            with self.subTest(action=action), self.assertRaises(tool.ReadOnlyError):
                tool.payload_for(action)

    def test_wrong_targets_extra_parameters_and_bounds_rejected(self):
        variants = [
            dict(InstanceId="lhins-other"),
            dict(InstanceIds=[tool.INSTANCE, "other"]),
            dict(Filters=[]),
            dict(Limit=20),
            dict(Limit=True),
            dict(Offset=-1),
            dict(Offset=True),
            dict(Offset=tool.MAX_ITEMS),
        ]
        for change in variants:
            with self.subTest(change=change), self.assertRaises(tool.ReadOnlyError):
                tool.validate_payload(
                    tool.ACTIONS[0], {**tool.payload_for(tool.ACTIONS[0]), **change}
                )
        with self.assertRaises(tool.ReadOnlyError):
            tool.validate_payload(tool.ACTIONS[2], {"InstanceIds": [], "Limit": 100, "Offset": 0})

    def test_wrong_endpoint_method_host_region_and_api_version_rejected(self):
        urls = [
            "http://" + tool.ENDPOINT,
            "https://other.invalid",
            "https://" + tool.ENDPOINT + ":444",
            "https://user@" + tool.ENDPOINT,
            "https://" + tool.ENDPOINT + "/extra",
            "https://" + tool.ENDPOINT + "?x=1",
            "https://" + tool.ENDPOINT + "#fragment",
        ]
        options = {"verify": True, "allow_redirects": False}
        for url in urls:
            with self.subTest(url=url), self.assertRaises(tool.ReadOnlyError):
                tool.guard_transport(self.prepared(url=url), options)
        for header, value in [
            ("Host", "other.invalid"),
            ("X-TC-Action", "DeleteInstances"),
            ("X-TC-Region", "ap-guangzhou"),
            ("X-TC-Version", "wrong"),
        ]:
            prepared = self.prepared()
            prepared.headers[header] = value
            with self.subTest(header=header), self.assertRaises(tool.ReadOnlyError):
                tool.guard_transport(prepared, options)
        with self.assertRaises(tool.ReadOnlyError):
            tool.guard_transport(self.prepared(method="GET"), options)

    def test_final_transport_body_cannot_broaden_target_or_limit(self):
        for action in tool.ACTIONS:
            prepared = self.prepared(action)
            prepared.body = json.dumps({**tool.payload_for(action), "Limit": 101})
            with self.subTest(action=action), self.assertRaises(tool.ReadOnlyError):
                tool.guard_transport(prepared, {"verify": True, "allow_redirects": False})

    def test_redirects_and_disabled_tls_rejected(self):
        for options in [
            {"verify": True},
            {"verify": True, "allow_redirects": True},
            {"verify": False, "allow_redirects": False},
        ]:
            with self.subTest(options=options), self.assertRaises(tool.ReadOnlyError):
                tool.guard_transport(self.prepared(), options)

    def test_custom_ca_overrides_rejected_at_final_transport(self):
        import certifi

        for verify in ["/tmp/untrusted-ca.pem", 1, {}, ""]:
            with self.subTest(verify=verify), self.assertRaises(tool.ReadOnlyError):
                tool.guard_transport(self.prepared(), {"verify": verify, "allow_redirects": False})
        tool.guard_transport(self.prepared(), {"verify": certifi.where(), "allow_redirects": False})

    def test_system_ca_only_fixed_regular_nonwritable_file(self):
        import stat

        with patch.object(
            tool.SYSTEM_CA.__class__,
            "stat",
            return_value=SimpleNamespace(st_mode=stat.S_IFREG | 0o644),
        ):
            self.assertEqual(tool.trusted_system_ca(), "/etc/ssl/certs/ca-certificates.crt")
        for mode in [stat.S_IFDIR | 0o755, stat.S_IFREG | 0o666]:
            with patch.object(
                tool.SYSTEM_CA.__class__, "stat", return_value=SimpleNamespace(st_mode=mode)
            ):
                self.assertIsNone(tool.trusted_system_ca())
        with patch.object(tool.SYSTEM_CA.__class__, "stat", side_effect=FileNotFoundError):
            self.assertIsNone(tool.trusted_system_ca())

    def test_nested_allowlists_exclude_commands_env_and_unknowns(self):
        clean = tool.sanitize_response(tool.ACTIONS[0], response(tool.ACTIONS[0], [container()]))
        self.assertEqual(
            set(clean[0]), set(tool.CONTAINER_FIELDS + ("PublishPortSet", "VolumeSet"))
        )
        self.assertEqual(set(clean[0]["PublishPortSet"][0]), set(tool.PORT_FIELDS))
        self.assertEqual(set(clean[0]["VolumeSet"][0]), set(tool.MOUNT_FIELDS))
        self.assertNotIn("OMIT_", json.dumps(clean))

    def test_firewall_and_traffic_only_allowed_fields(self):
        rule = SimpleNamespace(
            **dict.fromkeys(tool.FIREWALL_FIELDS, "fixture"),
            FirewallRuleDescription="OMIT_REMARK",
            Unknown="OMIT_UNKNOWN",
        )
        clean = tool.sanitize_response(tool.ACTIONS[1], response(tool.ACTIONS[1], [rule]))
        self.assertEqual(set(clean[0]), set(tool.FIREWALL_FIELDS))
        package = SimpleNamespace(
            **dict.fromkeys(tool.TRAFFIC_FIELDS, None),
            TrafficPackageId="OMIT_ID",
            Unknown="OMIT_UNKNOWN",
        )
        instance = SimpleNamespace(InstanceId=tool.INSTANCE, TrafficPackageSet=[package])
        clean = tool.sanitize_response(tool.ACTIONS[2], response(tool.ACTIONS[2], [instance]))
        self.assertEqual(set(clean[0]), set(tool.TRAFFIC_FIELDS))
        self.assertNotIn("OMIT_", json.dumps(clean))
        instance.InstanceId = "other"
        with self.assertRaises(tool.ReadOnlyError):
            tool.sanitize_response(tool.ACTIONS[2], response(tool.ACTIONS[2], [instance]))

    def test_non_scalar_and_oversized_allowlisted_values_rejected(self):
        for value in [{"password": SYNTHETIC_KEY}, "x" * 4097]:
            with (
                self.subTest(value_type=type(value).__name__),
                self.assertRaises(tool.ReadOnlyError),
            ):
                tool.sanitize_response(
                    tool.ACTIONS[0], response(tool.ACTIONS[0], [container(Status=value)])
                )

    def test_error_redaction_never_inspects_exception_message(self):
        error = tool.safe_error(SyntheticSDKError(), (SYNTHETIC_ID, SYNTHETIC_KEY))
        self.assertEqual(error, {"code": "ClientNetworkError", "RequestId": REQUEST_ID})
        for code in [SYNTHETIC_KEY, "Client" + SYNTHETIC_KEY, "Authorization: secret"]:
            with self.subTest(code=code):
                result = tool.safe_error(
                    SyntheticSDKError(code, SYNTHETIC_ID), (SYNTHETIC_ID, SYNTHETIC_KEY)
                )
                self.assertEqual(result, {"code": "SanitizedClientError", "RequestId": None})
        self.assertEqual(
            tool.safe_error(RuntimeError(SYNTHETIC_KEY)),
            {"code": "SanitizedClientError", "RequestId": None},
        )

    def test_permission_and_transport_errors_stop_remaining_queries(self):
        for code in ["UnauthorizedOperation", "AuthFailure.SecretIdNotFound", "ClientNetworkError"]:
            client = SequenceClient({tool.ACTIONS[0]: [SyntheticSDKError(code)]})
            with self.subTest(code=code):
                result = tool.collect(client, self.models)
                self.assertEqual(len(client.calls), 1)
                self.assertEqual(
                    result["api_results"][tool.ACTIONS[1]]["result"], "not_attempted_after_stop"
                )
                self.assertEqual(result["api_results"][tool.ACTIONS[0]]["error"]["code"], code)

    def test_pagination_offsets_and_completion(self):
        first = [container(i) for i in range(100)]
        client = SequenceClient(
            {
                tool.ACTIONS[0]: [
                    response(tool.ACTIONS[0], first, 101),
                    response(tool.ACTIONS[0], [container(100)], 101),
                ]
            }
        )
        result = tool.collect(client, self.models)
        self.assertEqual([call[1]["Offset"] for call in client.calls[:2]], [0, 100])
        self.assertEqual(len(result["api_results"][tool.ACTIONS[0]]["items"]), 101)
        self.assertTrue(all(item["result"] == "success" for item in result["api_results"].values()))

    def test_pagination_maximum_is_finite(self):
        pages = [
            response(tool.ACTIONS[0], [container(page * 100 + i) for i in range(100)], 1000)
            for page in range(10)
        ]
        client = SequenceClient({tool.ACTIONS[0]: pages})
        result = tool.collect(client, self.models)
        self.assertEqual(len(client.calls), 12)
        self.assertEqual(client.calls[9][1]["Offset"], 900)
        self.assertEqual(len(result["api_results"][tool.ACTIONS[0]]["items"]), 1000)

    def test_invalid_totals_empty_incomplete_and_oversized_pages_stop(self):
        pages = [
            response(tool.ACTIONS[0], [], 1),
            response(tool.ACTIONS[0], [], -1),
            response(tool.ACTIONS[0], [], True),
            response(tool.ACTIONS[0], [], 1001),
            response(tool.ACTIONS[0], [container()], 2),
            response(tool.ACTIONS[0], [container(i) for i in range(101)], 101),
            response(tool.ACTIONS[0], [container()], 0),
        ]
        for page in pages:
            with self.subTest(total=page.TotalCount):
                client = SequenceClient({tool.ACTIONS[0]: [page]})
                result = tool.collect(client, self.models)
                self.assertEqual(len(client.calls), 1)
                self.assertEqual(result["api_results"][tool.ACTIONS[0]]["result"], "error")
                self.assertNotIn("items", result["api_results"][tool.ACTIONS[0]])

    def test_changing_totals_and_page_budget_exhaustion_fail_closed(self):
        page = [container(i) for i in range(100)]
        client = SequenceClient(
            {
                tool.ACTIONS[0]: [
                    response(tool.ACTIONS[0], page, 200),
                    response(tool.ACTIONS[0], page, 201),
                ]
            }
        )
        self.assertEqual(
            tool.collect(client, self.models)["api_results"][tool.ACTIONS[0]]["error"]["code"],
            "PaginationBoundsRejected",
        )
        client = SequenceClient({tool.ACTIONS[0]: [response(tool.ACTIONS[0], page, 200)]})
        with patch.object(tool, "MAX_PAGES", 1):
            result = tool.collect(client, self.models)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(
            result["api_results"][tool.ACTIONS[0]]["error"]["code"], "PaginationBoundsRejected"
        )

    def test_live_synthetic_credentials_explicit_and_echoes_redacted(self):
        client = SequenceClient(
            {tool.ACTIONS[0]: [response(tool.ACTIONS[0], [container(Status=SYNTHETIC_KEY)])]}
        )
        with (
            patch.dict(
                tool.os.environ,
                dict(zip(tool.ENV_KEYS, [SYNTHETIC_ID, SYNTHETIC_KEY], strict=True)),
                clear=True,
            ),
            patch.object(tool, "make_client", return_value=client) as factory,
            patch.object(tool, "_sdk", return_value=(None, None, None, None, self.models)),
        ):
            result = tool.live_read(authorized=True)
        factory.assert_called_once_with(SYNTHETIC_ID, SYNTHETIC_KEY)
        self.assertNotIn(SYNTHETIC_KEY, json.dumps(result))
        self.assertEqual(result["api_results"][tool.ACTIONS[0]]["items"][0]["Status"], "[REDACTED]")

    def test_missing_credentials_and_wrong_sdk_fail_before_client_creation(self):
        with (
            patch.dict(tool.os.environ, {}, clear=True),
            patch.object(tool, "make_client") as factory,
            patch.object(tool, "_sdk", return_value=(None, None, None, None, self.models)),
        ):
            result = tool.live_read(authorized=True)
        factory.assert_not_called()
        self.assertEqual(result["error"]["code"], "CredentialsMissing")
        with (
            patch.object(tool.importlib.metadata, "version", return_value="0.0.0"),
            patch.object(tool.os, "environ", PoisonEnvironment()),
        ):
            with self.assertRaises(tool.ReadOnlyError):
                tool.live_read(authorized=True)

    def test_missing_optional_sdk_fails_before_credential_access(self):
        with (
            patch.object(
                tool.importlib.metadata,
                "version",
                side_effect=importlib.metadata.PackageNotFoundError("synthetic-missing-sdk"),
            ),
            patch.object(tool.os, "environ", PoisonEnvironment()),
        ):
            with self.assertRaisesRegex(tool.ReadOnlyError, "^SDKUnavailable$"):
                tool.live_read(authorized=True)

    def test_sdk_noise_and_exception_headers_never_reach_output(self):
        class NoisyClient:
            def DescribeDockerContainers(self, request):
                print(SYNTHETIC_KEY)
                print("Authorization: " + SYNTHETIC_ID, file=tool.sys.stderr)
                logging.getLogger("tencentcloud").critical(SYNTHETIC_KEY)
                raise SyntheticSDKError()

        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            result = tool.collect(NoisyClient(), self.models, (SYNTHETIC_ID, SYNTHETIC_KEY))
        self.assertEqual(output.getvalue() + error.getvalue(), "")
        self.assertNotIn(SYNTHETIC_KEY, json.dumps(result))

    @unittest.skipUnless(SDK_AVAILABLE, "optional pinned Tencent SDK not installed")
    def test_three_official_sdk_mock_requests_sign_deserialize_and_sanitize(self):
        import requests

        self.models = tool._sdk()[-1]
        observed = []

        def fake_send(session, prepared, **options):
            tool.guard_transport(prepared, options)
            observed.append(prepared.headers["X-TC-Action"])
            self.assertTrue(prepared.headers["Authorization"].startswith("TC3-HMAC-SHA256"))
            self.assertTrue(options["verify"])
            body = {
                "RequestId": REQUEST_ID,
                "TotalCount": 0,
                tool.COLLECTIONS[prepared.headers["X-TC-Action"]]: [],
            }
            if observed[-1] == tool.ACTIONS[0]:
                body.update(
                    TotalCount=1,
                    DockerContainerSet=[
                        {
                            "ContainerId": "fixture",
                            "ContainerName": "fixture",
                            "ContainerImage": "fixture/image:1",
                            "Command": "OMIT_COMMAND",
                            "Env": "OMIT_ENV",
                            "State": "running",
                            "PublishPortSet": [],
                            "VolumeSet": [],
                        }
                    ],
                )
            response = requests.Response()
            response.status_code = 200
            response._content = json.dumps({"Response": body}).encode()
            return response

        with (
            patch("requests.sessions.Session.send", autospec=True, side_effect=fake_send),
            patch(
                "requests.sessions.get_netrc_auth", side_effect=AssertionError("netrc forbidden")
            ),
        ):
            with tool._quiet_sdk():
                client = tool.make_client(SYNTHETIC_ID, SYNTHETIC_KEY)
                result = tool.collect(client, self.models, (SYNTHETIC_ID, SYNTHETIC_KEY))
        self.assertEqual(observed, list(tool.ACTIONS))
        self.assertTrue(all(item["result"] == "success" for item in result["api_results"].values()))
        self.assertNotIn("OMIT_", json.dumps(result))

    @unittest.skipUnless(SDK_AVAILABLE, "optional pinned Tencent SDK not installed")
    def test_redirect_response_is_not_followed(self):
        import requests

        self.models = tool._sdk()[-1]

        def redirect(adapter, prepared, **options):
            response = requests.Response()
            response.status_code, response._content = 302, b""
            response.headers["Location"] = "https://other.invalid/"
            response.request = prepared
            return response

        with (
            patch(
                "requests.adapters.HTTPAdapter.send", autospec=True, side_effect=redirect
            ) as send,
            patch(
                "requests.sessions.get_netrc_auth", side_effect=AssertionError("netrc forbidden")
            ) as netrc,
        ):
            with tool._quiet_sdk():
                result = tool.collect(tool.make_client(SYNTHETIC_ID, SYNTHETIC_KEY), self.models)
        self.assertEqual(send.call_count, 1)
        netrc.assert_not_called()
        self.assertEqual(result["api_results"][tool.ACTIONS[0]]["result"], "error")

    @unittest.skipUnless(SDK_AVAILABLE, "optional pinned Tencent SDK not installed")
    def test_sdk_explicit_existing_proxy_retained_without_requests_discovery(self):
        with patch.dict(tool.os.environ, {"HTTPS_PROXY": "http://proxy.invalid:8080"}, clear=True):
            with tool._quiet_sdk():
                client = tool.make_client(SYNTHETIC_ID, SYNTHETIC_KEY)
        self.assertFalse(client.request.conn._session.trust_env)
        self.assertEqual(
            client.request.conn.proxy,
            {"http": "http://proxy.invalid:8080", "https": "http://proxy.invalid:8080"},
        )


if __name__ == "__main__":
    unittest.main()
