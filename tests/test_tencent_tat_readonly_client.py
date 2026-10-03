"""Offline fixed TAT read contracts, including the real pinned SDK transport."""

import base64
import importlib.util
import io
import json
import logging
import socket
import stat
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/tencent_tat_readonly.py"
SPEC = importlib.util.spec_from_file_location("costflow_tat_readonly_test", SCRIPT)
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)
REQUEST_ID = "38e98d65-6e3f-4ba2-b647-c6808b461276"
SECRET = "SYNTHETIC_NEVER_LOG_KEY"
SECRET_ID = "SYNTHETIC_NEVER_LOG_ID"
try:
    SDK_AVAILABLE = all(
        tool.importlib.metadata.version(package) == version
        for package, version in tool.SDK_PINS.items()
    )
except tool.importlib.metadata.PackageNotFoundError:
    SDK_AVAILABLE = False


class PoisonEnvironment:
    def get(self, *args):
        raise AssertionError("environment values must not be accessed")

    def __getitem__(self, key):
        raise AssertionError("environment values must not be accessed")


def command(**changes):
    values = dict(
        CommandId=tool.COMMAND,
        CommandName="costflow-host-report-v2",
        CommandType="SHELL",
        Content=base64.b64encode(tool.BODY).decode(),
        Username="root",
        WorkingDirectory="/",
        Timeout=50,
        EnableParameter=False,
        DefaultParameters="{}",
        DefaultParameterConfs=[],
        OutputCOSBucketUrl="",
        OutputCOSKeyPrefix="",
        Description=SECRET,
    )
    return SimpleNamespace(**(values | changes))


def response(**changes):
    return SimpleNamespace(
        **(dict(TotalCount=1, CommandSet=[command()], RequestId=REQUEST_ID) | changes)
    )


class FixedReaderTests(unittest.TestCase):
    @staticmethod
    def prepared(**changes):
        values = dict(
            url="https://" + tool.ENDPOINT,
            method="POST",
            body=json.dumps(tool.payload_for()),
            headers={
                "Host": tool.ENDPOINT,
                "X-TC-Action": tool.ACTION,
                "X-TC-Region": tool.REGION,
                "X-TC-Version": tool.VERSION,
            },
        )
        return SimpleNamespace(**(values | changes))

    @staticmethod
    def options(**changes):
        return (
            dict(
                verify=str(tool.SYSTEM_CA),
                allow_redirects=False,
                stream=True,
                timeout=tool.REQUEST_TIMEOUT,
                cert=None,
            )
            | changes
        )

    def test_import_and_default_never_access_credentials_sdk_or_network(self):
        output = io.StringIO()
        with (
            patch.object(tool.os, "environ", PoisonEnvironment()),
            patch.object(tool, "_sdk", side_effect=AssertionError("SDK forbidden")),
            patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
            redirect_stdout(output),
        ):
            fresh = importlib.util.module_from_spec(SPEC)
            SPEC.loader.exec_module(fresh)
            self.assertEqual(fresh.main([]), 0)
        result = json.loads(output.getvalue())
        self.assertFalse(result["credentials_accessed"])
        self.assertEqual(result["network_calls"], 0)
        self.assertEqual(result["payload"], tool.payload_for())
        self.assertFalse(result["execution_supported"])

    def test_flag_and_activation_stop_before_sdk_and_environment(self):
        with (
            patch.object(tool.os, "environ", PoisonEnvironment()),
            patch.object(tool, "_sdk", side_effect=AssertionError("SDK forbidden")),
        ):
            with self.assertRaisesRegex(tool.ReadOnlyError, "^LiveReadFlagRequired$"):
                tool.live_read()
            with self.assertRaisesRegex(tool.ReadOnlyError, "^ReadActivationBlocked$"):
                tool.live_read(authorized=True)

    def test_exact_activation_requires_both_confirmed_receipts_and_policy(self):
        record = json.loads(tool.TEMPLATE.read_text())
        proposal = record["next_permission_proposal"]
        proposal["association_ready"] = True
        proposal["TAT_network_preflight"]["network_approval_received"] = True
        proposal["command_settings_read_activation"].update(
            enabled=True,
            grant_association_confirmed=True,
            network_route_confirmed=True,
            grant_confirmation_reference="synthetic-receipt",
            network_confirmation_reference="synthetic-receipt",
        )
        with patch.object(Path, "read_text", return_value=json.dumps(record)):
            tool.require_activation()
        variants = []
        for key in (
            "enabled",
            "grant_association_confirmed",
            "network_route_confirmed",
            "grant_confirmation_reference",
            "network_confirmation_reference",
        ):
            copy = json.loads(json.dumps(record))
            copy["next_permission_proposal"]["command_settings_read_activation"][key] = None
            variants.append(copy)
        copy = json.loads(json.dumps(record))
        copy["next_permission_proposal"]["command_settings_read_only_policy"]["statement"][0][
            "resource"
        ] = ["*"]
        variants.append(copy)
        for variant in variants:
            with (
                self.subTest(variant=variant),
                patch.object(Path, "read_text", return_value=json.dumps(variant)),
                self.assertRaisesRegex(tool.ReadOnlyError, "^ReadActivationBlocked$"),
            ):
                tool.require_activation()

    def test_invalid_cli_does_not_echo_argument_and_abbreviations_fail(self):
        for args in (["--endpoint", SECRET], ["--command", SECRET], ["--live"]):
            output, error = io.StringIO(), io.StringIO()
            with redirect_stdout(output), redirect_stderr(error):
                self.assertEqual(tool.main(args), 1)
            self.assertNotIn(SECRET, output.getvalue() + error.getvalue())
            self.assertEqual(json.loads(output.getvalue())["error"]["code"], "InvalidArguments")

    def test_no_other_action_target_filters_pages_or_encoding(self):
        for action in ("InvokeCommand", "RunCommand", "CreateCommand", None):
            with self.subTest(action=action), self.assertRaises(tool.ReadOnlyError):
                tool.validate_payload(action, tool.payload_for())
        for changes in (
            dict(CommandIds=[]),
            dict(CommandIds=[tool.COMMAND, "other"]),
            dict(Filters=[]),
            dict(Limit=2),
            dict(Limit=True),
            dict(Offset=1),
            dict(Offset=False),
            dict(ContentEncoding="Base64"),
        ):
            with self.subTest(changes=changes), self.assertRaises(tool.ReadOnlyError):
                tool.validate_payload(tool.ACTION, tool.payload_for() | changes)

    def test_final_endpoint_headers_method_and_signed_payload_are_fixed(self):
        tool.guard_transport(self.prepared(), self.options())
        for url in (
            "http://" + tool.ENDPOINT,
            "https://other.invalid",
            "https://" + tool.ENDPOINT + ":444",
            "https://user@" + tool.ENDPOINT,
            "https://" + tool.ENDPOINT + "/extra",
            "https://" + tool.ENDPOINT + "?x=1",
            "https://" + tool.ENDPOINT + "#x",
        ):
            with self.subTest(url=url), self.assertRaises(tool.ReadOnlyError):
                tool.guard_transport(self.prepared(url=url), self.options())
        for key in ("Host", "X-TC-Action", "X-TC-Region", "X-TC-Version"):
            request = self.prepared()
            request.headers[key] = "wrong"
            with self.subTest(key=key), self.assertRaises(tool.ReadOnlyError):
                tool.guard_transport(request, self.options())
        for changes in (
            dict(method="GET"),
            dict(body=json.dumps(tool.payload_for() | {"Offset": 1})),
        ):
            with self.subTest(changes=changes), self.assertRaises(tool.ReadOnlyError):
                tool.guard_transport(self.prepared(**changes), self.options())

    def test_tls_cannot_be_disabled_or_replaced_redirects_cannot_be_enabled(self):
        for verify in (False, True, None, "/tmp/other-ca.pem", 1):
            with self.subTest(verify=verify), self.assertRaises(tool.ReadOnlyError):
                tool.guard_transport(self.prepared(), self.options(verify=verify))
        for changes in (
            dict(allow_redirects=True),
            dict(allow_redirects=None),
            dict(stream=False),
            dict(timeout=60),
            dict(cert="/tmp/client.pem"),
        ):
            with self.subTest(changes=changes), self.assertRaises(tool.ReadOnlyError):
                tool.guard_transport(self.prepared(), self.options(**changes))

    def test_existing_ca_missing_symlink_or_writable_stops_without_fallback(self):
        for mode in (stat.S_IFLNK | 0o777, stat.S_IFDIR | 0o755, stat.S_IFREG | 0o666):
            with (
                patch.object(Path, "lstat", return_value=SimpleNamespace(st_mode=mode)),
                self.assertRaisesRegex(tool.ReadOnlyError, "^ExistingCAUnavailable$"),
            ):
                tool.trusted_system_ca()
        with (
            patch.object(Path, "lstat", side_effect=FileNotFoundError),
            self.assertRaises(tool.ReadOnlyError),
        ):
            tool.trusted_system_ca()

    def test_response_identity_and_total_checked_before_body_access(self):
        class WrongCommand:
            CommandId = "other"

            @property
            def Content(self):
                raise AssertionError("unrelated content must not be read")

        for result in (
            response(TotalCount=2),
            response(TotalCount=True),
            response(CommandSet=[]),
            response(CommandSet=[WrongCommand()]),
        ):
            with self.subTest(result=result), self.assertRaises(tool.ReadOnlyError):
                tool.sanitize_response(result)

    def test_matching_body_has_only_expected_fingerprint_and_closed_statuses(self):
        result = tool.sanitize_response(response())
        self.assertTrue(result["settings_accepted"])
        self.assertEqual(result["verified_body_sha256"], tool.BODY_HASH)
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertNotIn(tool.BODY.decode(), json.dumps(result))

    def test_body_drift_secret_defaults_cwd_or_cos_never_leak_values(self):
        result = tool.sanitize_response(
            response(
                CommandSet=[
                    command(
                        Content=base64.b64encode(SECRET.encode()).decode(),
                        Username=SECRET,
                        WorkingDirectory=SECRET,
                        DefaultParameters=json.dumps({"key": SECRET}),
                        DefaultParameterConfs=[SimpleNamespace(Value=SECRET)],
                        OutputCOSBucketUrl=SECRET,
                        OutputCOSKeyPrefix=SECRET,
                    )
                ]
            )
        )
        self.assertFalse(result["body_matches"])
        self.assertIsNone(result["verified_body_sha256"])
        self.assertFalse(result["settings_accepted"])
        self.assertNotIn(SECRET, json.dumps(result))

    def test_null_fields_remain_unverified_and_wrong_types_cannot_pass(self):
        result = tool.sanitize_response(
            response(
                CommandSet=[
                    command(
                        EnableParameter=None,
                        DefaultParameters=None,
                        DefaultParameterConfs=None,
                        OutputCOSBucketUrl=None,
                        OutputCOSKeyPrefix=None,
                        Timeout=True,
                    )
                ]
            )
        )
        self.assertFalse(result["settings_accepted"])
        self.assertEqual(result["setting_status"]["EnableParameter"], "unverified")
        self.assertEqual(result["setting_status"]["Timeout"], "mismatch")

    def test_invalid_base64_oversized_content_fail_without_content_output(self):
        for content in ("not base64!", "A" * 6000, base64.b64encode(b"x" * 4097).decode(), SECRET):
            with self.subTest(content_len=len(content)), self.assertRaises(tool.ReadOnlyError):
                tool.sanitize_response(response(CommandSet=[command(Content=content)]))

    def test_error_codes_are_closed_and_exception_messages_never_examined(self):
        class Error(Exception):
            def get_code(self):
                return "Client" + SECRET

            def get_request_id(self):
                return SECRET

            def __str__(self):
                raise AssertionError("do not inspect error text")

        self.assertEqual(
            tool.safe_error(Error()), {"code": "SanitizedClientError", "RequestId": None}
        )
        self.assertEqual(
            tool.safe_error(tool.ReadOnlyError(SECRET))["code"], "SanitizedClientError"
        )

    def test_sdk_logging_and_response_values_are_never_forwarded(self):
        class NoisyClient:
            def DescribeCommands(self, request):
                print(SECRET)
                print(SECRET, file=tool._retained.sys.stderr)
                logging.getLogger("tencentcloud").critical(SECRET)
                return response(CommandSet=[command(DefaultParameters=SECRET)])

        class Request:
            def from_json_string(self, text):
                self.payload = json.loads(text)

        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            result = tool.collect(NoisyClient(), SimpleNamespace(DescribeCommandsRequest=Request))
        self.assertEqual(output.getvalue() + error.getvalue(), "")
        self.assertNotIn(SECRET, json.dumps(result))

    def test_live_synthetic_only_route_uses_one_explicit_credential_pair(self):
        with (
            patch.object(tool, "require_activation"),
            patch.dict(
                tool.os.environ,
                dict(zip(tool.ENV_KEYS, [SECRET_ID, SECRET], strict=True)),
                clear=True,
            ),
            patch.object(tool, "_sdk", return_value=(None,) * 5 + ("fixture_models",)),
            patch.object(tool, "make_client", return_value="fixture_client") as factory,
            patch.object(tool, "collect", return_value={"result": "success"}) as collect,
        ):
            self.assertEqual(tool.live_read(authorized=True)["result"], "success")
        factory.assert_called_once_with(SECRET_ID, SECRET)
        collect.assert_called_once_with("fixture_client", "fixture_models", (SECRET_ID, SECRET))

    def test_missing_or_mismatched_optional_sdk_stops_before_credentials(self):
        for version, error in ((None, "SDKUnavailable"), ("0.0.0", "SDKVersionMismatch")):
            metadata = (
                {"side_effect": tool.importlib.metadata.PackageNotFoundError("synthetic")}
                if version is None
                else {"return_value": version}
            )
            with (
                self.subTest(error=error),
                patch.object(tool, "require_activation"),
                patch.object(tool.os, "environ", PoisonEnvironment()),
                patch.object(tool.importlib.metadata, "version", **metadata),
                self.assertRaisesRegex(tool.ReadOnlyError, "^" + error + "$"),
            ):
                tool.live_read(authorized=True)


@unittest.skipUnless(SDK_AVAILABLE, "optional pinned Tencent SDK not installed")
class SDKTransportTests(unittest.TestCase):
    def setUp(self):
        self.models = tool._sdk()[-1]

    @staticmethod
    def http_response(payload=None, status=200, headers=None):
        import requests

        result = requests.Response()
        result.status_code = status
        result.headers.update(headers or {})
        result._content = json.dumps(
            {
                "Response": payload
                or {"TotalCount": 1, "CommandSet": [vars(command())], "RequestId": REQUEST_ID}
            }
        ).encode()
        result._content_consumed = True
        return result

    def test_official_sdk_signs_one_exact_request_and_sanitizes_without_network(self):
        observed = []

        def send(adapter, prepared, **options):
            self.assertEqual(json.loads(prepared.body), tool.payload_for())
            self.assertTrue(prepared.headers["Authorization"].startswith("TC3-HMAC-SHA256"))
            self.assertEqual(options["verify"], str(tool.SYSTEM_CA))
            self.assertTrue(options["stream"])
            observed.append(prepared.headers["X-TC-Action"])
            return self.http_response()

        with (
            patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=send) as adapter,
            patch(
                "requests.sessions.get_netrc_auth", side_effect=AssertionError("netrc forbidden")
            ),
            patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
        ):
            with tool._retained._quiet_sdk():
                client = tool.make_client(SECRET_ID, SECRET)
                result = tool.collect(client, self.models, (SECRET_ID, SECRET))
                second = tool.collect(client, self.models, (SECRET_ID, SECRET))
        self.assertEqual(adapter.call_count, 1)
        self.assertEqual(observed, [tool.ACTION])
        self.assertTrue(result["settings_accepted"])
        self.assertEqual(second["result"], "error")
        self.assertNotIn(SECRET, json.dumps(result))

    def test_redirect_rejected_before_requests_redirect_body_or_netrc_processing(self):
        for status in (301, 302, 303, 307, 308, 304):
            response = self.http_response(
                status=status, headers={"Location": "https://other.invalid"}
            )
            with (
                self.subTest(status=status),
                patch.object(
                    response, "iter_content", side_effect=AssertionError("redirect body forbidden")
                ),
                patch.object(response, "close") as close,
                patch("requests.adapters.HTTPAdapter.send", return_value=response) as send,
                patch(
                    "requests.sessions.get_netrc_auth",
                    side_effect=AssertionError("netrc forbidden"),
                ) as netrc,
            ):
                with tool._retained._quiet_sdk():
                    result = tool.collect(tool.make_client(SECRET_ID, SECRET), self.models)
                self.assertEqual(result["result"], "error")
                send.assert_called_once()
                netrc.assert_not_called()
                close.assert_called_once()

    def test_declared_and_chunked_decompressed_oversize_close_before_sdk_parse(self):
        for headers, chunks in (
            ({"Content-Length": "65537"}, [b"x"]),
            ({}, [b"x" * 1024] * 65),
            ({"Content-Length": "bad"}, [b"x"]),
        ):
            result = self.http_response(headers=headers)
            with (
                self.subTest(headers=headers),
                patch.object(result, "iter_content", return_value=iter(chunks)),
                patch.object(result, "close") as close,
                self.assertRaisesRegex(tool.ReadOnlyError, "^ResponseBoundsRejected$"),
            ):
                tool.bound_response(result)
            close.assert_called_once()

    def test_network_and_provider_failures_do_not_retry_or_print_diagnostics(self):
        for side_effect in (RuntimeError(SECRET), None):
            raw = self.http_response(
                payload={
                    "Error": {"Code": "UnauthorizedOperation", "Message": SECRET},
                    "RequestId": REQUEST_ID,
                }
            )
            output, error = io.StringIO(), io.StringIO()
            with (
                self.subTest(error=side_effect is not None),
                patch(
                    "requests.adapters.HTTPAdapter.send", return_value=raw, side_effect=side_effect
                ) as send,
                redirect_stdout(output),
                redirect_stderr(error),
            ):
                with tool._retained._quiet_sdk():
                    result = tool.collect(
                        tool.make_client(SECRET_ID, SECRET), self.models, (SECRET_ID, SECRET)
                    )
            send.assert_called_once()
            self.assertEqual(result["result"], "error")
            self.assertNotIn(SECRET, json.dumps(result) + output.getvalue() + error.getvalue())

    def test_existing_proxy_retained_without_new_proxy_or_netrc_discovery(self):
        with patch.dict(tool.os.environ, {"HTTPS_PROXY": "http://proxy.invalid:8080"}, clear=True):
            with tool._retained._quiet_sdk():
                client = tool.make_client(SECRET_ID, SECRET)
        self.assertFalse(client.request.conn._session.trust_env)
        self.assertEqual(
            client.request.conn.proxy,
            {"http": "http://proxy.invalid:8080", "https": "http://proxy.invalid:8080"},
        )
        self.assertTrue(client.profile.disable_region_breaker)
        self.assertEqual(type(client.profile.retryer).__name__, "NoopRetryer")


if __name__ == "__main__":
    unittest.main()
