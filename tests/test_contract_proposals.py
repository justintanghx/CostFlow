import asyncio
from urllib.parse import urlencode

import pytest

from business_api import contract_proposals as api
from costflow.services.link_opening import contract_link_candidates


def head():
    return {
        "raw_json": {
            "_source_contract": {
                "source_identity": [
                    "z1wxnr4c1l",
                    "international",
                    "V58pbeYEaahd9HsGjKdu1ifgsCc",
                    "tblFzApsj6DGcpo0",
                    "rec1",
                ],
                "display": {"proposals": [{"file_token": "file1"}]},
            }
        }
    }


@pytest.mark.parametrize("mode", ["ok", "empty", "changed", "hostile"])
def test_source_bound_actual_attachment_only(monkeypatch, mode):
    calls = []

    class Transport:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def request(self, method, path, **kwargs):
            calls.append(path)
            if "/bitable/" in path:
                token = "file2" if mode == "changed" else "file1"
                return {
                    "data": {
                        "record": {
                            "record_id": "rec1",
                            "fields": {
                                "Proposals": [
                                    {
                                        "file_token": token,
                                        "name": "proposal.pdf",
                                        "tmp_url": "https://open.larksuite.com/open-apis/drive/v1/medias/batch_get_tmp_download_url?"
                                        + urlencode({"file_tokens": token, "extra": "{}"}),
                                    }
                                ]
                            },
                        }
                    }
                }
            return {
                "data": {
                    "tmp_download_urls": []
                    if mode == "empty"
                    else [
                        {
                            "file_token": "file1",
                            "tmp_download_url": "https://evil.example/file"
                            if mode == "hostile"
                            else "https://internal-api-drive-stream.larksuite.com/download?code=temporary",
                        }
                    ]
                }
            }

    monkeypatch.setattr(api, "LarkReadTransport", Transport)
    if mode == "ok":
        value = asyncio.run(api.resolve_contract_proposals(head()))
        assert value["attachments"][0]["name"] == "proposal.pdf" and value["temporary"]
        assert "file_token" not in str(value)
    else:
        with pytest.raises(ValueError, match="contract_proposal_"):
            asyncio.run(api.resolve_contract_proposals(head()))
    if mode == "changed":
        assert len(calls) == 1


def test_preview_candidate_requires_live_resolution_without_fabricated_url():
    rows = [{"contract_id": "c1", "contract_name": "Contract", "has_source_proposals": True}]
    candidate = contract_link_candidates("Contract", rows, "preview_url")[0]
    assert candidate.requires_resolution and candidate.url == ""
    assert contract_link_candidates("Contract", rows, "download_url") == []
