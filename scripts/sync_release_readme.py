#!/usr/bin/env python3
"""Generate homepage release blocks from the published feed and verified Git tag.

No cloud writes, Git mutations, package downloads or third-party dependencies.
Editorial review is explicit: per-version notes bind both README bodies and art.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "https://github.com/justintanghx/CostFlow"
CHANNEL = "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/costflow/velopack"
FEED_URL = f"{CHANNEL}/releases.win.json"
STATE_PATH = "docs/releases/published.json"
READMES = {"en": "README.md", "zh-CN": "README.zh-CN.md"}
REVIEW_PATHS = (
    *READMES.values(),
    "docs/assets/costflow-overview.svg",
    "docs/assets/costflow-workflow-en.svg",
    "docs/assets/costflow-workflow-zh.svg",
    "docs/assets/costflow-architecture-en.svg",
    "docs/assets/costflow-architecture-zh.svg",
)
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")


def version_key(value: str) -> tuple[int, ...]:
    if VERSION.fullmatch(value) is None:
        raise ValueError("release version must be stable major.minor.patch")
    return tuple(map(int, value.split(".")))


def block_pattern(name: str) -> re.Pattern[str]:
    return re.compile(
        rf"<!-- {name}:start -->\n.*?<!-- {name}:end -->", re.DOTALL
    )


def replace_block(text: str, name: str, body: str) -> str:
    if text.count(f"<!-- {name}:start -->") != 1 or text.count(f"<!-- {name}:end -->") != 1:
        raise ValueError(f"README must have exactly one {name} marker pair")
    result, count = block_pattern(name).subn(
        lambda _: f"<!-- {name}:start -->\n{body}\n<!-- {name}:end -->", text
    )
    if count != 1:
        raise ValueError(f"README {name} markers are malformed")
    return result


def review_digests(root: Path) -> dict[str, str]:
    result = {}
    for path in REVIEW_PATHS:
        content = (root / path).read_text(encoding="utf-8")
        if path in READMES.values():
            for name in ("release", "highlights"):
                content = replace_block(content, name, "")
        result[path] = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return result


def load_review(root: Path, version: str, *, verify_body: bool = True) -> dict:
    version_key(version)
    path = root / "docs/releases" / f"{version}.json"
    if not path.is_file():
        raise ValueError(f"review required: docs/releases/{version}.json")
    review = json.loads(path.read_text(encoding="utf-8"))
    if review.get("version") != version:
        raise ValueError("feature review version does not match release")
    if verify_body and review.get("review_sha256") != review_digests(root):
        raise ValueError("README text or diagrams changed; review and update review_sha256")
    for language in READMES:
        highlights = review.get("highlights", {}).get(language)
        if not isinstance(highlights, list) or not 1 <= len(highlights) <= 6:
            raise ValueError(f"review needs 1–6 {language} published highlights")
        if any(not isinstance(item, str) or not item.strip() or "\n" in item for item in highlights):
            raise ValueError("release highlights must be nonempty single lines")
    paths = review.get("source_paths")
    if not isinstance(paths, list) or not paths:
        raise ValueError("feature review needs tagged-source evidence paths")
    for path in paths:
        if not isinstance(path, str) or re.fullmatch(r"[A-Za-z0-9_./-]+", path) is None:
            raise ValueError("invalid source evidence path")
        if path.startswith("/") or ".." in path.split("/"):
            raise ValueError("source evidence path must be repository-relative")
    return review


def git_text(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=root, check=False, capture_output=True, encoding="utf-8"
    )
    if result.returncode:
        raise ValueError("tagged source is unavailable; fetch the published tag before checking")
    return result.stdout.strip()


def validate_source(root: Path, state: dict, review: dict) -> None:
    version = state["version"]
    version_key(version)
    tag_ref = f"refs/tags/v{version}"
    commit = git_text(root, "rev-parse", "--verify", f"{tag_ref}^{{commit}}")
    if state.get("source_commit") != commit:
        raise ValueError("published source commit differs from the release tag")
    source = git_text(root, "show", f"{tag_ref}:costflow/__init__.py")
    match = re.search(r'^__version__\s*=\s*[\'"]([^\'"]+)[\'"]', source, re.MULTILINE)
    if match is None or match[1] != version:
        raise ValueError("tagged application version differs from the published feed")
    for path in review["source_paths"]:
        git_text(root, "cat-file", "-e", f"{tag_ref}:{path}")
    asset = state.get("full_package", {})
    if (
        re.fullmatch(r"[0-9a-f]{64}", str(asset.get("sha256", ""))) is None
        or not str(asset.get("name", "")).startswith(f"CostFlow-{version}-")
        or not str(asset.get("name", "")).endswith("-full.nupkg")
        or not isinstance(asset.get("size"), int)
        or asset["size"] <= 0
    ):
        raise ValueError("published full-package identity is invalid")


def state_from_feed(root: Path, feed: dict, expected: str) -> dict:
    version_key(expected)
    assets = feed.get("Assets")
    if not isinstance(assets, list):
        raise ValueError("official feed has no Assets list")
    full = [a for a in assets if a.get("PackageId") == "CostFlow" and a.get("Type") == "Full"]
    if not full:
        raise ValueError("official feed has no CostFlow full packages")
    latest = max(full, key=lambda a: version_key(a["Version"]))
    version = latest["Version"]
    if version != expected:
        raise ValueError(f"live published version is {version}, expected {expected}; no files changed")
    if sum(a["Version"] == version for a in full) != 1:
        raise ValueError("official feed has duplicate latest full packages")
    review = load_review(root, version)
    state = {
        "version": version,
        "source_commit": git_text(root, "rev-parse", f"refs/tags/v{version}^{{commit}}"),
        "full_package": {
            "name": latest["FileName"],
            "sha256": latest["SHA256"].lower(),
            "size": latest["Size"],
        },
    }
    validate_source(root, state, review)
    prior = root / STATE_PATH
    if prior.exists() and version_key(json.loads(prior.read_text(encoding="utf-8"))["version"]) > version_key(version):
        raise ValueError("refusing a homepage version downgrade")
    return state


def _open_official(request):
    # Reuse the operator's HTTPS/no-redirect transport. urllib's default
    # redirect handler can consume an unbounded redirect body before our limit.
    try:
        from scripts.release_226_cos import _default_public_opener
    except ImportError:
        from release_226_cos import _default_public_opener
    try:
        return _default_public_opener()(request)
    except Exception as exc:
        close = getattr(exc, "close", None)
        if callable(close):
            close()
        raise ValueError("official channel request failed; no redirect or download fallback") from None


def read_official_feed() -> dict:
    request = urllib.request.Request(FEED_URL, headers={"Cache-Control": "no-cache"})
    with _open_official(request) as response:
        if response.url != FEED_URL:
            raise ValueError("unexpected official feed redirect")
        limit = 2 * 1024 * 1024
        declared = response.headers.get("Content-Length")
        if declared is not None:
            try:
                length = int(declared)
            except (TypeError, ValueError):
                raise ValueError("official feed has an invalid Content-Length") from None
            if length < 0 or length > limit:
                raise ValueError("official feed exceeds the documentation read limit")
        data = bytearray()
        while chunk := response.read(min(65536, limit - len(data) + 1)):
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError("official feed exceeds the documentation read limit")
        if declared is not None and len(data) != length:
            raise ValueError("official feed length differs from Content-Length")
    if len(data) > limit:
        raise ValueError("official feed exceeds the documentation read limit")
    return json.loads(data)


def verify_installer(version: str) -> None:
    url = f"{CHANNEL}/CostFlow-Full-Setup-{version}.exe"
    request = urllib.request.Request(url, method="HEAD")
    with _open_official(request) as response:
        if response.status != 200 or response.url != url or int(response.headers.get("Content-Length", "0")) <= 0:
            raise ValueError("official Full Setup is unavailable")


def verify_full_package(state: dict, *, verification_receipt: Path | None = None, public_opener=None) -> dict:
    """Reuse trusted package evidence plus a fresh public HEAD, never a body GET."""
    asset = state["full_package"]
    name = asset["name"]
    expected_hash = asset["sha256"]
    if (
        re.fullmatch(rf"CostFlow-{re.escape(state['version'])}-[0-9a-f]{{12}}-full\.nupkg", name)
        is None
        or not name.startswith(f"CostFlow-{state['version']}-{expected_hash[:12]}")
    ):
        raise ValueError("full package filename does not bind its feed SHA-256")
    if verification_receipt is None:
        raise ValueError("published full package requires an explicit trusted verification receipt; no automatic download")
    try:
        from scripts import release_226_cos as cos
    except ImportError:  # Direct script execution.
        import release_226_cos as cos
    channel = urllib.parse.urlsplit(CHANNEL)
    host = re.fullmatch(r"([a-z0-9-]+)\.cos\.([a-z0-9-]+)\.myqcloud\.com", channel.netloc)
    if channel.scheme != "https" or host is None:
        raise ValueError("published full package channel identity is invalid")
    store = cos.TencentCosObjectStore(
        None, host[1], region=host[2], environment="production", public_opener=public_opener,
    )
    try:
        store.load_verification_receipt(verification_receipt)
        result = store.recheck_public_receipt(channel.path.strip("/") + "/" + name)
    except cos.CosObjectStoreError as exc:
        raise ValueError(f"published full package verification stopped: {exc}") from None
    if result["bytes"] != asset["size"] or result["sha256"] != expected_hash:
        raise ValueError("published full package evidence differs from feed SHA-256/size")
    return result


def render(root: Path, state: dict, *, review_body: bool = True) -> dict[str, str]:
    version = state["version"]
    review = load_review(root, version, verify_body=review_body)
    validate_source(root, state, review)
    tag = f"{REPOSITORY}/tree/v{version}"
    if review.get("distribution") == "github":
        installer = f"{REPOSITORY}/releases/tag/v{version}"
        download_labels = {"en": "Release files", "zh-CN": "发布文件"}
    else:
        installer = f"{CHANNEL}/CostFlow-Full-Setup-{version}.exe"
        download_labels = {"en": "Full Setup mirror (COS)", "zh-CN": "备用下载（COS Full Setup）"}
    output = {}
    for language, path in READMES.items():
        if language == "en":
            release = f"**Published desktop release: [{version}]({tag}) · Windows x64**\n\n[Install from GitHub](docs/GITHUB_INSTALL.md) · [{download_labels[language]}]({installer}) · [Source tag]({tag})\n\nFollow the GitHub guide for a new installation. For an existing installation, use the in-app update prompt."
            heading = f"**Available in {version}**"
            source = "Published source"
        else:
            release = f"**桌面端已发布版本：[{version}]({tag}) · Windows x64**\n\n[从 GitHub 安装](docs/GITHUB_INSTALL.md) · [{download_labels[language]}]({installer}) · [源码标签]({tag})\n\n首次安装请按 GitHub 指南操作。已安装用户请使用软件内的更新提示。"
            heading = f"**{version} 已发布能力**"
            source = "已发布源码"
        highlights = heading + "\n\n" + "\n".join(f"- {item}" for item in review["highlights"][language])
        highlights += f"\n\n{source}: [`{state['source_commit'][:12]}`]({REPOSITORY}/commit/{state['source_commit']})."
        text = (root / path).read_text(encoding="utf-8")
        output[path] = replace_block(replace_block(text, "release", release), "highlights", highlights)
    return output


def update(root: Path, state: dict, *, check: bool, review_body: bool = True) -> list[str]:
    output = render(root, state, review_body=review_body)
    output[STATE_PATH] = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
    changed = [p for p, content in output.items() if not (root / p).exists() or (root / p).read_text(encoding="utf-8") != content]
    if check and changed:
        raise ValueError("generated release documentation is stale: " + ", ".join(changed))
    if not check:
        for path in changed:
            (root / path).write_text(output[path], encoding="utf-8", newline="\n")
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="offline consistency check (default)")
    mode.add_argument("--refresh", action="store_true", help="read live feed/installer and update local documentation")
    mode.add_argument("--review-digests", action="store_true", help="print body/art hashes after editorial review")
    parser.add_argument("--expected-version", help="required for refresh; prevents accidental release selection")
    parser.add_argument("--review-version", help="require candidate notes and body/diagram review before Build")
    args = parser.parse_args(argv)
    try:
        if args.review_digests:
            print(json.dumps(review_digests(ROOT), indent=2))
            return 0
        if args.review_version:
            load_review(ROOT, args.review_version)
        if args.refresh:
            if not args.expected_version:
                raise ValueError("--refresh requires --expected-version")
            state = state_from_feed(ROOT, read_official_feed(), args.expected_version)
            verify_installer(state["version"])
        else:
            state = json.loads((ROOT / STATE_PATH).read_text(encoding="utf-8"))
            if args.expected_version and state["version"] != args.expected_version:
                raise ValueError("homepage has not advanced to the expected published version")
        # A candidate may change static copy before publication. Its new review
        # binds that copy; the still-published version retains its old highlights.
        review_body = not args.review_version or args.review_version == state["version"]
        changed = update(ROOT, state, check=not args.refresh, review_body=review_body)
        print(f"README release {state['version']}: {'updated ' + ', '.join(changed) if changed else 'consistent; no changes'}")
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"README release check failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
