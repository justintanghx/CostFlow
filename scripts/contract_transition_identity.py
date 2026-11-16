"""Opt-in contract identity frame; never consumes the image-only input protocol."""
from __future__ import annotations

import json
import re
import unicodedata
import uuid
from dataclasses import dataclass, field

MAGIC = b"COSTFLOW-CONTRACT-IDENTITY/1\n"
LENGTH_WIDTH = 8
MAX_PAYLOAD_BYTES = 16 * 1024


class IdentityFrameError(ValueError):
    def __init__(self):
        super().__init__("Invalid contract identity frame")


@dataclass(frozen=True, repr=False)
class ContractTransitionIdentity:
    bearer: str = field(repr=False)
    actor_session_id: str = field(repr=False)
    user_id: str = field(repr=False)
    org_id: str = field(repr=False)
    run_id: str = field(repr=False)
    preview_token: str = field(repr=False)
    base_revision: int = field(repr=False)
    rebuild_id: str = field(repr=False)

    def __repr__(self):
        return "ContractTransitionIdentity(<redacted>)"


def _exact(pipe, length):
    data = bytearray()
    while len(data) < length:
        chunk = pipe.read(length - len(data))
        if not isinstance(chunk, bytes) or not chunk or len(chunk) > length - len(data):
            raise IdentityFrameError()
        data.extend(chunk)
    return bytes(data)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise IdentityFrameError()
        result[key] = value
    return result


def read_contract_identity_frame(pipe):
    """Read one frame from the existing deadline-bound BoundedInputPipe.

    Wire: MAGIC + eight ASCII decimal length bytes + exactly that many UTF-8
    JSON bytes. The caller must supply its existing bounded pipe so every read
    shares the release deadline. This function never reads a byte of TAR suffix.
    No authentication is inferred: the live API must verify this supplied identity.
    """
    try:
        if _exact(pipe, len(MAGIC)) != MAGIC:
            raise IdentityFrameError()
        header = _exact(pipe, LENGTH_WIDTH)
        if not re.fullmatch(rb"[0-9]{8}", header):
            raise IdentityFrameError()
        size = int(header)
        if not 0 < size <= MAX_PAYLOAD_BYTES:
            raise IdentityFrameError()
        payload = json.loads(_exact(pipe, size).decode("utf-8"), object_pairs_hook=_unique)
        fields = set(ContractTransitionIdentity.__dataclass_fields__)
        if type(payload) is not dict or set(payload) != fields:
            raise IdentityFrameError()
        for key in fields - {"base_revision"}:
            value = payload[key]
            if (type(value) is not str or not value or value != value.strip()
                    or any(unicodedata.category(c).startswith("C") for c in value)):
                raise IdentityFrameError()
        if (type(payload["base_revision"]) is not int or payload["base_revision"] < 0
                or payload["org_id"] != "local"
                or str(uuid.UUID(payload["run_id"])) != payload["run_id"]
                or re.fullmatch(r"[0-9a-f]{64}", payload["rebuild_id"]) is None):
            raise IdentityFrameError()
        result = ContractTransitionIdentity(**payload)
    except Exception:
        # Do not retain parsing exceptions (which may include sensitive input).
        failed = True
    else:
        failed = False
    if failed:
        raise IdentityFrameError() from None
    return result
