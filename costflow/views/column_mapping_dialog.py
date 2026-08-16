"""Generic column-mapping dialog for ad-hoc Excel imports (Phase 6.2).

Used by the Budget import flow when the source workbook's column headers
don't match any of the known aliases. The user is shown each *required*
target column with a dropdown of detected source columns; they pick one
or leave blank to skip.

The dialog is intentionally tiny — no validation beyond "required cannot
be blank". Callers handle the actual data import after `selection()`
returns the mapping.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from costflow.services.i18n import t as _ui_t


@dataclass
class TargetSpec:
    """One required column on the import target side."""
    key: str
    label: str
    required: bool = False
    hint: str = ""


class ColumnMappingDialog(QDialog):
    def __init__(
        self,
        source_columns: Sequence[str],
        targets: Sequence[TargetSpec],
        *,
        title: str | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle(title or _ui_t("ui.view.column_mapping_dialog.on_accept.title"))
        self.setMinimumWidth(480)
        self._targets = list(targets)
        self._source_columns = list(source_columns)
        self._combos: dict[str, QComboBox] = {}
        self._build_ui()

    # ---- UI ---------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        intro = QLabel(
            _ui_t("ui.view.column_mapping_dialog.build_ui.text")
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#555;padding:4px;")
        outer.addWidget(intro)

        form = QFormLayout()
        outer.addLayout(form)
        for tgt in self._targets:
            combo = QComboBox(self)
            combo.addItem(_ui_t("ui.view.column_mapping_dialog.build_ui.item"), "")
            for sc in self._source_columns:
                combo.addItem(sc, sc)
            # Heuristic — best-guess preselection by literal match.
            preselect_idx = 0
            tgt_low = tgt.label.casefold()
            for i, sc in enumerate(self._source_columns):
                if sc.casefold() == tgt_low or tgt.key.casefold() == sc.casefold():
                    preselect_idx = i + 1  # +1 because of the "(不导入)" entry
                    break
            combo.setCurrentIndex(preselect_idx)
            star = " *" if tgt.required else ""
            label_text = f"{tgt.label}{star}"
            if tgt.hint:
                label_text += f"  ({tgt.hint})"
            form.addRow(label_text, combo)
            self._combos[tgt.key] = combo

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        btns.accepted.connect(self._on_accept)
        btns.rejected.connect(self.reject)
        outer.addWidget(btns)

    # ---- result ----------------------------------------------------------
    def selection(self) -> dict[str, str]:
        """Return ``{target_key: source_column_name}`` (empty string = skipped)."""
        return {key: combo.currentData() or "" for key, combo in self._combos.items()}

    def _on_accept(self) -> None:
        missing = [t.label for t in self._targets
                   if t.required and not self._combos[t.key].currentData()]
        if missing:
            QMessageBox.warning(
                self, _ui_t("ui.view.column_mapping_dialog.on_accept.title"),
                _ui_t("ui.view.column_mapping_dialog.on_accept.message").format(
                    required_fields="\n".join(f"  • {m}" for m in missing)
                ),
            )
            return
        self.accept()
