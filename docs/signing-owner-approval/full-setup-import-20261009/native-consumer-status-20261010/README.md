# 原生共享解包体终态与下一段真实未签名包准备 — 2026-10-10

本记录下文保留run38010785140之后的历史缺口。随后
[run38016567437](../../../unsigned-product-approval/retained-run-38016567437/README.md)
已在精确e175来源补齐真实unsigned构建和完整包留存；签名/安装/升级仍未取得资格。
后续顺序先完成云端可验证前提，再审阅完整Windows序列，不另起独立unsigned安装run。

本记录更新总准备集成的状态，保留已接受精确来源与待验收边界。
文档基点是 `f6c6ca48d3b56c0ddae87adc27d62d278a13490d`，tree
`e189b04804aa9c763a10f2b99e51df153ca9ee13`；没有导入86诊断实现或其workflow。

## 已接受原生结果

| 项目 | 精确记录 |
| --- | --- |
| 实跑 | [run38010785140](https://github.com/justintanghx/CostFlow/actions/runs/38010785140)，attempt1，success |
| 源 | `86f03d7541251eb497549eebf4a92764b2d4e535` / tree `9d8eac507dbd92efa1108c79960aec03bdd5fd26` |
| 注册 workflow / job | `375069873`，`.github/workflows/native-minimum-diagnostic.yml` / `114090041953`，`native_consumer_readback` |
| 唯一接受范围 | `fixed_public_shared_extraction_body` |
| 外层终态 | `native_consumer_qualified/shared_extraction_body_qualified/checks_passed=true` |
| reader 单次调用摘要 | `4da678ffcb0d584ca5c45dc1fd18b1f842e2bfbaad4661c6b9602bfa7e23ce58` |
| 内容读回 | 反斜杠 listing 通过；95文件、15,554,931字节精确读回 |
| 终态清理 | 源/工具前后干净；108文件清理完成 |
| 耗时 | run112秒，job107秒，诊断4.755秒 |
| 原始 Library | `libfile_3ddbf989ec78819184936f125d1e877d`，ZIP1584字节 |
| API artifact / 摘要 | `11652884594` / `edefea63cd3a29b25bcc87a113aea85bddf5dcf8c62d6a22f012fa543ad7eea7` |

GitHub run/job/artifact 元数据和精确源由本任务只读核验；报告内容、源/工具干净和108
清理来自父任务已接受原始报告。一次受支持 Library materialization 返回
`download failed`，未重试；本任务没有独立读回 ZIP 正文或重算其文件摘要。
内层报告写于外层清理及 qualification 前，其 false 保留原义；以上接受结论只用外层。

CLI、production lock admission、Full Setup、签名/生产签名、安装升级、完整CI与发行
资格仍未取得。集成基点 reader 摘要为
`755a801cee5554b099bfbbcb408a9ada4b0f87ebb0e979c1b6c673d140047649`，与上述实跑
reader 不同。固定公开 Inno 分布的解包结果也不是 CostFlow 产品包构建结果。

父任务00:54:24 UTC计费读回为 $0 billable、remaining113.3、account delta3.4；
账户差值不能作为该run精确扣量，历史快照不授权下次执行。

## 已有真实产品打包路径与尚缺的产物

[历史 run37156911118 记录](../../../unsigned-product-approval/run-37156911118.json)
绑定产品源 `550d14fbfb4d90867b66c639fff75237c456020d` / tree
`836b8ae9d03b987b198cbaef4976bde835dd3bcf`，激活源
`09d0102fc618858f22056721b1a2ae3ac2055b41`。记录表明真实 build、frozen self-test、
一次 pack 和 full/portable/Setup 内嵌读回已成功。这是历史来源结果；没有转移到当前集成。

其196,645,996字节内层 transport 保留 payload/source/provenance，3113成员。
生成的 full.nupkg、Portable.zip 和 Setup.exe 位于临时job目录，未进入上传transport。
原artifact独立字节/CRC/全成员读回未完成；不能从摘要推算原安装器hash，或把它作为
已可交付的新候选发行物。当前工作区也没有这些真实 CostFlow Windows bytes。

最小的下一段真实构建终点是：**当前精确候选的真实 CostFlow build → 既有 frozen
self-test → 锁定vpk单次 unsigned pack → full/portable/Setup精确读回 → 在既有限额内
留存选定真实包、源和hash清单 → 独立重开与受管清理**。成功产物用于后续构造验证，
所有 signing/intake/release/product acceptance、安装、trust/key/production flags 保持false。
这一阶段复用现有生产者；不需要签名Secrets、不运行安装器、不启动全量CI。

| 现有文件/函数 | 可复用能力与具体缺口 |
| --- | --- |
| `scripts/cloud_dev.py: build-unsigned` | 真实 PyInstaller `CostFlow.spec`、实际exe `--self-test`、版本/源绑定。Linux在创建输出前拒绝该入口；需要真实Windows构建环境和锁定依赖。 |
| `scripts/cloud_unsigned_product.py: packet` | 可离线测量精确源、锁和文件摘要，默认disabled。此次在干净f6上实际执行成功，source/tree精确，version2.4.7-rc.1，enabled/zero_spend_approved均false。文档后继或任何实现修复后必须重新测量，不能复用f6 packet激活新源。 |
| `scripts/cloud_unsigned_product.py: package_product` | 已有单次vpk pack、payload前后不变、full/portable/Setup和feed精确读回。生产入口要求hostedWindows、独立allocation及新ref历史读回；当前不是离线本地执行入口。 |
| `scripts/cloud_unsigned_product.py: make_transport` 与 `tests/test_cloud_unsigned_product.py` | 当前只上传payload和metadata。最小实现修复是在这里增加明确选定真实包的留存契约及独立重开核验，复用既有inventory/hash机制；不能只多写成功报告。 |
| `scripts/cloud_velopack_fixture.py: validate_fixture_assets` | 复用现有全成员/embedded readback与受管command；以真实CostFlow payload和生成包为输入，不替换为toy或公开fixture。 |

留存修复需先测量真实包大小，再确定明确allowlist。重复payload和全部生成包未必能
共同装入transport；可以准备只保留下一consumer所需的选定真实包及manifest/source的
封装，并从该包完整读回payload作比较。未得到实际大小前不能承诺该布局一定可行。
超限必须失败并保留有界失败回执，不能拆分多次上传、删除测试或提高额度掩盖。
Full/portable/Setup当前全读回断言、精确失败状态与清理 gate 均保留。

现有上限不变：payload1GiB、临时packages805,306,368字节、source134,217,728字节、
transport249,561,088字节、upload reserve251,658,240字节、失败回执131,072字节；
单次pack、零patch、pack timeout600秒、job40分钟、一run/attempt、retention1day、
增量费用上限$0。这是原生产者既有限额，不是新增时间或大小估计；Windows A 的25分钟
job、270上限、55MiB和1day接线完全不改。

## 当前可离线完成的边界与激活 gate

本Linux任务已完成canonical严格verify/doctor和干净f6的disabled packet；没有运行
Windows build、dotnet/vpk、ISCC、安装器或native子进程，也没有取得真实包字节。
要在无网络的Windows上构建，需事先按现有hash锁准备Python/PyInstaller依赖、固定
vpk archive及允许成员、预装.NET8，以及当前源；不能用联网成功或Linux模拟替代。
现有`verify_packet/verify_run_once`还要求GitHub hosted上下文及只读run-history，因此
**现有生产CLI没有可直接执行的真正offline模式**。需要另行明确本地无上传构造范围，
或者保留既有受控hosted路径；不得伪造CI环境、allocation、token或历史receipt绕过。

`.github/workflows/cloud-unsigned-product.yml`仍hard-false、frozen source/tree/approval
空白；`scripts/cloud_unsigned_product_approval.json`仍disabled。v5 ref曾被历史run消耗，
不能删除重建或重跑；后续启用必须独立冻结新候选/文件锁/审批hash、选定新的一次ref，
核实当时runner与$0 minute/storage余量、一次run/attempt和有界清理/上传预算，最后才
执行精确授权的gate变更。本文及历史计费、成功报告不授权这一步。

真正CostFlow Full Setup还存在下一层缺口：`scripts/cloud_full_setup.py`仅接受live
signed-inner pack/controller，且native signature、生产compiler/extractor locks必须满足；
legacy `build_full_setup.py`也校验CA与signed inner。86固定公开共享解包体资格不能打开
这些门禁。若目标改为**unsigned outer构造诊断**，最小独立准备应只复用
`build_full_setup.stage_public_inputs/compiler_arguments`、真实ISS、固定工具与共享读回，
明确采用真实未签名inner和已审public输入，隔离到不授权签名/安装的构造范围；不得向
现有signed生产入口伪造completion或放宽签名/lock admission。这仍需真实Windows编译
和真实包输入，不是本次文档后继已经完成的资格。

本次只修改状态文档。诊断implementation/workflow、工具锁、Secrets、main、tags、
PR4和生产均不改变；最终文档commit/tree、离线检查与远端回读由任务交付回执绑定。
