"""Desktop deployment and data identity, fixed for the life of the process."""
import os

_profile = os.environ.get("COSTFLOW_DESKTOP_PROFILE", "production")
if _profile not in {"production", "validation"}:
    raise ValueError("Unknown CostFlow desktop profile")

IS_VALIDATION = _profile == "validation"
CLOUD_ORIGIN = "https://api.costflowx.com"
SERVICE_BASE = CLOUD_ORIGIN + ("/costflow-validation" if IS_VALIDATION else "")
BUSINESS_API_URL = SERVICE_BASE if IS_VALIDATION else CLOUD_ORIGIN + "/business-api"
