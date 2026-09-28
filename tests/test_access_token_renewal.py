"""Bounded renewal through the installed SDK and a loopback Auth protocol stub."""

from __future__ import annotations

import base64
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from costflow.db import open_db
from costflow.services.cloud import CloudClient, CloudSessionReadyError


def _token(generation, *, user="user", expiry=None):
    payload = base64.urlsafe_b64encode(json.dumps({
        "sub": user, "exp": int(time.time()) + 3600 if expiry is None else expiry,
    }).encode()).decode().rstrip("=")
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
    signature = base64.urlsafe_b64encode(f"local-test-{generation}".encode()).decode().rstrip("=")
    return f"{header}.{payload}.{signature}"


def test_real_sdk_loopback_serializes_refresh_and_recovers_after_sleep_and_outage(tmp_path, monkeypatch):
    user = {"id": "user", "aud": "authenticated", "app_metadata": {}, "user_metadata": {},
            "created_at": "2026-01-01T00:00:00Z"}
    state = {"generation": 0, "refreshes": 0, "status": 200}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass  # Never log credentials or request bodies.

        def reply(self, status, body):
            encoded = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self):
            assert self.path == "/auth/v1/user"
            self.reply(200, user)

        def do_POST(self):
            assert self.path == "/auth/v1/token?grant_type=refresh_token"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["refreshes"] += 1
            if state["status"] != 200:
                self.reply(state["status"], {"code": "unexpected_failure", "msg": "temporary outage"})
                return
            if body["refresh_token"] != f"refresh-{state['generation']}":
                self.reply(400, {"code": "refresh_token_already_used", "msg": "rejected rotation"})
                return
            state["generation"] += 1
            self.reply(200, {
                "access_token": _token(state["generation"]),
                "refresh_token": f"refresh-{state['generation']}",
                "token_type": "bearer", "expires_in": 3600,
                "expires_at": int(time.time()) + 3600, "user": user,
            })

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    db = open_db(str(tmp_path / "session.db"))
    cloud = CloudClient(db)
    try:
        cloud.configure(f"http://127.0.0.1:{server.server_port}", "local-test-anon-key")
        sdk = cloud._ensure_client()
        initial_token = _token(0)
        sdk.auth.set_session(initial_token, "refresh-0")
        cloud._business_access_token = initial_token
        cloud._business_refresh_token = "refresh-0"
        cloud._user_id = "user"
        cloud._session_ready = True
        assert sdk.auth._refresh_token_timer is None, "SDK timer must not race the desktop renewal lock"

        def concurrent(call):
            barrier = threading.Barrier(6)

            def run():
                barrier.wait(timeout=5)
                return call()

            with ThreadPoolExecutor(max_workers=6) as executor:
                return list(executor.map(lambda _: run(), range(6)))

        rejected = cloud._business_access_token
        renewed = concurrent(lambda: cloud.refresh_access_token(rejected))
        assert len(set(renewed)) == 1 and renewed[0] != rejected
        assert state["refreshes"] == state["generation"] == 1
        assert cloud._business_refresh_token == "refresh-1"

        # Resume after hours asleep: the next ordinary token read refreshes,
        # without a new login or an independently racing SDK timer.
        after_sleep = time.time() + 7200
        monkeypatch.setattr(time, "time", lambda: after_sleep)
        resumed = concurrent(cloud._access_token)
        assert len(set(resumed)) == 1 and resumed[0] != renewed[0]
        assert state["refreshes"] == state["generation"] == 2
        assert sdk.auth._refresh_token_timer is None

        state["status"] = 503
        with pytest.raises(CloudSessionReadyError) as caught:
            cloud.refresh_access_token(resumed[0])
        assert caught.value.code == "session_refresh_unavailable"
        assert cloud.is_session_ready and cloud._business_refresh_token == "refresh-2"
        state["status"] = 200
        assert cloud.refresh_access_token(resumed[0]) != resumed[0]
        assert state["generation"] == 3
    finally:
        cloud._discard_supabase_client()
        db.close()
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
        assert not worker.is_alive()


@pytest.mark.parametrize("case", [
    "foreign_sdk_session", "foreign_refresh_response", "login_changed", "logout", "unchanged", "late_rejection",
])
def test_rejected_request_cannot_replace_or_cross_authentication_identity(tmp_path, case):
    db = open_db(str(tmp_path / "session.db"))
    cloud = CloudClient(db)
    rejected = _token(0)
    current = _token(1)
    foreign = _token(2, user="other")
    cloud._user_id = "user"
    cloud._session_ready = True
    cloud._business_access_token = current if case == "late_rejection" else rejected
    cloud._business_refresh_token = "refresh-0"
    calls = []

    class Auth:
        def get_session(self):
            calls.append("get")
            return SimpleNamespace(
                access_token=foreign if case == "foreign_sdk_session" else rejected,
                refresh_token="refresh-0",
            )

        def refresh_session(self, refresh_token):
            calls.append("refresh")
            assert refresh_token == "refresh-0"
            if case == "login_changed":
                cloud._user_id = "other"
                cloud._business_access_token = foreign
                cloud._business_refresh_token = "other-refresh"
            elif case == "logout":
                cloud._session_ready = False
                cloud._business_access_token = cloud._business_refresh_token = ""
                cloud._user_id = None
            return SimpleNamespace(
                access_token=foreign if case == "foreign_refresh_response" else rejected if case == "unchanged" else current,
                refresh_token="refresh-1",
            )

    cloud._client = SimpleNamespace(auth=Auth())
    try:
        if case == "late_rejection":
            assert cloud.refresh_access_token(rejected) == current
            assert calls == []
        else:
            with pytest.raises(CloudSessionReadyError) as caught:
                cloud.refresh_access_token(rejected)
            assert caught.value.code == (
                "session_refresh_identity_mismatch" if case.startswith("foreign") else "session_refresh_unavailable"
            )
            if case.startswith("foreign") or case == "unchanged":
                assert cloud._business_access_token == rejected
                assert cloud._user_id == "user"
            elif case == "login_changed":
                assert cloud._business_access_token == foreign and cloud._business_refresh_token == "other-refresh"
                assert cloud._user_id == "other"
            else:
                assert not cloud.is_session_ready and not cloud._business_access_token
    finally:
        db.close()
