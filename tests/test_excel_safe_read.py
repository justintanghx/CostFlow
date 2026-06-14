"""修复批·条3: 健壮 xlsx 读取(safe_load_workbook)。

owner 的工人名单(WPS 导出)在 ``xl/styles.xml`` 写了非法颜色 ``rgb="FFRGB(204, 204, 204)"``,
openpyxl 严格颜色校验拒绝并以误导性的 "could not read stylesheet ... invalid XML" 报错。
本测试: 造一个同款坏文件, 确认原生 load_workbook 崩、safe_load_workbook 修复后能正常读出数值。
"""

from __future__ import annotations

import io
import os
import tempfile
import unittest
import zipfile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from costflow.services.excel_safe_read import _coerce_argb, safe_load_workbook


def _write_corrupt_color_xlsx(path: str) -> None:
    """造一个 styles.xml 含非法颜色(WPS 风格)的 xlsx。"""
    wb = Workbook()
    ws = wb.active
    ws.append(["Cesar Ramos", "Frame", "06-11-0010"])
    ws.append(["Juan Castro", "Frame", "06-11-0010"])
    ws["A1"].font = Font(color="FF112233")  # 制造一个 rgb 颜色, 待会儿改坏
    wb.save(path)

    with zipfile.ZipFile(path, "r") as zin:
        infos = zin.infolist()
        blobs = {it.filename: zin.read(it.filename) for it in infos}
    styles = blobs["xl/styles.xml"].decode("utf-8")
    assert "FF112233" in styles
    blobs["xl/styles.xml"] = styles.replace("FF112233", "FFRGB(204, 204, 204)").encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for it in infos:
            zout.writestr(it, blobs[it.filename])
    with open(path, "wb") as fh:
        fh.write(buf.getvalue())


class ExcelSafeReadTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.mkdtemp()
        self.path = os.path.join(self._dir, "bad.xlsx")
        _write_corrupt_color_xlsx(self.path)

    def tearDown(self):
        try:
            os.remove(self.path)
            os.rmdir(self._dir)
        except OSError:
            pass

    def test_native_load_raises_on_bad_color(self):
        # 守住前提: 原生 openpyxl 确实读不了这种坏文件(否则本修复就没意义)。
        # openpyxl 把非法颜色包成 ValueError("Unable to read workbook ... invalid XML")。
        with self.assertRaises(ValueError):
            load_workbook(self.path, data_only=True)

    def test_safe_load_repairs_and_reads_values(self):
        wb = safe_load_workbook(self.path, data_only=True)
        ws = wb[wb.sheetnames[0]]
        rows = [[c.value for c in r] for r in ws.iter_rows()]
        self.assertEqual(rows[0], ["Cesar Ramos", "Frame", "06-11-0010"])
        self.assertEqual(rows[1][0], "Juan Castro")

    def test_safe_load_passthrough_for_good_file(self):
        good = os.path.join(self._dir, "good.xlsx")
        wb = Workbook()
        wb.active.append(["x", "y"])
        wb.save(good)
        try:
            got = safe_load_workbook(good, data_only=True)
            self.assertEqual([c.value for c in next(got.active.iter_rows())], ["x", "y"])
        finally:
            os.remove(good)

    def test_coerce_argb(self):
        self.assertEqual(_coerce_argb("FFRGB(204, 204, 204)"), "FFCCCCCC")
        self.assertEqual(_coerce_argb("rgb(0,0,0)"), "FF000000")
        self.assertEqual(_coerce_argb("garbage"), "FF000000")


if __name__ == "__main__":
    unittest.main()
