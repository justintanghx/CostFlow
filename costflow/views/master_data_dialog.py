"""标准项目 / 标准供应商 主数据管理界面 (Step 0b).

DB 是主数据的唯一真相 (识别项目名称 / 识别收款单位 都基于它)。本对话框让用户
直接在界面里查看、搜索、排序、增删改这两张标准表，保存即写回 DB(软删除 + 版本号
+ updated_at，为后续同步功能留好缓存机制)。

The save diff (which rows to upsert vs soft-delete) is a pure function
:func:`compute_master_save_plan` so it is unit-tested without Qt.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import List, Sequence, Tuple

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

# Sxxxx-NN, NN != 00 → child of Sxxxx-00 (mirrors project_map id convention).
_ID_CHILD = re.compile(r"^([A-Za-z0-9]+)-(\d+)$")


def derive_parent_id(project_id: str) -> str:
    """The parent project id implied by a child id (``S0069-01`` → ``S0069-00``);
    empty string for a parent / unrecognised id."""
    m = _ID_CHILD.match(str(project_id or "").strip())
    if m and int(m.group(2)) != 0:
        return f"{m.group(1)}-00"
    return ""


def _row_parent_id(row) -> str:
    """Effective parent id for a ``cloud_project_master`` row: the explicit
    override stored in ``raw_json`` if present, else derived from the id."""
    try:
        raw = row["raw_json"]
    except (KeyError, IndexError, TypeError):
        raw = None
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict) and "parent_id" in data:
                return str(data.get("parent_id") or "")
        except (ValueError, TypeError):
            pass
    try:
        return derive_parent_id(str(row["project_id"] or ""))
    except (KeyError, IndexError, TypeError):
        return ""


@dataclass
class MasterSavePlan:
    upserts: List[Tuple[str, str]] = field(default_factory=list)  # (id, name)
    deletes: List[str] = field(default_factory=list)  # ids removed from the table


def compute_master_save_plan(
    original_ids: Sequence[str], rows: Sequence[Sequence[str]]
) -> MasterSavePlan:
    """Diff the edited table against what was loaded.

    ``rows`` = current rows in the table; ``row[0]`` is the id, ``row[1]`` the
    name (rows may carry extra columns, e.g. 父项目). Every row with a non-empty
    id is upserted; any originally-loaded id no longer present is soft-deleted.
    """
    current = {str(r[0]).strip() for r in rows if str(r[0]).strip()}
    upserts = [(str(r[0]).strip(), str(r[1]).strip()) for r in rows if str(r[0]).strip()]
    deletes = [str(i).strip() for i in original_ids if str(i).strip() not in current]
    return MasterSavePlan(upserts=upserts, deletes=deletes)


def validate_rows(rows: Sequence[Sequence[str]]) -> List[str]:
    """Return human-readable problems (empty id / duplicate id) blocking save."""
    problems: List[str] = []
    ids = [str(r[0]).strip() for r in rows]
    if any(not i for i in ids):
        problems.append("有行的编号为空，请填写或删除该行。")
    seen, dups = set(), set()
    for i in ids:
        if not i:
            continue
        if i in seen:
            dups.add(i)
        seen.add(i)
    if dups:
        problems.append("编号重复：" + "、".join(sorted(dups)))
    return problems


class _MasterTablePanel(QWidget):
    """One editable master table (projects or vendors)."""

    def __init__(
        self,
        *,
        id_label: str,
        name_label: str,
        list_fn: Callable[[], list],
        upsert_fn: Callable[..., None],
        delete_fn: Callable[[str], None],
        show_parent: bool,
        parent_fn: Callable[[object], str] | None = None,
        on_saved: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._list_fn = list_fn
        self._upsert_fn = upsert_fn
        self._delete_fn = delete_fn
        self._show_parent = show_parent
        self._parent_fn = parent_fn
        self._on_saved = on_saved
        self._original_ids: List[str] = []

        # ① 第三列改为"子行标记": 显示「子行」表示该项目不参与识别(只是子条目)；
        #   空=顶层项目(参与识别)。用户填「子行」或清空即可操作，无需填写父项目编号。
        cols = [id_label, name_label] + (["子行（填「子行」=不参与识别，空=参与）"] if show_parent else [])
        self._id_key = "project_id" if show_parent else "vendor_id"
        self._name_key = "project_name" if show_parent else "vendor_name"

        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel("搜索"))
        self.search = QLineEdit(self)
        self.search.setPlaceholderText("按编号或名称过滤…")
        self.search.textChanged.connect(self._apply_filter)
        top.addWidget(self.search, 1)
        layout.addLayout(top)

        self.table = QTableWidget(0, len(cols), self)
        self.table.setHorizontalHeaderLabels(cols)
        self.table.setSortingEnabled(True)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)

        btns = QHBoxLayout()
        btn_add = QPushButton("新增行", self)
        btn_add.clicked.connect(self._add_row)
        btn_del = QPushButton("删除选中行", self)
        btn_del.clicked.connect(self._delete_selected)
        btn_save = QPushButton("保存", self)
        btn_save.clicked.connect(self.save)
        btns.addWidget(btn_add)
        btns.addWidget(btn_del)
        btns.addStretch(1)
        btns.addWidget(btn_save)
        layout.addLayout(btns)

        self.reload()

    # ---- data ----------------------------------------------------------
    def reload(self) -> None:
        rows = list(self._list_fn())
        self._original_ids = [str(r[self._id_key] or "").strip() for r in rows]
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        for r in rows:
            parent = self._parent_fn(r) if self._parent_fn else ""
            self._append_row(str(r[self._id_key] or ""), str(r[self._name_key] or ""), parent)
        self.table.setSortingEnabled(True)

    def _append_row(self, rid: str, name: str, parent: str = "") -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setItem(row, 0, QTableWidgetItem(rid))
        self.table.setItem(row, 1, QTableWidgetItem(name))
        if self._show_parent:
            # ① 子行标记: parent 有值 或 按编号能推导出父项目 → 显示「子行」; 否则空。
            is_child = bool(parent) or bool(derive_parent_id(rid))
            self.table.setItem(row, 2, QTableWidgetItem("子行" if is_child else ""))

    def current_rows(self) -> List[Tuple[str, str, str]]:
        out: List[Tuple[str, str, str]] = []
        for row in range(self.table.rowCount()):
            rid = self.table.item(row, 0)
            name = self.table.item(row, 1)
            parent = self.table.item(row, 2) if self._show_parent else None
            out.append(
                (
                    rid.text() if rid else "",
                    name.text() if name else "",
                    parent.text() if parent else "",
                )
            )
        return out

    # ---- actions -------------------------------------------------------
    def _apply_filter(self, text: str) -> None:
        needle = (text or "").strip().casefold()
        for row in range(self.table.rowCount()):
            rid = self.table.item(row, 0)
            name = self.table.item(row, 1)
            hay = f"{rid.text() if rid else ''} {name.text() if name else ''}".casefold()
            self.table.setRowHidden(row, bool(needle) and needle not in hay)

    def _add_row(self) -> None:
        self.table.setSortingEnabled(False)
        self._append_row("", "")
        self.table.setSortingEnabled(True)
        self.table.scrollToBottom()

    def _delete_selected(self) -> None:
        rows = sorted({idx.row() for idx in self.table.selectedIndexes()}, reverse=True)
        for row in rows:
            self.table.removeRow(row)

    def save(self) -> bool:
        rows = self.current_rows()
        problems = validate_rows(rows)
        if problems:
            QMessageBox.warning(self, "无法保存", "\n".join(problems))
            return False
        plan = compute_master_save_plan(self._original_ids, rows)
        for r in rows:
            rid = str(r[0]).strip()
            if not rid:
                continue
            name = str(r[1]).strip()
            if self._show_parent:
                child_text = str(r[2]).strip() if len(r) > 2 else ""
                if child_text == "子行":
                    # ① 子行: 先按编号约定推导父项目; 无法推导(非标准命名)则用哨兵
                    #   "__child__" 作为 parent_id → make_project 会设 is_parent=False
                    #   → 该行不参与识别, 但展示在管理界面里供参考。
                    override = derive_parent_id(rid) or "__child__"
                else:
                    # 空 → 显式顶层(即使编号看起来像子行也以用户意图为准)
                    override = ""
                self._upsert_fn(rid, name, override)
            else:
                self._upsert_fn(rid, name)
        for rid in plan.deletes:
            self._delete_fn(rid)
        self.reload()
        if self._on_saved is not None:
            self._on_saved()
        QMessageBox.information(
            self,
            "已保存",
            f"已更新 {len(plan.upserts)} 条，删除 {len(plan.deletes)} 条。",
        )
        return True


class MasterDataDialog(QDialog):
    """标准项目 + 标准供应商 管理对话框 (DB 为准)。"""

    def __init__(self, dao, org_id: str = "local", *, on_saved=None, parent=None):
        super().__init__(parent)
        self.setObjectName("master_data_dialog")
        self.setWindowTitle("标准项目 · 标准供应商 管理")
        self.resize(960, 640)
        self._dao = dao
        self._org_id = org_id
        self._on_saved = on_saved

        self.project_panel = _MasterTablePanel(
            id_label="项目编号",
            name_label="项目名称",
            list_fn=lambda: dao.list_projects(org_id),
            upsert_fn=lambda i, n, p=None: dao.upsert_project(org_id, i, n, p),
            delete_fn=lambda i: dao.soft_delete_project(org_id, i),
            show_parent=True,
            parent_fn=_row_parent_id,
            on_saved=on_saved,
            parent=self,
        )
        self.vendor_panel = _MasterTablePanel(
            id_label="供应商编号",
            name_label="供应商名称",
            list_fn=lambda: dao.list_vendors(org_id),
            upsert_fn=lambda i, n: dao.upsert_vendor(org_id, i, n),
            delete_fn=lambda i: dao.soft_delete_vendor(org_id, i),
            show_parent=False,
            on_saved=on_saved,
            parent=self,
        )

        tabs = QTabWidget(self)
        tabs.addTab(self.project_panel, "标准项目")
        tabs.addTab(self.vendor_panel, "标准供应商")

        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(
            QLabel("标准项目名称表 / 标准供应商库——识别项目名称与识别收款单位的数据来源。"),
            1,
        )
        btn_import = QPushButton("从 Excel 导入…", self)
        btn_import.setToolTip("从一个 Excel(含 Project / Vendor 工作表) 批量导入标准项目与供应商")
        btn_import.clicked.connect(self._import_from_excel)
        top.addWidget(btn_import)
        layout.addLayout(top)
        layout.addWidget(tabs, 1)

    def _import_from_excel(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择主数据 Excel", "", "Excel (*.xlsx *.xlsm);;所有文件 (*.*)"
        )
        if not path:
            return
        # 询问导入方式：合并(更新+新增) 还是 覆盖(以 Excel 为准, 软删 Excel 中没有的)。
        box = QMessageBox(self)
        box.setWindowTitle("导入方式")
        box.setText("如何导入？\n\n合并：更新已有 + 新增（不删除界面里已有的行）\n覆盖：以 Excel 为准（Excel 中没有的将被软删除）")
        merge_btn = box.addButton("合并", QMessageBox.ButtonRole.AcceptRole)
        replace_btn = box.addButton("覆盖", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked not in (merge_btn, replace_btn):
            return
        mode = "replace" if clicked is replace_btn else "merge"
        try:
            from costflow.master_data_sync import import_master_indexes
            from costflow.project_map import load_projects, load_vendors

            projects = load_projects(path, "")
            vendors = load_vendors(path, "")
            if not projects.all and not vendors.all:
                QMessageBox.warning(
                    self, "导入失败", "未读到任何项目/供应商。请确认 Excel 含 Project / Vendor 工作表。"
                )
                return
            res = import_master_indexes(
                self._dao, self._org_id, projects, vendors, mode=mode
            )
        except Exception as e:  # pragma: no cover - defensive
            QMessageBox.warning(self, "导入失败", f"导入出错：{e}")
            return
        self.project_panel.reload()
        self.vendor_panel.reload()
        if self._on_saved is not None:
            self._on_saved()
        QMessageBox.information(
            self,
            "导入完成",
            f"项目：更新/新增 {res.projects_upserted}，软删 {res.projects_deleted}\n"
            f"供应商：更新/新增 {res.vendors_upserted}，软删 {res.vendors_deleted}",
        )
