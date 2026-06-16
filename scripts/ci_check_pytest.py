"""CI 判绿助手 —— 读 pytest 的 ``--junit-xml`` 报告, 按**真实测试结果**决定退出码。

为什么不用 pytest 进程退出码: 本项目在 headless Linux(及本机 Windows/Py3.14)上, 测试**全部跑完
之后**, 解释器 / Qt / C 扩展(pymupdf 等)在关闭阶段会段错误(``Current thread (most recent call
first):`` 后无 Python 帧 = 空栈 = 崩在 C 层 teardown, 非任何测试内)。该段错误把进程退出码污染成
139, 还可能因 stdout 块缓冲未 flush 而丢掉 "N passed" 汇总行 → 单看退出码 / grep stdout 都会误红。

``report.xml`` 在 pytest session 结束时即写、早于 C 层 teardown 崩溃、不受 stdout 缓冲影响, 故用它
判绿: **有 failures / errors, 或报告缺失 / 0 测试(没跑完)→ 退出 1**(真失败绝不掩盖); 否则退出 0
(只容忍"全部通过之后"的 teardown 段错误)。
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def main(path: str) -> int:
    report = Path(path)
    if not report.exists():
        print(f"::error::找不到 {path} —— 测试没跑起来 / 未跑完")
        return 1
    root = ET.parse(report).getroot()
    suites = root.findall("testsuite")
    if not suites and root.tag == "testsuite":
        suites = [root]
    tests = sum(int(s.get("tests", 0)) for s in suites)
    fails = sum(int(s.get("failures", 0)) for s in suites)
    errs = sum(int(s.get("errors", 0)) for s in suites)
    print(f"report.xml: tests={tests} failures={fails} errors={errs}")
    if tests == 0:
        print("::error::report.xml 里 0 个测试(未跑完)")
        return 1
    if fails or errs:
        print(f"::error::真实测试失败: {fails} failed / {errs} error")
        return 1
    print(f"OK —— 全部 {tests} 个测试通过(已容忍跑完后的解释器/Qt teardown 段错误)。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "report.xml"))
