# 不可执行的运行输入计划

这份工程计划不是 runtime profile、批准文件、global batch claim 或可执行命令。`schema=costflow.nonexecutable_runtime_input_plan.v1`、`mode=PLAN_ONLY`，执行/dispatch/批准标志全 false；314个原始字段及issuer资源policy共315项分类，未制造 run/SID/receipt/许可。

推荐应用 source **e1753a97b95ced195fe2ccb958d3cdc44ae0fe9d** / tree **8ecb5d37db7643e8ae795536a4a84cde1944d805** / **2.4.7-rc.1**，构建 controller **96c23eed0ecbaa5be48df5050149ab666ddecbfa** / tree **d4ff8edfcc4db0d9368ad2b0ceb7c1bc93955755**。原2.4.6 source095e488/treee7efa735是baseline，不应为得到绿灯而回退为新产品。e175从2.4.6血缘继续，含应用更新；`costflow/`整个tree、CostFlow.py、CostFlow.spec及Python/lock均与96相同。后续ISS的WMI存在性、检查taskkill、ssInstall中止及提取修复不在e175，明确由96构建层提供；两个source身份分别绑定。

| 字段类别 | 已做的工程选择 / 真正缺失项 |
| --- | --- |
| engineering_value | source/version/runtime/lock、controller25pins、公共CA/工具路径与字节、schema及scope常量可现在选定或计算。新计划已填写这些值；accounting需新鲜普通只读观测。资格布尔值需要精确既有证据映射，不能视为需要一整套新测试 |
| source_identity_to_read | Signing后继commit/tree/ref和实际workflow原摘要，以及真正V7安装身份。已认证7e628登记仍是V6/d3e98；V7 prepared reference为54cacb；实际owner模板期待e53066，需工程整合对齐。V7tag当前404，未创建。不把改过的代码继续标96或把V6commit标V7 |
| future_run_output | 正式producer/root/package原件、13receipt索引、原QA run/SID/challenge、issuer响应、host工具/runtime image byte pins、实际输出/retention。来自真实原件或host observation，不用旧run/fixture代填 |
| owner_permission | 真正的signing/custody、临时CurrentUserRoot、installer/app、machine Root/TrustedPublisher、提权/交互和exact-run consent。普通准备/测试授权不补齐这些scope；private-key bytes/credentials不交给本executor |

工程next：先整合现有V7 controls/registration并对齐profile选择，准备真实source freeze；补齐独立issuer ready-before-challenge的既有materializer输入接口；捕获必要host/original-output值。选定e175的同源CI/正式producer原件仍缺，但本任务不启动CI/build。这样无需等待一个未解释来源的filled profile，亦不制造批准。

clock源核对：QA step1保存batch时钟；steps2-10完成checkout/Python/publictools/input；step11在challenge创建/上传前仅保存一次60秒时钟。独立issuer的dispatch输入却需要已上传challenge的ID/hash/SID，所以其queue/setup和响应上传必然占用这60秒。receiver及input verify都沿用原时钟，超时拒绝；不是静默越权。

最小安全修正设计：同一既有issuer先完成preflight并提供source/run/attempt/ref就绪证明，QA只在认证就绪后首次生成challenge，独立owner再选择精确输入，原packet consumer验收保持60秒/1170秒及全部run/SID/hash绑定。当前workflow_dispatch输入固定、run-name绑定最终authorization hash，不能直接先dispatch空body或未来批准；必须在现有bridge中做真实的延后材料交付及ready绑定。计时/接口修正尚未实现，没有增加新审批框架或预留。任何新协议字节需要新摘要/source身份；直接重置receiver时钟、延长challenge、改SID或重传challenge均非这里的修正。

单独补齐一个已证实的源接线缺陷：input_delivery.py加载桥接前的BRIDGE_SHA256仍指df9b；固定controller后的bridge为bd6a。只同步该常量和QA内嵌supplier/摘要。新supplier SHA **c28985fc72a854e715056cfb780b7e80ab02179355e012a49686507a8a5d47df**；新QA workflow SHA **2815ff623d9c1839e8514fcf168b38b5f5ff46a23a99e699162025507b01dc7c**。controller96、bridgebd6a、权限、关闭开关、计时协议均不变。七路径独审已完，只有这项新delta需要独审；旧测试/CI/unsigned run不重复。
