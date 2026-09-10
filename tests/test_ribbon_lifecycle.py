"""An application event filter must tolerate Python/Qt teardown ordering."""

from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QWidget

from costflow.views.ribbon import ExcelRibbon


def test_late_application_event_after_ribbon_python_state_is_cleared(qapp):
    parent = QWidget()
    target = QWidget()
    ribbon = ExcelRibbon(parent)
    # Cyclic GC can clear a wrapper before its parent-owned C++ filter dies.
    # Deliver through Qt's actual application filter, not a direct method call.
    ribbon.__dict__.clear()
    try:
        QCoreApplication.sendEvent(target, QEvent(QEvent.Type.User))
    finally:
        qapp.removeEventFilter(ribbon)
        parent.deleteLater()
        target.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
