"""#15 导出项目层级表(owner 2026-06-19): 每个选中项目 → 一个多-sheet Excel。

**所见即所得**: 导出与「导出当前显示页」完全同一路径——把 live grid scope 到每个项目、逐视角渲染,
再 ``Grid.export_snapshot()``(真实合并单元格/样式/折叠全保留)。该编排在 ``main_window`` 控制器侧
(``_v2_export_project_hierarchy`` + 辅助), 因为要驱动 live grid。本模块只留与 grid 无关的纯工具。

历史: 早先用过「headless GridRow→ExportSheet 转换器」, 但它丢失了合并单元格(合并由 live grid 的
apply_state/setSpan 计算, 不在 GridRow 上)→ 导出与软件不一致。owner 2026-06-19 要求所见即所得后,
改为驱动 live grid + export_snapshot, 该转换器与按 db 装配的 sheet 构造器已退役。
"""

from __future__ import annotations

import re


def safe_filename(name: str) -> str:
    """项目名 → 安全文件名片段(去 Windows 非法字符, 截断)。"""
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", str(name or "").strip())
    return (cleaned or "项目")[:80]
