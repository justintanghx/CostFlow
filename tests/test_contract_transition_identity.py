"""Synthetic-only contract input framing and non-disclosure checks."""
import io
import json

import pytest

from scripts.contract_transition_identity import (
    MAGIC,
    MAX_PAYLOAD_BYTES,
    IdentityFrameError,
    read_contract_identity_frame,
)


def payload():
    return dict(bearer="synthetic-secret", actor_session_id="session-secret", user_id="owner-secret",
                org_id="local", run_id="6ee9ac05-f644-479b-a860-84b5f150270d",
                preview_token="preview-secret", base_revision=3, rebuild_id="a" * 64)


def frame(value=None, raw=None):
    raw = json.dumps(payload() if value is None else value).encode() if raw is None else raw
    return MAGIC + f"{len(raw):08d}".encode() + raw


def test_exact_suffix_preserved_and_repr_redacted():
    pipe = io.BytesIO(frame() + b"TAR-SUFFIX")
    result = read_contract_identity_frame(pipe)
    assert result.bearer == payload()["bearer"]
    assert result.base_revision == 3
    assert pipe.read() == b"TAR-SUFFIX"
    for value in payload().values():
        assert str(value) not in repr(result)


@pytest.mark.parametrize("cut", [0, 1, len(MAGIC), len(MAGIC) + 7, -1])
def test_truncated(cut):
    with pytest.raises(IdentityFrameError, match="^Invalid contract identity frame$"):
        read_contract_identity_frame(io.BytesIO(frame()[:cut]))


@pytest.mark.parametrize("data", [MAGIC + b"99999999", MAGIC + b"00000000", MAGIC + b"abcdefgh",
                                  b"X" + MAGIC[1:] + b"00000001{}"])
def test_bad_header_or_size(data):
    with pytest.raises(IdentityFrameError):
        read_contract_identity_frame(io.BytesIO(data))


@pytest.mark.parametrize("key,value", [("bearer", "x\nsecret"), ("bearer", 1), ("bearer", ""),
    ("actor_session_id", "x\x00"), ("user_id", "\u200bsecret"), ("org_id", "other"),
    ("run_id", "not-uuid"), ("rebuild_id", "A" * 64), ("base_revision", True),
    ("base_revision", -1), ("base_revision", 1.0), ("url", "https://unapproved.test"),
    ("password", "secret"), ("preview_token", " trailing ")])
def test_invalid_identity(key, value):
    data = payload()
    data[key] = value
    with pytest.raises(IdentityFrameError) as exc:
        read_contract_identity_frame(io.BytesIO(frame(data)))
    assert "secret" not in str(exc.value)
    assert exc.value.__context__ is None


@pytest.mark.parametrize("raw", [b'{"bearer":"secret","bearer":"other"}', b"[]", b"null", b"\xff",
                                  b"x" * (MAX_PAYLOAD_BYTES + 1)])
def test_invalid_json(raw):
    with pytest.raises(IdentityFrameError):
        read_contract_identity_frame(io.BytesIO(frame(raw=raw)))


def test_partial_reads_and_deadline_failure():
    class Partial(io.BytesIO):
        def read(self, size=-1):
            return super().read(min(size, 3))
    pipe = Partial(frame() + b"TAIL")
    assert read_contract_identity_frame(pipe).org_id == "local"
    assert pipe.read(4) == b"TAI"

    class Expired:
        def read(self, size):
            raise RuntimeError("sensitive upstream error")
    with pytest.raises(IdentityFrameError) as exc:
        read_contract_identity_frame(Expired())
    assert exc.value.__context__ is None
