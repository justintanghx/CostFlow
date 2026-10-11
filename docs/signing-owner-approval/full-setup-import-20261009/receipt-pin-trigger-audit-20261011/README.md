# 原回执固定与 release/tag 只读审计

协调方独立实测原 1003 B 回执 ZIP SHA256 **19578cb4721f5b53d2169d44b6d138296926b1221fc2bf128b604a24580bab84**，并确认真实 JSON 符合现有 driver。当前增量把这一个真实身份固定在 driver 和关闭 carrier，移除可替换它的 dispatch 输入；不同 peer hash 在访问文件前拒绝。这里消费协调方的非秘密实测结果，没有重新下载原件，没有拿合成 ZIP 的 hash 冒充原回执。

用户已有合理 unsigned 阶段测试授权，普通测试无需重复审批。纠正原 README 的相关表述；本轮按最新指令保持 workflow/driver/adapter 三个 false 开关，只准备回执固定和只读审计，不启动 workflow。后续完整交付设计及不可变源绑定的验证是技术核对，不能误列为缺少普通测试权限；签名、私钥、扩大凭据/权限和生产安全 floor 仍独立治理。

## 已读范围和全部匹配项

官方 API 按不可变 commit 读取了 main **d0b28eb3f588a16757019b27d3382e40cd2c5019** 的全部 5 个 workflow，以及已审准备 **1c0caf952c29460788130b96e4f4d35d9300bd8e** 的全部 26 个 workflow。递归树返回完整，31 份源码字节均保留 SHA/Blob/source commit；全部 `on` 和 job `if` 在 `release-tag-audit.json`，未只扫描文件名。Actions registry 另返回 26 项，其中 release 名称的 5 项逐一读取最后运行 commit 的源码、查询原分支，5 个分支均 HTTP404。

| 入口 | 这次读取的全部匹配项及结果 |
| --- | --- |
| `release`，包括 published/prereleased/created/edited | **0**，两个被审源树均没有 `on: release`。发布诊断 prerelease 或相关 release 事件不会匹配这些源树的 Actions。 |
| `push` tag / 无 ref 类型过滤的 push | **0**。main CI 只监听 main/master 分支 push；准备树 19 个 push workflow 全部显式指定 branches、没有 tags/tags-ignore，也没有无过滤 push。branch-only 条件不匹配 tag push。 |
| `create` / `delete` | **0**，没有 Git ref 创建/删除事件入口。 |
| `workflow_run` / `repository_dispatch` / schedule 自动链 | **0**，被审源树无这些入口。其余入口是 pull_request 或人工 workflow_dispatch，不因资产上传/创建 tag 自动 dispatch。 |
| 名称含 release 的旧 registry 项 | 5 项如下，最后运行源码均为固定 branch push，不是 release/tag listener；源码文件也不在当前 main/准备树内，原分支已不存在。registry 的 active 状态不等于当前部署了对应 listener。 |

| 旧 workflow | 最后运行源中唯一 push branch |
| --- | --- |
| release-228-transfer.yml | codex/release-228-transfer |
| release-232-readback.yml | codex/release-232-readback-20260908 |
| release-232-transfer.yml | codex/release-232-transfer-20260908 |
| release-233-readback.yml | codex/release-233-readback-20260909 |
| release-233-transfer.yml | codex/release-233-transfer-20260909 |

`cloud-unsigned-generic.yml` 虽在 job if 中要求固定 tag `costflow-unsigned-generic-v1`，其事件只有 workflow_dispatch；创建该 tag 自身不会触发该 producer。诊断资产 tag 不应冒用已有生产/producer tag。

结论限定为上述不可变源树的 GitHub Actions。拟用诊断 tag 名和 target commit 目前未提供；后续设计必须固定实际 tag target 并读取该树的全部 workflow，不能把现在的 main HEAD 或这份检查当成任意历史 tag target 的保证。`prerelease` 标记本身不屏蔽 workflow：GitHub 的 `release: published` 可匹配 prerelease；tag-only 判断依据是事件/ref 过滤，而不是资产是否诊断用途。此规则来自 [GitHub release event 文档](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#release) 和 [push branches/tags 文档](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#onpushbranchestagsbranches-ignoretags-ignore)。

## 真实交付缺口与验证

现 carrier 只断言 `RUNNER_TEMP/costflow-retained-originals/` 中两个原件存在；fresh hosted runner 没有这些文件，因而在这一步必失败。固定回执 hash 仅消除身份未知，**没有修复传递路径**。同一私有 CostFlow 仓库的诊断 prerelease 资产设计需完成来源身份、原字节上传/下载、固定 tag target/asset identity、数据 caps/源边界、原文件不变与资源约束核对，再接下载步骤。当前无下载实现；未保存 200 MB 到 Git、未重建原产物、未用额外 Actions 探路。

新增回执固定测试 **2 passed，原 15 项 deselected**；Ruff、driver/test compile/AST、workflow YAML及嵌入 Python 语法检查通过。真实 JSON 结构由协调方独立核对，不把此处接口/合成数据测试当真实消费者 readback。原 19 项 controller pin、9a65 运行时代码及历史 profile 均不修改。原 1c sourcehash/patch/测试记录作为历史证据保留，当前差异由本目录 `implementation.disabled.patch` 精确叠加。

本轮未创建 release/tag、未上传资产、未启动任何 workflow、未新增 Library 上传；只进行了获准源准备提交和只读触发条件核对。
