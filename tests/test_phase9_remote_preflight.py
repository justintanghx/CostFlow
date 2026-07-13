from __future__ import annotations

import ssl
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from phase9_remote_preflight import _http_probe  # noqa: E402


class _Response:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def test_http_probe_requires_public_ca_and_hostname(monkeypatch) -> None:
    captured = {}

    def fake_urlopen(url, *, context, timeout):
        captured.update(url=url, context=context, timeout=timeout)
        return _Response()

    monkeypatch.setattr("phase9_remote_preflight.urllib.request.urlopen", fake_urlopen)

    result = _http_probe(
        "https://api.costflowx.com/business-api/health",
        "business_api",
        expect={200},
        blocking=True,
    )

    assert result.status == "pass"
    assert captured["context"].check_hostname is True
    assert captured["context"].verify_mode == ssl.CERT_REQUIRED
