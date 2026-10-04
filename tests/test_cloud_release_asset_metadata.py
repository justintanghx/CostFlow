"""New read-only metadata contracts; synthetic responses, no native acceptance."""

import copy
import hashlib
import json

import pytest

from scripts import cloud_release_assets as assets
from tests.test_cloud_release_assets import Transport, frozen, json_response

__all__ = ["frozen"]  # Re-export the retained synthetic transport/source fixture.


def tag_ref(row, *, kind="commit", sha=None):
    return {"ref": "refs/tags/" + row["tag"], "object": {"type": kind, "sha": sha or row["source_sha"],
             "url": "https://example.invalid/untrusted-provider-url"}}


def metadata_transport(frozen, ref=None, objects=()):
    manifest, _, metadata, release, _ = frozen
    return Transport([json_response(release), json_response(metadata),
                      json_response(ref or tag_ref(manifest["assets"][0]))]
                     + [json_response(value) for value in objects])


def test_readonly_metadata_never_uses_hosted_token_staging_or_binaries(frozen, monkeypatch):
    for name in ("_hosted_token", "_fresh_staging", "_download"):
        monkeypatch.setattr(assets, name, lambda *a, **k: pytest.fail("read-only boundary crossed"))
    monkeypatch.setattr(assets.sys, "platform", "linux")
    frozen[0]["ready"] = False
    transport = metadata_transport(frozen)
    result = assets.inspect_metadata(frozen[0], transport=transport)
    assert result["schema"] == assets.METADATA_SCHEMA
    assert result["assets"][0]["tag_commit"] == frozen[0]["assets"][0]["source_sha"]
    assert result["must_revalidate_before_download"] is True
    assert result["cache_revalidation_requested"] is True
    for name in ("acquisition_authorized", "binary_hash_verified", "native_trust_qualified",
                 "tag_signature_qualified", "github_authorization_header_sent", "staging_created",
                 "origin_freshness_proved"):
        assert result[name] is False
    assert result["binary_bytes_downloaded"] == 0
    assert result["observation_started_utc"] <= result["observation_completed_utc"]
    assert frozen[4] == [("a" * 40, "b" * 40, "1")] * 2
    assert len(transport.calls) == 3
    for url, headers, timeout in transport.calls:
        assert url.startswith("https://api.github.com/repos/justintanghx/CostFlow/")
        assert headers["Accept"] == "application/vnd.github+json"
        assert headers["Cache-Control"] == "no-cache"
        assert "Authorization" not in headers
        assert 0 < timeout <= assets.SOCKET_TIMEOUT


def test_shared_release_and_tag_read_once_but_each_asset_rechecked(frozen):
    manifest, _, metadata, release, _ = frozen
    second = assets.known_asset(597402411)
    manifest["assets"].append(second)
    second_metadata = {"id": second["asset_id"], "name": second["name"], "size": second["bytes"],
                       "digest": "sha256:" + second["sha256"], "state": "uploaded",
                       "url": f"{assets.API_ROOT}/assets/{second['asset_id']}"}
    release["assets"].append(second_metadata)
    transport = metadata_transport(frozen)
    transport.responses.append(json_response(second_metadata))
    result = assets.inspect_metadata(manifest, transport=transport)
    assert len(result["assets"]) == 2 and len(transport.calls) == 4
    assert [url for url, *_ in transport.calls][-1] == second_metadata["url"]


def test_draft_asset_refused_before_any_transport_or_source_read(frozen):
    frozen[0]["assets"] = [assets.known_asset(597830626)]
    transport = Transport([])
    with pytest.raises(assets.AcquisitionError, match="Published immutable assets only"):
        assets.inspect_metadata(frozen[0], transport=transport)
    assert transport.calls == [] and frozen[4] == []


@pytest.mark.parametrize("field,value", [("immutable", False), ("draft", True), ("assets", [])])
def test_release_drift_stops_before_asset_or_tag_reads(frozen, field, value):
    frozen[3][field] = value
    transport = metadata_transport(frozen)
    with pytest.raises(assets.AcquisitionError) as caught:
        assets.inspect_metadata(frozen[0], transport=transport)
    assert len(transport.calls) == 1
    assert caught.value.diagnostic()["stage"] == "release-metadata-validation"
    assert caught.value.diagnostic()["asset_id"] == 597402415


@pytest.mark.parametrize("field,value", [("digest", "sha256:" + "0" * 64), ("size", 1)])
def test_asset_drift_stops_before_tag_read(frozen, field, value):
    frozen[2][field] = value
    transport = metadata_transport(frozen)
    with pytest.raises(assets.AcquisitionError) as caught:
        assets.inspect_metadata(frozen[0], transport=transport)
    assert len(transport.calls) == 2
    assert caught.value.diagnostic()["stage"] == "asset-metadata-validation"


def test_annotated_tag_follows_only_constructed_official_object_url(frozen):
    row = frozen[0]["assets"][0]
    ref = tag_ref(row, kind="tag", sha="c" * 40)
    obj = {"sha": "c" * 40, "tag": row["tag"], "object": ref["object"] | {"type": "commit", "sha": row["source_sha"]}}
    transport = metadata_transport(frozen, ref, [obj])
    result = assets.inspect_metadata(frozen[0], transport=transport)
    assert result["assets"][0]["tag_commit"] == row["source_sha"]
    assert transport.calls[-1][0] == assets.GIT_ROOT + "/tags/" + "c" * 40


@pytest.mark.parametrize("ref_change", [
    {"ref": "refs/tags/v9.9.9"},
    {"object": {"type": "commit", "sha": "d" * 40}},
    {"object": {"type": "blob", "sha": "c" * 40}},
    {"object": {"type": "tag", "sha": "../outside"}},
    {"object": {"type": [], "sha": "c" * 40}},
])
def test_actual_tag_mismatch_blocks_even_when_release_target_commitish_matches(frozen, ref_change):
    ref = tag_ref(frozen[0]["assets"][0]) | ref_change
    transport = metadata_transport(frozen, ref)
    with pytest.raises(assets.AcquisitionError) as caught:
        assets.inspect_metadata(frozen[0], transport=transport)
    assert len(transport.calls) == 3
    assert caught.value.diagnostic()["stage"] == "tag-ref-validation"
    assert caught.value.diagnostic()["kind"] == "metadata-identity"


@pytest.mark.parametrize("failure", ["cycle", "depth", "object-sha", "name"])
def test_annotated_tag_chain_has_finite_bound_and_exact_first_identity(frozen, failure):
    row = frozen[0]["assets"][0]
    ref = tag_ref(row, kind="tag", sha="c" * 40)
    objects = [{"sha": character * 40, "tag": row["tag"],
                "object": {"type": "tag", "sha": next_character * 40}}
               for character, next_character in zip("cdef", "def0", strict=True)]
    if failure == "cycle":
        objects[0]["object"]["sha"] = "c" * 40
    elif failure == "object-sha":
        objects[0]["sha"] = "0" * 40
    elif failure == "name":
        objects[0]["tag"] = "v9.9.9"
    transport = metadata_transport(frozen, ref, objects)
    with pytest.raises(assets.AcquisitionError) as caught:
        assets.inspect_metadata(frozen[0], transport=transport)
    assert len(transport.calls) == (7 if failure == "depth" else 4)
    assert caught.value.diagnostic()["stage"] == "tag-object-validation"


def test_four_annotated_objects_can_resolve_to_exact_commit(frozen):
    row = frozen[0]["assets"][0]
    ref = tag_ref(row, kind="tag", sha="c" * 40)
    objects = [{"sha": character * 40, "tag": row["tag"],
                "object": {"type": "tag", "sha": next_character * 40}}
               for character, next_character in zip("cdef", "def0", strict=True)]
    objects[-1]["object"] = {"type": "commit", "sha": row["source_sha"]}
    result = assets.inspect_metadata(frozen[0], transport=metadata_transport(frozen, ref, objects))
    assert result["assets"][0]["tag_commit"] == row["source_sha"]


def test_source_change_after_reads_prevents_success_receipt(frozen, monkeypatch):
    def source_check(*args):
        if frozen[4]:
            raise RuntimeError("changed checkout")
        frozen[4].append(args)

    monkeypatch.setattr(assets.cloud_dev, "check_source", source_check)
    transport = metadata_transport(frozen)
    with pytest.raises(assets.AcquisitionError) as caught:
        assets.inspect_metadata(frozen[0], transport=transport)
    assert len(transport.calls) == 3
    assert caught.value.diagnostic()["stage"] == "source-after"


def test_denied_metadata_request_has_no_retry_credential_or_sensitive_diagnostic(frozen):
    response = json_response({"secret": "synthetic-secret"})
    response.status = 403
    transport = Transport([response])
    with pytest.raises(assets.AcquisitionError) as caught:
        assets.inspect_metadata(frozen[0], transport=transport)
    diagnostic = caught.value.diagnostic()
    assert len(transport.calls) == 1 and diagnostic["http_status"] == 403
    assert diagnostic["get_attempt"] == 1 and "synthetic-secret" not in json.dumps(diagnostic)


def test_cli_metadata_mode_has_no_output_staging_and_excludes_apply(frozen, tmp_path, monkeypatch, capsys):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(frozen[0]))
    args = ["--manifest", str(path), "--manifest-sha256", hashlib.sha256(path.read_bytes()).hexdigest()]
    observed = []
    monkeypatch.setattr(assets, "inspect_metadata", lambda manifest, **kwargs: observed.append(copy.deepcopy(manifest)) or {"prepared": True})
    assert assets.main(args + ["--metadata-only"]) == 0 and observed == [frozen[0]]
    assert assets.main(args + ["--metadata-only", "--output", str(tmp_path / "never-created")]) == 2
    assert not (tmp_path / "never-created").exists()
    assert assets.main(args + ["--metadata-use-existing-token"]) == 2
    assert len(observed) == 1
    with pytest.raises(SystemExit) as caught:
        assets.main(args + ["--metadata-only", "--apply"])
    assert caught.value.code == 2
    capsys.readouterr()


def test_explicit_existing_token_stays_on_fixed_metadata_gets_and_out_of_receipt(frozen):
    transport = metadata_transport(frozen)
    token = "synthetic-metadata-token"
    result = assets.inspect_metadata(frozen[0], transport=transport, use_existing_token=True,
                                    environ={"GH_TOKEN": token})
    assert result["github_authorization_header_sent"] is True
    assert token not in json.dumps(result) and result["binary_bytes_downloaded"] == 0
    assert result["acquisition_authorized"] is False and result["staging_created"] is False
    for url, headers, _ in transport.calls:
        assert url.startswith("https://api.github.com/repos/justintanghx/CostFlow/")
        assert headers["Authorization"] == "Bearer " + token
        assert headers["Accept"] == "application/vnd.github+json"


@pytest.mark.parametrize("value", [None, "", "line\nbreak", "space value", "x" * 4097])
def test_explicit_token_unavailable_or_unsafe_stops_before_transport(frozen, value):
    transport = Transport([])
    with pytest.raises(assets.AcquisitionError) as caught:
        assets.inspect_metadata(frozen[0], transport=transport, use_existing_token=True,
                                environ={"GH_TOKEN": value, "GITHUB_TOKEN": "no-fallback"})
    assert transport.calls == []
    assert caught.value.diagnostic()["stage"] == "metadata-token-preflight"
    assert "no-fallback" not in json.dumps(caught.value.diagnostic())


def test_invalid_plan_and_anonymous_mode_never_read_existing_token(frozen):
    class UnreadableEnvironment:
        def get(self, key):
            pytest.fail("environment token read before authority or without explicit flag")

    transport = Transport([])
    with pytest.raises(assets.AcquisitionError) as caught:
        assets.inspect_metadata({}, transport=transport, use_existing_token=True,
                                environ=UnreadableEnvironment())
    assert caught.value.diagnostic()["stage"] == "manifest-plan"
    assert transport.calls == []
    result = assets.inspect_metadata(frozen[0], transport=metadata_transport(frozen),
                                    environ=UnreadableEnvironment())
    assert result["github_authorization_header_sent"] is False


def test_transport_initialization_error_has_own_sanitized_stage(frozen, monkeypatch):
    def failed():
        raise OSError("synthetic sensitive proxy text")

    monkeypatch.setattr(assets, "HttpTransport", failed)
    with pytest.raises(assets.AcquisitionError) as caught:
        assets.inspect_metadata(frozen[0])
    diagnostic = caught.value.diagnostic()
    assert diagnostic["stage"] == "transport-initialization"
    assert "proxy text" not in json.dumps(diagnostic)


@pytest.mark.parametrize("flag", ["false", 1, None])
def test_direct_caller_requires_exact_bool_before_token_access(frozen, flag):
    class UnreadableEnvironment:
        def get(self, key):
            pytest.fail("untyped authority read environment")

    with pytest.raises(assets.AcquisitionError) as caught:
        assets.inspect_metadata(frozen[0], use_existing_token=flag, environ=UnreadableEnvironment())
    assert caught.value.diagnostic()["stage"] == "manifest-plan"


def test_nested_tag_wrong_commit_is_classified_at_object_validation(frozen):
    row = frozen[0]["assets"][0]
    ref = tag_ref(row, kind="tag", sha="c" * 40)
    obj = {"sha": "c" * 40, "tag": row["tag"], "object": {"type": "commit", "sha": "d" * 40}}
    with pytest.raises(assets.AcquisitionError) as caught:
        assets.inspect_metadata(frozen[0], transport=metadata_transport(frozen, ref, [obj]))
    assert caught.value.diagnostic()["stage"] == "tag-object-validation"
