"""全局界面英译挂钩(UI 重构 Part1 收尾 · 全量 app i18n)。

不去逐一改 400+ 处 ``setText/setWindowTitle/QMessageBox`` 调用点(高风险), 而是给 Qt 常用
「文本落地点」装一层薄包装: 文本落地前先经 ``i18n.label()`` 反查英文。**零风险**:

* 中文界面 → ``label()`` 原样返回 → 完全无副作用(等价没挂钩)。
* 英文界面但该串未登记 → 原样返回(仍显示中文, 与今日一致)。
* 英文界面且已登记 → 显示英文。

只挂「显示用」落地点(QLabel / QAbstractButton / QAction / QGroupBox / QMenu 标题 /
窗口标题 / 工具提示 / QMessageBox 静态便捷方法), **绝不挂** ``QLineEdit`` /列表项/表格项/
下拉项 —— 那些要么是用户输入、要么是数据值, 且代码可能回读其 ``text()`` 做判断。
(已核实仓库无「回读已显示文本与中文比较做分支」的逻辑, 故本挂钩不影响任何业务判断。)

落地时把「原文」另存到控件动态属性, 供运行时切换语言后 :func:`retranslate_tree` 双向重译
(开机即英文则纯靠 ``label()`` 不需要它; 它只为「运行中点中/EN 互切」补齐持久控件)。
"""

from __future__ import annotations

from typing import Any

# 存原文用的动态属性名前缀(每种 setter 一个槽, 避免按钮 setText 与 setToolTip 互相覆盖)。
_PROP = "_i18n_src__"
_INSTALLED = False


def _label(text: str) -> str:
    """局部包裹 i18n.label, 任何异常都退回原文(挂钩绝不能让 UI 崩)。"""
    try:
        from costflow.services.i18n import label

        return label(text)
    except Exception:  # noqa: BLE001
        return text


def _wrap_instance_setter(cls: Any, name: str) -> None:
    """给实例方法 ``cls.name(self, text, ...)`` 套英译包装(幂等, 已包装则跳过)。"""
    orig = getattr(cls, name, None)
    if orig is None or getattr(orig, "_i18n_wrapped", False):
        return
    prop = _PROP + name

    def wrapper(self, text, *args, **kwargs):  # noqa: ANN001
        if isinstance(text, str) and text:
            try:
                self.setProperty(prop, text)
            except Exception:  # noqa: BLE001
                pass
            text = _label(text)
        return orig(self, text, *args, **kwargs)

    wrapper._i18n_wrapped = True  # type: ignore[attr-defined]
    wrapper._i18n_orig = orig  # type: ignore[attr-defined]
    wrapper._i18n_prop = prop  # type: ignore[attr-defined]
    setattr(cls, name, wrapper)


def _wrap_messagebox_static(cls: Any, name: str) -> None:
    """给 QMessageBox 静态便捷方法 ``(parent, title, text, ...)`` 套英译包装(标题+正文)。"""
    orig = getattr(cls, name, None)
    if orig is None or getattr(orig, "_i18n_wrapped", False):
        return

    def wrapper(*args, **kwargs):
        args = list(args)
        # 位置: args[0]=parent, args[1]=title, args[2]=text。
        if len(args) >= 2 and isinstance(args[1], str) and args[1]:
            args[1] = _label(args[1])
        if len(args) >= 3 and isinstance(args[2], str) and args[2]:
            args[2] = _label(args[2])
        for k in ("title", "text"):
            v = kwargs.get(k)
            if isinstance(v, str) and v:
                kwargs[k] = _label(v)
        return orig(*args, **kwargs)

    wrapper._i18n_wrapped = True  # type: ignore[attr-defined]
    wrapper._i18n_orig = orig  # type: ignore[attr-defined]
    setattr(cls, name, staticmethod(wrapper))


def install_global_ui_translation() -> bool:
    """安装全局界面英译挂钩(在 ``main()`` 建 QApplication 后调一次)。返回是否安装成功。"""
    global _INSTALLED
    if _INSTALLED:
        return True
    try:
        from PyQt6.QtGui import QAction
        from PyQt6.QtWidgets import (
            QAbstractButton,
            QGroupBox,
            QLabel,
            QMenu,
            QMessageBox,
            QWidget,
        )
    except Exception:  # noqa: BLE001 — 无 Qt(纯逻辑环境)则跳过
        return False

    # 显示用文本落地点(基类挂一次, 子类经 MRO 命中)。
    _wrap_instance_setter(QLabel, "setText")
    _wrap_instance_setter(QAbstractButton, "setText")  # 覆盖 Push/Check/Radio/Tool 按钮
    _wrap_instance_setter(QAction, "setText")
    _wrap_instance_setter(QGroupBox, "setTitle")
    _wrap_instance_setter(QMenu, "setTitle")
    _wrap_instance_setter(QWidget, "setWindowTitle")
    _wrap_instance_setter(QWidget, "setToolTip")
    _wrap_instance_setter(QAction, "setToolTip")

    for mname in ("warning", "information", "critical", "question", "about"):
        _wrap_messagebox_static(QMessageBox, mname)

    _INSTALLED = True
    return True


def _retranslate_widget(obj: Any) -> None:
    """对单个控件: 取存下的原文, 按当前语言重新落地(双向: 中→英 / 英→中)。"""
    from PyQt6.QtGui import QAction
    from PyQt6.QtWidgets import QAbstractButton, QGroupBox, QLabel, QMenu, QWidget

    table = (
        (QLabel, "setText"),
        (QAbstractButton, "setText"),
        (QAction, "setText"),
        (QGroupBox, "setTitle"),
        (QMenu, "setTitle"),
        (QWidget, "setWindowTitle"),
        (QWidget, "setToolTip"),
        (QAction, "setToolTip"),
    )
    for cls, name in table:
        if not isinstance(obj, cls):
            continue
        wrapped = getattr(cls, name, None)
        prop = getattr(wrapped, "_i18n_prop", None)
        if prop is None:
            continue
        src = obj.property(prop)
        if isinstance(src, str) and src:
            # 直接用包装方法(它会再次 label() + 重新存原文), 故原文不会被英文覆盖。
            try:
                getattr(obj, name)(src)
            except Exception:  # noqa: BLE001
                pass


def retranslate_tree(root: Any = None) -> None:
    """运行时切换语言后, 遍历所有顶层窗口及其子控件, 据存下的原文重新英译/还原。

    ``_v2_retranslate_ui`` 已逐一重设主窗 chrome; 本函数兜底覆盖**对话框/持久控件**里
    一切经挂钩落地过的文本(标签/按钮/标题/工具提示), 让运行中点「中/EN」也尽量全切。
    """
    if not _INSTALLED:
        return
    try:
        from PyQt6.QtGui import QAction
        from PyQt6.QtWidgets import QApplication
    except Exception:  # noqa: BLE001
        return
    app = QApplication.instance()
    if app is None:
        return
    roots = [root] if root is not None else list(app.topLevelWidgets())
    seen: set[int] = set()
    for top in roots:
        if top is None:
            continue
        stack = [top]
        while stack:
            obj = stack.pop()
            if obj is None or id(obj) in seen:
                continue
            seen.add(id(obj))
            _retranslate_widget(obj)
            # 子控件
            try:
                for child in obj.children():
                    stack.append(child)
            except Exception:  # noqa: BLE001
                pass
            # 菜单 / 动作(QAction 不在 children 树里, 经 actions() 取)。
            try:
                if hasattr(obj, "actions"):
                    for act in obj.actions():
                        if isinstance(act, QAction) and id(act) not in seen:
                            seen.add(id(act))
                            _retranslate_widget(act)
            except Exception:  # noqa: BLE001
                pass
