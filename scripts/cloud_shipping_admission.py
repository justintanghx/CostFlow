"""Credential-free admission engine embedded byte-for-byte in the runner gate."""
import datetime as dt
import hashlib
import json
import math
import os
import re
import sys


class AdmissionError(RuntimeError):
    """Fixed public diagnostic only."""


def require(condition, code):
    if not condition:
        raise AdmissionError(code)


def decode(raw):
    def pairs(items):
        value = {}
        for key, item in items:
            require(key not in value, "admission-json")
            value[key] = item
        return value
    try:
        return json.loads(raw, object_pairs_hook=pairs,
                          parse_constant=lambda _: require(False, "admission-json"))
    except (ValueError, UnicodeError, TypeError):
        raise AdmissionError("admission-json") from None


def utc(value):
    require(isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", value), "admission-utc")
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise AdmissionError("admission-utc") from None


def number(value):
    require(type(value) in {int, float}, "admission-type")
    try:
        require(math.isfinite(value), "admission-number")
    except OverflowError:
        raise AdmissionError("admission-number") from None
    return value


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def validate(raw, now, policy, expected_sha256=None):
    require(isinstance(raw, bytes) and len(raw) <= policy["maximum_bytes"], "admission-size")
    if expected_sha256 is not None:
        require(isinstance(expected_sha256, str) and re.fullmatch(r"[0-9a-f]{64}", expected_sha256)
                and digest(raw) == expected_sha256, "admission-hash")
    try:
        value = decode(raw.decode("utf-8"))
    except UnicodeError:
        raise AdmissionError("admission-json") from None
    fixed = policy["fixed_fields"]
    require(isinstance(value, dict) and set(value) == set(fixed) | {
        "checked_utc", "fresh_free_units_remaining", "artifact_existing_bytes", "reservation_ledger"}, "admission-schema")
    for key, expected in fixed.items():
        actual = value[key]
        if key.endswith("_usd"):
            require(number(actual) == expected == 0, "admission-budget")
        else:
            require(type(actual) is type(expected) and actual == expected, "admission-type")
    checked = utc(value["checked_utc"])
    require(now.tzinfo is not None and now.utcoffset() == dt.timedelta(0), "admission-utc")
    require(0 <= (now - checked).total_seconds() <= policy["maximum_age_seconds"], "admission-age")
    require(now < utc(policy["artifact_expiry_utc"]), "admission-artifact-expired")
    used = value["artifact_existing_bytes"]
    require(type(used) is int and used >= 0 and used + policy["artifact_reserve_bytes"] <= fixed["artifact_cumulative_cap_bytes"], "admission-artifact-cap")
    ledger = value["reservation_ledger"]
    require(isinstance(ledger, dict) and set(ledger) == {"schema", "source", "owner_login", "checked_utc", "basis", "entries"}, "admission-ledger")
    require(ledger["schema"] == "costflow.resource_reservation_ledger.v1"
            and ledger["source"] == "owner-reviewed-actual-ledger"
            and ledger["owner_login"] == policy["owner_login"]
            and ledger["checked_utc"] == value["checked_utc"]
            and ledger["basis"] == "official-remaining-before-reservations", "admission-ledger-source")
    entries = ledger["entries"]
    require(isinstance(entries, list) and 1 <= len(entries) <= 100, "admission-ledger")
    ids, others, observation = set(), [], []
    for entry in entries:
        require(isinstance(entry, dict) and set(entry) == {"reservation_id", "free_units", "purpose"}, "admission-ledger")
        identity = entry["reservation_id"]
        require(isinstance(identity, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", identity)
                and identity not in ids, "admission-ledger-duplicate")
        ids.add(identity)
        units = number(entry["free_units"])
        require(units > 0, "admission-ledger")
        if identity == policy["observation_reservation_id"]:
            require(entry["purpose"] == "this-observation" and units == fixed["observation_free_units_required"], "admission-ledger-observation")
            observation.append(units)
        else:
            require(entry["purpose"] == "approved-existing-work", "admission-ledger-source")
            others.append(units)
    try:
        retained = math.fsum(others)
        total = math.fsum(others + observation)
    except OverflowError:
        raise AdmissionError("admission-number") from None
    require(math.isfinite(total) and len(observation) == 1, "admission-ledger-observation")
    # This is the reviewed floor for this campaign, not a claimed future balance.
    require(retained >= policy["existing_reservations_floor_units"], "admission-ledger-floor")
    require(number(value["fresh_free_units_remaining"]) >= total, "admission-budget")
    return value


def main():
    try:
        require(sys.version_info >= (3, 11), "admission-runtime")
        policy = decode(os.environ.get("COSTFLOW_ADMISSION_POLICY_JSON", ""))
        require(isinstance(policy, dict), "admission-policy")
        raw = os.environ.get("RESOURCE_ADMISSION_JSON", "").encode("utf-8")
        value = validate(raw, dt.datetime.now(dt.UTC), policy,
                         os.environ.get("RESOURCE_ADMISSION_SHA256", ""))
        print(json.dumps({"admission_validated": True, "checked_utc": value["checked_utc"],
                          "admission_sha256": digest(raw)}))
        return 0
    except Exception as error:
        print(json.dumps({"admission_validated": False,
                          "failure": str(error) if isinstance(error, AdmissionError) else "admission-operation"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
