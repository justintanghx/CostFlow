"""Vendor-only sealing over the existing bounded business-candidate page store.

The existing six-role seal is deliberately unchanged. A directory seal names
only vendor_master and never manufactures completion for another source.
"""
from __future__ import annotations

import hashlib

from psycopg.types.json import Jsonb

from .api_business_candidate_pages import PAGE_ROWS, ApiBusinessCandidatePages
from .api_nightly_schedule import _authorize
from .api_source_staging import digest, encoded
from .api_vendor_direct_capture import SOURCE
from .api_vendor_directory_capture import MAX_MEMBERS, validate_directory_capture


class VendorDirectoryPages:
    def __init__(self, pool, *, source=SOURCE,
                 validate=validate_directory_capture, max_members=MAX_MEMBERS):
        self.pool = pool
        self.pages = ApiBusinessCandidatePages(pool)
        self.source = source
        self.validate = validate
        self.max_members = max_members

    async def stage(self, packet, *, user, owner_claim, page_rows=PAGE_ROWS):
        self.validate(packet)
        if type(page_rows) is not int or not 1 <= page_rows <= PAGE_ROWS:
            raise ValueError("api_vendor_directory_page_size_invalid")
        set_id = await self.pages.begin(user=user, owner_claim=owner_claim)
        try:
            rows = packet["candidates"]
            for start in range(0, len(rows), page_rows):
                await self.pages.append(set_id, self.source, rows[start:start + page_rows], user=user)
            return await self.seal(set_id, packet, user=user)
        except BaseException:
            await self.pages.fail(set_id, user=user)
            raise

    async def seal(self, set_id, packet, *, user):
        """Reject partial, duplicate or changed pages before sealing."""
        _authorize(user)
        expected = self.validate(packet)
        async with self.pool.connection() as conn:
            async with conn.transaction():
                async with conn.cursor() as cur:
                    await cur.execute(
                        "select state,owner_claim from business_api_business_candidate_sets "
                        "where set_id=%s and org_id=%s for update", (set_id, user.org_id))
                    current = await cur.fetchone()
                    if not current or current["state"] != "collecting":
                        raise ValueError("api_vendor_directory_set_not_collecting")
                    rows, counts, page_root = await self._rows(cur, set_id, user)
                    if rows != packet["candidates"]:
                        raise ValueError("api_vendor_directory_pages_incomplete_or_changed")
                    manifest = {"protocol": ("api.vendor-directory.pages.v1"
                                           if self.source == SOURCE else
                                           "api.master-directory.pages.v1"),
                                "source_id": self.source, "run_id": packet["run_id"],
                                "source_version": packet["source_version"],
                                "capture_hash": packet["packet_sha256"],
                                "receipt_hash": digest(packet["business_receipt"]),
                                "member_count": expected["member_count"],
                                "member_hash": expected["member_hash"],
                                "mapped_hash": expected["mapped_hash"],
                                "pages": len(counts), "page_counts": counts,
                                "page_root": page_root}
                    root = digest({self.source: manifest})
                    await cur.execute(
                        "update business_api_business_candidate_sets "
                        "set state='sealed',manifest=%s,content_root=%s "
                        "where set_id=%s and state='collecting'",
                        (Jsonb({self.source: manifest}), root, set_id))
                    return {"set_id": set_id, "content_root": root,
                            "manifest": manifest, "owner_claim": current["owner_claim"]}

    async def _rows(self, cur, set_id, user):
        await cur.execute(
            "select page_no,rows,row_count,payload_hash from "
            "business_api_business_candidate_pages where set_id=%s and org_id=%s "
            "and source_id=%s order by page_no", (set_id, user.org_id, self.source))
        rows, counts, root = [], [], hashlib.sha256()
        for page in await cur.fetchall():
            number = len(counts) + 1
            if (page["page_no"] != number or page["row_count"] != len(page["rows"])
                    or not 1 <= page["row_count"] <= PAGE_ROWS
                    or len(rows) + page["row_count"] > self.max_members):
                raise ValueError("api_vendor_directory_page_gap")
            counts.append(page["row_count"])
            root.update(encoded([number, page["row_count"], page["payload_hash"]]))
            rows.extend(page["rows"])
        return rows, counts, root.hexdigest()

    async def verified(self, cur, set_id, content_root, *, user):
        """Call inside the publisher transaction before applying any row."""
        _authorize(user)
        await cur.execute(
            "select state,manifest,content_root from business_api_business_candidate_sets "
            "where set_id=%s and org_id=%s for share", (set_id, user.org_id))
        saved = await cur.fetchone()
        if (not saved or saved["state"] != "sealed"
                or saved["content_root"] != content_root
                or digest(saved["manifest"]) != content_root
                or set(saved["manifest"]) != {self.source}):
            raise ValueError("api_vendor_directory_manifest_changed")
        manifest = saved["manifest"][self.source]
        rows, counts, root = await self._rows(cur, set_id, user)
        seen = set()
        for row in rows:
            key = digest(row["identity"])
            if key in seen:
                raise ValueError("api_vendor_directory_member_duplicate")
            seen.add(key)
        if (counts != manifest["page_counts"] or len(counts) != manifest["pages"]
                or root != manifest["page_root"]
                or len(rows) != manifest["member_count"]
                or digest(rows) != manifest["mapped_hash"]
                or digest(sorted(seen)) != manifest["member_hash"]):
            raise ValueError("api_vendor_directory_pages_incomplete_or_changed")
        return manifest, rows
