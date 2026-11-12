"""Resolve source-bound Proposals through the existing authorized Lark reader."""
from urllib.parse import parse_qs, urlsplit

from costflow.integrations.lark_api_registry import registered_sources
from costflow.integrations.lark_read_transport import LarkReadTransport
from costflow.services.contract_source_records import source_contract_packet_from_raw


def official_attachment_url(url):
    try:
        value = urlsplit(url)
        host = value.hostname or ""
        return (value.scheme == "https" and not value.username and not value.password
                and (host == "larksuite.com" or host.endswith(".larksuite.com")))
    except (ValueError, TypeError):
        return False


async def load_contract_proposal_binding(repository, *, org_id, contract_id):
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select id,project_id,raw_json from cloud_contract_ledger "
                "where org_id=%s and id=%s and coalesce(is_deleted,0)=0", (org_id, contract_id))
            head = await cur.fetchone()
            if not head:
                raise ValueError("contract_proposal_not_found")
            await cur.execute("select project_id from cloud_contract_ledger_lines where org_id=%s "
                "and contract_id=%s and coalesce(is_deleted,0)=0", (org_id, contract_id))
            projects = {str(r['project_id']) for r in await cur.fetchall() if r['project_id']}
            if head['project_id']:
                projects.add(str(head['project_id']))
    return dict(head), sorted(projects)


async def resolve_contract_proposals(head):
    packet = source_contract_packet_from_raw(head.get("raw_json"))
    if not packet:
        raise ValueError("contract_proposal_source_missing")
    source = next(s for s in registered_sources() if s.source_id == "sfh_contracts")
    identity = packet.get("source_identity")
    if (not isinstance(identity, list) or len(identity) != 5
            or identity[:4] != [source.tenant, "international", source.document_token, source.table_id]):
        raise ValueError("contract_proposal_source_invalid")
    rid = identity[4]
    if not isinstance(rid, str) or not rid.isalnum():
        raise ValueError("contract_proposal_record_invalid")
    bound = packet.get("display", {}).get("proposals", [])
    tokens = {a.get("file_token") for a in bound if isinstance(a, dict) and a.get("file_token")}
    if not tokens or len(tokens) > 20:
        raise ValueError("contract_proposal_attachment_scope_invalid")
    async with LarkReadTransport() as transport:
        response = await transport.request("GET", f"/open-apis/bitable/v1/apps/{source.document_token}/tables/{source.table_id}/records/{rid}")
        record = response["data"]["record"]
        if record.get("record_id") != rid:
            raise ValueError("contract_proposal_record_mismatch")
        attachments = record.get("fields", {}).get("Proposals", [])
        current = {a.get("file_token"): a for a in attachments if isinstance(a, dict)}
        if not tokens <= current.keys():
            raise ValueError("contract_proposal_attachment_changed_refresh_required")
        links = []
        for token in sorted(tokens):
            attachment = current[token]
            parts = urlsplit(attachment.get("tmp_url") or "")
            if (parts.scheme != "https" or parts.netloc != "open.larksuite.com"
                    or parts.path != "/open-apis/drive/v1/medias/batch_get_tmp_download_url"):
                raise ValueError("contract_proposal_resolution_endpoint_invalid")
            parsed = parse_qs(parts.query)
            if parsed.get("file_tokens") != [token] or set(parsed) - {"file_tokens", "extra"}:
                raise ValueError("contract_proposal_resolution_binding_invalid")
            params = {key: values[0] for key, values in parsed.items() if len(values) == 1}
            response = await transport.request("GET", parts.path, params=params)
            matches = [item for item in response["data"].get("tmp_download_urls", [])
                       if item.get("file_token") == token]
            if len(matches) != 1 or not official_attachment_url(matches[0].get("tmp_download_url")):
                raise ValueError("contract_proposal_official_link_unavailable")
            links.append({"name": str(attachment.get("name") or "Proposal")[:300],
                          "url": matches[0]["tmp_download_url"]})
    return {"attachments": links, "temporary": True, "persisted_source_binding": True}
