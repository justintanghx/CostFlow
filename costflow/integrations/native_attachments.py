"""Stable Lark approval references. Signed file URLs are resolved only on demand."""
from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import parse_qs, quote, urlsplit
from uuid import UUID

APPROVAL_LINK = "https://applink.larksuite.com/client/mini_program/open?mode=appCenter&appId=cli_9c7cc8a9a9edd105&path="


def approval_link(code):
    path = f"pc/pages/in-process/index?instanceId={str(UUID(str(code))).upper()}"
    return APPROVAL_LINK + quote(path, safe="")


def signed_approval_file(value):
    try:
        url = urlsplit(value)
        query = parse_qs(url.query)
        return bool(url.scheme == "https" and not url.fragment
                    and re.fullmatch(r"lf[0-9]+-approval-file-sign\.larksuitecdn\.com", url.netloc)
                    and url.path.startswith("/") and query.get("x-signature")
                    and len(query.get("x-expires", [])) == 1 and query["x-expires"][0].isdigit())
    except (ValueError, TypeError, AttributeError):
        return False


def approval_files(form):
    """Use file controls only, never URLs typed in a memo or on a linked supplier form."""
    if isinstance(form, str):
        form = json.loads(form)
    for cell in form:
        if not isinstance(cell, dict) or cell.get("type") not in {"attachmentV2", "image"}:
            continue
        files = cell.get("value")
        if not isinstance(files, list):
            continue
        ext = cell.get("ext")
        labels = [ext] if len(files) == 1 else str(ext or "").split(",")
        for pos, url in enumerate(files):
            if not isinstance(url, str):
                continue
            # Approval returns a client-only #/obj/obj.ext hint. It is not
            # part of the signed download and never belongs in a request.
            url, _, hint = url.partition("#")
            if not signed_approval_file(url):
                continue
            name = labels[pos] if len(labels) == len(files) else ""
            if not isinstance(name, str) or name == "<nil>" or re.search(r"[/\\\x00-\x1f]", name):
                name = ""
            if not name and re.fullmatch(r"/obj/obj\.[a-z0-9]{2,6}", hint, re.I):
                name = "attachment." + hint.split(".")[-1]
            yield {"control": cell["id"], "position": pos, "name": name.strip()[:240],
                   "object": hashlib.sha256(urlsplit(url).path.encode()).hexdigest(),
                   "type": cell["type"]}, url


def apply_file_observations(values, form, packet):
    files = [meta for meta, _ in approval_files(form)]
    # Keep explicit export preview keys. They are independent of instance codes.
    link = str(values.get("url") or "").strip()
    managed = link.startswith(APPROVAL_LINK)
    if not files and any(c.get("type") in {"attachmentV2", "image"} and c.get("value") for c in form):
        return
    if files or managed or not link:
        packet["approval_files"] = files
    if files:
        items = packet.get("native_details") or []
        if len(items) == 1:
            items[0]["attachment_names"] = [f["name"] for f in files if f["type"] == "attachmentV2" and f["name"]]
        if not link or managed:
            values["url"] = approval_link(packet["instance_code"])
        values.update(has_attachment="Yes", attachment_count=str(len(files)))
    elif managed or not link:
        values.update(has_attachment="无", attachment_count="", url="")
