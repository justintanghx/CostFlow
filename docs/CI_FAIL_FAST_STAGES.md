# 正式 CI 分阶段准备

本变更以 `55abd62e85d675549648f01aad04a0bc2ac9d93f` 为基线，仅准备
`.github/workflows/ci.yml`，不启动 Actions。顺序为
`postgres-server → windows-a → postgres-publication → windows-b → windows-c → postgres-coverage`。
失败、取消或跳过的前置阶段会阻止后续阶段。主测试步骤显式要求 `success()`；
仅清理、失败报告和证据上传使用 `always()`，失败不会改成成功。

每个执行阶段使用单成员 matrix，保留原测试步骤、真实 OS、解释器、checkout source、
锁校验、原 job 时间帽和 artifact 名称/目录。Windows A 的内部 job ID 仍为
`windows-checks`，Linux server 仍为 `postgres-linux`，避免改变原身份绑定；
对外六个 job name 与 ProducerV6 的要求逐项一致。coverage 依赖全部五个执行阶段，
仍下载同一 run 的五个 artifact，使用原七份 partition receipt 做完整、无重复、
同候选及环境验证。没有独立 diagnostic 复用入口。

各阶段 job 时间帽仍为 40、25、25、35、40、5 分钟；按原 Windows 二倍权重，
全流程最大加权帽仍为 270 分钟。Windows 报告 15 MiB、Linux 报告 5 MiB、
原文件数限制和保留期不变。本变更不证明剩余 139.7 分钟额度足够全流程。

ProducerV6 (`363b7da6395b3bcd162b4ceb7cb2f4c8b4516454`) 仍固定旧 CI SHA-256
`9e9f0fd4775fcb516d3559c6f0b18255aba0672974de49a720c4255bcd85ceac`，并要求
同 source、同 workflow、同一个 attempt 1 成功 run 中的六组全部成功。
新 CI SHA-256 为 `b1a8ce43ebf6f1b482089e58fa2fbf39aefea49a66b33b9092a4af217e38bbf0`；
未来必须由另行审查的 producer 新版本衔接。此准备提交不修改 producer、Signing policy
或旧 tag，也不宣称现有 V6 可以接受新字节。

本分支不修改 Linux owner 定义。另一线程新增的三个参数节点 owner 需在后续整合时保留；
本轮仅调整 `test_ci_postgres_partition.py` 中的 workflow 合同函数。
准备分支只推 `prep/ci-fail-fast-stages-20261009`，不建 PR，不更新 main 或 PR #4。
