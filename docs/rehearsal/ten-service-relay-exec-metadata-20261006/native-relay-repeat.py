"""Fifty serial real loopback relay controls using the unchanged retained fixture."""
import sys
from pathlib import Path

import pytest

ROOT = Path('/workspace/CostFlow-health-bootstrap')
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from test_real_auth_stack import test_owned_tcp_relay_preserves_raw_bytes_half_close_and_cleanup as retained_relay


@pytest.mark.parametrize('repeat', range(50))
def test_retained_real_relay_cleanup(repeat, monkeypatch):
    retained_relay(monkeypatch)
