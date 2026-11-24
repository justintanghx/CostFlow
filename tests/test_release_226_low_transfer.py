"""Only tiny synthetic objects cross the injected COS and public transports."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

import crcmod
import pytest

from scripts import release_226_cos as cos

KEY = "probe/CostFlow-win-Setup-2.4.29.exe"
VERSION = "2.4.29"
BUCKET = "release-bucket-123"
REGION = "ap-shanghai"
CRC = crcmod.mkCrcFun(0x142F0E1EBA9EA3693, initCrc=0, xorOut=0xFFFFFFFFFFFFFFFF, rev=True)


def sha(body):
    return hashlib.sha256(body).hexdigest()


def control(key):
    return key.rsplit("/", 1)[-1] in {"releases.win.json", "release-promotion.lock.json"}


class Missing(Exception):
    def get_status_code(self):
        return 404


class Response(io.BytesIO):
    def __init__(self, body, headers, url, method="GET"):
        super().__init__(body)
        self.headers, self.url, self.method = headers, url, method
        self.read_bytes = 0

    def getcode(self):
        return 200

    def geturl(self):
        return self.url

    def read(self, *args):
        assert self.method != "HEAD", "HEAD must not consume a response body"
        chunk = super().read(*args)
        self.read_bytes += len(chunk)
        return chunk


class Client:
    def __init__(self):
        self.objects = {KEY: b"tiny signed synthetic object"}
        self.overrides = {}
        self.calls = []
        self.public_calls = []
        self.allow_payload_get = False
        self.put_crc = True

    def headers(self, key):
        body = self.objects[key]
        headers = {
            "Content-Length": str(len(body)),
            "ETag": '"opaque-object-identity"',
            "x-cos-hash-crc64ecma": str(CRC(body)),
            "Last-Modified": "Fri, 06 Nov 2026 00:00:00 GMT",
            "Cache-Control": cos._cache_control_for_key(key),
        }
        headers.update(self.overrides.get(key, {}))
        return {k: v for k, v in headers.items() if v is not None}

    def send_request(self, method, **kwargs):
        return SimpleNamespace(status_code=204 if method == "DELETE" else 200)

    def get_bucket_versioning(self, **kwargs):
        return {}

    def head_object(self, **kwargs):
        self.calls.append(("HEAD", kwargs["Key"]))
        if kwargs["Key"] not in self.objects:
            raise Missing()
        return self.headers(kwargs["Key"])

    def get_object(self, **kwargs):
        key = kwargs["Key"]
        self.calls.append(("GET", key))
        assert control(key) or self.allow_payload_get, "implicit payload GET"
        if "IfMatch" in kwargs:
            assert kwargs["IfMatch"] == self.headers(key)["ETag"]
        raw = io.BytesIO(self.objects[key])
        return {**self.headers(key), "Body": SimpleNamespace(get_raw_stream=lambda: raw)}

    def put_object(self, **kwargs):
        key = kwargs["Key"]
        self.calls.append(("PUT", key))
        self.send_request("PUT")
        if kwargs.get("IfNoneMatch") == "*" and key in self.objects:
            raise ValueError("must not overwrite an immutable object")
        self.objects[key] = kwargs["Body"].read()
        result = {"ETag": self.headers(key)["ETag"]}
        if self.put_crc:
            result["x-cos-hash-crc64ecma"] = str(CRC(self.objects[key]))
        return result

    def delete_object(self, **kwargs):
        self.calls.append(("DELETE", kwargs["Key"]))
        self.send_request("DELETE")
        self.objects.pop(kwargs["Key"])
        return {}

    def public(self, request):
        key = urllib.parse.unquote(urllib.parse.urlsplit(request.full_url).path.lstrip("/"))
        method = request.get_method()
        self.public_calls.append((method, key))
        assert method == "HEAD" or control(key) or self.allow_payload_get
        body = b"" if method == "HEAD" else self.objects[key]
        return Response(body, self.headers(key), request.full_url, method)


def store(client):
    return cos.TencentCosObjectStore(
        client, BUCKET, region=REGION, environment="production", public_opener=client.public,
    )


def bind(target, client, tmp_path, key=KEY):
    path = tmp_path / Path(key).name
    path.write_bytes(client.objects[key])
    target.bind_local_asset(key, path=path, sha256=sha(path.read_bytes()),
                            size=path.stat().st_size, release_version=VERSION)
    return path


def test_inspect_refuses_unproven_payload_without_implicit_get():
    client = Client()
    try:
        store(client).inspect(KEY)
    except cos.CosObjectStoreError:
        pass
    assert client.calls == [("HEAD", KEY)]
    assert client.public_calls == []


def test_readback_refuses_unproven_payload_without_implicit_get():
    client = Client()
    try:
        store(client).readback(KEY, cache_bypass=True)
    except cos.CosObjectStoreError:
        pass
    assert not any(method == "GET" for method, _key in client.calls + client.public_calls)


def test_crc64_uses_the_cos_documented_vector(tmp_path):
    path = tmp_path / "vector"
    path.write_bytes(b"123456789")
    assert cos._local_fingerprint(path) == {
        "bytes": 9, "sha256": sha(b"123456789"), "crc64ecma": "11051210869376104954",
    }


def test_local_signed_descriptor_uses_only_provider_and_public_heads(tmp_path):
    client = Client()
    target = store(client)
    bind(target, client, tmp_path)
    assert target.inspect(KEY)["sha256"] == sha(client.objects[KEY])
    result = target.readback(KEY, cache_bypass=True)
    assert result["verification"]["method"] == "local_sha256_cos_crc64"
    assert result["verification"]["remote_full_body_sha256_verified"] is False
    assert result["verification"]["body_bytes_downloaded"] == 0
    assert client.calls == [("HEAD", KEY), ("HEAD", KEY)]
    assert client.public_calls == [("HEAD", KEY)]


def verified_once(client, tmp_path, key=KEY):
    target = store(client)
    path = tmp_path / "trusted-full-verification.json"
    client.allow_payload_get = True
    result = target.verify_full_object(
        key, release_version=VERSION, expected_sha256=sha(client.objects[key]),
        expected_bytes=len(client.objects[key]), confirmation=cos.FULL_VERIFY_CONFIRMATION,
        output_path=path,
    )
    client.allow_payload_get = False
    return path, result


def test_one_explicit_tiny_full_verification_is_reused_without_more_gets(tmp_path):
    client = Client()
    path, original = verified_once(client, tmp_path)
    assert original["verification"]["remote_full_body_sha256_verified"] is True
    assert original["verification"]["body_bytes_downloaded"] == len(client.objects[KEY])
    target = store(client)
    target.load_verification_receipt(path)
    for _ in range(3):
        result = target.readback(KEY, cache_bypass=True)
        assert result["sha256"] == original["sha256"]
        proof = result["verification"]
        assert proof["method"] == "trusted_receipt_head"
        assert proof["receipt_sha256"] == sha(path.read_bytes())
        assert proof["body_bytes_downloaded"] == 0
        assert proof["remote_full_body_sha256_verified"] is False
    assert [method for method, _ in client.public_calls].count("GET") == 1


@pytest.mark.parametrize("change", [
    {"ETag": '"another-object"'}, {"Content-Length": "99"},
    {"x-cos-hash-crc64ecma": "0"}, {"x-cos-hash-crc64ecma": None},
    {"Last-Modified": "Sat, 07 Nov 2026 00:00:00 GMT"}, {"x-cos-version-id": "new-version"},
])
def test_object_generation_or_checksum_change_refuses_receipt_reuse(tmp_path, change):
    client = Client()
    path, _ = verified_once(client, tmp_path)
    client.overrides[KEY] = change
    target = store(client)
    target.load_verification_receipt(path)
    with pytest.raises(cos.CosObjectStoreError, match="verification|CRC64"):
        target.readback(KEY, cache_bypass=True)
    assert [method for method, _ in client.public_calls].count("GET") == 1


@pytest.mark.parametrize("field,value", [
    ("bucket", "other-bucket"), ("region", "ap-other"),
    ("environment", "staging"), ("release_version", "2.4.26"),
    ("remote_key", "probe/CostFlow-win-Setup-2.4.26.exe"),
])
def test_receipt_cannot_move_to_another_object_destination_or_release(tmp_path, field, value):
    client = Client()
    path, original = verified_once(client, tmp_path)
    original["verification"]["object"][field] = value
    path.write_text(json.dumps(original), encoding="utf-8")
    with pytest.raises(cos.CosObjectStoreError, match="receipt"):
        store(client).load_verification_receipt(path)
    assert [method for method, _ in client.public_calls].count("GET") == 1


def test_old_receipt_without_object_identity_is_not_silently_upgraded(tmp_path):
    client = Client()
    path = tmp_path / "old-receipt.json"
    path.write_text(json.dumps({
        "schema": cos.OBJECT_VERIFICATION_SCHEMA, "ready": True,
        "destination": store(client).destination_identity("probe"), "remote_key": KEY,
        "release_version": VERSION, "bytes": len(client.objects[KEY]), "sha256": sha(client.objects[KEY]),
    }), encoding="utf-8")
    with pytest.raises(cos.CosObjectStoreError, match="bound object evidence"):
        store(client).load_verification_receipt(path)
    assert client.calls == client.public_calls == []


def test_user_sha_metadata_cannot_replace_body_or_trusted_evidence():
    client = Client()
    client.overrides[KEY] = {"x-cos-meta-sha256": sha(client.objects[KEY])}
    with pytest.raises(cos.CosObjectStoreError, match="verification"):
        store(client).inspect(KEY)
    assert client.calls == [("HEAD", KEY)]


def test_missing_server_crc_refuses_local_verification_without_fallback_get(tmp_path):
    client = Client()
    target = store(client)
    bind(target, client, tmp_path)
    client.overrides[KEY] = {"x-cos-hash-crc64ecma": None}
    with pytest.raises(cos.CosObjectStoreError, match="CRC64"):
        target.readback(KEY, cache_bypass=True)
    assert client.calls == [("HEAD", KEY)]
    assert client.public_calls == []


def test_new_upload_requires_response_crc_and_fresh_heads_without_payload_get(tmp_path):
    client = Client()
    target = store(client)
    path = bind(target, client, tmp_path)
    del client.objects[KEY]
    target.upload_if_unchanged(path, KEY, expected_remote_sha256=None)
    result = target.readback(KEY, cache_bypass=True)
    assert result["verification"]["method"] == "upload_crc64_local_sha256"
    assert client.calls == [("PUT", KEY), ("HEAD", KEY)]
    assert client.public_calls == [("HEAD", KEY)]


def test_unverified_upload_is_not_retried_or_downgraded_to_a_get(tmp_path):
    client = Client()
    target = store(client)
    path = bind(target, client, tmp_path)
    del client.objects[KEY]
    client.put_crc = False
    with pytest.raises(cos.CosObjectStoreError, match="CRC64"):
        target.upload_if_unchanged(path, KEY, expected_remote_sha256=None)
    with pytest.raises(cos.CosObjectStoreError, match="already attempted"):
        target.upload_if_unchanged(path, KEY, expected_remote_sha256=None)
    with pytest.raises(cos.CosObjectStoreError, match="unresolved"):
        target.readback(KEY, cache_bypass=True)
    assert [method for method, _ in client.calls].count("PUT") == 1
    assert not any(method == "GET" for method, _ in client.calls + client.public_calls)


def test_public_head_failure_never_falls_back_to_a_full_get(tmp_path):
    client = Client()
    target = store(client)
    bind(target, client, tmp_path)

    def fail(request):
        client.public_calls.append((request.get_method(), KEY))
        raise TimeoutError("secret details must not escape")

    target._public_opener = fail
    with pytest.raises(cos.CosObjectStoreError, match="public HEAD") as caught:
        target.readback(KEY, cache_bypass=True)
    assert "secret" not in str(caught.value)
    assert client.public_calls == [("HEAD", KEY)]


def test_full_verification_failure_is_one_shot_and_never_saves_a_success(tmp_path):
    client = Client()
    client.allow_payload_get = True
    target = store(client)
    path = tmp_path / "failed.json"
    for _ in range(2):
        with pytest.raises(cos.CosObjectStoreError):
            target.verify_full_object(
                KEY, release_version=VERSION, expected_sha256="0" * 64,
                expected_bytes=len(client.objects[KEY]), confirmation=cos.FULL_VERIFY_CONFIRMATION,
                output_path=path,
            )
    assert not path.exists()
    assert [method for method, _ in client.public_calls].count("GET") == 1


def test_control_objects_have_a_bounded_body_and_no_implicit_large_download():
    client = Client()
    key = "probe/releases.win.json"
    client.objects[key] = b"{}"
    client.overrides[key] = {"Content-Length": str(cos._MAX_CONTROL_BYTES + 1)}
    with pytest.raises(cos.CosObjectStoreError, match="bounded read limit"):
        store(client).inspect(key)
    assert client.calls == [("HEAD", key)]


def prepared(tmp_path):
    spec = importlib.util.spec_from_file_location("release_tail_fixture", Path(__file__).with_name("test_release_226_tail.py"))
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    return helper._prepare(tmp_path)


@pytest.mark.parametrize("apply", [False, True])
def test_real_tail_dry_run_or_skip_uses_no_payload_get_and_feed_is_last(tmp_path, apply):
    tail, inputs, manifest_path, manifest = prepared(tmp_path)
    client = Client()
    prefix = manifest["destination"]["prefix"]
    feed_key = prefix + "/releases.win.json"
    signed = json.loads(Path(inputs["signed_build"]).read_text(encoding="utf-8"))
    previous_feed = Path(signed["previous_feed"]["path"]).read_bytes()
    client.objects = {feed_key: previous_feed}
    first = manifest["assets"][0]
    client.objects[prefix + "/" + first["name"]] = Path(first["path"]).read_bytes()
    target = cos.TencentCosObjectStore(client, manifest["destination"]["bucket"],
                                     region=manifest["destination"]["region"],
                                     environment="production", public_opener=client.public)
    result = tail.promote_assets(
        manifest_path, object_store=target, prefix=prefix, apply=apply,
        confirmation=tail.APPLY_CONFIRMATION if apply else None,
        output_path=tmp_path / ("promoted.json" if apply else "plan.json"),
    )
    assert not any(method == "GET" and not control(key) for method, key in client.calls + client.public_calls)
    if apply:
        assert result["feed_published_last"] is True
        assert result["write_order"][-1] == feed_key
        assert result["promotion_lock"]["release_state"] == "released"
        assert result["asset_readbacks"][0]["verification"]["body_bytes_downloaded"] == 0
        assert result["feed_readback"]["verification"]["remote_full_body_sha256_verified"] is True
    else:
        assert result["actions"][0]["action"] == "skip"
        assert not any(method in {"PUT", "DELETE"} for method, _ in client.calls)
        assert client.public_calls == []


def test_descriptor_cannot_label_metadata_proof_as_full_body_sha256():
    with pytest.raises(ValueError, match="evidence type"):
        cos.release_226_tail._remote_descriptor({
            "bytes": 3, "sha256": sha(b"abc"),
            "verification": {"method": "local_sha256_cos_crc64",
                             "remote_full_body_sha256_verified": True, "body_bytes_downloaded": 3},
        }, label="synthetic")


def test_readme_reuses_the_same_receipt_with_only_public_head(tmp_path, monkeypatch):
    from scripts import sync_release_readme as docs

    client = Client()
    body = b"tiny full package, not a real distribution"
    name = f"CostFlow-{VERSION}-{sha(body)[:12]}-full.nupkg"
    key = "probe/" + name
    client.objects = {key: body}
    path, original = verified_once(client, tmp_path, key)
    before = list(client.calls)
    monkeypatch.setattr(docs, "CHANNEL", f"https://{BUCKET}.cos.{REGION}.myqcloud.com/probe")
    state = {"version": VERSION, "full_package": {"name": name, "size": len(body), "sha256": sha(body)}}
    result = docs.verify_full_package(state, verification_receipt=path, public_opener=client.public)
    assert result["sha256"] == original["sha256"]
    assert result["verification"]["checked_via"] == ["public_head"]
    assert result["verification"]["body_bytes_downloaded"] == 0
    assert client.calls == before, "README verification must not need SDK credentials"
    assert client.public_calls[-1] == ("HEAD", key)
    client.overrides[key] = {"ETag": '"changed"'}
    with pytest.raises(ValueError, match="changed"):
        docs.verify_full_package(state, verification_receipt=path, public_opener=client.public)
    assert [method for method, _ in client.public_calls].count("GET") == 1


def test_failed_payload_crc_never_publishes_feed_or_releases_uncertain_lock(tmp_path):
    tail, inputs, manifest_path, manifest = prepared(tmp_path)
    signed = json.loads(Path(inputs["signed_build"]).read_text(encoding="utf-8"))
    previous_feed = Path(signed["previous_feed"]["path"]).read_bytes()
    prefix = manifest["destination"]["prefix"]
    feed_key = prefix + "/releases.win.json"
    lock_key = prefix + "/release-promotion.lock.json"
    client = Client()
    client.objects = {feed_key: previous_feed}
    client.put_crc = False
    target = cos.TencentCosObjectStore(client, manifest["destination"]["bucket"],
                                     region=manifest["destination"]["region"],
                                     environment="production", public_opener=client.public)
    output = tmp_path / "must-not-pass.json"
    with pytest.raises(cos.CosObjectStoreError, match="CRC64"):
        tail.promote_assets(manifest_path, object_store=target, prefix=prefix, apply=True,
                            confirmation=tail.APPLY_CONFIRMATION, output_path=output)
    assert not output.exists()
    assert client.objects[feed_key] == previous_feed
    assert lock_key in client.objects
    assert not any(method == "PUT" and key == feed_key for method, key in client.calls)
    assert not any(method == "DELETE" for method, key in client.calls)
    assert not any(method == "GET" and not control(key) for method, key in client.calls + client.public_calls)


@pytest.mark.parametrize("change", [
    {"Content-Length": "999999999"}, {"ETag": "new-generation"},
    {"x-cos-hash-crc64ecma": "0"}, {"Last-Modified": "changed"},
    {"x-cos-version-id": "changed"}, {"Content-Length": None},
])
def test_explicit_get_rejects_changed_headers_before_any_body(tmp_path, change):
    client = Client()
    target = store(client)
    headers = client.headers(KEY)
    headers.update(change)
    headers = {k: v for k, v in headers.items() if v is not None}
    responses = []

    def replaced(request):
        assert request.get_header("If-match") == client.headers(KEY)["ETag"]
        response = Response(b"larger replacement never read", headers, request.full_url)
        responses.append(response)
        return response

    target._public_opener = replaced
    output = tmp_path / "not-success.json"
    for _ in range(2):
        with pytest.raises(cos.CosObjectStoreError):
            target.verify_full_object(KEY, release_version=VERSION,
                                      expected_sha256=sha(client.objects[KEY]),
                                      expected_bytes=len(client.objects[KEY]),
                                      confirmation=cos.FULL_VERIFY_CONFIRMATION, output_path=output)
    assert len(responses) == 1
    assert responses[0].read_bytes == 0 and responses[0].closed
    assert not output.exists()


def test_explicit_get_with_lying_headers_is_bounded_by_authorized_length(tmp_path):
    client = Client()
    target = store(client)
    responses = []

    def lying(request):
        response = Response(b"x" * 1024, client.headers(KEY), request.full_url)
        responses.append(response)
        return response

    target._public_opener = lying
    with pytest.raises(cos.CosObjectStoreError, match="declared length"):
        target.verify_full_object(KEY, release_version=VERSION,
                                  expected_sha256=sha(client.objects[KEY]),
                                  expected_bytes=len(client.objects[KEY]),
                                  confirmation=cos.FULL_VERIFY_CONFIRMATION,
                                  output_path=tmp_path / "no.json")
    assert responses[0].read_bytes == len(client.objects[KEY]) + 1
    assert responses[0].closed


@pytest.mark.parametrize("declared", [cos._MAX_CONTROL_BYTES + 1, None, 2])
def test_control_inspect_checks_get_headers_before_read_and_bounds_stream(declared):
    client = Client()
    key = "probe/releases.win.json"
    client.objects[key] = b"{}"
    raw = Response(b"x" * (cos._MAX_CONTROL_BYTES + 64), {}, "synthetic")

    def get(**kwargs):
        headers = client.headers(key)
        if declared is None:
            headers.pop("Content-Length")
        else:
            headers["Content-Length"] = str(declared)
        return {**headers, "Body": SimpleNamespace(get_raw_stream=lambda: raw)}

    client.get_object = get
    with pytest.raises(cos.CosObjectStoreError):
        store(client).inspect(key)
    assert raw.read_bytes == (cos._MAX_CONTROL_BYTES + 1 if declared == 2 else 0)
    assert raw.closed


@pytest.mark.parametrize("declared", [cos._MAX_CONTROL_BYTES + 1, None, 2, "invalid"])
def test_readme_feed_checks_headers_before_read_and_bounds_stream(monkeypatch, declared):
    from scripts import sync_release_readme as docs

    headers = {} if declared is None else {"Content-Length": str(declared)}
    response = Response(b"x" * (cos._MAX_CONTROL_BYTES + 64), headers, docs.FEED_URL)
    monkeypatch.setattr(docs, "_open_official", lambda *a, **kw: response)
    with pytest.raises(ValueError):
        docs.read_official_feed()
    assert response.read_bytes == (cos._MAX_CONTROL_BYTES + 1 if declared in {None, 2} else 0)
    assert response.closed


@pytest.mark.parametrize("apply", [False, True])
def test_real_cos_restore_binds_baseline_in_fresh_adapter_without_payload_get(tmp_path, apply):
    tail, inputs, manifest_path, manifest = prepared(tmp_path)
    client = Client()
    prefix = manifest["destination"]["prefix"]
    feed_key = prefix + "/releases.win.json"
    baseline = manifest["evidence"]["feed_baseline"]["baseline_full_nupkg"]
    client.objects = {
        feed_key: Path(manifest["feed"]["path"]).read_bytes(),
        baseline["remote_key"]: Path(manifest["baseline"]["path"]).read_bytes(),
    }
    target = cos.TencentCosObjectStore(client, manifest["destination"]["bucket"],
                                     region=manifest["destination"]["region"],
                                     environment="production", public_opener=client.public)
    result = tail.restore_previous_feed(
        manifest_path, object_store=target, apply=apply,
        confirmation=tail.RESTORE_CONFIRMATION if apply else None,
        output_path=tmp_path / "restored.json",
    )
    assert result["action"] == "restore"
    assert result["baseline_readback"]["verification"]["body_bytes_downloaded"] == 0
    assert not any(method == "GET" and not control(key) for method, key in client.calls + client.public_calls)
    if apply:
        assert result["ready"] is True
        assert result["promotion_lock"]["release_state"] == "released"
        prior = manifest["signed_build"]["previous_feed"]
        assert client.objects[feed_key] == Path(prior["path"]).read_bytes()
    else:
        assert not any(method in {"PUT", "DELETE"} for method, key in client.calls)


@pytest.mark.parametrize("mutation", ["version", "source", "path", "bytes", "destination", "rows", "lock", "duplicate"])
def test_malformed_receipts_are_rejected_atomically_without_network(tmp_path, mutation):
    client = Client()
    path, receipt = verified_once(client, tmp_path)
    if mutation == "version":
        receipt["release_version"] = "wrong"
    elif mutation == "source":
        receipt["verification"]["sha256_source"] = "user_metadata"
    elif mutation == "path":
        receipt["remote_key"] = "probe/../" + Path(KEY).name
        receipt["verification"]["object"]["remote_key"] = receipt["remote_key"]
    elif mutation == "bytes":
        receipt["bytes"] = True
        receipt["verification"]["object"]["bytes"] = True
    elif mutation == "destination":
        receipt["destination"] = ["bad"]
    else:
        receipt = {"schema": cos.release_226_tail.FEED_READBACK_SCHEMA, "ready": True,
                   "release_version": VERSION, "destination": receipt["destination"],
                   "promotion_lock": {"release_state": "released"},
                   "asset_readbacks": [receipt, {"not": "valid"}]}
        if mutation == "rows":
            receipt["asset_readbacks"] = "invalid"
        elif mutation == "lock":
            receipt["promotion_lock"] = "released"
        else:
            receipt["asset_readbacks"][1] = receipt["asset_readbacks"][0]
    path.write_text(json.dumps(receipt), encoding="utf-8")
    before = (list(client.calls), list(client.public_calls))
    target = store(client)
    with pytest.raises(cos.CosObjectStoreError):
        target.load_verification_receipt(path)
    assert target._trusted_verifications == {}
    assert before == (client.calls, client.public_calls)


def test_local_file_change_refuses_head_verification_without_get(tmp_path):
    client = Client()
    target = store(client)
    path = bind(target, client, tmp_path)
    path.write_bytes(b"changed local input")
    with pytest.raises(cos.CosObjectStoreError, match="local file changed"):
        target.readback(KEY, cache_bypass=True)
    assert not any(method == "GET" for method, key in client.calls + client.public_calls)


def test_readme_publisher_cli_uses_explicit_checkout_and_same_operator(tmp_path, monkeypatch):
    from scripts import publish_release_readme as publisher

    calls = []
    monkeypatch.setattr(publisher, "publish", lambda root, version, **kw: calls.append((root, version, kw)) or "dry_run")
    assert publisher.main(["--checkout", str(tmp_path), "--expected-version", VERSION]) == 0
    assert calls == [(tmp_path.resolve(), VERSION, {"apply": False, "review_commit": None,
                      "review_resolution": None, "verification_receipt": None})]


@pytest.mark.parametrize("installer", [False, True])
def test_readme_control_or_head_redirect_never_reads_body(monkeypatch, installer):
    from scripts import sync_release_readme as docs

    response = Response(b"unread redirect body", {}, "https://other.invalid/redirect")
    response.status = 200
    monkeypatch.setattr(docs, "_open_official", lambda *a, **kw: response)
    with pytest.raises(ValueError):
        docs.verify_installer(VERSION) if installer else docs.read_official_feed()
    assert response.read_bytes == 0 and response.closed


def test_readme_official_opener_refuses_redirect_in_shared_transport(monkeypatch):
    import urllib.error
    import urllib.request

    from scripts import sync_release_readme as docs

    body = Response(b"unread redirect body", {}, "https://other.invalid")
    handler = cos._NoRedirectHandler()
    request = urllib.request.Request(docs.FEED_URL)
    calls = []

    def refuse(req):
        calls.append(req)
        assert handler.redirect_request(req, body, 302, "Found", {}, "https://other.invalid") is None
        raise urllib.error.HTTPError(req.full_url, 302, "Found", {}, body)

    monkeypatch.setattr(cos, "_default_public_opener", lambda: refuse)
    with pytest.raises(ValueError, match="no redirect"):
        docs._open_official(request)
    assert calls == [request]
    assert body.read_bytes == 0 and body.closed
