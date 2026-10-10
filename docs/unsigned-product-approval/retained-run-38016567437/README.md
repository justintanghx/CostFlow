# 实际未签名 CostFlow 包已构建并留存 — 2026-10-10

[run38016567437](https://github.com/justintanghx/CostFlow/actions/runs/38016567437)
attempt1 成功，精确源 `e1753a97b95ced195fe2ccb958d3cdc44ae0fe9d` / tree
`8ecb5d37db7643e8ae795536a4a84cde1944d805`。已注册 workflow375069873 的
唯一 job114108047110 成功；run528秒（8分48秒），job523秒（8分43秒）。
实际 CostFlow build、既有 frozen exe self-test、单次 unsigned vpk pack、full/portable/
Setup 精确读回、真实包留存、实际 artifact 下载及外/内层读回完成。

| 实际产物 | 字节 / SHA-256 |
| --- | --- |
| 官方外层 artifact ZIP | 209,733,641 / `aec8ddf17335a4ac609a41e9708226b229c2e62fb283c6bf0bec8388facca77a` |
| 真实 Setup | 194,631,839 / `012a65777e721a89e237d33cda9d78b94086f57ee8ab408bfa3b3e5505f24140` |
| frozen CostFlow.exe | 31,493,765 / `b33c75b182c846cd9333f472781f301ed4ed582835e9c44647d37059d378e3fd` |
| Setup 内嵌 full package | 190,170,271；3119文件、427,406,447内容字节已验证 |

**完整包 bytes 已在 Library 留存**：`libfile_959982384bf88191809dd98d3c4071c3`，
文件名 `costflow-unsigned-package-38016567437-attempt1.zip`，不是只有metadata。
父任务实际下载了原artifact并完成字节/hash验证后保存。
独立读回回执为 `libfile_700be2ee7a988191b471f49c59563077`，1003字节ZIP，官方摘要
`19578cb4721f5b53d2169d44b6d138296926b1221fc2bf128b604a24580bab84`。
本任务只读核验GitHub元数据及Library的native文件身份/大小；一次小回执Library下载
失败且未重试，不声称本环境重复完成正文读回，也不将此局部失败改写成原包未留存。

原self-test为SELFTEST_OK，包括Qt、pandas、numpy、openpyxl、keyring、httpx、xlwings、
playwright、imports、QApplication和i18n。build清理26772文件/3,048,120,258字节；
独立读回清理5文件/818,208,667字节，均完成。精确记录见[run-evidence.json](run-evidence.json)。

父任务02:34:04 UTC计费读回为$0、remaining98.3、account delta15；账户差值不是该run
精确扣量，旧快照不授权后续执行。1day artifact留存不等于持久发行；Library另保留真实包。

只接受上述unsigned构建/自检/打包/留存范围。签名、安装、升级、完整产品、release和
production资格仍false。该Velopack Setup不是Inno Full Setup资格。此集成后继只纳入文档，
没有合并e175生产者或workflow，不能把实跑结果外推到当前集成controller来源。

下一阶段先在云端完成可移植的signer/controller/admission、安装/升级计划及拒绝路径，
再提交一个有明确审批边界的Windows序列；不再准备独立unsigned安装run。
既有signed QA不接受此unsigned产品exe；不降低Valid或source/签名/cleanup断言。
升级还需要第二个固定baseline版本及真实字节、清单和合成数据基线。
