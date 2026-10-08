"""Small socket contracts; no PostgreSQL, product tests, installation or release."""

from __future__ import annotations

import argparse
import errno
import hashlib
import importlib.util
import json
import os
import socket
import sys
from pathlib import Path
from unittest.mock import patch


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model-preflight", action="store_true")
    args = parser.parse_args()
    native = sys.platform == "win32" and os.name == "nt" and sys.version.split()[0] == "3.13.7"
    if not native and not args.model_preflight:
        raise RuntimeError("Native Windows and Python 3.13.7 required")
    assert not args.output.exists() and not args.output.is_symlink()
    args.output.mkdir(mode=0o700)
    helper_path = Path(__file__).with_name("native-postgres-cleanup.py")
    spec = importlib.util.spec_from_file_location("native_postgres_cleanup", helper_path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    record = {
        "schema": "costflow.native_postgres_refusal_check.v1",
        "run_id": os.environ.get("GITHUB_RUN_ID"), "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
        "entry_commit": os.environ.get("GITHUB_SHA"), "entry_tree": os.environ.get("CF_ENTRY_TREE"),
        "fixture_process_id": os.getpid(), "owned_listener_closed": False,
        "platform": sys.platform,
        "python": sys.version.split()[0], "helper_sha256": hashlib.sha256(helper_path.read_bytes()).hexdigest(),
        "fixture_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "native_socket_qualified": False, "native_postgres_cleanup_qualified": False,
        "full_product_gate": False, "original_run_37302128717_reclassified": False,
        "original_product_tests_repeated": False, "postgres_started": False,
        "cases": {}, "return_code_models": [],
    }
    pid_file = args.output / "owned-model-postmaster.pid"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            if os.name == "nt":
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind(("127.0.0.1", 55439))
            listener.listen(2)
            occupied = helper.probe_loopback_refusal(55439)
            record["cases"]["actual_owned_listener"] = occupied
            assert occupied["connect_ex_return"] == 0 and occupied["positive_refusal"] is False
            occupied_cleanup = helper.postgres_cleanup_readback(pid_file, stop_exit_code=0)
            record["cases"]["actual_other_listener_cleanup_rejected"] = occupied_cleanup
            assert occupied_cleanup["complete"] is False and occupied_cleanup["probe"]["connect_ex_return"] == 0
        assert listener.fileno() == -1
        record["owned_listener_closed"] = True
        short = helper.probe_loopback_refusal(55439, timeout_seconds=2.0)
        record["cases"]["actual_closed_original_two_second_observation"] = short
        closed = helper.postgres_cleanup_readback(pid_file, stop_exit_code=0)
        record["cases"]["actual_closed_ten_second_observation"] = closed
        assert closed["complete"] is True and closed["probe"]["connect_ex_return"] == errno.ECONNREFUSED
        if native:
            assert errno.ECONNREFUSED == errno.WSAECONNREFUSED == 10061
        # These are explicit injected return-code contracts, not native network results.
        for code, accepted in ((errno.ECONNREFUSED, True), (0, False), (errno.EWOULDBLOCK, False),
                               (errno.ETIMEDOUT, False), (errno.EACCES, False), (8888, False)):
            class InjectedProbe:
                def __init__(self, result_code):
                    self.result_code = result_code
                def __enter__(self):
                    return self
                def __exit__(self, *unused):
                    return False
                def settimeout(self, seconds):
                    assert seconds == 10.0
                def connect_ex(self, target):
                    assert target == ("127.0.0.1", 55439)
                    return self.result_code
            with patch.object(helper.socket, "socket", return_value=InjectedProbe(code)):
                result = helper.postgres_cleanup_readback(pid_file, stop_exit_code=0)
                assert result["complete"] is accepted
                record["return_code_models"].append({"kind": "injected_return_contract", "return": code,
                                                     "expected_accepted": accepted, "readback": result})
        for error in (TimeoutError(), OSError(errno.ECONNREFUSED, "injected exception")):
            with patch.object(helper.socket, "socket", side_effect=error):
                result = helper.postgres_cleanup_readback(pid_file, stop_exit_code=0)
                assert result["complete"] is False and result["probe"]["outcome"] == "probe_exception"
                record["return_code_models"].append({"kind": "injected_exception_contract",
                                                     "exception_type": type(error).__name__, "expected_accepted": False,
                                                     "readback": result})
        pid_file.write_text("owned synthetic PID-presence model\n", encoding="utf-8")
        with patch.object(helper, "probe_loopback_refusal", side_effect=AssertionError("PID-present must not probe")):
            present = helper.postgres_cleanup_readback(pid_file, stop_exit_code=0)
            assert present["complete"] is False and present["probe"] is None
            record["cases"]["pid_present_contract_model"] = present
        pid_file.unlink()
        with patch.object(helper, "probe_loopback_refusal", return_value=closed["probe"]):
            failed_stop = helper.postgres_cleanup_readback(pid_file, stop_exit_code=1)
            assert failed_stop["complete"] is False
            record["cases"]["failed_shutdown_contract_model"] = failed_stop
        record["contracts_passed"] = True
        record["native_socket_qualified"] = native and not args.model_preflight
        return 0
    finally:
        if pid_file.exists():
            pid_file.unlink()  # Only the literal fixture-created PID model.
        raw = (json.dumps(record, indent=2, sort_keys=True) + "\n").encode("utf-8")
        assert len(raw) <= 32 * 1024
        (args.output / "native-postgres-refusal.json").write_bytes(raw)
        print(raw.decode("utf-8"))


if __name__ == "__main__":
    raise SystemExit(main())
