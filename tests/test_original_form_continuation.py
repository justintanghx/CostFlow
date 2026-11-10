import pytest

from business_api import original_form_capture_cache as cache
from costflow.services import original_form_continuation as continuation
from costflow.services.business_api_client import BusinessApiError


class Settings:
    values = {}

    def __init__(self, db):
        pass

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value


class Client:
    def __init__(self, mode="ok"):
        self.runs = {}
        self.calls = []
        self.mode = mode
        self.once = False
        self.commits = 0

    def _actor_session(self):
        return "s1"

    def _request(self, method, path, *, payload, **kwargs):
        self.calls.append((path, payload))
        if path == "/source/refresh/begin":
            existing = next((r for r in self.runs.values() if r["begin_key"] == payload["begin_key"]), None)
            if existing:
                return existing
            rid = str(len(self.runs) + 1)
            self.runs[rid] = {
                "run_id": rid,
                "status": "collecting",
                "begin_key": payload["begin_key"],
            }
            if self.mode == "begin_timeout" and not self.once:
                self.once = True
                raise BusinessApiError("Unknown", code="network_error")
            return self.runs[rid]
        if path == "/source/refresh/original-forms":
            run = next(r for r in self.runs.values() if r["begin_key"] == payload["begin_key"])
            if self.mode == "deny":
                raise BusinessApiError("Denied", code="lark_read_document_or_scope_forbidden")
            if self.mode == "expire" and payload["capture_id"] and not self.once:
                self.once = True
                run["status"] = "failed"
                raise BusinessApiError("Expired", code="original_form_capture_expired")
            if run["status"] != "succeeded":
                self.commits += 1
            run["status"] = "succeeded"
            if self.mode == "timeout" and not self.once:
                self.once = True
                raise BusinessApiError("Unknown", code="network_error")
            return {
                "result": {"original_form_record_keys": payload["record_keys"]},
                "capture_id": "cache",
            }
        return self.runs[path.rsplit("/", 1)[-1]]


@pytest.fixture(autouse=True)
def reset(monkeypatch):
    Settings.values = {}
    cache._ENTRIES.clear()
    monkeypatch.setattr(continuation, "SettingsDAO", Settings)


def response(count=501):
    return {
        "source_key": "speed_lark",
        "source_batch_id": "b1",
        "changed_record_keys": [str(i) for i in range(count)],
    }


def test_more_than_500_continues_all_batches_reusing_capture():
    client = Client()
    result = continuation.continue_original_forms(client, None, response())
    assert result == {"status": "completed", "completed": 501, "remaining": 0}
    calls = [body for path, body in client.calls if path.endswith("original-forms")]
    assert [len(x["record_keys"]) for x in calls] == [250, 250, 1]
    assert [x["capture_id"] for x in calls] == ["", "cache", "cache"]
    assert client.commits == 3


def test_unknown_outcome_is_read_before_resume_not_duplicate_commit():
    client = Client("timeout")
    first = continuation.continue_original_forms(client, None, response(1))
    assert first["status"] == "pending" and client.commits == 1
    before = len(client.calls)
    result = continuation.continue_original_forms(client, None, response(1))
    assert client.calls[before][1]["action"] == "read"
    assert result["status"] == "completed" and client.commits == 1


def test_expiration_only_recaptures_unfinished_batch_and_denial_stops():
    client = Client("expire")
    result = continuation.continue_original_forms(client, None, response())
    assert result["status"] == "completed" and client.commits == 3
    calls = [body for path, body in client.calls if path.endswith("original-forms")]
    assert calls[1]["record_keys"] == calls[2]["record_keys"]
    assert calls[2]["capture_id"] == ""
    client = Client("deny")
    result = continuation.continue_original_forms(client, None, response(1))
    assert result["status"] == "blocked" and client.commits == 0
    assert sum(path.endswith("original-forms") for path, _ in client.calls) == 1


def test_capture_bound_to_owner_source_business_hash_not_installed_proof(monkeypatch):
    owner = ("local", "u", "s", "speed_lark")
    row = {
        "record_key": "k",
        "source_key": "speed_lark",
        "amount": "1",
        "raw_json": {"original": 1},
    }
    hashes = cache.business_snapshot([row], "speed_lark")
    key = cache.put_capture(owner, hashes, [{"source_identity": ["speed_lark", "k"], "record": "minimal"}])
    row["raw_json"]["_original_form"] = {"trusted_installed": True}
    assert cache.get_capture(key, owner, cache.business_snapshot([row], "speed_lark"))
    with pytest.raises(ValueError, match="owner_mismatch"):
        cache.get_capture(key, ("local", "other", "s", "speed_lark"), hashes)
    row["amount"] = "2"
    with pytest.raises(ValueError, match="source_changed"):
        cache.get_capture(key, owner, cache.business_snapshot([row], "speed_lark"))
    cache._ENTRIES[key] = (owner, 0, cache._ENTRIES[key][2])
    with pytest.raises(ValueError, match="expired"):
        cache.get_capture(key, owner, hashes)


def test_begin_timeout_recovers_same_idempotent_lease_before_install():
    client = Client("begin_timeout")
    first = continuation.continue_original_forms(client, None, response(1))
    assert first["status"] == "pending" and client.commits == 0
    result = continuation.continue_original_forms(client, None, response(1))
    assert result["status"] == "completed"
    assert len(client.runs) == client.commits == 1
    starts = [body for path, body in client.calls if path.endswith("/begin")]
    assert len(starts) == 2 and starts[0] == starts[1]
