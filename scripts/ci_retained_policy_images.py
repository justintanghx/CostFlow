"""Fail-closed supply of the exact retained Linux policy images to hosted CI."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "justintanghx/CostFlow"
IMAGE_IDS = (
    "sha256:ae469dbc8bfcf72c8513ac06b6148bd4dbc7000ba7cd9d4e31f7f1287e7d69ca",
    "sha256:bd839f907fce60ec68236c0742ba5dd82b7a7293e26a38fafd8aaf96a5ab58b1",
)
CONFIG_DIGESTS = {
    IMAGE_IDS[0]: "sha256:e480a4a6a6de19fecfce8ef8abaae057cfd2adb5f7e8435ee637c93c24f6b2f1",
    IMAGE_IDS[1]: "sha256:29146c5ec13ddb7146d3717d65d120b58b066625aaaa6bd67a29f9dc7f541ad9",
}
PIN_ROOT = ROOT / "tests/fixtures/retained_policy_images"
MAX_BYTES = 2 * 1024**3
LOCAL_DOCKER = "unix:///var/run/docker.sock"


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeError("Duplicate supply-contract field")
        result[key] = value
    return result


def pin_hashes() -> dict[str, str]:
    return {
        f"{kind}/{name}": hashlib.sha256((PIN_ROOT / kind / name).read_bytes()).hexdigest()
        for kind in ("recognition-policy-forward-overlay", "recognition-policy-rollback-overlay")
        for name in ("provenance.json", "source-pins.json")
    }


def validated_lock(path: Path) -> dict:
    lock = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    if lock.get("version") != 1 or lock.get("repository") != REPOSITORY:
        raise RuntimeError("Unsupported retained-image supply contract")
    archive = lock.get("archive")
    if not isinstance(archive, dict):
        raise RuntimeError(
            "Retained policy archive is not configured after audit and sharing approval"
        )
    review = archive.get("review")
    if not isinstance(review, dict):
        raise RuntimeError("Retained-image review is missing")
    if (
        type(archive.get("bytes")) is not int
        or not 0 < archive["bytes"] <= MAX_BYTES
        or not re.fullmatch(r"[0-9a-f]{64}", archive.get("sha256", ""))
        or archive.get("image_ids") != list(IMAGE_IDS)
        or archive.get("pins") != pin_hashes()
        or review.get("decision") != "approved-for-existing-private-repository-readers-and-actions"
        or not re.fullmatch(r"[0-9a-f]{64}", review.get("audit_report_sha256", ""))
        or type(archive.get("release_id")) is not int
        or archive["release_id"] <= 0
        or type(archive.get("asset_id")) is not int
        or archive["asset_id"] <= 0
        or not re.fullmatch(
            r"ci-retained-policy-images-[A-Za-z0-9.-]+", archive.get("release_tag", "")
        )
        or not re.fullmatch(
            r"retained-policy-originals-[a-f0-9]{12}\.docker\.tar", archive.get("name", "")
        )
        or archive["name"] != f"retained-policy-originals-{archive['sha256'][:12]}.docker.tar"
    ):
        raise RuntimeError("Retained-image archive identity, review or pins are incomplete")
    return archive


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def github_open(url: str, *, token: str = "", binary: bool = False):
    headers = {"Accept": "application/octet-stream" if binary else "application/vnd.github+json"}
    if token:
        if urlsplit(url).netloc != "api.github.com":
            raise RuntimeError("GitHub token cannot leave the API origin")
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(url, headers=headers, method="GET")
    return urllib.request.build_opener(NoRedirect()).open(request, timeout=60)


def download(archive: dict, destination: Path, *, token: str) -> None:
    if not token:
        raise RuntimeError("Existing GitHub read access is required for the private fixture asset")
    api = f"https://api.github.com/repos/{REPOSITORY}"
    try:
        with github_open(f"{api}/releases/{archive['release_id']}", token=token) as response:
            data = response.read(2 * 1024**2 + 1)
            if len(data) > 2 * 1024**2:
                raise RuntimeError("Fixture release metadata exceeds limit")
            release = json.loads(data, object_pairs_hook=unique_object)
        assets = [
            value for value in release.get("assets", []) if value.get("id") == archive["asset_id"]
        ]
        if (
            release.get("tag_name") != archive["release_tag"]
            or len(assets) != 1
            or assets[0].get("name") != archive["name"]
            or assets[0].get("size") != archive["bytes"]
            or assets[0].get("state") != "uploaded"
            or assets[0].get("digest") not in (None, "sha256:" + archive["sha256"])
        ):
            raise RuntimeError("Fixture release asset metadata does not match the reviewed lock")
        try:
            response = github_open(
                f"{api}/releases/assets/{archive['asset_id']}", token=token, binary=True
            )
        except urllib.error.HTTPError as redirect:
            if redirect.code not in (302, 303, 307, 308):
                raise
            url = redirect.headers.get("Location", "")
            parsed = urlsplit(url)
            if (
                parsed.scheme != "https"
                or parsed.netloc
                not in ("release-assets.githubusercontent.com", "objects.githubusercontent.com")
                or parsed.username
                or parsed.password
            ):
                raise RuntimeError(
                    "Fixture asset redirect is not a supported GitHub download origin"
                ) from None
            response = github_open(url, binary=True)  # Never forward Authorization across origins.
        with response, destination.open("xb") as stream:
            count = 0
            while chunk := response.read(256 * 1024):
                count += len(chunk)
                if count > archive["bytes"]:
                    raise RuntimeError("Fixture download exceeds reviewed size")
                stream.write(chunk)
            if count != archive["bytes"]:
                raise RuntimeError("Fixture download is incomplete")
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        # Private redirect URLs, headers and raw service errors must not enter CI logs.
        raise RuntimeError(
            "Private retained-image download failed; no alternate access or retry"
        ) from None


def load_archive(path: Path, archive: dict, *, run=subprocess.run) -> None:
    if path.is_symlink() or path.stat().st_size != archive["bytes"]:
        raise RuntimeError("Retained-image archive size or file identity mismatch")
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        if hashlib.file_digest(stream, "sha256").hexdigest() != archive["sha256"]:
            raise RuntimeError("Retained-image archive hash mismatch")
        after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns, before.st_ino) != (
            after.st_size,
            after.st_mtime_ns,
            after.st_ino,
        ):
            raise RuntimeError("Retained-image archive changed during verification")
        stream.seek(0)
        env = dict(os.environ)
        for key in (
            "DOCKER_HOST",
            "DOCKER_CONTEXT",
            "DOCKER_TLS",
            "DOCKER_TLS_VERIFY",
            "DOCKER_CERT_PATH",
        ):
            env.pop(key, None)
        env["DOCKER_HOST"] = LOCAL_DOCKER
        status = run(
            ["docker", "--host", LOCAL_DOCKER, "info", "--format", "{{json .DriverStatus}}"],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if status.returncode or ["driver-type", "io.containerd.snapshotter.v1"] not in json.loads(
            status.stdout
        ):
            raise RuntimeError(
                "Original OCI manifest identities require the containerd image store"
            )
        # The same open, verified file is streamed to the fixed local daemon.
        result = run(
            ["docker", "--host", LOCAL_DOCKER, "image", "load"],
            stdin=stream,
            env=env,
            capture_output=True,
            timeout=300,
            check=False,
        )
    if result.returncode:
        raise RuntimeError("Reviewed retained-image archive could not be loaded")
    for image in IMAGE_IDS:
        result = run(
            [
                "docker",
                "--host",
                LOCAL_DOCKER,
                "image",
                "inspect",
                "--format",
                '{{.Id}}|{{.Os}}|{{.Architecture}}|{{.Descriptor.digest}}|{{index .Descriptor.annotations "config.digest"}}',
                image,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if (
            result.returncode
            or result.stdout.strip()
            != image + "|linux|amd64|" + image + "|" + CONFIG_DIGESTS[image]
        ):
            raise RuntimeError("Loaded retained-image identity or platform mismatch")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, default=ROOT / "config/ci_retained_policy_images.json")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    archive = validated_lock(args.lock)  # Fail before filesystem, network or Docker mutations.
    args.output.mkdir(parents=True, exist_ok=False)
    source = args.output / archive["name"]
    download(archive, source, token=os.environ.get("GITHUB_TOKEN", ""))
    load_archive(source, archive)
    (args.output / "receipt.json").write_text(
        json.dumps(
            {
                "repository": REPOSITORY,
                "asset_id": archive["asset_id"],
                "bytes": archive["bytes"],
                "sha256": archive["sha256"],
                "image_ids": list(IMAGE_IDS),
                "config_digests": CONFIG_DIGESTS,
                "pins": archive["pins"],
                "audit_report_sha256": archive["review"]["audit_report_sha256"],
                "loaded": True,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
