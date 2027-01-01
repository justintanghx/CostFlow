"""Public GitHub Releases transport for the reviewed Windows channel."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path

import httpx

REPOSITORY = "justintanghx/CostFlow"
ROOT = f"https://raw.githubusercontent.com/{REPOSITORY}/main/docs/releases/velopack"
GUIDE = f"https://github.com/{REPOSITORY}/blob/main/docs/GITHUB_INSTALL.md"
BASE = f"https://github.com/{REPOSITORY}/releases/download"
ASSET_HOSTS = {
    "github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
}
MAX_FEED = 2 * 1024**2


class ChannelUnavailable(Exception):
    """The public index could not be reached during the COS transition."""


def is_channel(url):
    return str(url or "").rstrip("/") == ROOT


def fetch(timeout):
    with (
        httpx.Client(timeout=timeout) as client,
        client.stream(
            "GET", ROOT + "/releases.win.json", headers={"Cache-Control": "no-cache"}
        ) as response,
    ):
        if response.status_code in {408, 429, 500, 502, 503, 504}:
            raise ChannelUnavailable()
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_bytes(65536):
            data.extend(chunk)
            if len(data) > MAX_FEED:
                raise ValueError("Release index too large")
    import json

    return json.loads(data)


def verified_parts(name, size, digest, parts):
    if (
        type(size) is not int
        or not isinstance(digest, str)
        or not re.fullmatch("[A-Fa-f0-9]{64}", digest)
    ):
        raise ValueError("Invalid package metadata")
    if not isinstance(parts, list) or not 1 <= len(parts) <= 32:
        raise ValueError("Missing or invalid release parts")
    total = 0
    for i, part in enumerate(parts, 1):
        expected = name if len(parts) == 1 else f"{name}.part{i:03}"
        if (
            not isinstance(part, dict)
            or part.get("name") != expected
            or type(part.get("bytes")) is not int
            or not 0 < part["bytes"] < 2**31
            or not isinstance(part.get("sha256"), str)
            or not re.fullmatch("[a-f0-9]{64}", part["sha256"])
        ):
            raise ValueError("Invalid release part")
        total += part["bytes"]
    if total != size or (len(parts) == 1 and parts[0]["sha256"] != digest.lower()):
        raise ValueError("Release part metadata mismatch")
    return parts


def validate(data):
    assets = data.get("Assets") if isinstance(data, dict) else None
    if not isinstance(assets, list) or not assets:
        raise ValueError("Empty GitHub channel")
    identities = set()
    for a in assets:
        version = a["Version"]
        kind = a["Type"]
        key = (version, kind)
        if (
            a["PackageId"] != "CostFlow"
            or not re.fullmatch(r"\d+\.\d+\.\d+", version)
            or kind not in ("Full", "Delta")
            or key in identities
            or a["FileName"]
            != f"CostFlow-{version}-{a['SHA256'][:12].lower()}-{kind.lower()}.nupkg"
        ):
            raise ValueError("Invalid GitHub asset identity")
        identities.add(key)
        verified_parts(a["FileName"], a["Size"], a["SHA256"], a["Parts"])
    if any((v, "Full") not in identities for v, _ in identities):
        raise ValueError("Incomplete release")
    return data


def _restrict(request):
    url = request.url
    if (
        url.scheme != "https"
        or url.host not in ASSET_HOSTS
        or url.port not in (None, 443)
        or url.userinfo
    ):
        raise ValueError("Unexpected GitHub download location")


def _write_part(client, url, part, output, whole, progress, total):
    expected = part["bytes"]
    done = 0
    digest = hashlib.sha256()
    failures = 0
    while done < expected and failures < 4:
        end = min(done + 32 * 1024**2, expected) - 1
        headers = {"Accept-Encoding": "identity", "Range": f"bytes={done}-{end}"}
        failures += 1
        try:
            with client.stream("GET", url, headers=headers) as response:
                if response.status_code in {408, 429, 500, 502, 503, 504}:
                    continue
                if response.status_code == 206:
                    if response.headers.get("content-range") != f"bytes {done}-{end}/{expected}":
                        raise ValueError("Invalid resume response")
                elif response.status_code == 200 and done == 0:
                    end = expected - 1
                else:
                    raise ValueError("Release asset unavailable")
                for chunk in response.iter_bytes(1 << 20):
                    done += len(chunk)
                    if done > end + 1:
                        raise ValueError("Oversized GitHub part")
                    digest.update(chunk)
                    whole.update(chunk)
                    output.write(chunk)
                    if progress:
                        try:
                            progress(output.tell(), total)
                        except Exception:
                            pass
                if done == end + 1:
                    failures = 0
        except httpx.TransportError:
            continue
    if done != expected or digest.hexdigest() != part["sha256"]:
        raise ValueError("Incomplete or corrupt GitHub part")


def download(asset, dest, progress, timeout):
    """Commit only after per-part and aggregate verification."""
    parts = verified_parts(asset.file_name, asset.size, asset.sha256, asset.parts)
    whole = hashlib.sha256()
    path = Path(dest)
    with tempfile.TemporaryDirectory(prefix=".gh-", dir=path.parent) as td:
        temp = Path(td) / "package"
        with (
            temp.open("xb") as out,
            httpx.Client(
                timeout=timeout, follow_redirects=True, event_hooks={"request": [_restrict]}
            ) as client,
        ):
            for part in parts:
                _write_part(
                    client,
                    f"{BASE}/v{asset.version}/{part['name']}",
                    part,
                    out,
                    whole,
                    progress,
                    asset.size,
                )
        if temp.stat().st_size != asset.size or whole.hexdigest() != asset.sha256:
            raise ValueError("GitHub package checksum mismatch")
        os.replace(temp, path)
    return str(path)
