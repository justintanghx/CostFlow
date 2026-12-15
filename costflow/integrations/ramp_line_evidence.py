"""Read additional Ramp evidence without editing the original statement."""

import json
import re


def ramp_inputs(source):
    packet = source.get("raw_json")
    if isinstance(packet, str):
        try:
            packet = json.loads(packet)
        except ValueError:
            packet = None
    packet = packet if isinstance(packet, dict) else {}
    fields = packet.get("canonical_fields") or packet.get("canonical") or {}
    raw = packet.get("raw_values") or {}
    if not isinstance(fields, dict) or not isinstance(raw, dict):
        return "", "", "", ""
    line = str(fields.get("line_memo") or raw.get("Line Memo") or "").strip()
    user = str(fields.get("user") or raw.get("User") or "").strip()
    if user:
        line = re.sub(r"^" + re.escape(user) + r"(?:\s*[-–—:]\s*|$)", "", line, flags=re.I)
    if line.casefold() == str(fields.get("memo") or "").strip().casefold():
        line = ""
    # Headers usually describe a card statement covering many unrelated lines.
    header = str(raw.get("Header Memo") or "").strip()
    if (not line and not str(fields.get("memo") or "").strip()
            and re.match(r"^(?:project|job(?: site)?|work (?:order|description))\s*[:#-]", header, re.I)
            and not re.search(r"[|\n;]|\b(?:statement|transactions|card|batch)\b", header, re.I)):
        line = header
    if re.search(r"\b(?:bill to|remit(?:tance)? to|vendor address|cardholder|card transactions)\b", line, re.I):
        line = ""
    return (line, *(str(raw.get(key) or "").strip() for key in (
        "Accounting Merchant", "Intacct Vendor", "Intacct Vendor ID")))


def ramp_work(source, work):
    if source.get("source_key") != "ramp":
        return work
    line = ramp_inputs(source)[0]
    if not line or line.casefold() in work.casefold():
        return work
    return (work + "\n" + line).strip()
