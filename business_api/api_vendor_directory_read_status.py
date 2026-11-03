"""Product read contract for a pending vendor-directory recalculation."""
from __future__ import annotations

from fastapi import Depends

from .api_vendor_directory_publication import ApiVendorDirectoryPublication
from .read_models import ReadModelUnavailable


def require_financial_status_stable(before: dict, after: dict) -> None:
    """Do not label a page read across source/output promotion as current."""
    if before != after:
        raise ReadModelUnavailable("vendor directory financial status changed during read")


def attach_financial_status(payload: dict, status: dict, *,
                            metadata_key: str = "vendor_directory_financial") -> dict:
    """Annotate an existing read model before it receives its response hash."""
    if (not isinstance(payload, dict) or not isinstance(status, dict)
            or status.get("financial_state") not in
            {"not_initialized", "pending", "ready"}
            or type(status.get("financial_is_current")) is not bool
            or status["financial_is_current"] !=
               (status["financial_state"] == "ready")):
        raise ValueError("api_vendor_directory_read_status_invalid")
    presentation = dict(payload.get("presentation") or {})
    metadata = dict(presentation.get("metadata") or {})
    if metadata_key not in {"vendor_directory_financial",
                            "project_directory_financial"}:
        raise ValueError("api_directory_status_metadata_key_invalid")
    metadata[metadata_key] = {
        "state": status["financial_state"],
        "is_current": status["financial_is_current"],
        "source_head": status["source_head"],
        "displayed_revision": status["displayed_financial_revision"],
        "last_confirmed_revision": status["last_confirmed_financial_revision"],
        "ready_revision": status["ready_financial_revision"],
    }
    presentation["metadata"] = metadata
    return {**payload, "presentation": presentation}


def mount_financial_status_route(app, *, require_user, status_reader=None):
    """Call once from the product app factory with its existing auth dependency."""
    @app.get("/read-models/vendor-directory-financial-status")
    async def vendor_directory_financial_status(user=Depends(require_user)):
        if status_reader is not None:
            return await status_reader(user=user)
        return await ApiVendorDirectoryPublication(
            app.state.repository).financial_status(user=user)
