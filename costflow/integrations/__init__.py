"""Browser-automation / external-service integration workers.

Playwright-driven QThread workers that refresh Lark / Ramp source data and
download attachments. Browser workers are resolved only when a desktop caller
asks for them, so the headless Business API can import the pure ingestion
modules without installing Playwright or Qt.
"""

__all__ = [
    "DownloadWorker",
    "LarkDataRefreshWorker",
    "LarkLoginRequiredError",
    "PaymentLarkRefreshWorker",
    "RampDataRefreshWorker",
    "SingleLarkSourceRefreshWorker",
    "SpeedLarkRefreshWorker",
]


def __getattr__(name: str):
    if name == "DownloadWorker":
        from costflow.integrations.download import DownloadWorker

        return DownloadWorker
    if name == "RampDataRefreshWorker":
        from costflow.integrations.ramp_refresh import RampDataRefreshWorker

        return RampDataRefreshWorker
    if name in {
        "LarkDataRefreshWorker",
        "LarkLoginRequiredError",
        "PaymentLarkRefreshWorker",
        "SingleLarkSourceRefreshWorker",
        "SpeedLarkRefreshWorker",
    }:
        from costflow.integrations import lark_refresh

        return getattr(lark_refresh, name)
    raise AttributeError(name)
