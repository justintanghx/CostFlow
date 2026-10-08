"""Isolated synthetic API/worker wiring; never used by production entry points."""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import threading
import time
from pathlib import Path

from psycopg.conninfo import conninfo_to_dict


def checked_dsn(path: Path) -> str:
    dsn = path.read_text().strip()
    value = conninfo_to_dict(dsn)
    allowed = {"user", "dbname", "host", "port", "options"}
    if (set(value) - allowed or value.get("user") != "costflow_business"
            or value.get("dbname") != "costflow_shadow" or value.get("host") != "127.0.0.1"
            or value.get("port") != "5432"
            or not re.fullmatch(r"-c search_path=costflow_lane_a_[0-9a-f]{32}", value.get("options", ""))):
        raise RuntimeError("Only the owned synthetic fixture binding is accepted")
    return dsn


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=("api", "worker", "driver"))
    args = parser.parse_args()
    if os.environ.get("COSTFLOW_SYNTHETIC_STACK") != "1":
        raise RuntimeError("Synthetic stack marker required")
    path = Path("/run/costflow/resources-verified" if args.service == "driver" else "/run/costflow/schema-dsn")
    deadline = time.monotonic() + 180
    while not path.exists():
        if time.monotonic() >= deadline:
            raise RuntimeError("Runtime guards timed out" if args.service == "driver" else "Fixture bootstrap timed out")
        time.sleep(0.25)
    if args.service == "driver":
        os.execv(os.sys.executable, [os.sys.executable, "-m", "pytest", "scripts/cloud_workload.py", "-q",
                                  "-p", "no:cacheprovider", "--override-ini", "addopts=",
                                  "--junitxml=/output/junit.xml"])
        raise RuntimeError("Driver process replacement unexpectedly returned")
    dsn = checked_dsn(path)
    os.environ["BUSINESS_DB_DSN"] = dsn
    stop_path = path.parent / "stop"
    if args.service == "worker":
        deadline = time.monotonic() + 180
        while not (path.parent / "seed-ready").exists():
            if stop_path.exists():
                (path.parent / "worker-stopped").touch()
                return
            if time.monotonic() >= deadline:
                raise RuntimeError("Synthetic seed commit timed out")
            time.sleep(0.25)
        def stop_worker():
            while not stop_path.exists():
                time.sleep(0.25)
            os.kill(os.getpid(), signal.SIGTERM)
        threading.Thread(target=stop_worker, daemon=True).start()
        from business_api.compute_projection_jobs import main as worker_main
        try:
            code = worker_main(["--loop", "--max-jobs", "20"])
        finally:
            (path.parent / "worker-stopped").touch()
        raise SystemExit(code)
    import uvicorn

    from business_api.app import create_app
    from business_api.models import UserContext
    from tests.test_business_api_contracts import FakeSessionChecker, _settings

    class SyntheticAuth:
        async def user_from_bearer(self, token):
            if token not in {"source", "observer-a", "observer-b", *(f"editor-{i}" for i in range(4))}:
                raise RuntimeError("Unknown synthetic actor")
            return UserContext(user_id=token, role="super_admin")

    app = create_app(_settings(business_db_dsn=dsn), auth_backend=SyntheticAuth(),
                     session_checker=FakeSessionChecker())

    @app.middleware("http")
    async def trace(request, call_next):
        started = time.monotonic()
        response = await call_next(request)
        print(json.dumps({"stage": "api-response", "phase": request.headers.get("X-Diag-Phase", "health")[:100],
                          "path": request.url.path, "status": response.status_code,
                          "elapsed_ms": (time.monotonic() - started) * 1000}), flush=True)
        return response

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8080, log_level="warning"))
    def stop_api():
        while not stop_path.exists():
            time.sleep(0.25)
        server.should_exit = True
    threading.Thread(target=stop_api, daemon=True).start()
    try:
        server.run()
    finally:
        (path.parent / "api-stopped").touch()


if __name__ == "__main__":
    main()
