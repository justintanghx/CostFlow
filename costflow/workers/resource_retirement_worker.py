"""Hash and retire old private bundle files outside the GUI thread."""

from PyQt6.QtCore import QThread

from costflow.services.retired_translation_resources import (
    retire_translation_resources,
    write_retirement_report,
)


class ResourceRetirementWorker(QThread):
    def __init__(self, roots, report_path, parent=None):
        super().__init__(parent)
        self.roots, self.report_path = roots, report_path
        self.result = None
        self.error = None

    def cancel(self):
        self.requestInterruption()

    def run(self):
        try:
            self.result = retire_translation_resources(
                self.roots, cancelled=self.isInterruptionRequested,
                record_plan=lambda result: write_retirement_report(self.report_path, result),
            )
            write_retirement_report(self.report_path, self.result)
        except Exception as error:
            self.error = type(error).__name__
