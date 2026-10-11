# Wrapper 角色请求摘要接线修复（关闭）

基于已审数据准备提交 `bbbf181e2bbce519881b73756305164a6f35fdfd` / tree
`8006f404ae7c7403b03549886c737a22117eb796`，继续同一普通准备分支。
保留前一数据准备入口及其9项已通过合同，本轮没有重跑它们。

## 已有签名实现与当前缺口

controller71a3d52已包含完整的关闭编排：Velopack正式callback →
`DerivedNativeOwner` → `Invoke-DerivedPackageOwner.ps1`同进程监督器 →
`Invoke-PreparedSigning.ps1 -DerivedWrapperMode`既有原生签名器 →
原生结果/字节/cleanup/replay验证 → Setup/full/portable读回 → Full Setup编译、
原生签名及nested payload回读 → `consume_signed_package`独立QA消费。
固定三个角色为stub、Setup和Full Setup；旧V7的EXE-only权限完全独立。
原生签名/key/cert/Root实现并非缺失，签名激活及实际Windows结果仍未取得。
前一交接将“未激活/未验收”表述为“未实现”过宽，已修正其README。

本轮确认并复现的源码缺口在**签名前请求接收**：监督器验证了worker帧中的原请求
SHA，但未把它传给`admit-role`。后者先解析request，再等待独立API刷新，然后复制
request并重新计算当前摘要。因此刷新期间更换请求，可能产生绑定了新请求字节的
角色审批；最终package检查虽仍可拒绝，签名前这处接线应先拒绝。基点单项回归实际
RED：`DID NOT RAISE PreparationError`，旧接口在inert fixture中生成了替换请求的
synthetic审批。没有真实签名、凭据或信任操作。

独立审查随后确认300ee522仍有一处残留：approval.request_sha256重新测量request，
而manifest已使用冻结摘要。重测看到替换B、最终复核前恢复A，会留下B摘要审批，
但现有verify_approval会以DERIVED_REQUEST拒绝，**不是签名绕过**。本次最小后继将
该审批字段同样改用expected_request_sha256；新增一项针对替换/恢复路径的回归。
该case在300ee522上实际RED为DERIVED_REQUEST，修复后GREEN；仅运行这一项，
未重跑此前8+1或数据准备9项。此前“manifest和approval均沿用冻结摘要”的表述描述
修复目标，本次补齐才使两处源码完全一致。

## 最小修复

监督器把已核验原摘要作为`--request-sha256`传给现有public checker；没有新增模式、
请求schema、角色、目标或端点。`admit_role`要求该摘要，在解析前绑定原文件bytes/SHA；
API刷新后、dependency复制后及角色审批写出前复核原文件。复制的dependency必须与
同一原描述符一致，manifest和approval沿用冻结摘要，不再接纳刷新后的重新测量值。
原host、source/profile、latest/same-source/attempt1、六job/CI、subject、原artifact、
大小、时限、顺序、replay、native结果及cleanup门禁均保留。

两个运行源码变更仅为：

- `scripts/Invoke-DerivedPackageOwner.ps1`：转发原peer摘要的public参数。
- `scripts/cloud_derived_package_owner.py`：接收和贯穿原摘要，拒绝请求或副本变更。

原`Invoke-PreparedSigning.ps1`整份文件、key/Root C#、信任模块、签名policy、
工具锁、完成包intake和QA trust等11个控制文件逐字节不变。
已发布Signing owner75549b76/QAa4c0d98d不改；这些发布身份由协调任务提供，本执行器
未访问实际Signing仓库。修复属于未来controller的关闭准备，旧已发布controller/profile
不会自动获得此改动；新的精确controller/code pin需后续审查，所有现行授权保持false。
没有创建凭据、改权限、执行私钥/信任/native owner、正式tag、PR或Actions。

## 离线证据与仍待验证事项

8个新定向case与1个现有三角色接线case通过，分两次进程共9项、零失败/错误/skip。
覆盖原peer摘要缺失/不符、API期间替换、副本替换、审批前late drift、CLI参数转发、
有效原字节绑定及原三角色完整闭环。复用既有明确inert API/package/compiler/native
fixtures；一次pack/一次compile只是在该模拟中的调用计数，不是Windows或真实签名
资格。Ruff三份Python通过、AST三份通过，Linux PS7仅解析监督器source通过。
没有重跑原数据准备9项、工具诊断或build。准确源码hash、RED/GREEN JUnit及控制
文件不变证据随本目录保留。

真实产品原件准确身份：

| 原件 | Library / file ID | 文件名 / listed bytes |
| --- | --- | --- |
| 原产品包 | `libfile_959982384bf88191809dd98d3c4071c3` / `file_00000000605c8230b5af14af46a5508b` | `costflow-unsigned-package-38016567437-attempt1.zip` / 209733641B |
| 独立回执 | `libfile_700be2ee7a988191b471f49c59563077` / `file_00000000a0dc82309300d40c351123d9` | `costflow-unsigned-package-readback-38016567437-attempt1.zip` / 1003B |

原CostFlow run38016567437/attempt1 success，workflow head
`e1753a97b95ced195fe2ccb958d3cdc44ae0fe9d` / tree
`8ecb5d37db7643e8ae795536a4a84cde1944d805`；内部source仍待原包核对。
协调任务新提供2026-10-10 02:34 UTC历史实际下载核验值：原产品外ZIP209733641B，
SHA256 `aec8ddf17335a4ac609a41e9708226b229c2e62fb283c6bf0bec8388facca77a`。
这是需由原独立回执复核的历史预期，不是当前消费者重算或核验结果；回执摘要仍待取得。
当前GitHub列出零artifact，Library metadata已定位留存。早先搜索结果download
helper在正文传输前返回hosted apps tools/list network错误。此次经明确授权按当前
resolved-reference流程重新prepare两份原件，服务成功返回支持的signed transfer；
当前11084B helper逐份实际materialize均返回`library file transfer failed: download failed`、
exit1，无HTTP状态或更详细错误。本执行器没有正文；未猜URL、换身份、增加权限、
进行200MB文本/Base64或重build。只查已知相关路径，没有找到相同原ZIP；一个同大小
1003B文件为disabled配置JSON，不能当独立回执。本实际原件仍是核验该产物的必要
输入，不阻塞关闭源码修复。完整非敏感调用阶段、历史预期和留存查询见配套收据。

**取得原包与独立回执及可核对摘要，即可继续前一data-only准备；不要求签名profile、
最新六job CI或operational工具准入。** API provenance仍可如实报告false。它们与
固定tag/custody/trust授权属于之后的签名/原生运行准入，不得添加为数据准备门槛。
本修复的真实监督器/Windows取消、原生签名、Job/root/key清理、安装、完整链验收
均pending；同一关闭scope内没有任何新的运行授权。

审查包目录包含本目录的patch/sourcehash/JUnit/validation/unchanged-controls，
四份当前源码/测试（两个运行源码、一个现有测试适配、一个新增定向测试），
以及修正的前一数据准备README/sourcehash。完整原公共报告和前一data-only实现
仍随后继综合审查包保留，精确提交/tree和远端字节回读写在外层交付收据。
