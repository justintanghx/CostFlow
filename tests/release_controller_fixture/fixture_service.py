"""Synthetic HTTP/process fixture in fixed app images; not an app/auth test."""

import json
import os
import signal
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError
from urllib.request import urlopen


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        source = os.environ.get("COSTFLOW_IMAGE_SOURCE_COMMIT", "")
        if os.environ["FIXTURE_MODE"] == "gateway":
            try:
                with urlopen("http://api:8080/", timeout=3) as response:
                    status, body = response.status, response.read()
            except HTTPError as error:
                status, body = error.code, error.read()
        else:
            status = 503 if source == os.environ.get("FIXTURE_FAIL_SOURCE", "<never>") else 200
            body = json.dumps({"fixture": True, "source": source}).encode()
        self.send_response(status)
        self.end_headers()
        self.wfile.write(body)


signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
