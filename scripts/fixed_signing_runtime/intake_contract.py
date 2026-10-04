"""Pure PE/SDK predicates projected unchanged from d32fc2f3 qualified intake.

No batch authority or application execution. Public diagnostic decoration is
replaced by sanitized propagation; all validation function bodies are retained.
"""
import re
import struct
from contextlib import contextmanager

from scripts.cloud_fixed_signing import require
from scripts.fixed_signing_runtime import release_signing_preflight as gate

SDK_PATH = "C:/Program Files (x86)/Windows Kits/10/bin/10.0.26100.0/x64/signtool.exe"

@contextmanager
def zip_observation(*unused):
    yield

def unsigned_pe(z):
    """Read only the owned main PE header; never launch a candidate or SDK tool."""
    info = z.getinfo("payload/CostFlow.exe")
    with zip_observation("transport", info, z.infolist().index(info)):
        with z.open(info) as f:
            dos = f.read(64)
            require(len(dos) == 64 and dos[:2] == b"MZ", "INSPECTION_MAIN_PE_DOS")
            offset = struct.unpack_from("<I", dos, 60)[0]
            require(64 <= offset <= 65536 and offset + 264 <= info.file_size, "INSPECTION_MAIN_PE_OFFSET")
            f.seek(offset)
            header = f.read(264)
        require(len(header) == 264 and header[:4] == b"PE\0\0", "INSPECTION_MAIN_PE_SIGNATURE")
        machine, sections, _, _, _, optional, flags = struct.unpack_from("<HHIIIHH", header, 4)
        require(machine == 0x8664 and 0 < sections <= 96 and optional >= 240
                and flags & 2 and not flags & 0x2000 and struct.unpack_from("<H", header, 24)[0] == 0x20B,
                "INSPECTION_MAIN_PE_X64")
        directories = struct.unpack_from("<I", header, 24 + 108)[0]
        require(directories >= 5 and struct.unpack_from("<II", header, 24 + 112 + 32) == (0, 0),
                "INSPECTION_MAIN_ALREADY_SIGNED")
        return {"machine": "x64", "optional_header": "PE32+", "certificate_table_absent": True}

def sdk_organization(der_hex):
    """Decode only the bounded public DN's organization RDN; display text is not identity."""
    require(isinstance(der_hex, str) and 0 < len(der_hex) <= 4096
            and len(der_hex) % 2 == 0 and re.fullmatch("[0-9a-f]+", der_hex), "SDK_SUBJECT_DER_REQUIRED")
    raw = bytes.fromhex(der_hex)

    def item(data, at):
        require(at + 2 <= len(data), "SDK_SUBJECT_DER_TRUNCATED")
        tag, length = data[at:at + 2]
        start = at + 2
        if length & 128:
            count = length & 127
            require(1 <= count <= 2 and start + count <= len(data)
                    and data[start] != 0, "SDK_SUBJECT_DER_LENGTH")
            length = int.from_bytes(data[start:start + count], "big")
            require(length >= 128, "SDK_SUBJECT_DER_LENGTH")
            start += count
        require(start + length <= len(data), "SDK_SUBJECT_DER_TRUNCATED")
        return tag, data[start:start + length], start + length

    tag, name, end = item(raw, 0)
    require(tag == 0x30 and end == len(raw), "SDK_SUBJECT_DER_NAME")
    organizations = []
    at = 0
    while at < len(name):
        tag, rdn, at = item(name, at)
        require(tag == 0x31 and rdn, "SDK_SUBJECT_DER_RDN")
        cursor = 0
        while cursor < len(rdn):
            tag, attribute, cursor = item(rdn, cursor)
            require(tag == 0x30, "SDK_SUBJECT_DER_ATTRIBUTE")
            tag, oid, offset = item(attribute, 0)
            require(tag == 6, "SDK_SUBJECT_DER_OID")
            tag, value, finish = item(attribute, offset)
            require(finish == len(attribute), "SDK_SUBJECT_DER_ATTRIBUTE")
            if oid == b"\x55\x04\x0a":
                require(tag in {12, 19, 20, 30}, "SDK_SUBJECT_DER_STRING")
                organizations.append(value.decode({12: "utf-8", 19: "ascii", 20: "latin1", 30: "utf-16-be"}[tag]))
    require(organizations == ["Microsoft Corporation"], "SDK_MICROSOFT_ORGANIZATION_REQUIRED")
    return organizations[0]

def verify_sdk(value):
    fields = {"schema", "path", "bytes", "sha256_before", "sha256_after", "status", "signature_type",
              "subject", "issuer", "thumbprint", "certificate_sha256", "code_signing_eku",
              "file_version", "product_version", "machine", "image_os", "image_version",
              "subject_der_hex", "organization", "organization_count"}
    require(set(value) == fields and value["schema"] == "costflow.signing_sdk_observation.v1"
            and value["path"] == SDK_PATH and type(value["bytes"]) is int and 0 < value["bytes"] <= 16777216
            and gate._hex(value["sha256_before"]) and value["sha256_before"] == value["sha256_after"]
            and value["status"] == "Valid" and value["signature_type"] in {"Authenticode", "Catalog"}
            and isinstance(value["subject"], str)
            and value["organization"] == sdk_organization(value["subject_der_hex"])
            and type(value["organization_count"]) is int and value["organization_count"] == 1
            and value["code_signing_eku"] is True
            and gate._hex(value["certificate_sha256"]) and value["machine"] == "x64"
            and isinstance(value["thumbprint"], str) and re.fullmatch(r"[0-9A-F]{40}", value["thumbprint"])
            and all(isinstance(value[k], str) and 0 < len(value[k]) <= 512 for k in
                    ("subject", "issuer", "file_version", "product_version", "image_os", "image_version"))
            and re.fullmatch(r"10\.0\.26100\.[0-9]{1,5}", value["product_version"])
            and int(value["product_version"].rsplit(".", 1)[1]) <= 65535,
            "INSPECTION_MICROSOFT_SDK_DIFFERS")
    return value
