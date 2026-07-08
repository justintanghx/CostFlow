from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from phase9_admin_service_hardening import (  # noqa: E402
    _compose_admin_service_patched,
)


def test_compose_patch_adds_explicit_phase9a_admin_flags() -> None:
    original = """
services:
  admin_service:
    build: ./admin_service
    environment:
      SUPABASE_URL: "http://kong:8000"
      SERVICE_ROLE_KEY: "${SERVICE_ROLE_KEY}"
      ADMIN_USER_IDS: "${ADMIN_USER_IDS}"
    expose:
      - "8080"
  studio:
    image: supabase/studio:latest
""".lstrip()

    patched = _compose_admin_service_patched(original)

    assert 'ADMIN_API_ENABLE_DOCS: "${ADMIN_API_ENABLE_DOCS:-0}"' in patched
    assert 'ALLOW_PUBLIC_ACCOUNT_REQUESTS: "${ALLOW_PUBLIC_ACCOUNT_REQUESTS:-0}"' in patched
    assert patched.index("      ADMIN_USER_IDS") < patched.index("      ADMIN_API_ENABLE_DOCS")
    assert patched.index("      ALLOW_PUBLIC_ACCOUNT_REQUESTS") < patched.index("    expose:")


def test_compose_patch_replaces_existing_phase9a_admin_flags() -> None:
    original = """
services:
  admin_service:
    build: ./admin_service
    environment:
      ADMIN_API_ENABLE_DOCS: "1"
      ALLOW_PUBLIC_ACCOUNT_REQUESTS: "1"
    expose:
      - "8080"
""".lstrip()

    patched = _compose_admin_service_patched(original)

    assert 'ADMIN_API_ENABLE_DOCS: "${ADMIN_API_ENABLE_DOCS:-0}"' in patched
    assert 'ALLOW_PUBLIC_ACCOUNT_REQUESTS: "${ALLOW_PUBLIC_ACCOUNT_REQUESTS:-0}"' in patched
    assert 'ADMIN_API_ENABLE_DOCS: "1"' not in patched
    assert 'ALLOW_PUBLIC_ACCOUNT_REQUESTS: "1"' not in patched


def test_compose_patch_adds_environment_section_when_missing() -> None:
    original = """
services:
  admin_service:
    build: ./admin_service
    expose:
      - "8080"
""".lstrip()

    patched = _compose_admin_service_patched(original)

    assert "    environment:\n" in patched
    assert 'ADMIN_API_ENABLE_DOCS: "${ADMIN_API_ENABLE_DOCS:-0}"' in patched
    assert patched.index("    environment:") < patched.index("    expose:")
