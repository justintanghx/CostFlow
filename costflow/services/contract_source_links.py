"""Source-record navigation, deliberately separate from attachment links."""
import re
from urllib.parse import urlencode

from costflow.integrations.lark_api_registry import registered_sources
from costflow.services.contract_source_records import (
    SOURCE_CONTRACT_SCHEMA,
    source_contract_id,
    source_contract_packet_from_raw,
)


def _record_url(source, record_id):
    return (f"https://{source.tenant}.larksuite.com/base/{source.document_token}?"
            + urlencode({"table": source.table_id, "record": record_id}))


def contract_source_record_url(raw, contract_id):
    """Fail closed unless persisted evidence binds the exact registered record."""
    try:
        packet = source_contract_packet_from_raw(raw)
        if not packet or packet.get("schema") != SOURCE_CONTRACT_SCHEMA:
            return ""
        source = next(s for s in registered_sources() if s.source_id == "sfh_contracts")
        identity = packet.get("source_identity")
        if (not isinstance(identity, list) or len(identity) != 5
                or identity[:4] != [source.tenant, "international", source.document_token, source.table_id]
                or not isinstance(identity[4], str)
                or not re.fullmatch(r"rec[A-Za-z0-9]+", identity[4])
                or source_contract_id(identity) != str(contract_id)):
            return ""
        data = packet.get("source_contract", {})
        if (data.get("contract_id") != str(contract_id)
                or data.get("source_table") != "|".join(identity[:4])
                or data.get("source_record_id") != identity[4]
                or packet.get("raw_record", {}).get("record_id") != identity[4]):
            return ""
        return _record_url(source, identity[4])
    except (ValueError, TypeError, AttributeError, StopIteration):
        return ""


def validated_source_record_url(url, contract_id):
    """Validate the compact authoritative projection against registry and UUID."""
    from urllib.parse import parse_qs, urlsplit

    try:
        source = next(s for s in registered_sources() if s.source_id == "sfh_contracts")
        parts = urlsplit(url)
        query = parse_qs(parts.query, strict_parsing=True)
        rid = query.get("record", [""])[0]
        if (parts.scheme != "https" or parts.netloc != f"{source.tenant}.larksuite.com"
                or parts.path != f"/base/{source.document_token}" or parts.fragment
                or query != {"table": [source.table_id], "record": [rid]}
                or not re.fullmatch(r"rec[A-Za-z0-9]+", rid)):
            return ""
        identity = [source.tenant, "international", source.document_token, source.table_id, rid]
        expected = _record_url(source, rid)
        return expected if source_contract_id(identity) == str(contract_id) and url == expected else ""
    except (ValueError, TypeError, AttributeError, StopIteration):
        return ""


def is_source_record_page(url):
    """A Base navigation page is never an attachment preview."""
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    host = parts.hostname or ""
    return (host.endswith((".larksuite.com", ".feishu.cn"))
            and parts.path.startswith("/base/"))
