"""健壮的 xlsx 读取(修复批·条3) —— openpyxl.load_workbook 的容错封装。

owner 导入工人名单时报 "Unable to read workbook: could not read stylesheet ... invalid XML"。
真因不是 XML 非法: 该文件(WPS 导出)的 ``xl/styles.xml`` 里有非法颜色值
``rgb="FFRGB(204, 204, 204)"`` —— openpyxl 的严格颜色校验(只收 6/8 位 aRGB hex)拒绝它,
却以误导性的 "invalid XML" 报错。``read_only=True`` 也救不了(样式表在 read_only 之前就解析)。

本模块: 先走原生 ``load_workbook``; 若失败, 就地把 ``styles.xml`` 里的非法颜色规整成合法
aRGB 后在内存里重打包重读; 仍失败则抛原始错误(信息更准)。仅用于「读数值」场景
(配合 ``data_only`` / ``read_only``), 颜色被规整不影响取值。
"""

from __future__ import annotations

import io
import re
import zipfile
from typing import Any, Optional

_STYLES_ARC = "xl/styles.xml"
# openpyxl 接受的合法 aRGB(见 styles/colors.py:46): 6 或 8 位十六进制。
_ARGB_RE = re.compile(r"^([A-Fa-f0-9]{8}|[A-Fa-f0-9]{6})$")
# WPS 常写成 CSS 风格 ``rgb(204, 204, 204)``(可能带 ``FF`` 前缀)。
_CSS_RGB_RE = re.compile(r"rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)", re.IGNORECASE)


def _coerce_argb(value: str) -> str:
    """把非法颜色值转成合法 aRGB(8 位 hex)。识别 ``rgb(r,g,b)`` 形式精确转换;
    其余无法识别一律回退黑色 ``FF000000``(只读数值, 颜色不影响结果)。"""
    m = _CSS_RGB_RE.search(value or "")
    if m:
        r, g, b = (max(0, min(255, int(x))) for x in m.groups())
        return f"FF{r:02X}{g:02X}{b:02X}"
    return "FF000000"


# styles.xml 里颜色属性写法: ``rgb="..."`` (出现在 <color>/<fgColor>/<bgColor> 等)。失败模式是
# 「合法 XML + 非法颜色值」, 故纯正则替换属性值即可修, 不需任何 XML 解析器。
_RGB_ATTR_RE = re.compile(r'rgb="([^"]*)"')


def _repair_styles_bytes(raw: bytes) -> Optional[bytes]:
    """修 ``styles.xml`` 里 openpyxl 严格校验会拒的颜色值。无可修复返回 None。

    lxml 可用时优先用它(顺带 ``recover`` 真正畸形的 XML); 没装 lxml(CI / 打包件常如此)则退回
    纯字节正则, 只规整 ``rgb="..."`` 属性值。**绝不能**依赖 lxml 这个未声明的可选依赖, 否则修复路径
    在 CI/发布环境静默失效(本就是 owner 报障的那条 "could not read stylesheet" 路径)。"""
    fixed = _repair_styles_with_lxml(raw)
    if fixed is not None:
        return fixed
    return _repair_styles_with_regex(raw)


def _repair_styles_with_lxml(raw: bytes) -> Optional[bytes]:
    """lxml 路径(可 recover 畸形 XML)。lxml 不可用 / 无需修复 → 返回 None。"""
    try:
        from lxml import etree
    except Exception:
        return None
    root = etree.fromstring(raw, parser=etree.XMLParser(recover=True, huge_tree=True))
    if root is None:
        return None
    changed = False
    for el in root.iter():
        v = el.get("rgb")
        if v is not None and _ARGB_RE.match(v) is None:
            el.set("rgb", _coerce_argb(v))
            changed = True
    if not changed:
        return None
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _repair_styles_with_regex(raw: bytes) -> Optional[bytes]:
    """无 lxml 时的兜底: 直接在字节上把非法 ``rgb="..."`` 属性值规整成合法 aRGB。无可修复返回 None。"""
    try:
        text = raw.decode("utf-8")
    except Exception:
        return None
    changed = False

    def _sub(m: "re.Match[str]") -> str:
        nonlocal changed
        val = m.group(1)
        if _ARGB_RE.match(val) is None:
            changed = True
            return f'rgb="{_coerce_argb(val)}"'
        return m.group(0)

    new = _RGB_ATTR_RE.sub(_sub, text)
    if not changed:
        return None
    return new.encode("utf-8")


def _repair_xlsx(path: str) -> Optional[io.BytesIO]:
    """复制整个 xlsx 到内存, 只把 ``styles.xml`` 换成修好的版本, 其余原样。失败返回 None。"""
    try:
        with zipfile.ZipFile(path, "r") as zin:
            if _STYLES_ARC not in zin.namelist():
                return None
            fixed = _repair_styles_bytes(zin.read(_STYLES_ARC))
            if fixed is None:
                return None
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist():
                    data = fixed if item.filename == _STYLES_ARC else zin.read(item.filename)
                    zout.writestr(item, data)
        buf.seek(0)
        return buf
    except Exception:
        return None


def safe_load_workbook(path: str, **kwargs: Any):
    """``openpyxl.load_workbook`` 的健壮版: 正常先走原生; 若因坏样式表(非法颜色)崩, 修复后重读。"""
    from openpyxl import load_workbook

    try:
        return load_workbook(path, **kwargs)
    except Exception as first_err:
        repaired = _repair_xlsx(path)
        if repaired is not None:
            try:
                return load_workbook(repaired, **kwargs)
            except Exception:
                pass
        raise first_err
