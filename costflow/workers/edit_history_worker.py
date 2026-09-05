"""Keep history HTTP and durable retry IO away from the GUI thread."""

from PyQt6.QtCore import QThread


class EditHistoryWorker(QThread):
    def __init__(self, operation, parent=None):
        super().__init__(parent)
        self.operation = operation
        self.result = None
        self.error = None

    def cancel(self):
        self.requestInterruption()

    def run(self):
        try:
            if not self.isInterruptionRequested():
                self.result = self.operation()
        except Exception as error:
            self.error = error
