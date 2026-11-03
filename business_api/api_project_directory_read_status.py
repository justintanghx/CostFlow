"""Project directory freshness in authenticated product reads."""
from __future__ import annotations

from fastapi import Depends

from .api_project_directory_publication import ApiProjectDirectoryPublication
from .api_vendor_directory_read_status import attach_financial_status as _attach
from .read_models import ReadModelUnavailable


def require_financial_status_stable(before: dict, after: dict) -> None:
    if before != after:
        raise ReadModelUnavailable("project directory financial status changed during read")


def attach_financial_status(payload: dict, status: dict) -> dict:
    return _attach(payload, status, metadata_key="project_directory_financial")


def mount_financial_status_route(app, *, require_user):
    @app.get("/read-models/project-directory-financial-status")
    async def project_directory_financial_status(user=Depends(require_user)):
        return await ApiProjectDirectoryPublication(
            app.state.repository).financial_status(user=user)
