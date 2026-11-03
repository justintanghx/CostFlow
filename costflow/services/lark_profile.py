"""Validation for optional enterprise display data, independent of permissions."""

import ipaddress
import re
from urllib.parse import parse_qsl, urlsplit


def profile_name(value):
    text = value.strip() if isinstance(value, str) else ""
    if ("\ufffd" in text or re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", text)
            or text.startswith(("ou_", "on_"))):
        return ""
    return text


def profile_avatar_url(value):
    """Accept public HTTPS image locations without embedded login credentials."""
    if not isinstance(value, str) or len(value) > 4096 or any(ord(c) < 33 for c in value):
        return ""
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        if (url.scheme != "https" or not host or "." not in host or url.username or url.password
                or url.fragment or url.port not in (None, 443)
                or host.endswith((".local", ".localhost", ".internal"))):
            return ""
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            return ""
        if any(key.casefold() in {"token", "access_token", "refresh_token", "authorization", "app_secret"}
               for key, _ in parse_qsl(url.query)):
            return ""
    except (ValueError, UnicodeError):
        return ""
    return value
