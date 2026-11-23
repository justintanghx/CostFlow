"""Select the isolated desktop service before any CostFlow modules are imported."""
import os

os.environ["COSTFLOW_DESKTOP_PROFILE"] = "validation"
