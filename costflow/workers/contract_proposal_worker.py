"""Bounded non-blocking official proposal resolution, never logs signed URLs."""
from PyQt6.QtCore import QThread, pyqtSignal


class ContractProposalWorker(QThread):
    resolved = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, client, contract_id, parent=None):
        super().__init__(parent)
        self.client = client
        self.contract_id = contract_id

    def run(self):
        try:
            self.resolved.emit(self.client.resolve_contract_proposals(self.contract_id))
        except Exception as exc:
            code = str(getattr(exc, 'code', '') or 'contract_proposal_resolution_failed')
            self.failed.emit(code if code.replace('_', '').isalnum() else 'contract_proposal_resolution_failed')
