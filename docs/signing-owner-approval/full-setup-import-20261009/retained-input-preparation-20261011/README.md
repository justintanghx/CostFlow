# 真实留存 Setup → Full Setup 输入准备（关闭）

原公共诊断 ZIP 已在本执行器只读校验：1858B，SHA-256
`e81e4efa83ab2f18f1477e45ea84d04025f0c538642ee27678862eab8dba700c`。
`summary.json` 4574B/SHA `06452e8f131e0c27b3aba497e9b822573dd81c4edcce19975b3b54031ff9bd57`。
run38104669194/attempt1、workflow源dbc823ab、controller71a3d52和全部18项false
标志吻合；实际报告随本目录保留。该原ZIP的传输阻塞已解除。

报告证明公开工具放置、文件清理和native文件身份观测通过；没有执行compiler、
extractor、SignTool或安装器。唯一SignTool候选匹配历史固定hash；compiler版本资源
为0.0.0.0、extractor无版本资源是原报告事实，不能推断为获得operational资格。
原profile及工具锁保持关闭。Signing owner75549b76、QAa4c0d98d为协调任务提供的
当前发布身份；本执行器未访问实际Signing仓库。owner/QA操作准入仍pending。
公共诊断执行分支仍在c3df1886关闭，本准备不重新开放或重复该检查。

最小真正推进安装器链的终点是：**真实留存CostFlow inner Setup作为数据 → 原ISS
无签名编译一次 → 严格三文件读回 → 内层Setup和embedded full字节仍一致 →
受管Job/process和字面清理终态**。历史固定工具小样本及共享提取逻辑已有通过记录，
无需重跑。生产`cloud_full_setup`要求signed inner/native签名/正式工具准入；不能向
它伪造completion或打开锁来运行这个unsigned构造范围。

本补丁完成该终点的**数据准备部分**。在controller71a3d52/tree26914ff1基础上，新增
`scripts.cloud_unsigned_product.prepare_retained_full_setup(outer, output,
expected_source, expected_run, expected_sha, public_ca)`，没有增加native CLI或workflow。
它沿用完整原artifact/retained reader重新读取CRC、全部成员、source archive、embedded
full与原字节hash；然后调用原`build_full_setup.stage_public_inputs`，生成严格四文件
staging（ISS及inner Setup/public CA/InstallCert.ps1）和三内嵌文件清单。原产物、CA、
固定builder/ISS/script和工具锁在复制前后复核；多余文件、变更、重用输出、链接均拒绝。
预览明确inner是unsigned product，未来compiled installer为null；不能转作signed-inner
completion、signer intake或签名目标扩展。成功也保持ready/enabled/execution/
signing/install/trust/key/qualification标志false；未来使用者还必须核对
`preparation.json`的终态及其绑定的preview摘要，失败目录不是成功交付。

真实包run38016567437/attempt1已成功（只读GitHub元数据），head e1753a97/tree8ecb5d37。
目前GitHub列出零artifact。Library已找到
`libfile_959982384bf88191809dd98d3c4071c3`：
`costflow-unsigned-package-38016567437-attempt1.zip`，listed209733641B；独立回执
`libfile_700be2ee7a988191b471f49c59563077`，listed1003B。
本执行器一次受支持下载返回`hosted apps tools/list request failed: network`，未获得
正文；没有重试、换下载通道、身份或权限。故实际原包hash、内部source和本入口处理
真实包的结果均pending。Library列示大小与GitHub成功状态不能代替原字节核验。

下一步依赖及审查边界：

1. 通过明确授权且受支持路径取得上述两个原件及可核对的原摘要；核对实际bytes/SHA、
   run/attempt、内部source/metadata与真实包。数据准备不要求签名profile、最新六job
   CI或operational工具准入；API provenance仍报告false。无需重新build/pack留存产品。
2. 执行本数据准备入口，得到实际source、inner Setup、固定公开输入与三文件清单。
   这份旧源真实包只用于明确的unsigned构造验证，不获得当前产品/CI资格。
3. 单独审查冻结unsigned-outer native intake/adapter，复用原compiler_arguments、
   受管OwnedCommand和共享reader；证明完整工具前后分布、版本、输出scope/上限、
   三文件及nested Setup/full回读、Job/tree终态和正常/失败的字面清理。
   此unsigned adapter现已完成关闭源码准备，见相邻unsigned-native-adapter-20261011；
   未激活或取得真实Windows资格，本入口不提供执行授权。
4. 若以后允许运行，先重新核实当时未预留分钟、存储和$0边界，保留同源/ref/
   attempt1/原artifact回读与失败证据，再取得单次明确执行授权。目前约95标准分钟
   只是上下文，不是预算预留。本任务启动Actions零次，不增加预算或环境。
5. 操作工具准入、当前同源最新六job CI、固定producer/Signing tag、custody/root
   scope、真实wrapper/Setup/Full Setup签名和独立QA仍单独pending。

**安装器wrapper的关闭实现已存在，尚未激活或完成真实签名/Windows验收。**
既有DerivedNativeOwner、监督器和原生签名器已接线stub/Setup/Full Setup三个严格角色；
此前将“未激活/未验收”写成“未实现”不准确，见相邻wrapper-request-binding-20261011
的源码证据与最小请求绑定修复。本unsigned输入准备及EXE-only合同重绑都不能表示
完整签名链；EXE权限不增加Setup/stub等签名目标。

9项定向合同测试复用已有synthetic Velopack fixture与实际固定controller输入，覆盖
独立来源/hash、CA/controller不符、多余目标、staging/preview变更和重复输出拒绝。
子进程、下载、工具发现与legacy builder执行均禁止；测试通过不代表真实产品包或
Windows构造通过。Ruff与两份Python source语法通过。不重复已接受测试、不跑全CI；
工具锁、CI workflow、历史policy、原profile、Secrets/权限、主分支/tag/PR均无改动。
精确patch、文件hash、JUnit和pending见本目录配套文件及提交回读收据。

2026-10-11后续：协调方已在dot执行器取得两份原件并验证大包历史SHA；本环境传输失败独立保留，
不表示原件丢失。独立回执正文与真实native构造验收仍pending；不重复下载或重建。
