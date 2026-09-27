# CostFlow data path repair V2 execution

## 最终收口：完整Gate通过，本轮结束（2026-09-27）

冻结产品/测试候选 `69f8f8849f0583e74b34e57601b86b024e11ec6c` / tree `0d560d6870ed575225b729095fd5ed3ffadc568a` 已提交推送。原入口 `check.ps1 -RequirePostgres -RuffBaseRef v2.3.4 -Workers 2` 于02:49:14.342869—04:38:41.729083 UTC完整执行，exit 0，所有强制section通过；没有用不同候选或focused拼接。A=6721 passed/+35 subtests/1既有手动opt-in skip，B=965 passed，C=658 passed/0 skip；总计8344项通过、零失败/错误。既有advisory格式/lint债务继续准确保留。

同一最终Gate明确通过两个旧阻断：40k桌面580.395秒、30k COPY取消/回滚/重试210.727秒；独立双Qt HTTP/SSE23.613秒、25,208行/200真实变化/12项目财务和FLOW终点172.884/205.201秒。以上均为**测试总耗时**，不是业务P95或参考环境性能资格。40k末尾稳定叶行ID→金额断言通过；30k原15秒取消限制没有放宽，所有内容和回滚断言保留。

完整Gate收据SHA-256 `91c1908d3564e48a3eb96e456549ccb87ee60940c2107f37e08e5e9cc355f809`，外置目录 `CostFlow-v2-240-completion-final-20260927`；三通道JUnit、console、最终收据和源码包哈希索引在 `.codex/v2-gate-completion-20260927-015300/final-result.json`。源码包69f8f884已静态读回2.4.0/086和1515项，无私有目录，7,893,702字节，SHA-256 `f4c347213ad430e77aa848060e083f29b10c29658315347981a20e42499cb889`。归档准备时的pending记录保留，最终资格由final-result与Gate原收据明确覆盖；未执行正式构建、签名、安装或上传。

资源核对无测试进程/其他影子库连接，三个原有costflow_lane_a schema及public与启动前完全一致，共享PG容器、用户目录和历史失败记录保留。最终只改STATUS/PROGRESS，不改已测产品/测试/脚本，文档提交不冒称新的运行身份，也不重复完整Gate。本次01:52:59 UTC开始，截至04:38:41 Gate结束已用165分43秒；后续文档、推送和读回继续计入私有completion-record，原窗口419.66分钟独立保留。

本轮开发、回归及非生产准备完成后结束。P1—P5已验证成果保留，进一步性能研究、P6和原参考环境性能目标仍延期/未验收；真实认证/睡眠/第三方、签名成品兼容回退、生产等价恢复、正式发布及未批准历史清理仍在范围外。本次没有恢复持续目标、A/B或新的自动工作窗口。

## 用户要求继续完成：两个Gate阻断（历史，2026-09-27）

01:52:59 UTC从32ba3db9/8f3c91ca接续，用户明确要求完成工作；保留上次约7小时投入及全部失败历史，没有创建任务、worktree或恢复原持续目标。范围是两个失败业务路径、回归及最终完整Gate，不开展性能A/B、P6或生产交付。

- 共享台账入口的纯回归先得到2 failed；区分确认的供应商名称与推导别名后52项通过，补充唯一别名仍匹配、共享别名与重复确认名拒绝、付款退款净额80及原值不变。40k真实桌面终点另行验证。
- 30k原取消场景先稳定RED，超时栈停在 `reconcile_lark_import` 的既有父流程锁定查询，尚未COPY。简化临时表上原查询执行12.37秒、集合对照55ms仅为SQL诊断；真实夹具确认集合查询约0.54秒，取消却仍在后续 `plan_source_import_changes` 读取超时。因此不能把局部改善写成完整恢复。
- 两条分批指纹/正文查询的集合改写在真实连接上产生长查询，按绑定的本机测试backend取消，原日志保存为 `copy-all-reads-fixed`，该改写已撤回。当前方案复用Lark校验已在同一事务锁定的来源记录，继续原有逐字段比较，避免再次查同一数据。新增类别/读取回归同时验证来源隔离及零重复查询。原15秒取消限制、失败回滚和最终重试断言不变；临时追踪已去除。
- 当前原始证据目录 `.codex/v2-gate-completion-20260927-015300/`，新完整Gate必须绑定修正后冻结候选。前次Gate结果不改写、不与focused拼接。

冻结前focused结果：`ledger-alias-final.xml` 52 passed；`source-reuse-focused.xml` 中原30k取消及16项其他来源检查通过，两项大规模来源先因3→2读取计数RED，保留原收据；更新准确计数并增加只锁定200条目标来源后，`terminals-focused.xml` 40 passed/0 skip，包含原40k桌面全终点562.078秒、独立双Qt HTTP/SSE19.468秒及两种25k差分终点171.616/202.620秒。这些是测试总耗时，不是业务P95或参考环境性能验收。有效focused去重109项；原30k测试15秒限制、COPY/VALUES逐字段对照、两类故障回滚、取消回滚、单连接归还及成功重试全部保留并通过。

40k用例通过后，末尾核算读回从同父多叶行的无序fetchone加强为稳定叶行ID→金额字典，明确只将指定叶行80改90、同父另一叶行仍80；并纠正记录标签为39,998父记录/40,000叶行。该增强不改变产品，最终完整Gate会验证这一最终测试形状。最终产品形状已稳定，准备冻结运行同一候选完整Gate；没有签名、生产写入或发布。

## 前次收口记录：2.4.0 Gate RED（2026-09-27）

最终产品/测试候选 `23309766e45758ddb81daf2c996150c0a6b492c6` / tree `e1a1e015651868a31274c892dc9c8d5475fffbd6`，沿用原分支及原目录，无worktree。最终完整Gate17:00:44.565901—18:57:14.139539 UTC，耗时116分29.574秒，自然exit1，未触发预算中止。A=6717 passed/+35 subtests/1既有skip，B=965 passed，C=656 passed/2 failed；其余强制静态与文档检查通过，既有advisory格式/lint债务保留。`quality-gate.json` SHA-256及三通道JUnit、原始console日志hash已记录在私有 `release240-repaired-final-result.json`，原失败收据不改写。

- 40k台账的1002→1003分组修正已由最终Gate证实，但FLOW-001匹配仍待确认，后续核算未运行。`ledger-recipient-alias-final-diagnosis.json`使用当前 `_flow_comparison_context`→`compare_ledger` 两个真实共享函数，两个80.00叶行、相同原始Recipient与不同识别供应商生成相同失败；合成对照仅更改第二叶行原始名称即匹配。两个group身份及金额不变，排除仅因GUI转换或计入状态缺失才能发生该机制；不声称已记录失败GUI中的全部中间对象，也不将诊断对照当修复。原始值不应被篡改，身份歧义保护不应被删除，后续需要明确收款身份优先级并验证合法同父多收款方完整终点。
- 30k COPY取消检查在最终C串行环境仍于15秒等待失败；1251行对应检查通过。前置差异写入及故障回滚已通过，未到取消注入点的具体准备阶段仍缺测。原“并行竞争”只能解释较早一次环境影响，不能再作为本次失败结论。保持原断言/超时，无隐藏重试，无性能重构。
- 最新完整Gate中 `test_two_independent_qt_clients_account_and_receive_real_sse_then_preserve_reimport_conflict[086]` 和 `test_25208_source_inventory_uploads_only_200_changed_bodies` 的financial/flow两个终点均通过，独立证据有效；局部成功不能改写整体失败。
- 截止资源核对：无在途Gate/pytest进程，影子库其他连接0；非系统schema仍为原三个 `costflow_lane_a_...` 和public，与最终Gate启动时完全一致。唯一运行PG容器仍为既有 `costflow-bugfix-release-pg-20260911`；未删除历史中断遗留schema、用户目录或原始证据。见 `release240-final-resource-inventory.json`。
- 新候选源码包仅为非生产准备输入：7,887,632字节，SHA-256 `2500852c2394a2bdc850660dc66a02637f5d25cfba2b9ea2b900562e0752aab8`，1515项，版本2.4.0及086迁移读回正确、无私有用户目录。它绑定23309766且Gate失败，不能用于正式发布。已下载2.3.4官方包、公开签名CA及静态签名核验保留，未构建/签名/执行安装包或上传。

窗口12:06:37起算，收口约7小时；剩余不足新完整Gate的保留时间，不追加预算或衍生修复循环。本次Gate后只有状态文档更新；代码/测试资格仍准确绑定23309766，不要求为这一说明性文档改动重跑产品Gate，也不声称新文档HEAD通过。进展提交推送后暂停：调整后V2范围和2.4.0正式交付均未完成。

## 本窗口执行记录：调整后范围最终收口（2026-09-26）

用户确认保留P1—P5已验证收益，延期进一步性能研究及P6，批准继续其余功能、正确性和非生产交付准备。独立窗口12:06:37—20:06:37 UTC，最多8小时，旧窗口投入独立保留。原分支基线2dabd9b/98600266，tracked干净，无旧执行者；用户目录及证据保留，不进行生产/签名/发布。

2.4.0冻结前更新：用户选择版本2.4.0。旧4aa903e6候选完整Gate中A=6706 passed/1既有skip/+35subtests、B=965 passed，C于14:08:30 UTC因版本和发布适配切换而中止；不完整结果保留于外置 `CostFlow-v2-closeout-final-20260926-123300` 及 `version-transition-interruption.json`。不与新候选拼接。

正式发布目录从045—060补至045—086，要求真实060基线及精确目录身份，原SQL不改。新增V2最终结构/权限/触发器/准确索引读回；scalar模式接入API/executor配置和实际容器readback，保持默认关闭及atomic_v1依赖deferred_v1。独立PG15.8的060→086演练通过：40k来源/438项目，99原表原列内容不变，失败事务完整回滚、错/缺/未来目录拒绝、重试保留后续写入，7类结构/权限漂移拒绝。初版索引检查受search_path影响误拒绝，现按对象OID的实际显示形式比较准确结构，并覆盖public/pg_catalog两种路径；同名错误索引仍拒绝。

当前受影响检查去重469项通过：发布工具439、真实迁移8、当前版本/入口22。首个PG调用未提供DSN而skip，其后连接串格式错误及首次索引读回失败保留；不是产品通过。额外显式调用3个已退役历史模块出现固定2.2.2版本断言失败，未修改历史用例或常规选集；当前入口22项独立通过。编译/Ruff通过，稳定costflow版本后生成文档一次，无自动块差异。2.3.4官方完整包及包内签名/版本静态核验见 `release240-baseline-inputs.json`；未运行旧EXE或进行安装、签名、上传。

2.4.0候选e9d6b322/c0d1f575的完整Gate于16:06:45 UTC结束：A=6717 passed/1既有手动启用oracle skip/+35subtests，B=965 passed，C=636 passed/22 failed，退出1。原入口、原集合及所有失败保留于 `CostFlow-v2-240-final-20260926` 和 `release240-final-result.json`，不将A/B与以后C拼接。

C的预览凭据问题经真实前后哈希输入比对，差异只有其他项目人工行revision从0到2；外项目科目编辑不改变匹配事实却令本项目预览失效。最小修复已提交推送1513fae9，3项真实PG回归通过，包括两个发布窗口、独立并发锁及相关金额变化继续拒绝；本项目和共享父记录仍保留OCC。没有放宽Lark校验。其余夹具补齐来源更新时间，一个Lark父编号下保留合法多叶行；识别收款方先登记到权威主数据，再通过原编辑入口绑定，原始来源金额/范围/回滚断言继续执行。

12项受影响PG用例、12项Lark纯合同及串行19项PG/双Qt HTTP/SSE用例通过。一次并行PG检查出现共享事务锁竞争：双Qt请求超时及30k COPY取消注入点等待超时。双Qt已单独通过；30k仍保持原15秒限制，必须在最终串行Gate再次验证，不能把它记为已通过。1251行COPY/VALUES精确对照、失败/取消回滚及partial inventory边界2项通过。25,208行/200变化/12项目的两种终点和39,998来源父行/40,000叶行/438项目桌面路径另行完整复验，不作为性能资格；读取次数新增的父流程复核继续限于变化键。

串行大规模复验中，两种25,208行差分终点均通过；40k桌面入口实际收到1003叶行，但只有1002匹配组。快速重放真实supplier_resolver证明：夹具只登记Other Recipient时，Recipient被既有contains规则识别为它；补齐精确Recipient后是exact_name。夹具现显式登记两者，保留1003组及后续真实落账/显示/隔离断言，未修改产品识别规则或期望组数。该完整桌面终点以及30k取消检查由最终完整串行Gate复验，当前仍未标通过。

修正后的冻结候选如满足剩余窗口条件，将运行新的独立 `check.ps1 -RequirePostgres`，外置目录 `CostFlow-v2-240-repaired-final-20260926`，身份和结果由私有 `release240-repaired-final-result.json` 及对话给出。原失败不改写。只生成/检查当前文档，不重跑独立性能实验，不改变P1—P5未达标、P6延期或外部资格边界。

- 完整FLOW断连原入口两次RED，实际请求证明source_metadata消耗原总请求计数的两次EOF。按view范围注入后，原15项恢复检查全部通过，不改变等待/行数/错误/自动恢复断言。
- 原Qt访问冲突在单模块、全收集仅选模块及前驱组合下未复现。独立子进程检查证实选区模块收集时创建QApplication；修正为qapp fixture、原15项真实控件用例进入既有B隔离通道，新生命周期检查由RED转GREEN。32项受影响pytest通过；check-fast因两个旧文件既有格式债务整体RED，未更改检查规则，新文件格式修正；Ruff、编译、生成文档检查通过。
- 首轮Gate cb8e5eb2/ce463378于12:21:16—12:30:02 UTC，A=6704 passed/2 failed/1既有skip/+35subtests，没有原生错误。Lark Golden两失败经888563旧解析器与同一合成文件逐字段对照，只含批准新增的身份标记、Payment原始Level及真实工作表名。保留旧哈希，严格断言新增元数据再检验旧整行Golden；原21项解析/持久化/幂等检查通过。本轮产品代码未变。
- 首轮已确定失败，按记录PID与命令身份停止自有Gate树；原A/B部分日志及JUnit保留，C未运行。修正后冻结最终候选重新运行完整Gate，不以分片拼接通过。证据目录 `.codex/v2-scope-closeout-20260926-120637/`，第一轮完整入口证据位于 `C:/Users/thuai/AppData/Local/Temp/CostFlow-v2-closeout-gate-20260926-122200/`。

常规集合8331总项（含2个明确排除的原性能实验）；A/B/C=6707/965/657。本轮仅15项A→B及新增1项，不删除用例。真实认证/第三方/睡眠、当前候选成品兼容回退/生产等价恢复、历史引用与财务恢复及正式发布仍须独立证据和所需环境/权限。最终结果另记，旧性能失败与3组来源冲突不改写。

## 当前收口：暂停后 Lark 身份修复（2026-09-26）

用户批准使用暂停时剩余172分钟；恢复07:55:52 UTC，硬截止10:47:52 UTC，之前投入不清零。原分支HEAD888563/tree7446b783与未提交修改已只读核对；无重置、切换、新worktree、子任务、生产操作或性能实验。既有影子PG容器及保留schema不做清理，新检查使用自有隔离schema，保留生产OCC。完整Gate需要稳定后至少约3小时，本窗口不满足，不以focused结果替代。

修复在原事务中完成：来源时间选择完整版本，No定义业务父身份，既有物理键定义持续引用，二者不混同。唯一输入不被无故重写或迫使再次上传；有重复时才核对旧内容、唯一受保护父键与别名退休。旧客户端遇冲突整笔HTTP409回滚；新协议明确返回可确定部分和保留冲突。历史人工、删除、合同、账本、保留识别、旧审计和个人撤销历史均参与保护；没有手工推进版本或清空登记。SourceMeta仅在完整无冲突导入推进成功时间，冲突状态通过原元数据/SSE链收敛。

本轮额外捕获并修复：幂等回放把新结果字段误作请求差异；冲突元数据SQL表名；唯一输入注入技术字段造成hash变化；没有投影时遗漏持久拆分引用；物理键归属碰撞；客户端忽略冲突状态；Payment类别和两类Lark附件按No补齐造成版本字段串入。自动刷新汇总也将部分冲突保留为需处理状态，不计作整个来源成功，同时继续已接受变化的权威刷新。全部原失败日志保留。旧批量测试的“末行赢”已按用户新合同改为明确较新来源时间；旧编辑/来源作用域夹具补充明确来源时间，保持原批量边界、准确金额、身份、整笔回滚、幂等、过期自动编辑拒绝及跨项目不漂移断言；普通来源恢复测试仍检查无人工状态的来源自动恢复，人工删除不会复活。

原导出SHA256 `28cbf2c660d38fc3d519c25dd19b123e87acbb0c181fb8433977b7a75731c1ec` 保持不变。全文件25,010候选/2源内冲突；两目标6750 Under Review和5000 Approved经原始Qt入口、权威新revision和独立冷客户端完整内容检查。原Sep1/Sep7两批8条审计输入由归档旧函数在隔离库正常事务重放4→6，再由当前入口收敛6→2；这不是完整生产恢复。最终旧数据55组对应52组完整版本证明、2组时间歧义、1组旧附件混入；条件财务模型也已从早期53组调整为52组，具体数字及不可推导的生产净额见STATUS。

最终受影响检查去重179项及3个子检查通过，无未解决失败/错误/跳过：领域/解析/API/真实PG组合75，其他来源界面/适配器36，导入生命周期及诚实错误52，自动编辑拒绝与跨项目作用域13，独立双桌面HTTP/SSE1，原始输入GUI/旧批次重放2。相同GUI用例的最终复跑替换早期结果，不重复计数。编译、Ruff、冻结转换器身份、最终生成DEVELOPMENT/SYMBOLS及文档一致性通过；测试夹具仅补充新版本合同所需的来源时间，原断言保留。

最终JUnit索引、源码hash、实际投入和提交/远端身份在本目录私有 `validated-candidate.json` / `closeout.json` 收口。既有中止Gate的RED、性能未达标、P6延期、真实认证/参考网络/签名交付、全量历史恢复与生产修复继续未完成；本批不产生后续执行授权。

## 历史收口：原始 Ramp ZIP 与 Lark 来源身份（2026-09-23）

06:40 UTC用户调整优先级，原8小时窗口11:19:07 UTC硬截止不变。以039014/247e2d88为实际基线，原工作区tracked干净，保留全部用户文件。最终Gate所属进程已按身份停止，49份JUnit及hash保存于 `.codex/p9-acceptance-20260923-052400/gate-implemented-cancelled.json`；A Qt原生错误、B完整FLOW断连用例失败、C未启动，不能与前两轮拼接PASS。未追加完整Gate。

Ramp原始ZIP哈希：Construction `1c59d06b3d3524c819cfb6b1b87573175976a3e76eb3bf4c04f5fc04ba82f8e5`；Other `3eef0d30c36d3fe6119ac892ba81b2d419df4baeb54b90b9c92d530255caf539`。两者当前parser、流式HTTP预览、生产既有4772条来源/31条人工覆盖的只读快照配合本地预览计划均通过；同部署源码提交的本地Linux/Python3.13镜像也通过，不能把该本地镜像称生产同一image。生产仅只读诊断、容器/配置及数据库SELECT，没有生产预览POST、确认、回填或重算。出错电脑日志后来明确Other缺少专用列，日志中稍后的令牌过期与本次400分开。

错配输入在真实非生产PG/Qt入口复现400，六张业务表hash不变；正确选择时原始ZIP预览→确认→2196/3116来源持久化→正常队列发布→真实MainWindow→独立冷runtime的revision/root/sequence/presentation一致。随后按用户新要求移除类型下拉框，复用同一后台worker调用canonical表头识别；没有新增导入框架、服务器协议或迁移。每个输入表均需唯一且完整类型，ZIP/XLSX本地检查有50MiB/100倍展开约束；源值、准确金额、原服务器scope/OCC/幂等/人工保护保留。类型及缺列错误使用白名单本地化提示，不回显任意服务器数据。现有验收driver改为调用实际无类型选择入口，原正确性断言保留。

2316目标记录已从只读生产source_transactions、历史business_mutations输入、叶投影及本机8月31日原始导出逐层对照。两次实际输入中的四条内容字节相同，source_row整体+1使两个dup键变化；服务器按source_key/record_key增量upsert，旧键未退休。当前候选隔离PG生产OCC中用原8条审计输入复现4→6来源及4→6叶行，原字段不改。`lark-postgres-reproduction.json`明确标记 `KNOWN_PRODUCT_DEFECT_REPRODUCED_NOT_CORRECTNESS_PASS`，观察测试通过不表示业务正确。新delta协议的incremental模式也不删除缺失旧键，不能把部署新客户端当此问题修复。没有自动去重、历史迁移或生产清理；安全方案还需稳定来源身份或明确完整表单/多重集及旧键、人工状态的迁移合同。

所有原始失败保留：最初PG夹具缺少020/023/024导入生命周期表，已仅在自有schema补用已有迁移；第二份Ramp测试过早用旧快照满足显示条件，改为必须观察新revision后才比较冷客户端；Lark诊断初次使用Windows Proactor导致psycopg连接拒绝，改用既有Selector运行器。没有放宽校验、修改产品重试或超时。原始ZIP/数据库私有摘录不入Git，最终受影响检查与冻结身份在本节后续收口记录。

最终受影响验证去重 **166项通过**：原解析/客户端/适配器/双语120，Qt来源生命周期32（含真实PG delta worker），导入按钮10，既有真实入口driver接入3，原始ZIP完整PG/Qt路径1。最后一项要求自动选择HTTP表单、5312条源值及金额多重集一致、先导入表单不被后导入影响、正常发布后的新revision和单项目Qt/独立冷runtime根、事件序号、presentation一致；两客户端在同一测试进程，非两个签名客户端/真实JWT资格。`original-pg-qt-automatic-final.xml` 150.83秒是完整测试运行时间，不是导入性能验收。原错配矩阵400/业务hash不变也保留。Lark另1项是已知缺陷复现，明确不计业务通过数。Ruff/编译/生成文档一致性通过；最终costflow代码稳定后生成一次DEVELOPMENT/SYMBOLS。没有修复或抹去P9已中止Gate中的两个失败。

07:39 UTC资源复核：本轮测试进程均退出，仅原保留影子PG容器运行；生产无写入/服务变更，原ZIP字节hash保持。新增产品及受影响检查之外没有继续优化或重跑完整Gate。Ramp优先级排查起点约06:40 UTC，至收口约60分钟；不重置原预算。完成提交推送后暂停；最终HEAD/tree、远端一致性及实际截止时间记入私有 `closeout.json`。

## 历史执行：P9 非生产验收与交付准备（2026-09-23）

**最新顺序调整（2026-09-23）：** 用户要求先完成全部本轮可实施的兼容与隔离恢复工作，再冻结运行最终完整Gate，覆盖先前“尽早运行/最多两轮”安排。第二轮在A仍运行时已按指令中止，所属进程退出、原影子库无其他连接，原日志保留，不能计为完整Gate。三个提示键修复和59项检查不回滚。已复用既有带身份保护的独立PG恢复夹具验证migration086及人工账本数据的真实dump/restore、完整数据/元数据读回和旧命令保护；不让旧服务端写原影子库。原8小时窗口硬截止不变，只有全部可实施项完成且至少约3小时剩余才启动新授权的一轮最终Gate。

最新侧栏授权从 **2026-09-23 05:24:00 UTC** 接续，只使用已批窗口剩余时间，硬截止仍为 **11:19:07 UTC（北京时间19:19:07）**，包含检查、必要修复、完整 Gate 等待、文档、提交推送及资源收尾。P8 已用50.99分钟独立保留。不恢复 B/A、性能实验、P6 或 V2 持续目标；不做生产写入、发布构建、签名、部署、main合并或历史数据清理。所有旧证据和用户文件保留。

实际基线 `53b1d1777e2b9343b3bbb14de001ed398f0f23d1` / tree `710af5b4472330b7cb164265060cabd6c97f62a3`，原分支与目录，tracked干净、无旧测试执行者。环境核对为本机隔离PostgreSQL15.8，目标数据库身份确认、无其他连接，保留原单个测试schema；当前新增协议集成夹具使用migration086。证据目录 `.codex/p9-acceptance-20260923-052400/`。

| 资格 | 当前证据和边界 | 本轮动作／剩余条件 |
|---|---|---|
| 常规产品 Gate | 历史P7/P8 focused保留；首轮收集8279项，常规A/B/C=6688/947/642，仅排除原2项独立性能实验；其后新增1个恢复用例 | 稳定候选运行保留 `scripts/check.ps1`，B逐模块进程隔离、C显式真实PG且零skip；结果待记录 |
| 跨层业务合同 | 完整包末帧/根/scope、单叶增量、准确金额/OCC/幂等/回滚、来源人工保护、P7原子决定及P8真实终端已在常规模块 | 由完整Gate复验，不重复整套focused或40k；不得仅凭ACK判定完成 |
| 协议和存储 | `ledger_decisions.v1`及`payment_edit_protocol=1`复用现有账本JSONB；当前服务器拒绝未知协议和不兼容旧命令；真实PG合同检查包含持久化读回和拒绝后hash不变 | 无需为过时计划新增迁移；合同测试不等于混合版本部署/真实回退 |
| 混合版本／恢复 | 新增真实隔离PG15.8、migration086/生产OCC账本dump/restore，110表、schema及序列一致，原值/人工更正/新决定及完整API回执保留；既有两种切回及重命名原子失败检查通过 | 本机恢复合同通过；生产等价恢复及实际双版本部署未验收。源码回退候选53b1d177的服务端/SQL/脚本与本轮一致，但没有绑定签名成品；禁止P7-b直接写新账本 |
| 真实环境 | 本机loopback、测试身份、Qt offscreen及自有Chromium下载源；未取得合法非生产IdP/账户、第三方登录源或实机睡眠证据 | 未覆盖真实JWT过期刷新、实际第三方下载、睡眠恢复及参考服务器/网络。分别需要获准环境与账户，不搭替代平台 |
| 性能 | 既有失败按原候选保留，B仍B_NOT_VALIDATED；P9不重跑两个独立实验或新P95 | 性能未通过，§12.1阈值无豁免；完整加载/GUI/来源容量生产边界等不因Gate通过而验收 |
| 正式交付 | 源码可审查，未构建签名资产、未生产等价迁移/回退、未部署/发布 | 未完成。先解决或另行明确处理上述资格，再另行授权发布；P6继续延期 |

初始预检发现 `test_phase9_migration_rollback_reapply.py` 使用注入连接，不能充当真实恢复演练；因此后续补入下述真实隔离恢复检查。现有 `check-fast.ps1` 已支持相关TestFiles/SourceFiles及模块独立进程，不重复实现。最初的“正常一轮、最多两轮”编排已由顶部最新指令替代；两次早期启动/中止记录如下，不能拼接为完整Gate。

首轮冻结提交 `477d868a3fd3357b8920cdc44a1eeec4f8de8693` / tree `7a165f7f6cdd4c87bc4e1f396f5636aab4d8c1d4`。A lane在529.57秒后得到6686通过、1失败、1既有opt-in跳过及35通过subtests；JUnit将subtests计入，共6723条。失败为三个流水提示键暴露“权威/authoritative”实现术语，既有 `test_i18n.py` 断言未改。确认失败后于B阶段停止本轮自有进程，保留原JUnit/日志，B/C未完成，首轮不能称完整Gate。原始Gate目录 `C:/Users/thuai/AppData/Local/Temp/CostFlow-p9-gate-20260923-053300`。

最小修复仅调整三个提示键的中文/英文表述，保持落账、显示和核算预览确认语义；没有改业务分支、测试选集或断言。受影响检查59项通过：文案/导出23项、独立Qt流水对话框33项、独立付款对话框3项，编译/Ruff通过。稳定修复后再次运行生成文档确认无变化；第一次生成对应首轮冻结候选，未隐去该记录。第二轮开始前剩余超过五小时，满足至少三小时条件；按当时授权重新冻结并启动第二轮；随后依照最新顺序指令中止。完成可实施工作后的最终Gate另受顶部新条件约束。

本轮可实施恢复项已实际执行：扩展现有 `test_phase9_database_recovery_postgres.py` 的身份绑定独立容器，使用真实PG15.8与086生产OCC夹具，正常预览/提交保留原流水-100、人工更正-120、版本化决定及来源原金额100；真实pg_dump/pg_restore后，全部110表内容、序列和schema合同一致。独立API实例/连接池（同一测试进程）的完整读回和已完成任务时点的幂等回执与源库相同，旧命令/未知协议/过期版本拒绝后数据不变。另复验原有两种数据库切回及第二次重命名失败回滚，共4项通过；23项新旧传输/错误协商/完整末帧合同通过。测试身份及ASGI边界保留，不称真实JWT、双版本成品或生产数据恢复验收。

接入失败均保留：首个连接超时使用重启前端口59357，而实际映射已为61603，夹具现于重启后重新读取端口；测试初始化的直接UPDATE违反生产OCC，改用已有typed row mutation，未禁用触发器或人工修复版本；读取接口字段与提交回执字段不同，按真实 `lines` 读取；任务完成后queued_jobs状态已变化，改在相同完成时点要求整份幂等回执一致，未删除内容校验。原始dump按SHA256保存在 `.codex/p9-acceptance-20260923-052400/verified-v2-ledger.dump`（444103字节，`e2c66876a32f9e6da1f6a12ed3dc4d917d3d964e94eb9619acaa7331c788692c`）。所有演练写入独立自有容器；原影子库和原保留schema不参与恢复写入。

最终受影响检查去重 **129项通过**：文案/导出/独立Qt 59，协议兼容23，真实恢复4，账本及旧新证明41，P7独立双GUI HTTP/SSE 1和P8来源状态双GUI HTTP/SSE 1；零失败/错误/跳过。生产OCC触发器保留，未修改任何业务断言或常规选集。源码编译、Ruff及文档一致性通过。当前可实施项完成，未发现需要额外修改权限/版本/同步/发布逻辑的证据；剩余真实IdP、第三方、睡眠、参考网络、签名兼容成品/真实双版本部署、性能及P6属于外部资格或已暂停范围。现在冻结候选运行新授权的一轮最终完整Gate；结果单独记录，不与前两轮拼接。

Authority: user-approved V2 plan in the implementation conversation, 2026-09-12.
Baseline: `c2f889cb7543e94df600895fc70ebdcd45969f2a`, tree
`5c7123486c2e0d37c4718761c2080fbe5c4a514a`.
Branch: `codex/costflow-data-path-repair-v2` in the primary checkout.
Preserve `.codex/`, `.costflow-release/`, and all existing worktrees.

## Invariants

- Complete FLOW loading, never user-facing 200-row paging.
- Raw source values immutable; manual recognized leaf overrides survive imports.
- Financial writes follow actual changed leaves, not read/candidate closures.
- An A-only leaf edit must leave other projects' amounts and versions unchanged.
- Atomic authoritative financial commits, OCC, idempotency and independent-client convergence.
- No performance acceptance by disabling projects, postponing authority, or upgrading hardware.
- Source ledger signs: negative payment, positive refund. Foreign-project costs
  require explicit confirmation; only current-project leaf allocations change.

## Ordered work and evidence

### Bounded feasibility review and explicit pause (2026-09-20)

- New user direction starts a maximum 16 active-hour review at
  2026-09-20 02:03:10 UTC. STATUS carries the cumulative budget across restarts;
  the review ends early, with 15 minutes conservatively charged including
  closeout. The full-delivery goal remains paused, not complete.
- Drained original source-scale handle67412, exit0, without duplicate launch.
  The pre-existing verified-coverage aggregation experiment passed scoped
  PostgreSQL parity but did not establish full-terminal benefit: complete
  receive58.635s/paint66.781s; source candidate13.238s without GUI.
  Unchanged stages also slowed, so no causal regression claim is made.
- Saved the exact implementation/test patch under
  `.codex/v2-coverage-aggregate-experiment.patch`, then reversed only those
  task-owned changes. Product/test contents match c76419ae again. Raw evidence
  and user directories remain; no cleanup or production change.
- No new decisive implementation experiment admitted (0 of at most2).
  The cost budget shows the current small changes cannot close the main gap;
  no quantified, validated remaining path supports further open-ended work.
- See COSTFLOW_DATA_PATH_REPAIR_V2_FEASIBILITY_REVIEW.md for each metric,
  nesting/overlap caveats, conditional effort ranges and the recommendation
  to stop this optimization approach pending the user's decision.
  P6/P7/P8/P9 and full Gate/delivery remain incomplete. No gen_docs or final
  Gate: this closeout changes documentation only and is not a final candidate.

### Check timing variability and reject shared generated FLOW styles (2026-09-20)

- Read-only host/container checks found no remaining test process, about
  3.2GB available physical memory, no PostgreSQL container CPU/memory limit,
  and an idle container using 1.163GiB. Brief paging samples ranged from zero
  to 175 input pages/second; they do not establish a paging cause. No other
  application was stopped and no resources were expanded or cleaned.
- Existing slow measurements also consumed more CPU time: original client
  decode wall/CPU was 9,744/9,906ms, adjacent restored baseline 12,589/12,547ms.
  Server normalization wall/CPU rose from 8,496/8,312 to 10,462/10,344ms.
  This does not support attributing the slowdown solely to waiting. Its precise
  machine cause remains unproven; no timing requirement is relaxed.
- Tested a build-local, 256-entry immutable cache for generated FLOW styles,
  keyed by relevant recognition/warning states and bypassed for explicit styles.
  99 focused tests passed, including 800 rows comparing the full canonical
  output against ordinary normalization across levels, recognition states,
  warnings and explicit overrides. Evidence:
  `.codex/v2-flow-style-state-parity-final.xml`. An initial fixture used invalid
  level 4; corrected to the supported levels 0-3, with validation unchanged.
- Full 40,003-row PG/HTTP/client/paint passed correctness but showed no clear
  gain: receipt 52,062.87ms, decode 12,378.91ms, Grid 6,808.21ms, through paint
  60,050.40ms versus adjacent original 60,218.26ms. Normalization increased to
  11,177.1ms. `.codex/v2-flow-style-reuse-complete.xml`.
- Withdrew both product edits exactly. Retained the generic 800-row owned vs
  ordinary normalization parity test, passing again on original product in
  `.codex/v2-flow-style-restored-parity.xml`. Do not repeat this style-cache
  mechanism without new evidence. All handles ended; no final Gate/gen_docs,
  production mutation or resource cleanup. Overall delivery remains incomplete.

### Reject direct decoded-value arrays and refresh adjacent baseline (2026-09-20)

- Tried eliminating the transient full value dictionary between decoded row
  arrays and immutable columns. Complete-field rows restored vector/mirror
  references in private arrays; sparse rows retained the existing path. All
  end/EOF/root and field/reference checks remained. 202 protocol tests passed,
  including frame-descendant detachment and immutable nested result checks.
  `.codex/v2-direct-array-final-bundle.xml`.
- Full 40,003-row PG/HTTP/client/Grid measurement passed correctness but took
  55,069.39ms receipt, 17,224.33ms decode and 63,286.57ms through paint.
  Unchanged server stages slowed too (read 10,174ms, normalize 10,611ms,
  encoding 16,734ms). `.codex/v2-direct-array-complete.xml`.
- Withdrew the entire product change, then ran an adjacent original-code
  complete measurement: receipt 52,079.93ms, decode 12,589.18ms, Grid 6,734.93ms,
  through paint 60,218.26ms, extra private peak 367.035MiB. Read 10,138ms, normalization 10,462ms, index
  9,400ms and encoding 10,788ms. The environment is substantially slower than
  earlier runs; those older times are not a permanent current-machine baseline.
  Neither this variability nor reduced object construction establishes a gain.
  `.codex/v2-direct-array-restored-baseline.xml` passes complete correctness
  and the retained decoder/frame-isolation regression on original product code.
- Only the generic frame-isolation test and evidence remain. Do not repeat
  this direct-array mechanism without new evidence. Investigate broad timing
  variability before attributing small stage differences to code. All processes
  ended; no final Gate/gen_docs, production mutation or resource cleanup.

### Reject producer-typed profile comparison shortcut (2026-09-20)

- Rechecked the complete-read architecture: durable FLOW content heads contain
  hash indexes/metadata, not a current complete row body. They cannot supply a
  correct cold full transfer without building rows. No cache shortcut added.
  The host had no remaining Python test process, 18% instantaneous CPU load
  and about 3GB free physical memory; this is not a load trace or an excuse
  to relax the target.
- Tested eliminating recursive JSON type comparison only for profile fields
  whose fixed types are constructed by the server normalizer. Arbitrary
  tooltips and unknown fields retained strict comparison. 254 focused checks
  passed, including added canonical parity for 1, 1.0, true, 0.0 and -0.0 in
  tooltip parameters. `.codex/v2-typed-profile-focused.xml`.
- Actual 40,003-row PG/HTTP/independent client/Grid paint passed correctness:
  receipt 39,582.27ms, decode 10,083.22ms, Grid prepare 6,239.21ms, paint terminal
  47,243.42ms. Normalization 8,864.93ms, read 7,615.35ms, index 5,445.90ms,
  encoding 8,059.91ms. `.codex/v2-typed-profile-complete.xml`. No normalization
  or complete-terminal improvement established; unchanged stages also varied.
- Withdrew both product edits exactly. Retained only the new tooltip parity
  test, which passes again on restored product code in
  `.codex/v2-typed-profile-retained-parity.xml`. Do not repeat this shortcut.
  No full Gate, gen_docs, production change or cleanup. All processes ended;
  full scope and targets remain unchanged.

### Reject query-local source coverage transport sharing (2026-09-20)

- Tested sharing the measured 2.37MB repeated source-coverage subtree inside
  the existing status query. A window partition used exact text/C collation
  (preserving numeric representation), sent each body once, and reconstructed
  independently mutable original proofs before all existing hash/version/state
  checks. No persistent schema, cross-transaction cache or new authority.
- 22 focused checks passed, including real PostgreSQL legacy/current proof
  parity and damaged references/private-object isolation. Two additional real
  8/438-project tests proved one body was transmitted and all states remained
  valid. Evidence: `.codex/v2-coverage-transfer-final-focused.xml` and
  `.codex/v2-coverage-transfer-counts.xml`.
- Complete 25,208-input/200-change/12-project source path passed correctness
  but took 1,771.81ms commit, 7,083.07ms financial publication and 7,261.79ms
  through verified FLOW candidate. Target status SQL took 789.44ms over two
  calls, worse than the retained 554ms sample. Evidence:
  `.codex/v2-coverage-transfer-scale.xml`. No GUI paint qualification.
- Withdrew all product and experimental test edits; retained code is unchanged.
  Sharing bytes through an additional query-local window/join/reconstruction
  does not establish net benefit. Do not repeat this mechanism without new
  evidence. Persisted-proof normalization would be a different, broader change
  requiring compatibility/migration analysis; it is not implemented here.
- All processes ended. Only this result/status documentation is retained;
  no final Gate, gen_docs, production operation or cleanup. V2 remains open.

### Measure shared subtrees in financial status proofs (2026-09-20)

- Extended the existing opt-in generation SQL diagnostic in the source scale
  test with component bytes, copy counts and distinct-content counts. It logs
  no proof bodies or business identifiers and keeps no extra product cache.
  Diagnostic EXPLAIN/inventory overhead is not performance qualification.
- Two real 25,208-input/200-change/12-project/438-enabled runs passed retained
  delta, amount, unchanged-peer and verified-root assertions. First inventory:
  `.codex/v2-source-proof-component-inventory.xml`; finer publication inventory:
  `.codex/v2-source-proof-publication-inventory.xml`.
- Whole proofs and their input scope records/flow numbers are project-specific:
  438 distinct proofs, 3,979,608 compact JSON bytes before and 3,918,240 after.
  Do not treat the entire roughly 4.2MB SQL proof column as duplicate data.
- The actual repeated subtree is publication.source_coverage: before the delta,
  one 5,406-byte value occurs 438 times (2,367,828 bytes); afterward two values
  occupy 5,698 unique bytes but 2,306,460 transmitted component bytes. Metadata
  contributes 154,614 bytes for one/two distinct 353-byte objects. Project FLOW
  identity remains distinct for every project.
- This identifies a bounded next implementation seam: share exact publication
  coverage values while reconstructing the original proofs for complete hash,
  identity, version and pending/failure checks within the same DB snapshot.
  It does not authorize dropping scope checks or altering proof hashes. No
  product change or measured speedup yet; tests-only diagnostics need no public
  contract regeneration. Ruff/diff checks pass; all test processes ended.

### Reject relational project-scope expansion after source terminal measurement (2026-09-20)

- Reused retained normalization/read profiles, excluding previously rejected
  profile-key and driver conversion experiments. Source SQL evidence identified
  the batch financial-status query as the largest accumulated query: two calls
  at 554ms in the template-hash source measurement. The retained EXPLAIN report
  estimated two rows for 438 projects and showed 95,703/186,150 rejected join
  pairs. This justified testing a relational scope rather than a hidden array.
- Temporarily changed the materialized requested scope from one project array
  to unnest rows with equality joins, retaining every selected project, proof,
  status and financial check. Twelve relevant real PostgreSQL checks passed.
  Two additional 8/438-project checks compared every returned raw field with
  the old query in the same database snapshot and passed. Evidence:
  `.codex/v2-status-relational-scope-focused.xml` and
  `.codex/v2-status-relational-scope-parity.xml`.
- Full 25,208-source/200-change/12-project/438-enabled measurement passed
  correctness but not performance: commit 1,691.46ms, financial publication
  6,522.36ms, verified FLOW candidate 6,727.67ms; target status query two calls
  621.91ms. Existing comparable candidate time was 6,647ms. No end-to-end or
  target-query gain established; neither sample includes GUI paint.
  `.codex/v2-status-relational-scope-scale.xml` records the complete result.
- Withdrew both product and experimental comparison-test edits exactly; no
  optimization retained. Do not repeat array-to-relation expansion alone.
  The retained diagnostic also shows roughly 4.2MB of proof columns per batch;
  reducing duplicate proof transport/processing is a separate possible seam,
  requiring exact validation and transaction-snapshot preservation.
- Product remains at 867f6bd1. No full Gate, generated-doc pass, production
  mutation or cleanup. All test processes ended; V2 remains incomplete.

### Align analysis query contracts with current scoped facts (2026-09-20)

- Resolved the three SQL-shape failures recorded below. The current query
  obtains row/source identity from canonical cost facts, with project-scoped
  leaves materialized before source joins; assertions still targeted removed
  leaf aliases and an obsolete SELECT prefix. Product SQL was not changed.
- Updated query detection and asserted organization, project, source, record
  and row join identity plus materialized project-leaf scope and its parameters.
  Retained bounded reads, no OFFSET, raw/override field assertions, cache reuse
  and revision invalidation counts, local oracle and visible footer checks.
- Analysis, filtered summary and fee modules: 76 passed, recorded in
  `.codex/v2-analysis-current-contracts-final.xml`. Independent PostgreSQL
  process: three cost-scope tests passed in
  `.codex/v2-analysis-scope-postgres-current.xml`, covering real query plans,
  unrelated-source bounds, shared-record project isolation, original source
  preservation and manual overrides. Existing deprecation warnings remain.
- Tests and status/history only; no product behavior or operating contract
  change, so no generated-doc pass or full Gate at this checkpoint. Performance
  remains unqualified and P6-P9 remain open. No production mutation or cleanup.

### Consolidate financial-display row scans with non-empty financial evidence (2026-09-20)

- Added phase timing for grouping and model installation to the existing
  changing-subset test. The blank-amount sample's subset/restore grouping was
  668/1,232ms, whereas Qt installation was 73/91ms. A targeted profile showed
  that blank amounts repeatedly invoked lazy display formatting before being
  parsed back to zero. These old synthetic timings are not real-amount proof.
- Added an independent financial variant alongside blank rows: 40,003 leaves,
  positive/negative cent amounts, two leaves per source record and distinct
  source identities. The test now checks exact split sums and source-deduped
  FLOW amounts for the 20,002-row subset and restoration of the full set.
  Existing legacy/current and flat/grouped small paths all remain covered.
- Before product changes, this financial variant took 1,596.42ms subset and
  2,506.50ms restoration; footer binding 811.26/919.87ms. Its CPU profile
  identified repeated eligibility/deletion/type/count scans and repeated
  boolean size checks on immutable column overlays, rather than Qt painting.
  Evidence: `.codex/v2-financial-changing-subset-scale.xml` and
  `.codex/v2-financial-filter-footer-profile.xml`.
- `build_cloud_financial_display` now derives eligible rows, detail count and
  contract/line counts in one pass. Per-column ownership, split-parent
  exclusion, source and visual-span deduplication, Decimal rules, error checks
  and server-footer identity checks remain intact. Raw mappings are read
  directly without repeatedly testing their length. No persistent cache added.
- Two unprofiled real-entry runs after the change measured subset 801/816ms
  and restore 1,727/1,790ms. Final footer stages 285.33/484.60ms; final matching
  125.65/264.64ms and grouping 202.16/806.64ms. Other stages varied too, so not
  all wall-clock improvement is attributed to the shared scan. Both still
  exceed 200ms. `.codex/v2-footer-single-scan-final-scale.xml` contains final
  ordered-row, count, amount, no-download, private-edit and paint assertions.
- Focused cloud financial/footer tests: 42 passed. Additional shared analysis,
  summary and fee tests: 73 passed, three failed on SQL-shape assertions.
  The same three failures reproduced in a separate process loading the exact
  HEAD financial-display module, without changing workspace files. They remain
  final-Gate debt, not waived: bounded cost-code query count, fee-category SQL
  join text and provider/runtime Qt SQL selection. Evidence:
  `.codex/v2-footer-single-scan-focused.xml`,
  `.codex/v2-footer-single-scan-contracts.xml`,
  `.codex/v2-footer-baseline-failures.xml`.
- No final Gate, generated-doc pass, production change or full memory claim.
  STATUS reflects the stronger financial sample and the outstanding failures.

### Measure changing FLOW subsets and reject broader child retention (2026-09-20)

- Extended the existing 40,003-row real Grid test beyond its all-matching
  header filter: select alternating canonical identities (20,002 rows), paint,
  verify exact ordered identities/count/Decimal split total, then restore all
  rows and paint. Snapshot/base and download count stay unchanged. This times
  selection-to-paint at the local working-set boundary, not panel predicate
  compilation or a server operation. Evidence:
  `.codex/v2-flow-changing-subset-scale.xml`: subset 952.45ms, restore 2,164.26ms;
  the same-selection control was 357.14ms. All still exceed 200ms.
- Experimentally retained the entire snapshot's private child map across
  filtered subsets, under the existing authority/edit/context invalidation.
  Object identity assertions proved no leaf recopy during restoration, but the
  measured subset/restore remained 1,169.62/1,941.57ms. This does not establish
  a broad latency win and retains additional hidden-row memory. Product change
  withdrawn; no expanded child cache remains. Evidence:
  `.codex/v2-filter-child-map-scale.xml`. Copy counts alone are not performance
  acceptance; grouping/footer/model work remains material.
- The broader reopen regression exposed an outdated injected-failure trigger:
  it expected a new footer call for an identical result set, now intentionally
  reused by b13bf155. The test now changes the filter to a true one-row subset
  before injecting that failure. Visible error, reuse invalidation and recovery
  assertions remain intact. This does not make failure silent on changed data.
- After withdrawing the cache experiment, all six affected filter/reopen
  cases passed: `.codex/v2-changing-filter-retained-regressions.xml`.
- Retained changes are tests/evidence only. No generated docs, final Gate,
  production action or memory qualification claim. Next performance work must
  cover changed subsets/restoration as well as identical selections.

### Retain the complete grouped projection when filter results are identical (2026-09-20)

- The existing guarded FLOW projection previously reused only leaf objects,
  even when a different filter expression selected exactly the same rows in
  the same order. It still rebuilt grouping, recomputed the footer and reset
  the model. Reuse now includes those three pieces for that exact selection.
- Eligibility remains bound to immutable complete snapshot identity, scope,
  permissions/display context, language/grouping settings and absence of
  pending edits, acknowledgments, errors or flash state. Changed ordered
  identities rebuild as before. Applied download/filter metadata and visible
  markers still update; no authority or network request is skipped by a cache
  pretending that a different working set is unchanged.
- The first 40,003-row grouped real-entry/paint run improved the measured
  all-matching filter from the earlier 1,721.70ms to 504.52ms. After removing
  now-unneeded retained-child and complete-set scans on this branch, the final
  run was 469.79ms; matching itself 332.63ms. Evidence:
  `.codex/v2-identical-selection-filter-final-scale.xml`. This is a narrow
  same-selection result, not arbitrary filtering/sorting <=200ms qualification.
- The test proves no model reset and identical financial-display object for
  the unchanged set, then selects one row and proves reset/recomputed totals,
  checks private edit invalidation, empty results, restoring all rows and
  highlight isolation. The canonical base and snapshot remain unchanged, with
  no download. The final affected regression set passed 34 checks, including
  the incomplete/paged compatibility presentation path:
  `.codex/v2-identical-selection-final-regressions.xml`.
- Product code changed only at the local FLOW projection boundary. Current
  STATUS documents the limited improvement. Final generated docs and product
  Gate remain pending until V2 code is stable; no production/storage mutation.

### Reject standard-encoded column fragments after complete FLOW measurement (2026-09-20)

- Tested encoding a `FlowColumnValues` fact directly with the retained Python
  canonical encoder, then handing that exact fragment to the native encoder.
  This eliminated the native preparation tree for that fact without changing
  row algorithms, fields, raw values or float representation. No new framework.
- Existing 231 bundle/template-hash checks passed. Expanded the existing
  numeric/Unicode corpus to encode packed columns directly and nested inside a
  row, including broad finite IEEE doubles and integers beyond native range;
  its canonical byte comparison passed. Evidence:
  `.codex/v2-column-fragment-contract.xml`, `.codex/v2-column-fragment-bundle.xml`,
  `.codex/v2-column-fragment-corpus.xml`.
- Full 40,003-row real PG/HTTP/isolated client/Grid paint passed correctness,
  but receipt took 42,129.59ms, Grid preparation 5,570.13ms and actual paint
  48,800.51ms. Server index 5,987.81ms versus prior template-mode 5,695.09ms;
  no end-to-end improvement established. Extra client private memory through
  paint was 366.81MiB (384,626,688 bytes), still one local narrow sample.
  `.codex/v2-column-fragment-complete.xml` retains stage details.
- Unchanged read/normalize/wire stages also varied, so the whole latency
  difference is not attributed to this experiment. Product edit withdrawn;
  retain only the broader canonical corpus. Do not repeat column-fragment
  encoding as an assumed improvement. No final Gate/gen_docs or production work.

### Separate SQL observation from real Grid latency (2026-09-20)

- Added `COSTFLOW_MEASURE_SCALAR_SQL_TRACE=0` to the existing Grid/PG
  measurement. It disables SQL shape hashing, relation extraction, caller
  timing and reader-context instrumentation, retaining a cheap statement count
  and the same transaction, repository and authoritative display timers.
  Default diagnostic behavior remains enabled; receipts explicitly identify it.
- All 44 real edits passed without tracing, including unchanged full-download
  and model-reset counts, persisted authority roots and displayed values.
  Remark/amount each have 21 samples, no warm-up exclusion. Transaction body
  P50 347.39/486.09ms, P95 417.67/559.07ms; repository P95
  463.59/606.10ms; authoritative display P95 610.47/745.56ms.
  SQL remains 107/156. Evidence: `.codex/v2-grid-scalar-untraced.xml`.
- These local small-fixture results still exceed 200ms and exclude HTTP and
  target-scale qualification. Removing observation does not explain the
  transaction deficit; do not claim the display variation as a product gain.
  Product code is unchanged. Scope re-derivation after lock waits and financial
  snapshot/version checks were reviewed and retained, not removed on the basis
  of query counts. Broad pipeline wrapping is not a safe drop-in replacement:
  rowcount, result dependencies and rollback/cancellation need preserved timing.
- This is measurement-only work with no public behavior change. No generated
  documentation or final Gate is due for this checkpoint; P1-P9 remains open.

### Reject small history-query batching after repeated Grid measurement (2026-09-20)

- Based on measured direct SQL round trips, combined split history topology and
  its ABA revision into one bounded PostgreSQL observation. Source locks kept
  their order; root resolution, tombstones, source identity and 1,000-row limit
  remained unchanged. No OCC/cancellation or financial assertion was removed.
- Seven real PG tests passed: foreign-user structural ABA, exact delete/restore,
  net-zero batch history, and history after whole projection removal. Evidence:
  .codex/v2-batched-history-relations-postgres.xml.
- The real 44-edit Grid distribution also passed root/display and no-reset/
  no-download checks. SQL fell deterministically from 107/156 to 105/154 for
  ordinary remark/amount cases, but latency did not improve. Transaction P50
  363.29/508.21ms and P95 583.42/601.06ms; authoritative-display P95
  799.21/829.24ms. Each field has 21 samples, no warm-up exclusion, local
  repository/PG with SQL tracing. Evidence:
  .codex/v2-batched-history-grid-distribution.xml.
- This is not proof that aggregation caused the entire timing variation, but
  eliminating two round trips does not establish an end-to-end benefit. The
  product experiment was fully restored to HEAD; no JSON topology aggregation
  remains. Do not repeat it without new evidence. Next implementation needs a
  materially larger reduction at a shared transaction boundary, retaining all
  protection and authoritative completion semantics. Avoid a sequence of
  two-query micro-optimizations.
- Current retained product is unchanged from 36169e27. No final Gate/gen_docs,
  production mutation, migration, signing or cleanup. All V2 obligations stay
  active; this evidence is neither performance qualification nor completion.


### Measure repeated Grid scalar transaction distributions (2026-09-20)

- Extended the existing real Grid -> runtime -> repository -> PostgreSQL test,
  enabled only by COSTFLOW_MEASURE_SCALAR_P95=1. Four original field cases are
  followed by twenty alternating remark/amount edits, each with a different
  value. All 44 operations verify installed authoritative roots and displayed
  values, no full snapshot download and no Grid reset. Worker cleanup remains
  in the original finally block. No product code changed.
- Each measured field has 21 observations, including its first edit; no warm-up
  exclusion. The report records the nearest-rank percentile method, sample
  counts and maxima. .codex/v2-grid-scalar-distribution.xml passes in 37.19s.
  This is local Grid/repository/PG with SQL tracing, not HTTP, representative
  438-project scale, cross-machine P95 qualification or full V2 acceptance.
- Remark transaction body P50/P95: 336.95/402.98ms; warm-pool repository commit
  P95 457.70ms; authoritative display P95 732.50ms. Amount transaction body
  P50/P95: 498.93/559.74ms; warm-pool repository commit P95 602.52ms;
  authoritative display P95 737.64ms. Both transaction distributions exceed
  200ms even before claiming a target-scale qualification.
- Median SQL execution / body: remark 320.58/336.95ms, amount 473.09/498.93ms.
  SQL counts are normally 107 for remarks and 156 for amounts (first remark
  116). Reader/caller records bind the next investigation to database round
  trips rather than client feedback: direct SQL median 260.39/357.99ms;
  scope expansion six/eight calls, repeated history/input/leaf reads and
  publication checks remain. Do not remove cancellation, OCC, coverage or
  failure checks merely to lower this count; inspect batching at unchanged
  transaction/locking boundaries.
- Ruff/diff checks pass. Only diagnostic tests and current status evidence
  changed, so no public documentation regeneration is due now. Final Gate,
  production-equivalent qualification, P6-P9 and complete delivery remain open.


### Reject normalization/checksum fusion after full terminal measurement (2026-09-20)

- Reused retained read/normalization profiles rather than collecting the same
  profile again. Tested a distinct fusion: the existing independent ordered
  33-field source checksum consumed normalized dictionaries before lossless
  column packing, removing the later full packed-row expansion. Source SQL
  checksum, field/sign semantics, count and final structure/identity checks
  remained enabled. No source read was skipped or authority deferred.
- 29 focused normalization/complete-transfer checks passed, plus four checksum
  cases. A matching checksum over duplicate identities still failed structure
  validation; sign/count corruption failed. Evidence:
  .codex/v2-fused-normalized-checksum-focused.xml and
  .codex/v2-fused-normalized-checksum-identity.xml.
- Real 40,003-row PG/HTTP/independent process/Grid-paint measurement passed
  correctness but did not establish improvement. Receipt 45,662.95ms,
  decode 10,409.13ms, Grid prepare 7,385.33ms, through paint 54,377.75ms,
  extra private peak 366.758MiB. Read 11,648.56ms, normalization including
  checksum 12,717.53ms, root index 5,802.93ms, encoding 9,137.14ms.
  Evidence: .codex/v2-fused-normalized-checksum-scale.xml.
- Unchanged read/decode/Grid stages also slowed; this sample cannot prove the
  fusion caused the entire regression. Conversely it provides no end-to-end
  gain or target qualification. Restored exactly the three active-turn product/
  test files to HEAD; no fusion option or generator remains. Retained product
  identity is 88ec8b7b. Do not repeat this attempt without new evidence.
- Current accepted measurements and V2 incomplete status remain unchanged.
  Next work must remove larger repeated construction rather than merely move
  existing per-row work. No final Gate/gen_docs, production mutation or cleanup.


### Verify template source terminal and reject slower server encoder (2026-09-20)

- Added an explicit test-only row checksum selection to the existing source
  complete-read helper and scale test. Normal defaults are unchanged. The test
  asserts the resulting FlowRowStore actually uses flow_row_templates.v1.
- .codex/v2-template-hash-source-scale.xml passes real PG/API baseline plus
  source-delta publication: 25,208 source rows, 438 enabled projects, 200 changed
  rows in twelve projects. Exactly 200 upserts reach the verified candidate;
  unchanged row objects, unrelated project heads/proofs and global version are
  preserved. Financial totals and persisted content root agree. 448 SQL calls.
  Commit through financial publication is 6,464.35ms; through verified FLOW
  candidate 6,647.13ms. This still FAILS 5s and does not include GUI paint.
  It is a local sample, not proof of sustained improvement over legacy 7.05s.
- Existing server measurement now optionally compares native/standard encoders
  on the same 5,000 actual normalized rows with four alternating passes. All
  digests match; all runs cache seven templates. Native: 589.06/597.60ms;
  standard: 639.22/657.79ms. Evidence:
  .codex/v2-template-server-encoder-probe.xml. This confirms template-cache misses
  are not the cause and standard encoding is not a better substitute. No
  product encoder change was made. The diagnostic is forbidden with Grid
  terminal measurement so added probe work cannot masquerade as performance.
- Next investigate repeated full-read/normalization work, maintaining the
  independent source-to-normalized parity check and all authority bindings.
  Do not repeat this encoder substitution without new evidence. Full FLOW
  remains about 44.79s in explicit new mode; the previous real paint measurement
  remains authoritative. P1-P5 qualification and P6-P9 remain incomplete.
- Only test instrumentation and current evidence documentation changed. No
  public behavior change, no gen_docs/final Gate, no production mutation or
  cleanup. Ruff/diff checks pass; original test handles were polled to exit.


### Negotiate and publish versioned FLOW roots; measure the real terminal (2026-09-20)

- Both snapshot HTTP routes accept explicit flow_template_row_buckets.v1
  negotiation, require root authority, and include it in the snapshot cache key.
  Materialization selects flow_row_templates.v1 before constructing its index.
  Client adapter negotiation and session/transport retries retain the selected
  schema and reject a server response with a different checksum domain.
- FlowContentScope validates the new domain and binds it to the root context.
  Existing persisted scope identities isolate legacy and template heads without
  a new table. Scalar/source baseline capture selects both supported versions
  and reconstructs each scope using its stored version; unknown versions are
  excluded. Default requests and source-write cutover remain unchanged.
- Real PG/API project and organization template edit cases pass, including
  complete-vs-delta roots, authoritative display state, protected caches, ACK,
  SSE and a second independent runtime. Added a coexisting legacy organization
  head: each edit produces both algorithm-specific deltas, each reconstructs
  its own full root, and both have the same business rows. A legacy project
  regression passes. 231 bundle/core checks pass in
  .codex/v2-template-hash-negotiated-contract.xml; Ruff/diff checks pass.
  Evidence: .codex/v2-template-hash-scalar-postgres.xml and
  .codex/v2-template-hash-mixed-legacy-postgres.xml (two cases each).
- The full 40,003-row PG/HTTP/separate-process/actual Grid paint test passes
  integrity, but performance still FAILS the target. Explicit template mode:
  receipt 38,097.05ms; decode 8,583.31ms; client CPU 8,640.63ms;
  Grid preparation 5,417.43ms; request through paint 44,786.62ms;
  extra private peak 367.328MiB. Evidence:
  .codex/v2-template-hash-complete-scale.xml. This does not prove improvement
  against retained legacy 44,490.17ms/367.270MiB, and is not a reason to switch.
- Current server stages in that sample: read 7,992.51ms, normalization
  8,469.71ms, independent canonical parity checksum 2,982.23ms,
  template index 5,695.09ms, bundle encoding 7,460.06ms. Some stages overlap;
  do not sum them. The new client hash benefit did not yield a whole-path gain.
  Investigate the server index path and the larger read/normalization work;
  do not repeat earlier rejected float/fragment/streaming experiments unchanged.
- New-version 200-row source completion still needs real scale verification.
  Protocol/full-load/edit integration is implemented, not final qualification.
  P1-P5 targets, P6-P9, final gen_docs/Gate and release remain open. No production
  mutation, migration, signing or cleanup was performed.


### Bind versioned hashes through bundle readers and cache (2026-09-20)

- The explicit payload row_hash_schema now becomes the root context algorithm;
  cache context/payload disagreement is rejected. The checksum domain is derived
  through one shared function, retaining the legacy default and manifest shape.
- The existing server bundle/footer encoder and client NDJSON reader validate
  the declared algorithm against the bucket manifest, footer and root authority.
  Runtime verification and financial-footer display accept the new checksum
  domain while rejecting mixed/downgraded bindings. No wire row representation
  changes, raw values or money conversions were introduced.
- Existing protected-cache storage needs no new table or parallel cache: its
  head already retains context and manifest, and the payload carries the version.
  The cache fixture verifies new-version restore, exact float parity, stale-base
  rejection and one changed bucket plus head only, with full-row iteration
  forbidden during incremental writing. This is the existing test protector,
  not a new production encryption qualification.
- Evidence: 225 bundle/core tests pass in .codex/v2-template-hash-readers-final.xml;
  15 runtime/cache focused tests pass in .codex/v2-template-hash-runtime-final.xml;
  two footer-display cases pass in .codex/v2-template-hash-footer-display.xml.
  Corrupt cases recompute the frame digest, proving rejection by algorithm/root
  binding rather than merely transport checksums. Ruff and diff checks pass.
- HTTP negotiation, FlowContentScope publication and scalar/source baseline
  selection still require integration before actual requests can select the new
  algorithm. Default requests remain legacy. No new full-scale performance claim:
  current retained complete terminal remains 44.49 seconds. Next integrate those
  shared entry points, then measure the actual PG/HTTP/Grid terminal. P6-P9 and
  final gen_docs/full Gate remain open; no production mutation or cleanup.


### Implement explicitly versioned template-row hash core (2026-09-20)

- Added opt-in context row_hash_schema=flow_row_templates.v1, with a separate
  flow_template_row_buckets.v1 row-checksum domain. Absent schema retains the
  released algorithm and exact old manifest shape. Deltas cannot change the
  algorithm; server patch calculations check context/manifest version agreement.
  Footer rebinding uses the matching row-checksum domain.
- Every non-route row field remains committed. Edit routes bind the complete
  static descriptor/base payload digest, target identity, expected revision and
  all variable payload fields. Explicit tags distinguish absent/null/raw/mapping
  forms. Compact bindings and expanded descriptors produce the same digest;
  nonstandard template partitions fall back to their effective descriptors.
  Only frozen, string-only static templates enter a 256-entry identity cache;
  mutable children and unknown scalar types are never trusted as cache keys.
- Full index construction, copy-on-write client delta, touched-bucket server
  patch and compact footer-context rebinding now share the versioned core.
  New core tests: 30 pass (.codex/v2-template-hash-core-final.xml), including
  authority/value sensitivity, raw signs, JSON scalar distinctions, schema
  downgrade rejection, forged before-images, immutable base protection and
  no full-index construction during updates. Existing FLOW 181 cases pass in
  .codex/v2-template-hash-core-and-legacy.xml (208 cases before the last three added
  cases); shared project hash regression: 17 pass in
  .codex/v2-template-hash-project-regression.xml. Ruff/diff pass.
- Existing real PG/HTTP 40,003-row test verifies the current wire protocol first,
  then exercises the new kernel on the received rows. New full index, 200-row
  delta, server patch calculation and full rebuild have identical target
  manifests. The isolated client kernel sample is 2,855.01ms for the full
  index and 55.04ms for the 200-row delta. Five-thousand-row alternating medians
  are 380.25ms current, 325.39ms versioned core, 261.30ms earlier prototype.
  The real implementation's gain is smaller than the prototype's; retain that
  distinction. Evidence: .codex/v2-template-hash-core-scale.xml.
- These are core consistency/CPU results, not a changed business terminal,
  server transaction P95, source-to-display latency or full-load qualification.
  Protocol negotiation, server scope/publication, transport verification and
  encrypted-cache version integration are NOT complete. No existing caller or
  default is switched to the new version; do not advertise it as ready for use.
  Next implementation must join those existing paths before a full end-to-end
  performance comparison. P4 scan/hash/encoding integration remains open.
- Updated STATUS to distinguish this implemented core from its missing entry
  integration. Final generated docs/Gate and P6-P9 remain outstanding; no
  production migration, signing, deployment or cleanup. Goal stays active.

### Measure lossless edit-template commitments on actual complete rows (2026-09-20)

- Extended the existing opt-in complete-client encoder diagnostic with
  COSTFLOW_PROFILE_FLOW_TEMPLATE_HASH=1. It retains all row/value fields and
  replaces expanded edit routes only in the diagnostic projection: each route
  binds a digest of its entire static descriptor/base payload, target identity,
  expected revision and complete variable payload. Template identity caching is
  capped at 256. No product hash algorithm, protocol or persistence changes.
- On 5,000 actual rows from the real 40,003-row PG/HTTP/independent-client
  fixture, all rows use seven templates. Reconstructing each projected row from
  its bound template yields exactly the original canonical bytes. Expanded
  bytes total 26,596,731 versus 22,286,731 projected bytes; these are diagnostic
  canonical bytes, not compressed transfer sizes.
- Six alternating encoding-plus-SHA samples (including per-row projection and
  rebuilding the bounded template cache each iteration) give medians 362.18ms
  for the current parsed-row encoder and 250.84ms for template commitments,
  about 31% lower in this isolated stage. Evidence:
  .codex/v2-template-row-commitment-probe.xml. Full current-protocol row counts,
  end/EOF/root and project-count integrity pass before the diagnostic runs.
- This establishes a concrete seam for eliminating repeated route expansion,
  not overall <=15s performance or a completed new hash implementation. Plan
  8.2 requires any new algorithm to have its own version; full-read, incremental
  patch, server publication, cached-root and compatibility consumers must agree
  before adoption. P4 scan/hash/compact-encoding integration is still required;
  this result alone does not close it. Existing body/root bytes are unchanged.
- Ruff/diff pass. Diagnostic-only change: retained product baseline remains
  619b314b and 44.49s / 367.270MiB. No final generated docs/Gate, production
  migration, release, or overall completion claim; all remaining V2 scope stays
  active.

### Reject server canonical-column preparation after whole-path comparison (2026-09-20)

- Tested preparing exact float tokens inside the existing owned FLOW column
  packing/profile freezing passes, so canonical hashing could serialize those
  immutable columns directly. The experiment also covered nested pre-existing
  frozen values and column vectors; no hash version, permissions, route or
  business amount changed. It did not add another full-table conversion pass.
- 235 bundle/normalization/contract cases pass, including random float/Unicode
  bytes, large integer fallback, nested old vectors, raw nested values, released
  wire parity and shared edit routes. Evidence:
  .codex/v2-canonical-packed-columns-final-contract.xml. Ruff/diff pass.
- Full real PG/HTTP/independent-client 40,003-row/end/EOF/root/project-count/
  Grid-paint test passes: receipt 37,111.61ms, Grid 5,394.68ms, through paint
  43,510.89ms, extra private memory 367.445MiB. Evidence:
  .codex/v2-canonical-packed-columns-scale.xml. This is the experimental
  candidate, not a new retained-product baseline or <=15s qualification.
- Against the preceding retained sample, server index construction decreases
  from 4,924.06 to 3,990.59ms, but normalization increases from 8,496.00 to
  9,131.76ms. Complete runtime construction plus the subsequent index stage
  changes only from about 26.16s to 25.98s. Meanwhile client CPU changes from
  9,906.25 to 9,109.38ms without a corresponding intended client optimization.
  Thus the roughly 0.98s whole-terminal difference does not isolate a material
  gain from this additional server representation.
- Reverted all seven experimental source/test files exactly to 619b314b.
  No canonical-column flag, extra slot or freezer/profile mode remains. Keep
  the previously verified parser-origin client path. Do not repeat this server
  float-preparation scheme without a new mechanism. Further work must eliminate
  larger repeated computation, including whether already-shared edit templates
  need to be expanded for every row commitment; plan 8.2 requires an explicit
  new version for any changed hash algorithm and full delta/read compatibility.
- No final Gate/generated docs, production mutation or release. P1-P5 targets
  and P6-P9 are still open; the complete goal remains active.

### Reuse parsed immutable rows for exact canonical encoding (2026-09-20)

- Extended the existing optional 5,000-real-row encoder probe to preserve
  Python's canonical float bytes with float tokens and native container
  traversal. Six alternating samples give median 499.36ms for current encoding
  versus 383.22ms for the exact-float variant; all sampled bytes match, including
  explicit exponent/signed-zero/Unicode cases. A separate conversion costs
  252.74ms, so that extra whole-row conversion is not the product solution.
  Evidence: .codex/v2-exact-float-native-encoder-probe.xml (diagnostic only).
- The strict bundle JSON parser now constructs immutable float tokens directly.
  Only this parser-origin index path enables direct native traversal; ordinary
  server/index callers retain the existing preparation path. Floats emit the
  exact standard JSON bytes, and unsupported native values/large integers
  retain standard encoding fallback. Arrays, shared edit templates, duplicate
  key rejection, counts/end/EOF, content roots and footer checks are unchanged.
  This removes a second recursive prepared-row graph on the initial client
  index, without retaining a second table or changing the root/hash schema.
- 188 bundle/runtime-cache checks pass, including 1,000 randomized numeric and
  Unicode byte comparisons with parsed floats, huge integer fallback, nonfinite
  rejection, immutable edits and incremental roots. Another 13 disk-cache
  checks pass; added fractional parser-origin rows round-trip through protected
  blocks and preserve roots while subsequent edits write only changed buckets.
  Evidence: .codex/v2-parsed-canonical-float-cache-contract.xml and
  .codex/v2-parsed-canonical-float-disk.xml. Ruff and diff checks pass.
- Real PG/HTTP/separate-client 40,003-row/end/EOF/root/project-count/Grid-paint
  test passes: receipt 37,714.11ms, decode contribution 9,743.53ms, client CPU
  9,906.25ms, Grid preparation 5,446.14ms, request through paint 44,490.17ms,
  extra private memory 367.270MiB. Evidence:
  .codex/v2-parsed-canonical-float-scale.xml. Previous retained client CPU was
  10,796.88ms, whole terminal 44,846.34ms / 365.016MiB. The isolated encoder
  gain is supported; whole-terminal differences remain within prior variation
  and do not establish overall acceleration or <=15s qualification.
- Server scan/normalization/hash/encoding remain the dominant unresolved work.
  P6-P9 are not advanced by this change. No final generated-doc/full-Gate pass,
  production mutation, signing or release; the complete goal remains active.

### Current v6 client profile and rejected duplicate-key-check experiment (2026-09-20)

- Re-profiled the actual 40,003-row PG/HTTP/independent client on product HEAD
  75e574da, with v6 decoding, end/EOF/root/project-count checks and Grid paint.
  .codex/v2-current-v6-client-profile.xml passes. Diagnostic instrumentation
  adds overhead; its elapsed time is not a replacement qualification sample.
- Current client profile has 30.57M calls. Canonical preparation remains the
  largest CPU seam: 6.84M calls, 7.894s internal / 10.821s cumulative under
  profiling. Packing costs 3.472s cumulative; JSON loading 1.927s. Duplicate
  freeze_flow_row entry calls (80,006) include the already-frozen fast path;
  their count alone does not prove another full deep copy. Thread waits appear
  in this profiler too; cumulative totals must not be added.
- Tested removing the Python string-key pre-scan while retaining native JSON
  key rejection and the existing standard-encoder fallback. All 181 bundle/hash
  cases pass, including extended numeric/null/subclass/mixed/unsupported key
  parity, float/Unicode bytes, cycles and incremental-root identity. Evidence:
  .codex/v2-canonical-key-validation-contract.xml. Ruff/diff checks pass.
- The unprofiled full candidate test passes but does not establish an overall
  gain: receipt 39,035.99ms, Grid preparation 5,325.83ms, request through actual
  paint 45,432.85ms, extra private memory 364.785MiB. Index construction is
  4,144.94ms, native read 9,216.81ms, normalization 8,639.39ms. Evidence:
  .codex/v2-canonical-key-validation-scale.xml. The prior retained whole sample
  is 44,846.34ms; these samples are not a statistical slowdown claim either.
- Reverted both experimental product/test changes exactly. Do not repeat this
  key-scan substitution or the previously rejected receive/hash overlap absent
  new evidence. Retained product remains 75e574da; the outstanding architectural
  issue is repeated complete-row construction, not another scalar/key spelling
  change. No final Gate, generated docs, production action or V2 completion.

### Reuse private grouped leaves across local filters (2026-09-20)

- Extended the existing single retained projection, without another persistent
  cache: local FLOW filtering indexes its currently retained private children
  only when snapshot/context/group/hide identity matches. Filter selection may
  differ. Each selected child is reused only under the same derived parent;
  headers, financial totals and selection are rebuilt from canonical rows.
  Uncached children retain the original deep-copy isolation. Existing pending
  edit, failure, highlight, snapshot and model invalidation fences still apply.
- 36 focused filter/navigation/failure/grouping/amount-ACK/cross-client cases
  pass (.codex/v2-retained-group-leaf-final-contract.xml). The entry test checks
  object reuse, a one-leaf working set, empty results, complete base retention,
  model-edit invalidation/rebuild, full recovery and highlight isolation.
- Final 40,003-leaf immutable grouped entry passes through actual Paint in
  1721.70ms: header selection 255.23ms, financial binding 344.51ms, zero leaf
  copies (.codex/v2-retained-group-leaf-final-scale.xml). This measures a clean
  eligible display; prior highlight-active timings are not an identical-state
  comparison. Highlights still force isolation. It remains above 200ms and
  is not full-width/continuous-memory or network qualification.
- The first scale attempt failed a newly added test assertion that converted
  the fixture's blank amount directly to float. Corrected that assertion to
  the existing blank-as-zero rule; product money calculation was unchanged.
  Ruff/diff checks pass. Cold-load behavior was not modified or requalified;
  final gen_docs/Gate and the remaining V2 packages remain open.

### Reduce immutable FLOW display-copy and truthiness work (2026-09-20)

- Bound CPU profile of the actual immutable flat filter entry records 12.20M
  calls, with deepcopy accounting for 6.94 profiled seconds. Empty mutable
  metadata containers repeatedly enter generic reconstruction. Evidence:
  .codex/v2-flow-root-filter-isolation-profile-bound.xml. The earlier file
  without the -bound suffix did not activate profiling and is not CPU evidence.
- GridRow now directly copies exact empty dict/list/set containers with memo
  identity preserved; nonempty/custom/nested objects retain deepcopy. Added
  empty aliases crossing direct fields and nested tooltips, plus private edit
  checks to the existing cycle/alias contract. This differs from the previously
  rejected arbitrary flat-style shortcut: it performs no per-item scalar scan.
- FlowCellOverlay truthiness now short-circuits on a surviving base field,
  instead of counting all private additions for every financial lookup.
  Deletion, clear, false-valued additions and restored base keys remain exact;
  the test rejects unnecessary override iteration with a nonempty base.
- Final immutable 40,003-leaf real filter-to-Paint samples:
  .codex/v2-flow-display-isolation-final-scale.xml: flat 2192.19ms, grouped
  2807.31ms, financial binding 369.97/365.72ms. Prior protocol-matched samples
  were 5139.64/4977.01ms. Isolation, exact order, highlight and no-download
  assertions pass. Both still exceed 200ms; these are narrow local fixtures.
- 181 bundle checks and 24 Qt/filter/navigation checks pass. Ruff on changed
  service/tests passes; Grid module retains exactly its 44 pre-existing Ruff
  findings with no additions. Diff checks pass.
- Full PG/HTTP/independent-client end/root/count/Grid-Paint test passes:
  .codex/v2-flow-display-isolation-complete-scale.xml. Receive 38705.03ms,
  Grid prepare 5057.06ms, request-through-paint 44846.34ms, extra private peak
  365.016MiB. No cold-load target achievement or demonstrated cold-load gain;
  retained changes address display copying/lookup work. No final gen_docs/Gate
  until complete V2 shape stabilizes, and no production mutation.

### Measure actual immutable-root FLOW filtering (2026-09-20)

- The existing filter-to-Paint benchmark used legacy row dictionaries. Added
  the same immutable FlowRowStore/root envelope used by the current navigation
  test, retaining legacy coverage. All four flat/grouped and legacy/root cases
  pass, including exactly one leaf isolation copy, import highlight isolation,
  unchanged authoritative base, row order and zero downloads:
  .codex/v2-flow-root-filter-entry-contract.xml.
- Complete 40,003-leaf immutable-root cases pass in
  .codex/v2-flow-root-filter-entry-scale.xml. Flat entry-to-Paint 5139.64ms,
  selection/isolation 3677.82ms, financial binding 1154.87ms. Grouped entry
  4977.01ms, selection 297.51ms, financial binding 751.78ms. These timings
  describe the new representation and must not be replaced by the faster
  legacy fixture numbers. Both remain far above 200ms.
- This is a narrow synthetic runtime with a real Qt entry/Paint, not a full
  production-width/network qualification. No product optimization in this
  checkpoint; next work must address immutable-to-display isolation and local
  financial binding. Existing generation-query EXPLAIN evidence already covers
  the source query shape, so it was not needlessly rerun. Ruff/diff pass;
  tests/docs only, no gen_docs or final Gate.

### Avoid overwritten project aggregates in publication metadata (2026-09-20)

- Shared metadata previously aggregated the selected projects' union before
  the following batch query replaced all five scoped revision components.
  Its shared read now uses an empty project selection; the existing grouped
  query remains the source of each project's exact bindings. Global revision
  checks, locks and all authoritative calculations remain unchanged.
- The real PostgreSQL metadata parity case passes for cross-project contracts,
  null/empty/deleted lines and independent project revisions. It also checks
  that the shared query no longer receives project sets:
  .codex/v2-metadata-single-scope-contract.xml. Ruff and diff checks pass.
- The actual Qt Grid to PG four-edit terminal passes, without reload/reset:
  .codex/v2-metadata-single-scope-grid.xml. Transaction bodies 333.52/491.88/
  479.35/548.71ms and authoritative display 492.43/652.89/648.63/693.12ms for
  remark/code/vendor/amount. Counts remain 116/156/158/156 SQL statements.
- Full source-scale correctness passes with all 438 projects enabled:
  .codex/v2-metadata-single-scope-source-scale.xml. For 25,208 inputs and
  200 changed rows/12 projects, commit 1871.04ms, financial publication
  6884.43ms, verified FLOW candidate 7054.46ms. This is still not the GUI
  terminal and exceeds 5 seconds. No demonstrated end-to-end timing gain;
  retain the equivalent removal of discarded aggregate work, not a speed claim.
- Public contracts unchanged. Final gen_docs/Gate await the complete V2
  candidate; no production operations. Larger transaction work remains open.

### Check atomic scalar edits in the local Linux runtime (2026-09-20)

- Executed the existing eight non-injected atomic repository/idempotency
  scenarios from current HEAD 55e64a30 with source mounted read-only in a
  disposable Linux container. Used the same host/shadow PostgreSQL via its
  container network, the existing 234-c2f889cb base image and current API
  requirements plus pytest 8.4.2. No new image or production change.
- All eight cases pass (.codex/v2-linux-scalar-current.xml). Transaction body
  times: amount 654.40ms, cost code 544.11ms, vendor 561.56/307.40ms, dynamic
  inclusion 281.41ms, remark 184.56ms, contract 333.18ms, project 301.86ms.
  Statement counts 116-176. Simple SELECT roundtrip medians 0.15-0.49ms were
  recorded separately, never subtracted from the business timer.
- This rules out attributing the unmet scalar target solely to the Windows
  runtime/connection path. The fixtures differ from the sequential Grid test;
  these samples are not a controlled OS speed comparison, target-scale P95,
  Windows GUI or network qualification. One remark sample below 200ms does
  not satisfy P3. Transaction SQL work remains the implementation target.
- The named --rm container completed successfully and is absent from running
  containers. Its probe and JUnit remain under .codex; no resources deleted
  outside that task-owned container. Documentation-only tracked change; no
  generated product docs or final Gate required for this diagnostic checkpoint.

### Compare current canonical encoders on identical complete rows (2026-09-20)

- Added an opt-in comparison to the existing independent PG/HTTP test, after
  actual normalization. It alternates native/standard/standard/native encoders
  over the same 40,003 rows, framing every encoded row into a SHA-256 digest.
  All four digests match. No product encoder or protocol was changed.
- .codex/v2-canonical-encoder-current-comparison.xml passes. Native encoding
  took 4670.94/4583.64ms; standard encoding 5817.90/5839.04ms. This directly
  compares current packed values and compact routes without profiler overhead;
  switching back to standard encoding is not a performance repair.
- The added comparison deliberately increases request duration, so the full
  test timing is diagnostic only, not a replacement qualification sample.
  Keep the native encoder; remaining work must eliminate repeated complete-row
  construction rather than substitute the slower serializer. Ruff/diff pass.
  Tests/docs only, no generated product documentation change or final Gate.

### Remove duplicate display isolation from grouped FLOW filtering (2026-09-20)

- The real header-filter path isolated all selected leaves, then cost-code
  grouping deep-copied every leaf again. Extended the existing paint/isolation
  test to flat and grouped modes and counted leaf copies: three leaves made
  six copies before the fix (.codex/v2-flow-group-filter-copy-red.xml).
- Grouped FLOW now performs read-only header selection, leaving isolation to
  its existing group-child construction. Import highlighting is applied after
  that copy. Flat presentation retains its original isolation. No canonical
  identity, amount, filter or grouping semantics change.
- Same 40,003-leaf grouped entry before/after: 6156.91ms to 3313.05ms through
  actual Paint. Header selection/isolation fell from 3283.09ms to 55.37ms;
  financial binding stayed about 202ms. Evidence:
  .codex/v2-flow-group-filter-before.xml (expected duplicate-copy failure),
  .codex/v2-flow-group-filter-single-copy-scale.xml (passes). One private copy
  per leaf, exact displayed order, no download, isolated edits and import
  highlight with unchanged base backgrounds are asserted.
- Ten focused navigation/group/filter/failure cases passed before the final
  highlight assertions; the complete grouped case then passed those assertions.
  All 15 filter-cascade checks and the flat cloud highlight/isolation case also
  passed (.codex/v2-flow-group-filter-cascade.xml).
  Ruff and diff checks pass. This narrow fixture improves grouped filtering,
  but remains above 200ms and does not qualify full-width memory, cold loading
  or remaining P1-P9 acceptance. No final Gate or production action.

### Preserve project completion counts with packed FLOW values (2026-09-20)

- Inspection of complete normalization found that project completion evidence
  counted only dict values. The owned FLOW path packs values as immutable
  FlowColumnValues (Mapping), so a populated project was reported as zero.
  Extended the existing owned/reference parity case with populated and empty
  projects; it failed with counts 0 versus 3 before the fix:
  .codex/v2-flow-packed-project-count-red.xml.
- The shared counter now accepts Mapping. All 52 attribution/normalization
  checks pass in .codex/v2-flow-packed-project-count-contract.xml, retaining
  original-row release, exact canonical equality and mutation route sharing.
- Added a receiver-side project-count assertion to the existing independent
  process PG/HTTP complete bundle test. The 40,003-row v6 case passes through
  end/root validation and actual Grid paint:
  .codex/v2-flow-packed-project-count-scale.xml. Receive 39551.75ms, Grid
  prepare 5497.55ms, request-through-paint 46329.23ms; extra private peak
  365.316MiB. This repairs evidence correctness, not cold-load performance.
- Ruff and diff checks pass. No production writes or final Gate; P1-P9 remain
  open under the existing acceptance boundaries.

### Exclude failed local presentation from retained FLOW state (2026-09-20)

- Injecting a financial display failure through the real header-filter entry
  exposed a retained stale projection after failure (red evidence:
  .codex/v2-flow-filter-failure-red.xml). Reporting a local presentation failure
  now invalidates the projection; local/filter errors also prevent capture.
  The authoritative snapshot and visible error remain intact. A successful
  filter retry clears the error and can retain its verified display again.
- Ten focused navigation/filter/failure/session checks pass in
  .codex/v2-flow-filter-failure-contract.xml; Ruff and diff checks pass. This
  correctness fence does not change the cold-load or performance claims.

### Retain the applied filtered FLOW projection (2026-09-20)

- Extended the existing single retained projection to bind serialized applied
  project/source/status/combo/header filters and sorts. It retains the actual
  filtered presentation source, footer and download filter identity while
  keeping the complete canonical base. Changed filters force reconstruction;
  pending edits and the existing identity/session invalidation fences remain.
- Nine focused navigation/filter/session checks passed. The 40,003-leaf
  immutable-root Qt entry test passed in
  .codex/v2-flow-filter-projection-scale.xml: unfiltered reopen 207.07ms,
  40,002-leaf subset reopen 190.19ms, single-leaf reopen 41.76ms. Assertions
  verify exact row order/footer, complete base preservation, no download and
  no Grid/group/financial rebuild on matching state. A saved filter changed
  while away forces rebuilding; clearing filters restores all leaves.
- Ruff and diff checks passed. These are narrow local fixture reopen samples,
  not initial filter latency, full-width memory or final qualification. Cold
  loading, source/edit latency and the remaining P1-P9 obligations stay open.

### Exercise 100 retained-projection view switches (2026-09-20)

- Extended the same real FLOW/supplier navigation test with an opt-in 100
  switch loop and process-memory sampling. Each iteration checks an actual
  FLOW Paint, all 40,003 leaves plus the derived group, supplier filter order,
  zero downloads and zero Grid/group/financial rebuild calls. The existing
  private-edit/group-change/session-loss fences run afterward and pass.
- .codex/v2-flow-retained-projection-100-switch.xml passes functional checks.
  First reopen 230.04ms; 100-switch P95 259.88ms, maximum 324.46ms, two samples
  above 300ms. The unqualified <=300ms requirement is therefore NOT established
  by this run; do not replace it with a P95 requirement.
- Private-memory baseline is after the first reopen, not before loading:
  711,229,440 bytes; sampled peak increase 2.223MiB. Ten-switch checkpoints
  settle around +0.383 to +0.387MiB from switch 10 through 100. Sampling is
  complete. No sustained growth appears in this static navigation sample.
- This is the narrow immutable runtime fixture, without edits inside the
  loop. It does not prove full-width loading <=384MiB or the required mixed
  edit/switch qualification. Product code remains 7fad6ea8; no cold-load gain,
  full Gate, generated docs, production operation or overall completion claim.

### Reuse the verified FLOW display across local view navigation (2026-09-20)

- The real reopen entry discarded both the prepared Grid and its grouped
  display, although the complete immutable snapshot was unchanged. Retain one
  FLOW projection using existing GridRow objects, base references, derived
  metadata and financial binding. Scope/facts/preferences identity, language,
  columns/admin context and grouping/hide state must match before local reuse.
- Admission currently excludes legacy/missing/incomplete stores, active
  filters/sorts/queries, pending or failed edits, retained leaf ACK overlays
  and import flash state. Those paths retain the original rebuild behavior.
  This is a bounded implementation slice, not completion of all P5 scenarios.
- Model data changes/resets and mutation dispatch invalidate the retained
  display. Runtime reconfiguration, FLOW publication clearing and session loss
  also release it. The authority state's existing current-scope/generation
  checks remain in front of publication; no raw/source values, authority
  completion, permission or download rules changed.
- 40,003-leaf immutable FLOW -> supplier -> FLOW entry through actual Paint:
  216.49ms, with one derived group and no download. Assertions prove zero Grid
  preparation, grouping and financial recomputation on this exact reuse path.
  Evidence: .codex/v2-flow-retained-projection-scale.xml; preceding same-entry
  controls were 4453.66ms and 5857.66ms. Narrow synthetic runtime fixture only;
  not full-width/network, continuous-memory or 100-switch qualification.
- Both protocol navigation tests pass, including private cell changes forcing
  authoritative rebuild, grouping changes forcing rebuild, supplier filters
  and invalidation refresh, and session loss prohibiting cached restoration:
  .codex/v2-flow-retained-projection-fences.xml. Fifteen cached/SSE/session/
  confirmation checks and 26 amount ACK/cross-client/root checks pass in
  separate focused runs: .codex/v2-flow-retained-projection-regressions.xml and
  .codex/v2-flow-retained-projection-edit-regressions.xml. Ruff/diff pass.
- Full cold-load <=15s, filtered/edited reopen, overall <=384MiB, 100-switch
  stability and two-independent-client qualification remain open. Final
  generated docs and full Gate are deferred until the complete V2 candidate
  is stable. No production writes, signing or resource deletion.

### Reject flat-style copy shortcut after navigation control (2026-09-20)

- Tested a GridRow deepcopy shortcut for exact scalar-only dict/list/set fields,
  with the existing memo preserving aliases and recursive fallback preserving
  nested values/cycles. Four cloud grouping/isolation checks and fifteen
  filter checks pass (.codex/v2-flow-flat-style-copy-contract.xml and
  .codex/v2-flow-flat-style-copy-filters.xml). No new Ruff findings beyond
  the existing 44 grid_columns modernization findings.
- Candidate 40,003-leaf immutable FLOW navigation: entry-to-paint 4431.05ms,
  Grid build 1907.01ms, grouping 2156.89ms, financial binding 162.64ms:
  .codex/v2-flow-flat-style-copy-reopen.xml. The untouched Grid-build phase
  also improved versus the preceding sample, requiring a current control.
- Restored the original method and ran the same entry: 4453.66ms total,
  Grid build 1734.41ms, grouping 2344.85ms, financial binding 160.23ms:
  .codex/v2-flow-flat-style-copy-control.xml. The 22ms whole-entry difference
  does not establish a useful gain. Both runs preserve complete leaf counts,
  grouping, supplier filter restoration and zero-download revisits.
- Product experiment reverted. Retained only flat-style dictionary/set alias
  isolation assertions in the existing copy contract, alongside prior nested
  overlay and cycle assertions. Do not repeat this shortcut absent new evidence.
  Eliminating whole-table projection creation/rebuild remains necessary; no
  <=300ms, full-width/memory, cold-load or overall V2 acceptance claim.

### Measure actual FLOW navigation reopen with immutable rows (2026-09-20)

- Extended the existing FLOW -> supplier -> FLOW MainWindow entry test with
  opt-in 40,003-row scale and viewport Paint observation. Preserved supplier
  filter/sort restoration, zero-download revisits and invalidation-triggered
  refresh checks. Covers both legacy dictionary rows and current immutable
  FlowRowStore/bucket-root envelopes; no product behavior changed.
- Current immutable-root sample: reopen entry-to-paint 5857.66ms; Grid rebuild
  2455.79ms; financial binding 209.17ms; local display/grouping 2982.27ms.
  Exactly 40,003 leaves plus one derived group are displayed. Evidence:
  .codex/v2-flow-navigation-reopen-root-scale.xml. This is a narrow synthetic
  runtime using the real navigation handler, not full-width/network acceptance.
- Legacy sample: 6999.97ms, Grid rebuild 3932.37ms, grouping 2829.10ms,
  financial binding 33.41ms (.codex/v2-flow-navigation-reopen-scale-final.xml).
  The first added count assertion incorrectly counted the derived group as
  another business row; corrected to verify all leaf rows, preserving grouping.
- Both default-size protocol variants pass, as do Ruff/diff checks:
  .codex/v2-flow-navigation-reopen-contract.xml. The earlier 4.73s manual
  clear/last-known installation measurement is a different entry and cannot
  substitute for this saved-grouping navigation path. <=300ms still fails.
- Next reuse work must cover the mutable grouping projection as well as Grid
  preparation; generation guards or private edit isolation cannot simply be
  removed to reuse cached rows. No cold-load improvement, final Gate,
  generated-symbol changes, production action or overall completion claim.

### Reject scalar-dispatch shortcut in canonical preparation (2026-09-20)

- Tried passing exact str/int/bool/None directly through the existing native
  canonical encoder's mapping/list comprehensions, retaining recursive float,
  complex-value and fallback behavior. This removes per-cell calls but does
  not remove the second prepared row construction.
- 181 bundle/hash contracts pass, including randomized float/Unicode bytes,
  huge integers, invalid values, cycles and standard incremental-root parity:
  .codex/flow-v2-scalar-prepare-contract.xml. Ruff and diff checks pass.
- Full real PG/HTTP/separate-client 40,003-row test also passes:
  .codex/flow-v2-scalar-prepare-scale.xml. Receive 39760.75ms, Grid prepare
  5422.65ms, request-through-paint 46508.19ms, extra private 364.469MiB.
  Bucket index 4765.32ms, normalization 9481.59ms, encoding 7462.20ms.
  Compared with recent retained 47056ms and earlier 44489ms full samples,
  this does not establish an end-to-end improvement or the required target.
- Reverted the two product edits. Do not repeat this scalar-dispatch shortcut
  absent a new mechanism. Retained product identity remains 8b914171; the
  important unresolved issue is repeated complete-row construction across
  scan/normalization/hash/encoding, not recursive call spelling. No new Gate,
  generated docs, production operation or completion claim.

### Revalidate complete-read attribution on 8b914171 (2026-09-20)

- Existing isolated PG/HTTP 40,003-row test passes with profiling restricted to
  read_complete_flow_projection_at_event; evidence:
  .codex/flow-v2-current-read-profile.xml. This is diagnostic, not a new latency
  qualification or improvement. No product edits.
- 16.16 million calls, profiled _flow_detail 6.981s, _row_dict 2.033s,
  _json_value 2.960s and 160,012 JSON loads. These overlapping totals closely
  match the earlier complete-read profile. Event-loop/thread waits also appear
  in this profiler; do not subtract process CPU from stage wall time and label
  the difference SQL execution. No evidence justifies retrying the rejected
  owned-driver conversion or binary-cursor experiments.
- Rechecked the actual retained path: SQL scan accumulates native details,
  normalize_runtime_snapshot replaces them, then separate canonical checksum,
  bucket construction and encoding traversals follow. Approved P4 scan/hash/
  encoding integration is still incomplete; relocation without eliminating
  repeated construction already failed and is not a new solution.
- PLAN 12.4 requires migration/two-client/rollback and business-terminal
  qualification before new-write defaults switch. The source delta opt-in
  cannot be removed merely to close the STATUS checkbox. Keep that ordered
  delivery dependency explicit while performance work continues.

### Cloud filtering: isolate display rows without generic reconstruction (2026-09-20)

- Corrected the measurement boundary: the previous local cost-code statistics
  scan does not run for cloud financial display. The actual cloud header-filter
  path intentionally isolates mutable display rows after selection. Generic
  hierarchy leaf reuse does not eliminate this outer copy.
- Added a 40,003-row opt-in measurement through the cloud MainWindow filter
  handler and observed viewport Paint, with unchanged snapshot/download count
  and a display edit that cannot mutate the base rows. This narrow synthetic
  runtime fixture is not real-network/full-width acceptance.
- Before: entry-to-paint 4344.09ms, header selection/isolation 3692.24ms,
  financial binding 394.95ms (.codex/v2-cloud-filter-entry-scale.xml).
  GridRow now supplies its deepcopy implementation, retaining exact immutable
  scalar metadata while recursively isolating mutable state with the same memo.
  After: 3197.14ms, 2688.62ms and 239.06ms respectively
  (.codex/v2-cloud-filter-row-copy-scale.xml). Still far above 200ms.
- Four focused checks pass, including grouped/hidden rows, original amounts,
  private nested overlays, aliases, cycles and immutable fact sharing:
  .codex/v2-cloud-filter-row-copy-contract.xml. The initial row-identity
  assertion was invalid for this cloud isolation contract and was replaced
  with base-value isolation and zero-download assertions, not relaxed timing.
- Full real PostgreSQL/HTTP/separate-client 40,003-row check passes:
  .codex/flow-v2-grid-row-copy-scale.xml. Receive 39933.28ms, Grid prepare
  6172.10ms, request-through-paint 47056.34ms, extra private memory 364.879MiB.
  No cold-load gain versus the preceding 44488.53ms sample. SQL read 8127ms,
  normalization 8567ms and encoding 7403ms remain major costs; stage timings
  overlap. This sample is not final network/P95/two-client qualification.
- Ruff reports the same 44 pre-existing grid_columns modernization findings
  as HEAD, with no introduced findings; diff check passes. Final generated
  docs and full Gate remain deferred until the full V2 code shape is stable.
  No production, signing, cleanup or completion claim.

### Measure the 40,000-leaf filter through the visible window (2026-09-20)

- Extended the retained leaf-reuse test through the actual MainWindow header
  filter handler, Grid installation, footer update and a verified viewport
  Paint event. Checks all 40,000 displayed leaf object identities, isolated
  group totals, original group preservation and visible footer 50,000.00.
- Final sample .codex/v2-filter-entry-footer-final.xml: entry-through-paint
  553.75ms; controller 531.15ms; hierarchy filter 299.82ms; set_rows 21.99ms;
  footer calculation 96.58ms; footer installation 9.62ms; statistics 100.60ms.
  Earlier same-path samples were 514/522ms, not a latency improvement claim.
- The fixture is the real local window handler with a synthetic narrow-column
  cost-code hierarchy, not full-width authoritative cloud FLOW or network
  acceptance. It proves that installation/paint is not the dominant remaining
  cost in this scenario. Filter/group sums and repeated footer/statistics
  traversal warrant further work; do not remove their distinct money rules.
- The initial added footer assertion incorrectly expected raw_cells although
  the existing local footer publishes display cells; corrected the assertion
  to the actual visible amount. Final test and Ruff pass. No product edits,
  generated-symbol changes, full Gate, production writes or resource cleanup.
  P5 <=200ms and the full V2 objective remain unmet.


### Reuse business leaves during hierarchy filtering (2026-09-20)

- While checking P5 presentation reuse, found that apply_header_state_to_hierarchy
  cloned every selected row and all mutable row fields, although only group
  totals are subsequently rewritten. This contradicted P5 index/reference-only
  filtering and the existing flat-filter behavior.
- Retain the original leaf working rows and their edit overlays. Clone only
  group rows, whose display totals and record counts remain isolated from the
  original authoritative groups. Hierarchy ordering, exact amount identities,
  deduplication and ancestor traversal remain unchanged.
- New 40,000-leaf identity assertion fails on retained code, then passes after
  the fix. Its filter plus split-amount group calculation took 762.12ms before
  and 369.56ms after. The original group stays untouched; its projected total
  is exactly 50,000.00. Evidence: .codex/v2-filter-leaf-copy-before.xml and
  .codex/v2-filter-leaf-reuse.xml. This helper sample excludes installation/
  paint, is not full-width FLOW, and still exceeds the 200ms target.
- Fifteen filter tests pass including real-window hierarchy behavior, ancestor
  order and amount ownership. The separate real-window cloud filter/card/fixed
  authority scope test passes: .codex/v2-filter-authority-reuse.xml. Ruff and
  diff checks pass. No cold-load performance improvement or overall P5 claim.
- Public amounts and filtering semantics are unchanged; this implements the
  approved shared-row contract. Final generated docs/full Gate stay deferred
  until V2 code is stable. No new cache, worktree or production operation.


### Reject cached array-bound layouts after complete FLOW measurement (2026-09-20)

- Tested a direct response to the current encoder profile: per-bundle bounded
  type-layout plans (128 entries) for native arrays, using native item getters
  and string/integer sizing while retaining nested traversal and byte/node caps.
  Every row rechecked actual scalar types. No cap, source field or hash changed.
- 181 bundle protocol tests and 71 transfer tests passed, including comparison
  against the retained bound traversal for type changes, integer extremes,
  non-ASCII/control text, nested immutable values, long fields, circular input
  and cache limits. Evidence: .codex/flow-v2-array-bounds-contract.xml and
  .codex/flow-v2-array-bounds-limits.xml.
- A synthetic 10,000-call probe improved 280ms to 191ms, but the real 40,003-row
  PG/HTTP/independent-client/end/EOF/root/Grid-paint run did not establish a gain:
  complete receipt 38,937.89ms, Grid preparation 5,377.02ms, request through paint
  45,435.15ms, extra private memory 364.895MiB; encoder 7,940.72ms. Evidence:
  .codex/flow-v2-array-bounds-scale.xml. Retained earlier whole sample remains
  44.49s with an approximately 7.51s encoder stage. Single-run differences are
  not statistical proof, but do not justify this added cache and dispatch.
- Reverted both product files and the dedicated experimental test. Retain no
  layout-cache implementation or speedup claim. Do not repeat this attempt
  without new evidence. No generated docs/full Gate or production operations;
  complete V2 acceptance remains open.


### Locate current complete FLOW encoder CPU cost (2026-09-20)

- Reused existing opt-in stage profiling on the current retained code; no
  product edits. The 40,003-row separate PG/HTTP/client completeness test passed
  with end/EOF/root verification. Evidence:
  .codex/flow-v2-current-encoder-profile.xml.
- The profile reports 25.20 million calls. Within the encoder's own call paths,
  small_json_subtree accounts for 9.38s cumulative / 6.10s self across 40,286
  calls, while json.dumps accounts for 1.67s cumulative. Grouped edit bindings
  account for 1.80s cumulative. These are profiled costs, not normal latency or
  additive whole-process timings: event-loop/sampler activity and a sampler
  join appear in the same report. Do not add overlapping stage totals.
- Confirmed registration runs concurrently with encoding and the end frame
  waits for registration success. Its duration is not solely JSON CPU work.
  Registration's authority fences, monotonic head checks and durable row hashes
  remain required; no delivery before registration is proposed.
- Next optimization target is repeated bounded-capacity traversal, preserving
  scalar types, circular handling, large-field streaming and exact byte caps.
  Native JSON serialization substitution alone does not address this hot path.
  Historical multi-row frame experiments already failed to show an end-to-end
  benefit and were not repeated. No new framework, product change, acceptance
  claim, final Gate or production operation in this diagnostic round.


### Reject binary server-cursor experiment after complete FLOW measurement (2026-09-20)

- Checked the retained normalization profile before changing code. Existing
  compact edit bindings/profile sharing are already active; no repeat of prior
  canonical/profile micro-optimizations. The database read stage remains a
  substantial part of complete loading. Current psycopg is 3.3.4 with its binary
  implementation, so this is not an accidental pure-Python driver fallback.
- Experimented only with binary=True on the existing named complete-read
  cursor. SQL, 1,000-row internal fetch batches, repeatable-read transaction,
  exact footer and raw/normalized content checksum paths were unchanged.
- Real 40,003-row PG/HTTP/separate client/end/EOF/root/Grid-paint test passed:
  read 8,573.89ms; normalization 8,939.21ms; full receipt 39,712.97ms;
  Grid preparation 5,550.62ms; request through actual paint 46,256.08ms.
  Evidence: .codex/flow-v2-binary-cursor-scale.xml.
- This does not improve the retained approximately 44.49s whole sample / 7.83s
  read stage. Samples are not a paired statistical claim that binary is slower,
  but provide no reason to retain the change. Reverted the sole product edit;
  do not repeat binary cursor substitution absent new evidence. Current normal
  candidate metrics stay unchanged. No source-delta, P95/network or overall V2
  qualification; no generated-doc/full-Gate or production actions this round.


### Reuse identity-only readiness reads during scalar edits (2026-09-20)

- Scalar preparation already captures the complete protected financial baseline,
  but its subsequent readiness-only check fetched the financial body again.
  Reused the existing include_financial_values=False reader option; retained
  generation identity, input proofs, pending/failed/unsealed checks and the
  complete baseline used for calculation. No locks or authority checks removed.
- Four real PG contracts passed: changed amount, unchanged amount/code version
  deduplication, independent project preservation, stale-baseline rejection and
  ready/pending/failed/unsealed compact/full status parity. The fixture status
  result is 1,670 bytes versus 5,728 bytes with financial values. Evidence:
  .codex/v2-scalar-identity-status-contract.xml.
- Complete existing real Grid-to-PG four-edit path passed with authoritative
  roots, no snapshot reload and no model reset. Transaction bodies were
  370/470/535/511ms; edit-to-authoritative-display 547/613/711/685ms for
  remark/code/vendor/amount. SQL counts remain 116/156/158/156. Evidence:
  .codex/v2-grid-edit-identity-status.xml. No clear end-to-end latency benefit
  versus the prior sample; retain the deterministic body reduction, not a
  timing improvement claim. P95<=200ms is still unproven and these samples fail
  that threshold. This is not target-scale or actual-network qualification.
- Ruff passed. No public behavior/API changes; final generated docs and full
  Gate remain deferred until the complete V2 candidate stabilizes. No production
  mutation, resources deleted or new worktrees.


### Refresh ordinary Grid edit measurements and identify bridged SQL readers (2026-09-20)

- Current real Qt Grid to PostgreSQL path passed all four sequential edits
  (remark, cost code, vendor, amount), authoritative root installation and no
  snapshot reload/model reset. Before new instrumentation, transaction bodies
  were 338/485/481/540ms with 116/156/158/156 statements; SQL execution accounted
  for 312/455/454/512ms. Evidence: .codex/v2-current-grid-edit-phases.xml.
- Extended this existing measurement only: a context variable carries the
  synchronous reader code location through the worker/async SQL bridge. Receipts
  contain module/line/function, statement counts and times, never parameters or
  closure contents. Reader counts must reconcile to the transaction SQL count,
  and the normalized FLOW-image reader must be observed.
- Diagnostic sample .codex/v2-grid-edit-reader-phases.xml: the two before/after
  FLOW-image queries cost 31-51ms; financial publication input readers use ten
  queries and 32-45ms; readiness reads use four queries and 24-26ms. These are
  distinct transaction responsibilities, not evidence that either before/after
  validation may be removed. Project ownership reads also surround different
  dependency/project/record lock boundaries and must not be blindly deduplicated.
- No product optimization or latency improvement claimed. Four fields are not
  a target-scale P95 or two-client/network qualification. Full V2 remains open.
  Final instrumentation assertions passed in the real Qt/PG test:
  `.codex/v2-grid-edit-reader-contract.xml`; Ruff and diff checks passed.
  Tests-only instrumentation needs no generated product symbols; final Gate and
  generated-doc pass stay deferred until the V2 candidate is stable.


### Avoid expanding compact edit routes for dropdown discovery (2026-09-20)

- Grid construction expanded each FlowEditBindings descriptor, including its
  identity/revision/payload, only to read the fixed options_source. The new
  expansion-count assertion failed on retained code in both non-admin route
  cases: `.codex/flow-v2-dropdown-expansion-before.xml`.
- Grid preparation and source candidate-directory rebinding now use one small
  descriptor iterator that reads the shared fixed template for compact routes.
  Expanded/legacy descriptors keep the existing path. Actual editing retains
  complete bindings; no authority descriptor, value or OCC revision changes.
- Four final Qt checks cover zero expansion in both paths, exact semantic
  supplier ID, shared candidate catalogs, preserved old generations, immutable
  bindings, and removal of non-admin raw-amount routes. Ruff passes. Evidence:
  `.codex/flow-v2-dropdown-shared-paths.xml`.
- Full 40,003-row PG/HTTP/separate-client/widget test passes: receive 37,807ms,
  Grid preparation 5,301ms, request-through-paint 44,489ms; extra private memory
  364.934MiB. Compared with retained 5,799ms Grid / 45,053ms whole sample, Grid
  preparation is about half a second lower; other stages vary. Evidence:
  `.codex/flow-v2-dropdown-template-scale.xml`. This remains far above 15 seconds.
  Timing precedes extraction of the same iterator into the shared helper and
  its use by candidate rebinding; final focused paths pass, source timing not
  rerun. No warm-reopen, network/P95, two-client or full-V2 qualification claim.
- Existing mutable GridRow overlays preclude blindly retaining prepared rows
  across edits/navigation; no second row cache was added. Generated docs/full
  Gate remain deferred until final V2 code shape. No production mutation.

### Measure complete-row-count FLOW confirmation through actual paint (2026-09-20)

- Extended the existing real-window confirmation test with opt-in 40,003 rows
  (`COSTFLOW_MEASURE_FLOW_CONFIRMATION=1`) and phase timing. The first sample
  called repaint without explicitly showing the window: its 19ms confirmation
  is not paint evidence. Added visible-window Paint event assertions for both
  phases and repeated once; no assumption that repaint invocation means paint.
- Actual-paint sample: last-known snapshot install 4,733.652ms, same-snapshot
  online confirmation 22.455ms. All 40,003 Grid rows retain their objects and
  confirmation performs zero Grid builds/installs. Evidence:
  `.codex/flow-v2-confirm-grid-scale-painted.xml`; initial diagnostic only:
  `.codex/flow-v2-confirm-grid-scale.xml`.
- This uses the existing test runtime and narrow synthetic FLOW rows. It is
  evidence for eliminating repeated confirmation work, not production network,
  full-width memory, edit/permission transitions, cold loading or <=300ms warm
  reopening. Last-known installation still clearly fails that timing target.
- Four focused visible Qt cases pass, covering content/grouping changes and
  the retained authoritative user-entry paint check. Ruff passed. Evidence:
  `.codex/flow-v2-confirm-grid-painted-contracts.xml`. No further product edits,
  final Gate, generated-doc pass or production changes in this measurement.

### Reuse an installed last-known FLOW on identical online confirmation (2026-09-20)

- The current profile comparison alternative was rejected before product edits:
  a 10,000-row fixture took 109ms through the existing interner versus 160ms
  for bounded canonical keys alone. No full-scale speedup claim or code change.
- Found a separate P5 repeated-work path: an already installed last-known FLOW
  was built/installed again when online verification returned the same snapshot.
  Extended the existing fact-view installation guard to plain FLOW. Reuse still
  requires exact presentation identity, display context, grid, model and row
  object sequence; local grouping/hide-split presentation excludes reuse.
  No new cache or extra retained row collection, no freshness check removed.
- Real-window Qt checks prove identical confirmation performs no Grid build or
  install and retains row objects; changed content installs new authoritative
  values, and local grouping rebuilds. Existing cached revisit and transient
  failure checks also pass. Evidence: `.codex/flow-v2-confirm-grid.xml` and
  `.codex/flow-v2-confirm-grid-final.xml`. Ruff passed. Initial test setup wrongly
  invoked last-known while the same scope was already displayed; corrected to
  clear the old publication first. Hidden-column injection was overwritten by
  normal preference restoration, so the local grouping branch tests a real
  retained presentation change instead.
- This removes duplicate confirmation work; it does not establish <=300ms
  warm reopening, <=15s complete loading, 100-switch memory or two-client
  qualification. Final gen_docs/full Gate remain deferred until the full V2
  code candidate is stable; no production/deployment changes.

### Refresh normalization CPU evidence on retained code (2026-09-20)

- Re-ran the existing isolated 40,003-row PG/HTTP/complete-client fixture with
  only normalize_runtime_snapshot profiling enabled. Correctness passes;
  `.codex/flow-v2-current-normalization-profile.xml` binds bd863b61 product code.
  No product changes. Profile timing is diagnostic, not qualification.
- About 35.0 million calls remain. Profiled normalize-row cumulative 12.411s,
  presentation-row 9.565s, display aliases 3.359s, profile interner 3.243s,
  column packing 3.108s, row authority 2.263s. These overlap and cannot be summed.
  `_same_json_profile` accounts for 2.496s; column scalar generator 1.926s.
- The profile includes unrelated event-loop/thread waits, so neither its grand
  total nor those waits identify normalizer CPU cost. Compared with the older
  September 19 profile, scalar freeze calls are no longer a leading hotspot.
  Do not reuse the old profile to justify another freezing optimization.
- The remaining seam is repeated per-row presentation/profile/column work,
  not evidence of a missing full JSON replacement. Existing parent/identity,
  structural-mirror and source-field checks must remain authoritative.

### Reject native wire-frame encoder after complete measurement (2026-09-20)

- Tested a bounded native JSON frame encoder with finite/scalar/type admission;
  special types, wide integers, oversized text and invalid values retained the
  original streaming/rejection path. Canonical row hashing was unchanged.
  All 182 protocol cases passed, including 1,000 seeded floating-point bitwise
  roundtrips, negative zero, frame chunk bounds, corruption and root checks.
  Evidence: `.codex/flow-v2-native-frame-contract.xml`. Ruff passed.
- Complete 40,003-row sample passed integrity and actual widget painting:
  receive 38,423ms, Grid preparation 6,095ms, request-through-paint 45,545ms,
  extra private memory 365.105MiB. Encoding 7,144ms is comparable to the retained
  7,119ms; the full sample does not improve retained 45,053ms. Evidence:
  `.codex/flow-v2-native-frame-scale.xml`. This is not <=15s qualification.
- Reverted all experimental product and test edits. The earlier small-fixture
  native-frame speedup does not carry through the complete pipeline. Do not
  retry serializer substitution without a new mechanism/evidence. Focus next
  on redundant whole-row construction/traversals rather than another encoder.

### Reject shared canonical-fragment cache (2026-09-20)

- Tested reusing native canonical byte fragments for the existing bounded
  immutable-subtree cache; merging edit templates still used prepared mappings.
  Two canonical parity tests passed, including the seeded float/Unicode corpus,
  expanded bindings and standard incremental-root parity.
- Complete 40,003-row PG/HTTP/separate-client/widget sample passed correctness
  but took 47,313ms through paint, with 40,213ms receive and 5,795ms Grid prepare.
  Server bucket construction took 5,182ms, not better than the retained sample.
  Evidence: `.codex/flow-v2-shared-fragment-contract.xml` and
  `.codex/flow-v2-shared-fragment-scale.xml`. Other stages also varied; no causal
  claim for the full regression. Product change fully reverted to HEAD.
- Do not retry fragment caching without new evidence. Current normalization
  still costs about 9 seconds in this diagnostic sample, followed by about
  8 seconds encoding; complete-loading target remains unmet. No protocol,
  hash, amount, permission or production behavior change retained.

### Recheck current generation-query costs (2026-09-20)

- Ran the existing actual-before/after EXPLAIN diagnostic on e4ef929d:
  `.codex/source-v2-generation-current-plan.xml`, one full-scale correctness
  case passed. This mode adds EXPLAIN inside the timer and is not qualification.
- Both reads return 438 rows and 4,281,240 / 4,214,760 proof bytes. PostgreSQL
  execution is 149.695 / 164.411ms, observed execute 307.087 / 312.594ms,
  fetch/decode 31.615 / 38.739ms. No JIT. Snapshot rows remain limited to the
  current 438 publications; historical expansion has not returned.
- Shared coverage reference extraction costs about 43 / 49ms. The before-read
  seal join also scans repeated organization candidates (about 20ms). These
  are smaller seams, not evidence for removing full proof validation or source
  scope. Financial-only proofs explicitly retain cross-project read scope;
  the existing real-PG contract requires that metadata. No product change made.
- These findings rule out treating this query alone as the missing performance
  solution. Continue with the larger complete-FLOW CPU path; do not repeat the
  already-fixed historical expansion or remove either state boundary check.

### Linux source runtime diagnostic (2026-09-20)

- Ran the existing complete source-scale fixture using current repository code
  mounted read-only in an ephemeral Linux Python 3.13.15 container, with current
  business_api requirements and pytest 8.4.2 installed inside that container.
  Base image was the existing `costflow-business-api:234-c2f889cb-20260911`;
  it is not a current release artifact. Code under test was f23d255c (product
  unchanged from 42a63175), not the image's old application copy.
- Same host and local shadow PostgreSQL, direct Docker bridge connection,
  25,208 inputs, 200 changed rows, 12 affected and all 438 enabled projects.
  Correctness passed: commit 1,829ms, through financial publication 5,757ms,
  verified FLOW candidate 5,905ms. Finalization 1,663ms, context 981ms, project
  handler 1,019ms. Evidence: `.codex/source-v2-linux-runtime-scale.xml`.
- Still exceeds 5 seconds. Runtime, interpreter and connection route differ
  together; this is not a controlled single-variable attribution, product
  speedup, Windows client timing, GUI terminal or production qualification.
  No hardware expansion or disabled projects. The --rm container exited and
  is absent from running containers; no image built or production changed.

### Reject vendor coverage grouping experiment (2026-09-20)

- Replaced DISTINCT ON temporarily with grouped maximum leaf revision. The
  full source fixture preserved correctness but took 7,249ms, including 320ms
  coverage SQL, versus the retained 6,358ms sample. Other phases also varied;
  this does not establish causality, but shows no end-to-end benefit. Reverted
  the product SQL. Evidence: `.codex/source-v2-vendor-group-scale.xml`.
- The focused vendor tests exposed an obsolete global revision-stamp assertion.
  The same two failures reproduced with the original SQL before changing tests
  (`.codex/source-v2-vendor-original-control.xml`). The replacement assertion
  binds changed rows to the new output and requires unchanged peer rows,
  including xmin, to remain exact. Stale-revision rejection remains checked.
- Added real PostgreSQL coverage for one source identity spanning projects:
  coverage must use its latest leaf, ignore non-leaf/deleted inputs, and retain
  the organization identity count even for record-scoped freshness checks.
  All three cases pass on restored product SQL:
  `.codex/source-v2-vendor-retained-contracts.xml`. No speedup claimed.

### Refresh source FLOW rollups only for affected projects (2026-09-20)

- Added opt-in phase timing to the existing source-scale test. Baseline verified
  candidate 6,756ms: source commit 1,813ms, finalization 1,942ms, of which context
  building took 1,172ms. All five completion checks totalled about 104ms. This
  identifies context work, not polling/completion updates, as the larger seam.
  The first diagnostic run failed on a misplaced hook; after terminal failure
  the corrected original-module hook ran successfully. Evidence:
  `.codex/source-v2-publication-stage.xml` (successful rerun).
- Source row changes now retain project identities from every before/current
  leaf of the affected source records, including unchanged sibling images.
  The context builder reads complete rollup groups for only those projects and
  replaces them in the admitted prior directory. Other projects retain their
  exact summaries. Deletions remove absent groups; project moves include both
  old and new groups. Database collation orders the final small directory.
  Missing old image identity or missing prior rollups uses the full scoped read.
- Existing source/head/dependency admission, financial generation and source
  coverage checks, exact footer calculation and atomic root/outbox writes remain.
  No permission, amount, OCC, idempotency or project enablement rule changed.
- Full 25,208-input/200-change/12-project/438-enabled PG run passed. Only the 12
  affected projects were requested by the rollup query; a separate full aggregate
  after the business timer matched the entire client summary. All 426 peer heads
  and proofs and 25,008 unchanged client row objects were preserved.
  Commit 1,695ms, through financial/finalization 6,201ms, verified FLOW candidate
  **6,358ms**. Context 1,040ms, finalization 1,772ms. This sample improves on the
  same-turn baseline but still fails 5s and does not include actual GUI display.
  Evidence: `.codex/source-v2-scoped-rollup-scale.xml`.
- Focused real PostgreSQL source paths for Speed/Payment passed; a separate
  PostgreSQL case checks A-to-B movement, deletion of the unassigned source and
  exact C retention against full aggregation. Four identity cases distinguish
  missing from empty identity and include unchanged siblings. Final compatibility
  fallback was added after the full timing and rechecked with focused paths.
  Evidence: `.codex/source-v2-scoped-rollup-boundaries.xml`,
  `.codex/source-v2-scoped-rollup-identity.xml`, `.codex/source-v2-scoped-rollup-final.xml`.
- Ruff passes. Operating documentation and current STATUS updated; no final
  generated-doc pass, full Gate or production mutation. P1–P5 qualification and
  P6–P9 remain open; this is a retained scope/performance improvement, not completion.

### Reject direct column lookup as an end-to-end optimization (2026-09-20)

- On `285b5bab`, tested avoiding `dict(FlowColumnValues)` inside the ordered
  33-field checksum. The immutable vector was read directly; other mappings
  retained their existing snapshot-copy behavior. No checksum was removed.
- Five targeted cases proved unchanged canonical bytes for precise source
  amounts, negative zero, a small float and a large integer, without iterating
  the full column vector. Changed raw payee still changed the checksum. Two
  allocation/contract identity checks passed; Ruff passed.
- Full 40,003-row PG/HTTP/client/Grid validation passed. Checksum time fell from
  2,798ms in the preceding restored control to 2,585ms, but continuous request
  through paint was **48,052ms**, compared with control **45,053ms**. Receive
  41,226ms, Grid preparation 5,865ms, extra private memory 364.770MiB. Other
  unmodified stages varied too; this is not proof of a causal 3s regression,
  but it does not demonstrate the required whole-chain benefit.
- Reverted both task-owned code and accompanying experimental tests. Do not
  repeat this small lookup rewrite without new evidence. Retained normal
  baseline remains the prior restored control, not this rejected experiment.
  Evidence: `.codex/flow-v2-column-checksum-focused.xml`,
  `.codex/flow-v2-column-checksum-attribution.xml`,
  `.codex/flow-v2-column-checksum-widget.xml`.
- Consolidated STATUS into implemented/verified/not-qualified/not-implemented
  categories and one current measurement table; removed stale percentages and
  superseded handoff timings from that current assessment. Historical evidence
  remains here and in Git. This retained delta is documentation only; no
  production change, generated-document run or full Gate. Goal remains active.

### Reject scalar-loop profile comparison after a full terminal check (2026-09-20)

- On `3697059b`, investigated the existing server profile attribution of
  1.32 million recursive strict-profile comparisons. Tried comparing native
  scalar children in the containing loop while preserving exact types,
  signed-zero distinctions and recursive container checks.
- 181 protocol tests passed, then the complete 40,003-row PG/HTTP/client/Grid
  path passed integrity but took 54,415ms through paint. Unmodified stages also
  slowed, so this single run cannot assign all regression to the experiment.
  Evidence: `.codex/flow-v2-profile-scalar-contract.xml` and
  `.codex/flow-v2-profile-scalar-widget.xml`.
- Reverted only that task-owned source edit and reran the same full scenario.
  Restored candidate: receive 38,267ms, Grid preparation 5,799ms, continuous
  request through paint **45,053ms**, extra client private **364.781MiB**.
  Server normalization 8,155ms, ordered 33-field checksum 2,798ms, root-index
  build 4,906ms, encoding 7,119ms (registration overlaps encoding).
  Evidence: `.codex/flow-v2-profile-restored-control.xml`.
- No product change retained and no repeat of this comparison rewrite without
  new evidence. The 15s requirement remains failed; the local memory sample
  does not prove sustained operations, real-network P95 or two-client behavior.
  Source remains 6.76s from the prior independent measurement. P6–P9 unchanged.
- Next concrete seam: `_canonical_flow_row_bytes` copies the complete shared
  column mapping before reading its 33-field surface. Investigate direct reads
  of immutable columns while retaining source/raw and canonical-byte checks;
  do not remove the normalization integrity check to save time.
  Documentation-only retained delta; final generation/Gate remain pending.

### Recheck current client CPU before changing the hash contract (2026-09-20)

- On `213ce7f1`, the full 40,003-row v6 PG/HTTP/client integrity path passed
  with decoding-only profiling. The profiler still records sampler/thread waits;
  those inclusive times are not latency measurements. Function counts identify
  6,840,058 calls to canonical `_prepare`, versus 40,006 JSON parses. Recursive
  canonical preparation dominates this client CPU sample; JSON parsing alone
  is not the main target. Evidence: `.codex/flow-v2-client-current-cpu.xml`.
- Added an opt-in diagnostic to the existing separate-process measurement,
  `COSTFLOW_PROFILE_FLOW_HASH_ENCODER=1`. After complete validation it compares
  5,000 received rows with the current encoder and native sorted encoding,
  alternating order across six runs and hashing both bodies. It checks decoded
  field/value equivalence and records canonical-byte differences. It cannot run
  together with Grid timing; it is explicitly not qualification evidence.
- Real fixture-row medians: current 674.14ms, native 467.76ms, about 31% lower;
  all 5,000 sample byte strings happened to match. This does not prove the
  complete float/Unicode/large-integer contract. Earlier narrow-row probing
  showed no gain, while synthetic 90-field rows overstated the gain at 54%.
  Evidence: `.codex/flow-v2-hash-encoder-probe.xml`; full integrity passed again.
- No product hash/schema change retained: a general native encoder would need
  an explicit algorithm version under plan §8.2, and this isolated gain is not
  enough to justify that migration or to meet 15s. Continue with server
  normalization/construction costs rather than treating this probe as a fix.
  Latest uninstrumented cold/source results remain 44.70s/6.76s. P6–P9 remain
  pending. Test/diagnostic-only change; no generated API documentation or full
  Gate yet. Ruff and diff checks pass; no production operations.

### Prepare the cold FLOW Grid on the existing worker (2026-09-20)

- Diagnosis: FLOW was excluded from the existing worker preparation hook, and
  `_prepare_cloud_grid` rejected snapshots without a project-facts manifest.
  Its approximately 5.6-second full-scale preparation therefore ran on the UI
  thread after reception. This is a responsiveness defect, not the whole 44.70s
  cold-load bottleneck.
- FLOW now uses that same worker and captured presentation context. A context
  change during preparation skips synchronous cached restoration on retry;
  the new worker prepares the replacement. Generation/scope/context fences,
  cancellation and visible error handling remain active.
- Real Qt tests block preparation while a UI timer still fires; verify actual
  authoritative row installation, context replacement, cancellation and visible
  failure. All row builds in those paths are asserted off the UI thread.
  Four FLOW scenarios plus four existing facts/context scenarios passed.
  Three workbook-entry and nine focused complete-FLOW/revisit checks passed in
  separate processes. Evidence: `.codex/flow-v2-worker-grid.xml`,
  `.codex/flow-v2-worker-workbook.xml`, `.codex/flow-v2-worker-authority.xml`.
- No new full-scale latency or memory claim: total preparation work is retained.
  Warm revisits may still rebuild synchronously; 300ms/100-switch qualification
  remains open. Latest cold 44.70s and source 6.76s are still over target.
  Final generated docs/Gate and P6–P9 remain pending; no production mutation.

### Transmit mirrored FLOW structure once with v6 row masks (2026-09-20)

- P4 still sent structural values twice, in top-level row fields and the value
  array. The same `flow_bundle.v1` now supports negotiated row encoding v6:
  a bounded integer mask references the fixed structural-field allowlist.
  Only identical source objects are aliased; distinct/missing values remain
  explicit. The decoder restores aliases after shared profiles, checks mask
  type/range/targets and verifies the unchanged complete roots. No raw amount,
  authority route or scope semantics change; v3/v4/v5 remain available.
- The first index-list prototype passed but increased decoded bytes to
  38,293,048 and had no time benefit (44,730.87 ms); it was replaced by the
  mask, not retained as an extra protocol variant. Superseded evidence:
  `.codex/flow-v2-mirrored-widget.xml`.
- Mask sample: 40,003 rows/end/root + actual Grid pass; receive 38,161.29 ms,
  Grid preparation 5,627.49 ms, install/paint 273.79 ms, continuous terminal
  44,695.51 ms. Extra private memory 365.316 MiB versus 374.754 MiB on the
  preceding v5 candidate; decoded body 36,892,943 versus 37,710,752 bytes.
  `.codex/flow-v2-mirrored-mask-widget.xml`. Time is effectively unchanged;
  this is structural/memory progress, not a 15-second qualification.
- The desktop factory now selects v6. Full bundle contracts: 181 passed,
  including exact root/values, immutable aliases, divergent/missing values,
  corrupted references with repaired frame digests, factory streaming and
  retry negotiation. Three real-PG small paths cover v3-v6 and the shipped
  factory; five focused runtime/cache/factory cases pass. Evidence:
  `.codex/flow-v2-mirrored-final-contracts.xml`,
  `.codex/flow-v2-mirrored-factory-pg.xml`, `.codex/flow-v2-mirrored-runtime.xml`.
  Fixed allowlist/client-factory wiring followed the large measurement without
  changing its explicit-v6 data path; focused checks use final wiring.
- Deploy the matching server before distributing the new client. No deployment
  occurred here. Generated docs/full Gate remain reserved for final stable
  shape. P1-P5 timing, sustained-memory/P95, P6/P7 and P8/P9 remain incomplete.

### Overlap complete-body encoding with fenced index registration (2026-09-20)

- The previous candidate waited for PostgreSQL index registration before
  starting body encoding. Registration of the already-built immutable candidate
  now overlaps the existing encoder worker. A `before_end` barrier awaits its
  success before any completion frame is emitted; failed registration cannot
  activate a client candidate. Encoding failure joins/cancels registration.
  The protocol, row values, root algorithm, locks and publication checks remain.
- New protocol checks prove all row frames precede the registration barrier,
  success completes normally, and failure leaves an incomplete rejected body.
  Actual PostgreSQL small legacy/root/profile paths pass; root paths require
  encoding to start before registration is allowed to finish. Four scope/schema
  cases also preserve concurrent-input rejection and now inject encoding failure
  to prove the pending registration task is reaped and cache stays empty.
- Focused evidence: 239 protocol/transfer checks, 7 cache checks, 3 real-PG small
  paths and 4 real-PG fencing/failure paths pass; Ruff/diff checks pass.
  `.codex/flow-v2-overlap-protocol.xml`, `flow-v2-overlap-cache.xml`,
  `flow-v2-overlap-small.xml`, `flow-v2-overlap-fencing.xml` under `.codex/`.
- Full separate-process PG/HTTP/client end/root + real Grid check passes for
  40,003 rows: receive 37,773.21 ms, Grid preparation 5,674.50 ms, install/paint
  497.76 ms, continuous request-to-paint 44,694.91 ms; extra client private
  memory 374.754 MiB. Evidence: `.codex/flow-v2-overlap-widget.xml`.
  Registration 3,775.14 ms overlaps encoding 6,867.67 ms: these stage times
  must not be added. Earlier construction was 21,757.03 ms. Prior retained
  terminal sample was 45,531.17 ms; both remain far above 15 seconds.
- A preliminary inline-scalar canonical-hash experiment was rejected before
  full-scale measurement: fair alternating 10,000-row streaming-hash medians
  1,042.48 / 1,008.86 ms showed only about 3 percent benefit. All its code was
  reverted; do not confuse it with this retained pipeline change.
- Updated operating documentation; final generated docs/Gate remain deferred
  to stable final shape. No production, migration, signing or cleanup work.
  P1-P5 targets, P6/P7 and P8/P9 qualification remain incomplete.

### Bound compact scalar arrays without per-cell stack dispatch (2026-09-20)

- The measured encoder hotspot now counts native scalar array cells directly
  in the existing conservative size probe. Nested objects and subclasses keep
  the original traversal; node/byte limits, oversized-string streaming and
  rejection rules remain. This is not a new encoder or protocol.
- Same-process alternating 20,000-frame probes (five rounds, normalized FLOW
  row shape) gave median 1,333.24 ms before / 1,192.81 ms after. This isolates
  a modest probe improvement; it is not a full-scale acceptance result.
- Final focused transfer/bundle checks: 237 passed; Ruff passed. Existing exact
  byte, oversized text, escaping, subclass, nonfinite and resource-boundary
  contracts cover this implementation. Evidence:
  `.codex/flow-v2-scalar-bound-focused.xml`.
- Complete separate PostgreSQL/HTTP/client 40,003-row end/root check and actual
  Grid terminal passed: receive 38,363.95 ms, Grid preparation 6,108.05 ms,
  install/paint 429.31 ms, continuous request-to-paint 45,531.17 ms; extra
  private memory 375.516 MiB. Encoder 6,313.30 ms; complete runtime construction
  20,436.87 ms. `.codex/flow-v2-scalar-bound-widget.xml`.
- Prior retained full sample was 48,958.51 ms. Other stages also varied; do not
  attribute the entire difference to this small change. The full FLOW 15-second
  target still fails, and sustained-memory/P95/network qualification is absent.
- No public behavior, data model or protocol change. Final generated docs and
  full Gate remain deferred until the final candidate; no production writes.
  Source-delta 5 seconds, leaf-edit P95, and P6-P9 remain open.

### Actual normalization and encoder CPU profile (2026-09-20)

- Retained candidate `4bbf908a` passed the separate-process 40,003-row real
  PostgreSQL/HTTP end/root test with CPU profiles on the two selected stages.
  `.codex/flow-v2-normalize-encode-cpu-profile.xml` is diagnostic evidence only;
  instrumentation overhead and sampled event-loop/wait functions prohibit
  using its wall times as qualification or adding overlapping cumulative times.
- Within encoder calls, `small_json_subtree` consumed 10.33 profiled seconds,
  versus 1.69 for JSON encoding. The repeated conservative byte-size walk is
  the largest actionable encoder cost, ahead of edit grouping (1.68) and
  binding extraction (1.32). Its bounded-allocation guarantee must remain.
- Actual normalized rows still spend most CPU in `_normalize_row` (12.65 s),
  including presentation (9.74), with interning (3.32) and packing (3.20) as
  additional work. These are cumulative profiled call costs, not elapsed
  production estimates. Moving those calls into the scan did not eliminate them.
- No product mutation accompanies this diagnostic. Next implementation must
  reduce repeated traversal while preserving oversized-text fallback, exact
  row bytes, raw values and full checks; no reduced-data or first-screen metric.

### Reject scan-only normalization relocation (2026-09-19)

- Tested the original normalizer inside bounded 1,000-row complete SQL scan
  batches, sharing its existing profiles, edit templates and column layouts.
  Final validation and canonical content checks remained enabled. Focused
  batching/parity checks passed; legacy/root/profile real PostgreSQL small
  bundle paths passed (`.codex/flow-v2-scan-normalization-small.xml`).
- Full 40,003-row end/root validation and real Grid terminal passed, but the
  request-to-paint measurement was 48,553.61 ms (receive 41,515.93 ms, Grid
  preparation 5,877.23 ms, paint 521.19 ms). Extra client private memory was
  375.457 MiB. This does not demonstrate improvement over the retained
  48,958.51 ms sample and does not qualify the 15-second target.
- Combined scan/normalization was 15,409.42 ms; remaining validation 975.08 ms,
  canonical business checksum 2,827.84 ms, bucket construction 5,551.69 ms,
  registration 2,481.53 ms, encoding 7,061.26 ms. Total runtime construction
  remained 21,457.96 ms. Merely relocating normalization did not remove work.
  Evidence: `.codex/flow-v2-scan-normalization-widget.xml` (stage instrumentation).
- Reverted all five experimental source/test files exactly to HEAD. No new
  normalized-reader API or pre-normalized trust path is retained. P4's actual
  shared scan/hash/encoding integration remains incomplete; the next work must
  eliminate repeated computation, not just rename stage ownership.
- No final Gate, documentation generation, production mutation or cleanup.
  P1-P5 performance and P6-P9 remain incomplete; the persistent goal is active.

### Reject owned-driver conversion branch; return to P4 scan contract (2026-09-19)

- Tried in-place SQL-type conversion only for dictionaries owned by a named
  psycopg cursor, retaining copies for external query runners; parsed contract
  IDs once per detail. Seven focused checks passed, including real PostgreSQL
  JSON-shaped raw source text and scalar/type preservation.
- Full 40,003-row sample passes completeness, but does not establish the
  proposed read-stage benefit: read 8,200.08 ms / CPU 3,828.13 ms versus prior
  7,582.51 ms / CPU 3,578.13 ms. Continuous real-Grid terminal 48,496.14 ms,
  extra private memory 375.574 MiB. The small total difference versus 48.96 s
  is not sufficient evidence for retaining the extra ownership branch.
  Evidence: `.codex/flow-v2-owned-driver-contracts.xml` and
  `.codex/flow-v2-owned-driver-widget.xml`.
- Reverted both experimental files to the retained candidate. No new driver
  ownership parameter or parse shortcut remains. Do not repeat without new
  evidence. Current accepted implementation/timing remains `1b2a5547` /
  48.96 s, and all V2 completion gaps remain open.
- Re-read approved P4 §7.1: the same consistent scan must perform count, row
  hashing and compact encoding. Current code streams SQL into native details,
  then normalizes the whole collection, verifies canonical rows, builds buckets,
  registers and encodes in serial stages. Reusing the input list saves memory
  but has not fulfilled that full pipeline requirement or the 15 s terminal.
  Subsequent work must address these stages together using existing builders,
  not add a parallel cache framework or continue isolated scalar micro-tuning.

### Reject client hash/receive overlap after full-scale measurement (2026-09-19)

- Tested fusing immutable-row storage and hashing into response consumption,
  rather than hashing after the last frame. A red-capable chunked-wire test
  proved the old ordering; the experiment preserved end/EOF/root checks and
  passed 168 bundle cases plus 24 cache/malformed-context cases.
- Nevertheless the independent PG/HTTP/client/real-Grid sample regressed:
  40,003 rows, receipt 45,537.57 ms, Grid 5,677.26 ms, paint 577.27 ms,
  continuous terminal **52,727.20 ms**, extra private memory 375.520 MiB.
  Client CPU rose from 9,890.63 to 11,671.88 ms; measured transfer waiting
  increased from 32,225.43 to 33,881.19 ms. Therefore earlier hash execution
  does not establish a latency benefit in this retained pipeline.
- Reverted all experimental product/test edits back to `1b2a5547`; no new
  parser, preverified-index bypass or alternate row-store path remains.
  Evidence: `.codex/flow-v2-streaming-hash-widget.xml`,
  `.codex/flow-v2-streaming-hash-contracts.xml`, and
  `.codex/flow-v2-streaming-hash-cache-contracts.xml`. Do not repeat this
  overlap attempt without new evidence. Latest retained performance remains
  48.96 seconds / 375.539 MiB, still not full V2 acceptance.
- A separate in-memory fused size-check/native-frame encoder probe improved
  only a small fixture by about 17%; no implementation was retained. The
  dominant pre-transfer normalization/read work remains the next target.
- Profiled the retained complete read separately:
  `.codex/flow-v2-complete-read-cpu-profile.xml` passes full completeness and
  exposes 16.16 million calls. Under profiling, `_flow_detail` costs 6.80 s,
  `_row_dict` 2.00 s and `_json_value` 2.82 s (overlapping totals), including
  160,012 JSON loads. Those profiled times are diagnosis, not acceptance timing.
  The next implementation should target repeated conversion of driver-native
  structured cells and native-to-presentation rows, with raw text semantics
  retained and another complete-terminal measurement before claiming gain.

### Preserve canonical bytes with native complete-row encoding (2026-09-19)

- A new complete-row hash profile identifies 6.62 seconds in hashing, including
  5.82 seconds in JSON dumps versus 0.54 seconds expanding edit descriptors.
  Evidence: `.codex/flow-v2-bucket-cpu-profile.xml`. This supports replacing
  the encoding work rather than retrying rejected descriptor-fragment stitching.
- Complete bucket construction now uses `CanonicalJsonEncoder` in the existing
  bounded JSON module. It prepares the exact expanded data for pinned orjson
  3.12.0, retains Python's float bytes through fragments, and falls back to the
  original encoder for unsupported values. At most 256 immutable subtrees are
  retained per construction. Standard incremental hashes, schema, signatures,
  full-content checks and all row values remain unchanged.
- Both desktop/API requirements pin the dependency. Checked upstream semantics:
  [orjson serialization documentation](https://github.com/ijl/orjson#serialize).
  The native wheel is installed locally; the initial isolated probe remains in
  `.codex/orjson-probe`. No production installation or package build occurred.
- Final bundle contracts: 167 passed, including 1,000 seeded numeric/Unicode
  samples, negative zero/exponents, large integers, invalid/circular values,
  compact bindings, standard-incremental root parity and missing-native fallback.
  Cache contracts: 20 passed, including protected block readback, delta writes,
  failed-transaction preservation and unbound-root rejection. Ruff passes.
  Evidence: `.codex/flow-v2-native-json-final-contracts.xml` and
  `.codex/flow-v2-native-json-cache-contracts.xml`.
- A final guard sends unknown container subclasses to the standard encoder,
  including a custom mapping that emits duplicate JSON keys; two focused
  parity cases pass (`.codex/flow-v2-native-json-subclass-contracts.xml`). The
  full timing below precedes that guard and covers the unchanged native types.
- Diagnostic full sample: 40,003 verified rows, hash stage 4,837.27 ms,
  request-through-real-paint 47,677.32 ms, extra client private memory
  375.6875 MiB (`.codex/flow-v2-native-json-widget.xml`). Final normal-install
  sample: receipt 41,988.86 ms, Grid 5,992.12 ms, install/paint 300.53 ms,
  continuous terminal **48,958.51 ms**, extra private memory **375.539 MiB**
  (`.codex/flow-v2-native-json-installed-widget.xml`). Both verify complete
  rows/end/root. Compared with prior 51,272.45 ms there is useful improvement,
  but samples vary and are not P95 or real-network qualification.
- Still far above 15 seconds. Normalization, other content checks, SQL reads and
  encoding remain substantial. P6/P7 and final P8/P9 requirements remain open;
  no final generated docs, full Gate, packaging, migration or release claim.

### Reuse source coverage scans without weakening completeness (2026-09-19)

- The measured largest source-delta SQL repeated active-source and leaf scans
  for counts, missing/extra records, stale batches and current vendor identities.
  It now materializes active source keys once and aggregates leaves per record
  once. Full joins retain separate missing/extra checks; any stale sibling is
  rejected even when another sibling has a newer current output revision.
  Manifest-scoped totals and organization-wide active vendor identities retain
  their original boundaries. No new storage, protocol or delayed authority.
- Real PostgreSQL eager/deferred delete/restore paths verify missing and orphan
  fingerprints, missing/orphan leaves, stale single leaves, stale older siblings,
  valid multiple leaves and proven-empty sources. The first sibling fixture
  attempted to insert a generated column and was corrected to explicit input
  columns; that failed fixture run is not accepted evidence.
- Final focused run: six cases passed, including both real PostgreSQL modes
  and provider contracts (`.codex/flow-v2-coverage-final-contracts.xml`).
  Ruff and diff checks pass. Status/progress documentation records this change;
  public behavior is unchanged, so no additional narrative contract change.
- The existing 25,208-source/200-change/12-project/438-active-project full-chain
  sample passes: source commit 1,629.71 ms, financial terminal 6,480.67 ms,
  verified FLOW candidate **6,761.52 ms**, versus previous 7,227.99 ms. Source
  coverage SQL falls from 702.59 to 319.42 ms. Exact 12 changed publications,
  426 unchanged peers and 25,008 retained client row identities still pass.
  Evidence: `.codex/source-v2-coverage-shared-scan.xml`.
- Still over 5 seconds, and this is not Qt repaint/two-client/network acceptance.
  The next largest SQL is now the two financial generation reads (565.36 ms);
  complete FLOW normalization/hash/encoding remains the larger time deficit.
  Full V2 remains incomplete. No final Gate, generated docs or production work.

### Retain immutable Grid field revisions and refresh full-chain evidence (2026-09-19)

- Grid metadata was copying the already-frozen field revision dictionary for
  every row. It now retains that immutable dictionary; the existing ACK path
  explicitly copies it before rebasing an edited row. Empty deletion sets in
  raw overlays are shared until a deletion needs private state.
- Overlay/field-set contracts: 3 passed. Eight focused real-window cases passed,
  including retained revision identity, immutable protection, consecutive ACKs,
  field-specific revision rebasing and packed-row filtering. Ruff/diff checks
  pass. Evidence: `.codex/flow-v2-shared-revisions-contracts.xml` and
  `.codex/flow-v2-shared-revisions-ui.xml`.
- Independent PG/HTTP/client/real-Grid sample retains 40,003 rows and passes
  complete/root verification: receipt 42,993.83 ms, preparation 6,354.73 ms,
  widget install/paint 606.41 ms, continuous request-through-paint 51,272.45 ms.
  Extra client private memory is **375.625 MiB** (previous widget sample:
  401.96 MiB). Evidence: `.codex/flow-v2-shared-revisions-widget.xml`.
  This single sample clears the memory ceiling, not the time threshold or the
  repeated edit/switch, P95 and real-network qualification requirements.
- Refreshed 25,208-source/200-change/12-project/438-active-project scenario:
  source commit 1,833.99 ms, financial terminal 7,051.35 ms, verified FLOW
  candidate 7,227.99 ms. Exactly 12 heads/proofs change; 426 peers and 25,008
  client row objects stay unchanged. 449 SQL executions include test probes.
  Source coverage remains the largest SQL at 702.59 ms, followed by two
  generation queries totaling 548.46 ms. Supplier optimization did not produce
  a new full-chain speed gain. Evidence: `.codex/source-v2-resume-full-chain.xml`.
  That candidate is still not actual Qt display or two-client SSE qualification.
- No production changes, final Gate, generated-doc pass or release. Full V2
  remains active; next work targets repeated source/leaf coverage scans.

### Resume V2: bound Grid display storage and share field profiles (2026-09-19)

- Took over the primary checkout at `5b68f9999d1d6fa826ac9b21e8072fa830831d17`,
  tree `7e065cde678b9be762c43779fab621c66d5f39b4`; origin matched. The old task
  was idle with completed turns, and there were no Python/pytest/CostFlow child
  processes. Tracked files were clean; `.codex/` and `.costflow-release/` remain.
- Refreshed the existing separate-process PostgreSQL/HTTP/client measurement:
  40,003 verified rows, 45,869.87 ms receipt, 8,060.68 ms Grid preparation,
  54,764.08 ms through preparation, 455.75 MiB extra client private memory.
  Evidence: `.codex/flow-v2-resume-baseline-pg.xml`. An earlier invocation was
  skipped because the new window lacked the disposable database environment;
  that skip is not verification. Reused the existing loopback shadow container.
- Rejected and removed canonical-JSON fragment stitching: two 10,000-row
  alternating probes were slower (about 792-808 vs 625-685 ms; revised version
  775-778 vs 658-676 ms). Canonical parity passed, but no performance gain.
  Do not repeat that approach without new evidence. No hash/protocol change remains.
- FLOW Grid now formats visible values on demand over the verified columns,
  using a per-prepared-table LRU capped at 4,096 cells. Aliases, raw source
  values, attachment URLs, private drafts and full mapping/export enumeration
  are retained. Field permission sets share immutable profiles and detach on
  row-local changes. Filtering copies mutable mapping/set overlays, preserving
  the base rows. This changes presentation allocation, not server permissions.
- Lazy text alone was insufficient: 7,745.35 ms preparation, 59,038.41 ms through
  preparation and 458.31 MiB extra client private memory
  (`.codex/flow-v2-lazy-grid-full.xml`). After sharing field profiles and empty
  containers, the complete run measured 45,401.07 ms receipt, 6,296.75 ms Grid,
  52,419.46 ms through preparation and 392.96 MiB extra client private memory.
  Grid growth is 152.39 MiB; server growth is 201.71 MiB. Evidence:
  `.codex/flow-v2-grid-shared-profiles-full.xml`. All 40,003 rows/end/root checks
  pass. **Still over both time and client memory limits; widget install/paint
  is excluded from those figures.** This is a measured P5 improvement only.
- Extended the same isolated-client diagnostic with opt-in real Grid install
  and repaint measurement (`COSTFLOW_MEASURE_FLOW_WIDGET=1`), retaining the
  continuous request timer and separate memory sample; no parallel runner.
- Final focused contracts/download/filter checks: 185 passed; real-window FLOW
  focused checks: 17 passed, including packed-value filtering/sorting, language,
  draft isolation, permissions and attachment export; separate Grid export module:
  13 passed. Evidence: `.codex/flow-v2-grid-final-contracts.xml`,
  `.codex/flow-v2-grid-final-ui.xml`, `.codex/flow-v2-grid-final-export.xml`.
  Ruff on touched modules and diff whitespace checks pass (the pre-existing
  annotation debt in grid_columns.py remains outside this slice).
  Actual widget run (`.codex/flow-v2-grid-widget-full.xml`) verifies 40,003 model
  rows after show/repaint: 43,138.20 ms receipt, 6,427.89 ms preparation,
  298.77 ms widget install/paint, 50,593.53 ms continuous request-through-paint,
  401.96 MiB extra client private memory. The single local fixture run is not
  P95 or real-user-network qualification; both limits remain unmet.
  No final Gate, generated-doc pass, production
  mutation, signing, deployment or cleanup. P1-P5 qualification and P6-P9 remain
  required; the complete V2 goal stays active.

### Share verified raw FLOW values with Grid cells (2026-09-19)

- The previous Grid preparation still retained one dictionary containing every
  raw field per row. `FlowCellOverlay` now shares the immutable column vector
  with the verified row store and holds only private presentation/candidate/draft
  changes. Deletion and restoration operate on the overlay; deepcopy retains
  verified facts and isolates mutable markers. Legacy dictionary rows and other
  views keep their existing behavior. The server candidate binder is unchanged
  unless the desktop explicitly requests retained FLOW values.
- Added direct lookup/containment to column vectors and overlays, preserving
  first-position, missing, null and deleted-key semantics. Raw-cell consumers for
  language refresh and selection restoration accept the presentation mapping.
  No protocol, canonical-hash, cache or financial algorithm changes.
- 213 bundle/candidate/download/export checks passed before the direct-lookup
  optimization (`.codex/flow-grid-overlay-consumers.xml`). Seventeen real-window
  checks pass afterward, including local filtering, language, attachment URL,
  shared-base isolation and real Grid export with the original hyperlink
  (`.codex/flow-grid-overlay-final-ui.xml`). Mutable overlay operations have
  focused contract coverage in the existing bundle tests.
- Initial complete 40,003-row measurement reduced Grid extra private memory from
  348,565,504 to 225,374,208 bytes, but preparation grew to 10,193.38 ms. Verified
  load was 51,198.16 ms and request-through-preparation 62,265.87 ms. This is not
  speed acceptance (`.codex/flow-grid-shared-facts.xml`); the direct-lookup candidate
  is measured separately below. Full GUI installation/paint is still excluded.
- Direct-lookup candidate: all 40,003 rows/root checks pass. Grid extra private
  memory is 224,976,896 bytes (35.5% below the preceding committed Grid adapter);
  pre-request-to-Grid peak growth is 476,741,632 bytes, still above 384 MiB.
  Verified load is 42,878.50 ms, Grid preparation 10,624.27 ms and continuous
  request-through-preparation 54,141.29 ms. The Grid time regression remains;
  direct lookups have not demonstrated a timing recovery. Evidence:
  `.codex/flow-grid-shared-facts-direct-lookup.xml`. Keep this as a measured
  memory improvement with explicit latency debt, not performance acceptance.
- Final bundle contract checks and staged Ruff delta checks are recorded with
  this checkpoint. A direct whole-file Ruff run also found 44 existing annotation
  diagnostics in `grid_columns.py`; staged comparison adds zero diagnostics.
  No full Gate, generated-doc pass, production migration, deployment or cleanup.
- Final bundle checks: 163 passed (`.codex/flow-grid-overlay-final-bundle.xml`).
  A subsequent bounded same-process 3,000-row Grid comparison found repeated
  mapping truth tests in `_display_value`: each cell requested overlay length.
  Replacing this with a None check measured 447.20/462.47 ms versus
  566.98/519.27 ms with the same rows. This removes unnecessary work without
  changing empty-source lookup semantics; the last complete-scale figures above
  precede this final small change and do not prove its end-to-end speed.

### Measure and reduce complete FLOW Grid preparation (2026-09-19)

- Resolved the previous two recovery-test failures by correcting their event
  fixture: empty entity/field events bypass the incremental manifest path, so
  the queued 503 responses never represented the asserted pending recovery.
  The fixture now submits a typed split-amount event. All cursor, pending,
  verification and recovery assertions remain, with extra checks for unchanged
  memory/page cache and actual manifest call counts. No product SSE behavior
  changed. The runtime FLOW selection is 44 passed (`.codex/flow-recovery-runtime-selection.xml`).
- Added optional real Grid-row preparation to the existing separate-process
  PostgreSQL/API/client test. First 40,003-row measurement: verified bundle
  42,946.60 ms, client extra private memory 230,371,328 bytes; Grid preparation
  alone 7,777.62 ms and a further 693,084,160 private bytes. This disproves
  whole-client memory acceptance based only on the decoded row store. Evidence:
  `.codex/flow-full-grid-preparation.xml`. That first artifact's combined timing
  sums load/preparation and excludes import/setup; the current harness instead
  records one continuous request-through-preparation clock.
- FLOW now formats declared columns, preserving hidden formal columns and all
  raw business fields, without stringifying internal metadata. Contract candidate
  binding uses the existing iterator rather than retaining a complete temporary
  row list. Grid edit metadata keeps immutable shared bindings; filtering the
  forbidden raw-amount field does not expand all remaining routes. No source
  value, permission, candidate identity or canonical hash is changed.
- Thirteen focused real-window checks pass, including language/attachment
  behavior, hidden-column preservation, per-row candidate consumption and compact
  route retention (`.codex/flow-grid-compact-bindings.xml`). Full-scale candidate
  evidence and the remaining qualification boundary are recorded below.
- Candidate 40,003-row Grid preparation extra private memory fell from
  **693,084,160 to 348,565,504 bytes** (49.7% lower). Time did not improve:
  8,123.38 ms versus 7,777.62 ms. Verified load was 45,080.68 ms; continuous
  request-through-preparation was 53,727.52 ms. The same process's peak minus
  pre-request baseline is 600,707,072 bytes, still above 384 MiB; widget install
  and paint remain excluded. Full data/root checks passed; 15 seconds remains
  unmet (`.codex/flow-grid-streamed-compact.xml`). This is a memory improvement,
  not demonstrated end-to-end speed improvement or completed P5 acceptance.
- Candidate/dropdown and complete bundle contracts: 181 passed
  (`.codex/flow-grid-candidate-bundle-contracts.xml`). Raw-cell dictionaries,
  display strings and Grid presentation containers still duplicate data; further
  changes must preserve their edit/export/language consumers. No full Gate,
  generated-doc pass, migration, production write or release in this slice.
- The four new Grid regressions fail when only the prior committed Grid method
  is substituted in memory: internal metadata becomes display strings and the
  candidate list is consumed before formatting begins. The current method
  passes those same tests. Evidence: `.codex/flow-grid-prior-method-red.xml`;
  no checkout files were reverted to run this control.
- Four existing real-window edit/candidate-rebinding paths also pass
  (`.codex/flow-grid-edit-consumers.xml`). Focused Ruff and whitespace checks
  pass. This remains a partial implementation checkpoint, not overall delivery.

### Retain shared column layouts on the desktop (2026-09-19)

- Server normalization already used compact value vectors, but bundle decoding
  and encrypted-cache reopening recreated a full field dictionary for each row.
  Added `freeze_flow_row` to reuse bounded immutable layouts across complete
  rows and ordinary deltas. Unchanged rows retain identity; nested values remain
  frozen and detached from mutable drafts. Layout overflow preserves all fields
  in frozen dictionaries. No wire/hash/SQL migration is needed.
- Updated the runtime and presentation validators and the real Grid input to
  recognize the existing `FlowColumnValues` type. Explicit JSON test comparisons
  now use the same FLOW JSON default as production canonical encoders; they
  still compare all bytes/types, including bool/int and signed zero. Mutable
  drafts use `thaw_flow_value`, which now expands column mappings correctly.
- 160 bundle contracts passed; new layout-sharing/delta isolation and 260-shape
  budget checks passed. Five shared-layout/cache/delta/Windows-DPAPI checks,
  two retained-authority checks and two real-window attachment/raw-URL checks
  passed. Evidence: `.codex/flow-client-columns-bundle.xml`,
  `flow-client-columns-bounds.xml`, `flow-client-columns-sharing.xml`,
  `flow-client-columns-validation.xml`, `flow-client-columns-grid.xml`.
- Real PostgreSQL scalar-edit chains pass for project and organization scopes.
  The organization test initially stopped in its dict-only diagnostic comparer;
  it now recursively compares mappings and still asserts the sole expected
  cursor-path difference. It then reaches all unchanged integrity assertions
  (`flow-client-columns-real-delta.xml`, `flow-client-columns-org-delta.xml`).
- The broader runtime FLOW selection is **42 passed, 2 failed**. Pending/503
  recovery tests expect an old event cursor but receive the next event; this
  remains unresolved. Both also fail with the prior validator while a guard
  proves they never enter the changed row-store construction. This is not a
  full clean-baseline checkout qualification and is not waived as green.
  Useful evidence: `flow-client-columns-cache.xml` and
  `flow-client-columns-baseline-recovery-isolated.xml`; an earlier attempted
  whole-module replacement had class-identity interference and is not used.
- Complete 40,003-row isolated measurement: client extra private bytes fell
  from **343,064,576 to 230,289,408** (about 32.9%). Server extra private bytes
  211,795,968; wire 2,252,620 bytes; decoded 37,710,752 bytes; all rows and roots
  verified. Total 43,329.11 ms / decode 10,449.56 ms, so **15 seconds remains
  unmet** (`.codex/flow-client-columns-isolated.xml`). This excludes Qt; Grid
  still copies display/raw-cell data, so P5's complete-client requirement is
  not proved. Next work must address that real retained duplication and the
  unresolved event-recovery path, not claim whole-client completion here.
- Ruff/diff checks pass. No final Gate, generated-doc pass, production write,
  migration or release. The complete V2 goal remains active and incomplete.

### Build retained FLOW bindings without full-route intermediates (2026-09-19)

- Current 40,003-row CPU sampling identified `_compact_flow_mutations` at
  2.964 s cumulative profiler time. Despite retaining shared templates, it
  called the full-route builder for every row, created route/payload dictionaries
  for every field, then split them back into templates and variable payloads.
  Evidence: `.codex/flow-current-normalization-profile.xml` (diagnostic overhead,
  not performance acceptance).
- Full descriptors and compact bindings now consume one `_flow_mutation_specs`
  rule stream. The compact path creates descriptors only for new templates and
  freezes the shared row/project variable once. The allocation-assignment payload
  remains separate, as do its OCC revision and the legacy contract-override
  revision. Original amount stays read-only; route permissions and hashes do not
  change. This removes temporary representations rather than introducing a
  second authority algorithm.
- The consumed-normalization ownership/parity test now rejects full-route
  intermediates. Running the prior committed compact builder in a separate
  Python process produces the expected failure (`flow-direct-binding-before.xml`);
  the new implementation passes (`flow-direct-binding-ownership.xml`). No
  checkout/reset was used. Independent comparison against the prior committed
  module verified 200 project/revision/contract-mode cases with exact canonical
  authority hashes, in addition to the existing full-vs-compact checks.
- Focused contracts/bundles: 212 passed. Final ownership/contracts: 52 passed.
  Two real PostgreSQL owning-transaction paths verify row- and record-scoped
  patches match complete rows (`flow-direct-binding-patch-parity.xml`). Ruff
  and diff checks pass. The route-only 40,003-row interleaved comparison reduced
  median construction from 765.98 to 341.85 ms
  (`.codex/flow-direct-binding-compare.json`); this is not an end-to-end claim.
- Complete isolated PostgreSQL/API/client run: 40,003 rows verified, 42,242.58 ms
  total, normalization 8,372.48 ms, decoder 9,920.16 ms. Wire/decoded bytes remain
  2,252,622 / 37,710,752. Extra private bytes: server 212,996,096; client
  343,064,576 (Qt excluded). Evidence: `.codex/flow-direct-binding-isolated.xml`.
  The neighboring preceding run was 45,034.61 ms total / 10,438.12 ms
  normalization; single-run variation is not P95 qualification. Complete-load
  15-second acceptance is still unmet. No final Gate, generated-doc pass,
  migration, production change or release occurred. Full V2 remains incomplete.

### Complete FLOW decode investigation and dense-array restore (2026-09-19)

- Profiled the real 40,003-row isolated client. The diagnostic exposed 40,006
  JSON loads, 80,006 array restores, repeated freezing and expanded canonical
  row serialization. Profiling adds overhead; its 51,041.85 ms total is not a
  performance acceptance result (`.codex/flow-client-full-decode-profile.xml`).
- Rejected and removed a multi-row-frame experiment. It reduced JSON framing
  and decoded bytes, but the complete run was 46,621.18 ms with 9,667.97 ms
  decoding, versus the earlier accepted 42,682.73 / 9,821.97 ms. Registration
  also varied from 2,385 to 5,401 ms. This does not prove an end-to-end gain.
  Candidate evidence: `.codex/flow-batched-frames.xml` and
  `.codex/flow-batched-frames-isolated.xml`; no batching change is retained.
- Retained only the direct dictionary construction for already-validated dense
  row arrays. It avoids Python index/set lookups when there are no missing
  fields. Width, missing-index, null, duplicate-key, end/EOF and content-root
  checks remain unchanged. A 40,003 x 110-column five-run comparison reduced
  median restore work from 608.60 to 333.91 ms; the sparse path was essentially
  unchanged (664.35 / 671.37 ms). This is a local operation benchmark only.
- All 160 existing bundle contracts pass (`.codex/flow-dense-restore.xml`).
  The complete independent-process PostgreSQL/API/client test also passes its
  integrity checks (`.codex/flow-dense-restore-isolated.xml`): all 40,003 rows,
  2,252,622 wire bytes, 37,710,752 decoded bytes, 45,034.61 ms total including
  10,240.43 ms decode. Extra private bytes: server 213,184,512 and client
  345,456,640, excluding Qt. These measurements do **not** establish faster
  complete loading; the 15-second requirement remains unmet. Normalization
  (10,438 ms), expanded bucket hashing (6,649 ms), encoding (7,169 ms) and
  decode/freezing remain material work, with stages potentially overlapping.
- Ruff/diff checks pass. This internal construction change does not alter a
  public contract; no architecture narrative or generated-doc update is needed
  for it. No final Gate, migration, production write or release was performed.
  The full V2 objective remains active and incomplete.

### Exclude known supplier labels before probing FLOW/manual eligibility (2026-09-19)

- Supplier supplementation was probing every eligible leaf and its source even
  when the payee already exactly matched an active master and Python would skip
  it. Do not simply restrict supplementation to imported rows: refresh also
  restores deleted supplemental suppliers and repairs matching other sources.
- The query now materializes active source candidates after exact active-label
  exclusion, then uses a bounded lateral leaf/manual eligibility lookup. Names
  not excluded still use the existing case/alias/fuzzy resolver. This preserves
  any-eligible-leaf semantics, parent/deleted/blank exclusions and source scope.
  There is no change to raw facts, identity, audit or supplier restoration rules.
- Extended the existing 30,000-source / 40,000-leaf no-statistics regression to
  count actual EXPLAIN leaf rows. Running the previous committed function in a
  separate process (without editing/resetting the worktree) fails at **40,000**
  rows; the new function passes at **1**, for the single unknown supplier.
  Evidence: `.codex/supplier-candidate-before.xml` (expected failure),
  `.codex/supplier-candidate-prefilter.xml`.
- Nine supplier defaults/import/undo/rename/restore/manual/scope tests pass. The
  differential SQL oracle still checks the prior full name set, then compares
  the new candidate set after removing only currently exact master labels. An
  initial observer mismatch was fixed to observe the new query, not ignored.
  Two legacy/precise cross-source restoration paths also pass, preserving source
  and FLOW bytes (`.codex/supplier-prefilter-cross-source-repair.xml`). Ruff and
  diff checks pass.
- This verifies processing-work reduction, not new end-to-end timing. The last
  normal full-chain measurement remains 7,218.68 ms, above the five-second goal.
  No full Gate, generated documents, production change, migration or release was
  performed. The full V2 objective remains active and incomplete.

### Restrict current status reads before expanding historical financial bodies (2026-09-19)

- Added optional `COSTFLOW_DIAGNOSE_GENERATION_SQL=1` to the existing scale test:
  capture EXPLAIN at each actual pre/post-import status query and record execute,
  fetch/decode time plus column byte counts. Extra EXPLAIN is inside the operation
  timer, so this mode is diagnostic, not acceptance. No field values are printed.
  Corrected the earlier coverage-plan selector: matching only `with latest as
  materialized` captured the global-repair predicate first, not the slow status
  query. Earlier 36-ms/no-JIT evidence must not be attributed to status reads.
- Actual status plans have no JIT. Before/after source execution is 351.37 /
  581.24 ms, observed execute 439.71 / 725.28 ms, decode 30.56 / 34.28 ms. The
  proof column is 4,281,240 / 4,214,760 bytes. The post-import compatibility-view
  branch emits 876 historical publication records before filtering to 438;
  financial body/presentation work therefore grows with history. Evidence:
  `.codex/generation-sql-boundary.xml`.
- Status SQL now joins the latest output, requested organization and project
  identities within each storage branch before reading versions/presentation.
  Compact mode reads financial identity directly without building overlays.
  Legacy values, coalesced seals/input hashes and all readiness checks retain
  their existing meaning. A 24-output history fixture proves one selected project
  expands only one current financial row, with exact values/proof parity against
  the compatibility reader. All four legacy/current and compact/full combinations
  pass (`.codex/latest-generation-history.xml`). Seven generation/proof/readiness
  focused cases pass (`.codex/latest-generation-snapshot-focused.xml`).
- Revalidated shared-coverage bounds on the final query: both 8/128 and 438/2,219
  cases still expand each shared set once and preserve pending/failed isolation
  (`.codex/latest-generation-shared-coverage.xml`). Ruff/diff checks pass.
- Normal scale run (no profiling/extra EXPLAIN) passes at **7,218.68 ms** through
  verified candidate, including 1,887.97-ms source commit. Status SQL totals
  563.12 ms across two reads; source coverage is 648.47 ms. Five compute jobs are
  235 / 359 / 730 / 200 / 1,124 ms; 447 observed SQL calls include verification
  probes. Exactly 12 heads/proofs change; 426 peers and 25,008 unchanged client
  rows remain unchanged/reused. Evidence: `.codex/source-flow-latest-generation.xml`.
- This remains above five seconds and is not Qt repaint/two-client qualification.
  Complete FLOW's separate fifteen-second target remains unproved. No final Gate,
  generated documents, production write, migration or release occurred.

### Expand shared terminal coverage once per batch, including 438 projects (2026-09-19)

- P2's shared storage still had a SQL read amplification: the status query's
  lateral aggregate expanded the same terminal list once per project. Extended
  the existing bounded-history test with actual EXPLAIN ANALYZE function-row
  counts. Before the fix, eight projects sharing 128 IDs expanded 1,024 IDs and
  failed the new requirement. Evidence: `.codex/terminal-expansion-before.xml`.
- The query now materializes a membership map for each distinct referenced
  `(org_id, content_hash)` before joining projects. Legacy arrays retain their
  original per-proof reader. Existing complete hash/reference validation runs
  afterward; null entries are not disguised as valid history, and missing or
  modified shared records still fail. No historical tasks/proofs were deleted.
- Real PostgreSQL verifies 8 projects/128 IDs expands exactly 128 IDs and the
  plan-sized 438 projects/2,219 IDs expands exactly 2,219 IDs. All projects share
  one stored coverage record and one validated Python list. The original wide
  historical-scope buffer-work bound remains for its original fixture. New
  pending and uncovered failed jobs still change only applicable project states.
  This is the terminal-coverage scale qualification, not full financial-load or
  source-update latency qualification.
- Missing, modified, null-containing and legacy coverage pass their expected
  accept/reject checks in both compact/full status modes. Batched metadata,
  generation-state parity, distinct per-project terminal coverage and unchanged
  peer packet tests pass. Evidence: `.codex/terminal-expansion-after.xml`,
  `.codex/terminal-expansion-scale.xml`,
  `.codex/terminal-expansion-scope-isolation.xml`. Ruff/diff checks pass.
- Overall latency targets, remaining P0-P9 terminals, final Gate and production
  rollout remain outstanding. No migration, cleanup, generated-document pass,
  production mutation or release occurred in this slice.

### Bind runtime financial generations to independent project versions (2026-09-19)

- Extended the existing real two-project publication/demand test to read runtime
  generations before and after editing only `deferred-peer`. Before the fix it
  failed: untouched `project-1` retained the same financial values, input proof,
  packet and input hash, but its generation tuple changed from revision `1` to
  `2`. `require_runtime_project_inputs` was using the latest organization output
  revision exposed by the status reader. Evidence:
  `.codex/independent-runtime-generation-before.xml` (expected failure).
- Runtime generation tuples now use each already-validated project's own
  `financial_values.financial_output_revision`, matching project-fact target
  identity. The status reader's organization-publication metadata retains its
  existing meaning. No proof, pending/failed-job or source/event fence is removed.
  After the peer edit, the untouched project's generation remains identical;
  only the peer entry changes in the organization tuple. Its existing project
  packet remains byte/content-identical through the real readers.
- Six PostgreSQL generation/proof/metadata checks pass, including compact/full
  status parity and missing/corrupt/legacy terminal coverage. Eight source FLOW
  completion/recovery/sequence/prepared paths pass for both Lark sources. Two
  scalar candidate-chain cases pass with ACK before/after metadata. Seven pure
  deferred-publication contracts pass. Ruff and diff checks pass. Evidence:
  `.codex/independent-runtime-generation-after.xml`,
  `.codex/independent-generation-source-flow.xml`,
  `.codex/independent-generation-scalar-chain.xml`.
- This repairs the demonstrated financial-generation invalidation component;
  it does not prove all peer FLOW cache fences are independent. Existing source,
  projection and event inputs still bind heads and must remain validated. Old
  incompatible heads are not silently blessed. No new full-scale latency claim,
  Qt/two-client qualification, final Gate, generated-doc pass, production write,
  migration or release occurred. The overall V2 plan remains incomplete.

### Profile source commit and measure retained before-images (2026-09-19)

- Added optional `COSTFLOW_PROFILE_SOURCE_COMMIT=1` to the existing scale test,
  not a new runner. It profiles only the source commit, times baseline capture,
  row-image preparation and aggregate preparation, and records existing returned
  counts/byte sizes. Text profiles are written to JUnit after business timers;
  no payload, credentials or business text is emitted. Normal runs do not enable
  profiling or wrap product functions.
- The 25,208-source / 200-change / 12-project / 438-active-project functional case
  passes under this diagnostic. Its retained preparation has one scope, exactly
  200 unique images, 1,177,639 decoded bytes and 57,121 compressed bytes. This
  rules out a complete 25,208-row body in this preparation for the fixture.
  Baseline capture is 787.91 ms, before-image construction 312.34 ms, and total
  preparation 1,177.92 ms (overlapping stages, not additive). After-state image
  construction later takes 176.32 ms. Source commit is 2,424.80 ms.
- Profile attribution identifies runtime generation validation at about 763 ms
  and compact source-root calculation at about 322 ms. The latter invokes JSON
  framing once per active record. Async waits and overlapping thread cumulative
  times must not be added as CPU totals. The prior 1,071.80-ms preparation INSERT
  is not a stable per-run result; this run's slow SQL list is instead led by two
  status queries totaling 1,042.42 ms and coverage at 611.10 ms.
- Diagnostic commit-to-verified-candidate time is 8,066.90 ms. It is explicitly
  **not performance acceptance**, because profiling changes execution overhead.
  It also does not include actual Qt repaint or independent-client convergence.
  Evidence: `.codex/source-commit-cpu-profile.xml`. Ruff/diff checks pass.
- No product code was changed in this diagnostic slice. The next investigation
  is the generation-query execution/serialization boundary and repeated compact
  inventory processing; do not infer either large-body writes or a database
  performance cause solely from the previous INSERT sample. Five-second source
  and fifteen-second complete FLOW requirements remain unmet. No final Gate,
  generated documents, production write or release occurred.

### Bound generation-guard financial values; retain slower full-chain evidence (2026-09-19)

- `require_runtime_project_inputs` now asks the existing batch status reader for
  only `financial_output_revision` from each project's financial values. The
  SQL still reads all input proofs, verifies their hashes and dependencies, and
  applies pending/failed/terminal-coverage rules. Malformed value types are not
  converted into valid-looking objects. Financial-edit and project-fact callers
  retain complete financial values by default.
- Real PostgreSQL compares compact/full results at ready, queued, dead and stale
  dependency states. The representative single-project result decreases from
  5,728 to 1,670 JSON bytes. The initial stale test setup was corrected to insert
  or increment the dependency revision: a direct source UPDATE did not represent
  a published dependency transition, and UPDATE of an absent revision changed
  no row. No product validation was relaxed to make that case pass.
- Expanded existing missing/corrupt/shared-reference and legacy-proof checks to
  both read modes. They pass, along with batched metadata parity and bounded
  terminal-history reads (five cases). The new state-parity and existing scoped
  summary cases also pass. Evidence: `.codex/generation-guard-compact.xml`,
  `.codex/generation-guard-integrity.xml`.
- The complete 25,208-row / 200-change / 12-write-project / 438-active-project
  case passes all unchanged-peer and verified-client-candidate checks. However,
  the measured terminal is **11,770.73 ms**, slower than the prior 8,919.63-ms run.
  Two generation status queries total 1,201.59 ms (previous 1,314.53 ms); coverage
  is 632.04 ms. Source commit rises to 4,139.58 ms, including a 1,071.80-ms
  preparation INSERT. These timings do not prove end-to-end acceleration or
  establish the reason for the source-write variation. Five compute jobs are
  204 / 340 / 734 / 202 / 1,242 ms; 448 observed SQL calls include test probes.
  Evidence: `.codex/source-flow-compact-generation.xml`.
- The compact projection removes unnecessary returned financial detail, but
  further source-commit/transaction and non-SQL profiling remains necessary.
  Neither the five-second update target nor complete FLOW target is met. This
  is not Qt/two-client qualification. No final Gate, generated documents,
  production modification, migration or release occurred.

### Remove measured JIT compilation from source FLOW metadata reads (2026-09-19)

- Captured the real organization coverage SQL from the 25,208-row / 200-change /
  12-project fixture. Optional `COSTFLOW_EXPLAIN_SOURCE_COVERAGE=1` repeats only
  captured read queries after all business-terminal timers and assertions, with
  transaction-local JIT on/off, preserving plans in existing JUnit properties.
  Coverage took 3,368.10 ms with JIT, including 2,679.47 ms compiling 284
  functions, versus 721.60 ms without it. Publication-input SQL captured after
  completion showed no JIT; this does not explain its earlier timed latency.
  Evidence: `.codex/source-delta-coverage-plans.xml`.
- Organization source FLOW context construction now opts into a scoped JIT-off
  transaction reader. SQL and completeness/identity/version checks are unchanged.
  It restores the caller's setting after success, and uses savepoint rollback
  after SQL error or cancellation. Cancellation drains the worker before the
  cursor/transaction is released. Project-scoped reads retain their default.
- Existing input-coverage and cancellation checks plus four real PostgreSQL
  on/off-success/failure cases passed (16 tests); a separate real repeated-
  cancellation/settings-restoration case passed. Ruff and diff checks passed.
- Final scale run passes: exactly 200 uploaded/upserted rows, 12 changed financial
  heads/proofs, 426 unchanged peer heads and 25,008 reused client row objects.
  Commit through verified candidate is 8,919.63 ms, versus 11,570.12 ms in the
  diagnostic baseline. Coverage SQL drops from 3,429.99 to 807.99 ms. Source
  commit remains 2,016.13 ms; two publication-input checks total 1,314.53 ms;
  five jobs take 231 / 384 / 829 / 266 / 1,534 ms. Observed SQL count is 458,
  including verification probes and scoped settings/savepoint statements.
  Evidence: `.codex/source-flow-candidate-jit-off.xml`.
- The 5-second requirement remains unmet. Candidate validation is not actual
  Qt repaint or independent-client SSE convergence. Complete FLOW remains above
  its 15-second target. No final Gate, generated-doc pass, production change,
  migration, signing or release occurred in this slice.

### Extend current-schema source scale evidence through a verified FLOW candidate (2026-09-19)

- Moved the existing 25,208-source / 200-change / 12-write-project / 438-active-
  cost-project fixture to migration 086. The financial terminal passes: exactly
  200 uploaded bodies, 12 changed heads/proofs, 426 physically unchanged peer
  heads and unchanged source rows/global dependency revision. Delta commit is
  1,015.41 ms and commit-through-financial-publication is 4,499.87 ms. Initial
  import/publication were separately measured at 24,649.41 / 157,642.81 ms.
  Evidence: `.codex/source-delta-scale-086.xml`.
- Added a second case enabling the existing source FLOW delta path and first
  acquiring a real organization-wide complete bundle through the API. The same
  200-row import emits one authoritative patch containing exactly 200 upserts
  and no deletions. The real desktop candidate verifier accepts it, matches the
  persisted head root and retains all 25,008 unchanged row objects. Financial
  scope/physical-write assertions still pass. No full FLOW is fetched to apply
  this patch. This is API/DB-to-candidate evidence, not Qt repaint or two-client
  SSE convergence.
- The extended case exposes an unmet performance requirement: commit through
  job completion/finalization takes 10,829.35 ms, and through verified candidate
  10,999.96 ms. Source commit itself is 2,011.84 ms; the five compute jobs are
  individually 228 / 372 / 757 / 208 / 1,188 ms. Existing SQL observation reports
  a 3,639.89-ms organization source-coverage query and two publication-input
  checks totaling 1,231.17 ms. These identify preparation/publication work that
  was absent from the 4.50-second financial-only claim. Evidence:
  `.codex/source-flow-candidate-scale-086.xml` (446 observed SQL calls including
  verification probes). Query-plan/CPU attribution is still required before
  changing those checks; no coverage or version protection has been removed.
- Both runs passed their respective functional terminals. The 5-second source
  update target and 15-second complete-load target remain unmet. No final Gate,
  generated documents, production mutation or release occurred. The case keeps
  the full 438-project baseline; project disabling is not used as an optimization.

### Avoid recursively revisiting already-shared profile children (2026-09-19)

- A descriptor-construction trial removed temporary dictionaries but did not
  improve alternating canonical-row-hash samples (662.85 versus 665.81 ms
  medians). Removed the trial after 30 relevant contracts passed; did not spend
  another complete-scale run on a candidate without a local gain. Evidence:
  `.codex/flow-descriptor-construction-ab.json`.
- Verified the current cold bundle path already sends compressor chunks through
  `streaming_flow_bundle_response`; no additional buffering fix was inferred.
  Encoding nevertheless revisits profiles already shared during normalization.
  Strict profile comparison now accepts identical child objects before entering
  the recursive helper. Distinct children retain the existing type-sensitive
  comparison, including signed zero and bool/int distinctions. The same shortcut
  already existed inside that helper, so hashes and accepted values are unchanged.
- All 23 profile/shared-column contracts pass. Six alternating samples over
  100,000 identical shared-profile comparisons measured medians 284.84 ms before
  and 183.72 ms after. Evidence: `.codex/flow-profile-identity-ab.json`.
  This is a local CPU reduction only; no new complete-load or P95 claim is made.
- Last full result remains 42.68 seconds, above the 15-second limit. Final Gate,
  production-equivalent qualification and deployment remain pending. No product
  protocol, permission check, financial rule or stored source value changed.

### Reduce immutable-row construction overhead and profile the decoder (2026-09-19)

- Extended the existing separate-process full-FLOW fixture with optional
  `COSTFLOW_PROFILE_FLOW_CLIENT=1`. The final hook profiles only the actual
  decoder after the collector's memory thread starts, retaining cumulative and
  internal-time summaries in the existing JUnit client property. Normal runs
  do not enable cProfile. The initial whole-request profile included HTTP and
  thread waits; its elapsed figures must not be used for performance acceptance.
- The decoder still restores every row, verifies end/EOF/body/root/count and
  constructs its immutable store before activation. No protocol, hash schema,
  authority binding, payload content or integrity check changed. Native dict/
  list comprehensions replace per-cell generator callbacks when freezing
  containers; shared already-frozen objects still retain identity.
- The 160 existing bundle contracts pass. Alternating old/new freezer calls on
  identical 110-cell rows, six samples of 20,000 rows each, measured median
  684.62 / 535.55 ms. This isolates the construction improvement; it is not a
  substitute for complete-load qualification. Evidence: `.codex/flow-freeze-ab.json`.
- Real 40,003-row separate-process load passes full validation in 42,682.73 ms,
  with client decode 9,821.97 ms. Server/client private growth is
  210,247,680 / 345,980,928 bytes (Qt excluded); decoded bytes remain 37,710,752.
  Server normalization is 9,003.30 ms, bucket index 6,196.19 ms and encoding
  6,624.63 ms; these stages overlap and must not be added. Evidence:
  `.codex/flow-freeze-comprehension-isolated.xml`.
- The 15-second limit, real Qt memory/100-switch stability and remaining V2
  terminals are still unproven. No production, generated-doc run, final Gate,
  deployment or release occurred. This is a measured local improvement only.

### Preserve driver-typed source text and avoid redundant scalar conversions (2026-09-19)

- A bounded pure-text cost-code formatting cache did not establish a useful
  full-load gain (44,497.63 ms total; normalization 9,527.84 ms). The cache and
  its candidate-only tests were removed. Evidence:
  `.codex/flow-code-display-cache-isolated.xml`.
- A fresh complete-read profile showed 3,160,252 `_json_value` calls and
  substantial Python row conversion/detail construction work; cursor iteration
  and connection waits did not explain most instrumented cost. Profiling
  perturbs timings and is not performance acceptance. Evidence:
  `.codex/flow-complete-read-profile.xml`.
- Driver-native scalar cells now pass through `_row_dict` directly. Previously,
  SQL text resembling JSON was parsed by content, so a source description such
  as `["unchanged",1,null]` became a Python list before display/hash handling.
  JSON string scalars and strings inside arrays are preserved too. UUID/date/
  Decimal conversions and legacy untrusted query-runner conversion remain.
  Known structured text columns still use explicit decoding; an intermediate
  candidate that broke contract-ID decoding failed and was repaired before
  the accepted complete run. No failing candidate is claimed as verified.
- Real PostgreSQL checks cover text/JSON/JSONB scalar/array preservation.
  The existing complete-versus-legacy read contract now includes JSON-shaped
  source details, alongside contract identity, scoped/empty reads and checksums.
  The initial eight targeted cases and all 62 read-model regression cases pass;
  the latter report is `.codex/flow-native-scalars-regressions.xml`.
- Final independent 40,003-row run passes count/end/root validation:
  44,346.24 ms total, 7,564.81 ms complete read, 9,153.09 ms normalization,
  11,926.86 ms client decode; 2,252,611 compressed / 37,710,752 decoded bytes.
  Server/client private growth: 211,034,112 / 344,035,328 bytes (Qt excluded).
  Evidence: `.codex/flow-native-scalars-final-isolated.xml`. The change fixes
  source fidelity; the single-run timings do not demonstrate whole-path speed
  acceptance. The 15-second threshold is still unmet.
- Production, migration/recovery rehearsal, final generated docs, full Gate
  and release remain pending. No production writes or cleanup occurred.

### Make the existing fast entry select the actual implementation slice (2026-09-19)

- `check-fast.ps1` now accepts `-TestFiles`, `-SourceFiles` and a new
  `-EvidenceDirectory`. Compilation/lint include the selected tests, explicit
  sources, tracked Python changes relative to HEAD and new Python files under
  the maintained source/test directories. It no longer compiles the entire
  application for every focused run. Targets must be existing repository files.
- Explicit tests are not filtered by the old unit marker. Each selected module
  runs serially in its own process to preserve Qt/TLS isolation. The unchanged
  default ten known unit modules still run together with the configured xdist
  worker count; no new concurrency is introduced. This is not the final Gate.
- JUnit files remain in a new evidence directory instead of being deleted.
  Output records compile, pytest-process, lint and total wall times alongside
  pytest setup/call/teardown durations. Nonzero process exits, report failures
  and a wholly skipped selection cannot become success.
- Six PowerShell-entry contracts pass, covering explicit/default command
  construction, process failure, all-skipped rejection, scope and isolation.
  Actual two-module execution passed 29 tests in 6.31 seconds end-to-end;
  the final entry reran its six contracts in 7.36 seconds including lint and
  compilation. These are local feedback timings, not product performance.
  Evidence: `.codex/check-fast-v2-real/`, `.codex/check-fast-v2-terminal/`.
- Presentation inspection still shows repeated style/profile generation, but
  no new cache has been added without a complete input/permission contract.
  Complete FLOW remains above 15 seconds. Production, final Gate, document
  generation and release remain pending; this slice changes tooling only.

### Reject scalar probe specialization without a measurable encoding gain (2026-09-19)

- A complete 40,003-row encoder profile identified `small_json_subtree` as
  the largest instrumented Python hotspot (10.73 seconds cumulative under
  cProfile). Profiling overhead is substantial; this is hotspot evidence,
  not acceptance timing. Evidence: `.codex/flow-encoder-profile-086.xml`.
- Trialed accounting native array scalars directly instead of pushing and
  popping every value. Transfer/bundle tests passed (226). A separate-process,
  unprofiled complete load passed count/end/root checks in 43,857.39 ms;
  encoding was 6,732.79 ms versus the preceding accepted 6,774.78 ms. This
  difference does not establish a useful gain, so the product change was
  removed. Do not treat the candidate's total as a new accepted baseline.
- Retained four encoder boundary checks for nested compact arrays, repeated
  children, Unicode/escaped strings, signed zero, mixed scalar values and
  long text, exercising both node budgets and 128-byte / 64-KiB allocation
  caps. They compare exact JSON bytes through the actual streaming encoder.
- Evidence: `.codex/flow-scalar-probe-isolated.xml`. The complete-load
  15-second threshold is still unmet. No production change, full Gate,
  generated-document run or release was performed in this slice.

### Reduce equivalent database digest-check work on complete registration (2026-09-19)

- Existing write EXPLAIN evidence attributed substantial time to the real
  40,003-node INSERT, including 40,003 FK checks; small input-fence/head reads
  were not the bottleneck. A read-only PostgreSQL comparison of the digest
  predicates over 40,003 generated hashes measured median 1,112.24 ms for
  `^[0-9a-f]{64}$` versus 132.28 ms for length 64 plus absence of non-hex chars.
- Added migration 086: validate the equivalent node row-hash constraint,
  replace the old predicate transactionally, retain its original name. No
  foreign key, RLS, bucket membership check, source value or hash is removed.
  Migration rollback/reapply tests preserve existing node values and xmin.
  8,708 SQL samples (all ASCII substitutions at all positions, length variants,
  selected Unicode/whitespace characters, and null) have identical predicate
  results; representative invalid writes remain rejected.
- Real index registration/scope/delta/no-op/rollback checks pass on old 080 and
  new 086, both small and 40,000-added-node cases (5 tests including migration).
  Two large initial registrations measured 3,484.44 / 3,537.53 ms on the old
  fixture versus 2,276.26 / 2,300.61 ms on the new one. The existing migration
  catalog tests pass (50); Ruff and diff checks pass. Production lock-window
  rehearsal and deployment remain pending, as does the final product Gate.
- Independent 40,003-row complete client load on 086 passes end/root/count:
  44,431.40 ms total, 10,058.09 ms decode, 2,252,618 wire bytes,
  37,710,752 decoded bytes. Registration is 2,421.51 ms, compared with
  3,816.56 ms in the accepted 085 run. Server/client private growth:
  209,735,680 / 344,018,944 bytes (client Qt excluded). These are local single
  runs; not P95, production or whole-plan acceptance. The 15-second limit
  remains unmet. Other overlapping stages: read 7,666.81 ms, normalization
  9,790.20 ms, canonical parity 2,887.03 ms, bucket index 6,829.48 ms,
  encoding 6,774.78 ms. The generic hash counter confirms 40,003 row hashes;
  the preceding rejected candidate is absent.
- Evidence: `.codex/flow-digest-constraint-postgres.xml`,
  `flow-digest-constraint-catalog.xml`, `flow-digest-constraint-isolated-40000.xml`.
  No production writes, cleanup, full Gate or release occurred.

### Reject a template-encoding optimization without full-scale benefit (2026-09-19)

- Investigated the 6.51-second complete bucket-index stage. A candidate reused
  escaped canonical JSON fragments for immutable edit templates, preserving
  exact expanded row hashes and bounding its memo at 256 entries / 256 KiB.
  An 8,000-row synthetic comparison improved median hashing from 725 to 649 ms.
  Escaping, typed values, memo capacity and delta/root parity checks passed;
  transfer/bundle regression checks passed (233 tests at that candidate stage).
- This did not translate into the real complete build. First 40,003-row run
  produced 46,343.67 ms total / 6,593.32 ms index. Typed allocation revisions
  were found to trigger its fallback. After supporting exact JSON encoding of
  those typed variables, a second run proved **zero generic row-hash fallbacks**
  but still took 6,931.91 ms in the index (46,032.38 ms total). The neighboring
  accepted baseline was 6,511.88 ms / 46,738.81 ms; total variation is not proof
  of improvement in the targeted stage.
- Removed the entire candidate hasher, its candidate-specific tests and its
  proposed runtime documentation. Product code remains at the preceding
  accepted implementation. Retained only a counter in the existing isolated
  performance harness to expose generic row-hash calls and prevent future
  claims based on a path that was never exercised. Next work must address the
  remaining real normalization/serialization volume, rather than assume a
  synthetic template benchmark solves it. The 15-second target is still open.
- Candidate evidence (not accepted performance):
  `.codex/flow-template-hash-regressions.xml`, `flow-template-hash-typed.xml`,
  `flow-template-hash-isolated-40000.xml`,
  `flow-template-hash-typed-isolated-40000.xml`. No migration, production write,
  final Gate or release occurred in this investigation.
- Retained harness change: independent-process small complete load passes with
  three measured generic row hashes (`.codex/flow-hash-counter-small.xml`);
  Ruff and diff checks pass. No public behavior change or generated-symbol
  update is needed for this test-only instrumentation.

### Validate unchanged source fingerprints without reloading full bodies (2026-09-19)

- Project input coverage previously transferred every scoped source's full
  fingerprint fields/raw JSON and recomputed their hash on every read. Migration
  085 adds an internal UUID input token generated by a database INSERT/UPDATE
  trigger. The existing fingerprint job records token plus computed digest in
  an additive binding. A matching binding returns only source identity,
  deletion and batch fields; missing/old/mismatched bindings preserve the full
  validation path. Proof-digest corruption cannot retain a matching binding.
  Leaf generation, vendor generation, manifest counts, deleted/unresolved and
  zero-leaf protections remain. This changes scoped coverage only; the separate
  organization-wide coverage path is not claimed optimized.
- Preserved old-schema producer/reader behavior through capability detection.
  Fingerprint scope, replay, cancellation rollback and unrelated rows pass on
  077 and 085. Database tests cover repeated source changes in one transaction,
  attempted reuse of an old token, damaged/null bindings, changed proof hashes,
  rollback, and narrow recomputation. Small metadata is asserted at the actual
  coverage SQL result boundary, rather than inferred from method arguments.
- Migration test starts from populated 084, rolls back DDL, reapplies 085,
  verifies unchanged raw business fields and existing proofs, and validates
  those legacy proofs via fallback. Initial UUID initialization rewrites source
  storage: production migration still needs the planned restore rehearsal,
  lock window and disk/WAL headroom. No production migration was performed.
- Focused evidence: fingerprint contracts 3 passed; coverage/deletion/migration
  and existing shadow-gate tests 63 passed; Ruff/diff checks passed. An initial
  new-schema test correctly failed because the migration catalog still ended
  at 084; catalog and fixture support now include 085 and the rerun passed.
- Independent complete v5 run: 40,003 verified rows, 46,738.81 ms total,
  10,472.97 ms decode, 2,252,624 wire / 37,710,752 decoded bytes. Scoped coverage
  took 1,983.15 ms versus 3,520.89 ms in the preceding cursor run. Server private
  growth 212,000,768 bytes; client 343,687,168 bytes (Qt excluded). These are
  single local observations, not controlled P95 or production acceptance.
  Other nested stages: complete DB read 9,396.97 ms, normalization 9,634.45 ms,
  canonical hash 2,811.10 ms, bucket index 6,511.88 ms, content registration
  3,816.56 ms, encoding 6,947.56 ms. Do not add overlapping stage durations.
  The 15-second requirement remains unmet; no full Gate or release performed.
- Receipts: `.codex/flow-bound-fingerprint-contracts.xml`,
  `flow-bound-fingerprint-coverage.xml`, `flow-bound-fingerprint-isolated-40000.xml`.

### Consume complete FLOW through one transaction-owned server cursor (2026-09-19)

- Pooled complete reads now use one named cursor inside their existing
  repeatable-read transaction, with internal 1,000-row driver buffers. There is
  still one complete response and no user cursor or paging action. Each raw row
  contributes its SQL-derived digest, existing exact-money footer and final
  detail in one pass; the full raw Python list and full driver result buffer
  are no longer retained. Transaction-owned query-runner callbacks retain
  their existing behavior and may still supply buffered results.
- Real PostgreSQL checks retain exact detail/hash/footer parity with the legacy
  reader for organization, selected-project and empty scopes (3 passed). A
  second-row conversion failure closes the named cursor, restores local planner
  settings and permits a successful complete read on the same pooled backend
  (1 passed). Initial failure-injection setup lacked deferred publication mode
  and stopped before cursor entry; corrected setup passed without weakening
  the publication guard. Ten focused unit checks cover raw-row release,
  single-pass inventory parity, timing and footer behavior. Three small real
  API protocol cases also passed. Ruff and diff checks passed.
- Independent server/client 40,003-row v5 run completed and verified end/root:
  48,120.84 ms total, 11,066.27 ms client decode, 2,252,613 wire bytes and
  37,710,752 decoded bytes. Server private growth was 215,576,576 bytes
  (205.59 MiB), versus 282,894,336 bytes in the previous run; client growth was
  344,322,048 bytes (328.37 MiB), excluding Qt. This is a single local run,
  not production/P95 acceptance. The 15-second target remains unmet.
- Nested stage timings (not additive): DB complete read 8,158.61 ms,
  normalization 9,954.00 ms, canonical hash 2,862.77 ms, bucket index
  6,271.31 ms, content registration 3,778.30 ms, encoding 8,246.73 ms.
  Remaining CPU/serialization work still requires repair. No full Gate,
  production mutation or deployment performed in this slice.
- Evidence: `.codex/flow-cursor-small.xml`, `flow-cursor-contracts.xml`
  (3 passes plus the setup failure), `flow-cursor-recovery.xml`,
  `flow-cursor-unit.xml`, `flow-cursor-isolated-40000.xml`.

### Group repeated per-leaf edit bindings in negotiated v5 rows (2026-09-19)

- The v4 packet repeated entity ID, OCC revision and row/project payload for
  every edit field, despite shared permission templates. Added v5 row encoding
  inside the same complete gzip-NDJSON response: identical native-string binding
  payloads share one group plus template indices. Other typed/nested extensions
  stay separate. Unrecognized legacy routes remain inline. No raw amount route,
  business row, permission, revision, hash or EOF check was removed.
- Strict decoder rebuilds immutable FlowEditBindings before checking unchanged
  snapshot/bucket roots. Invalid/empty groups, duplicate fields, bool/negative
  indices, key overrides, changed identity/revision and corrupt body-root pairs
  are rejected. JSON-distinct values (bool/int, signed zero) retain exact bytes
  after canonical serialization. v3/v4 compatibility remains exercised.
- Desktop factory requests v5 explicitly for both manifest and stream. Session
  and transport retries retain negotiation; encoding downgrade is rejected.
  Matching server deployment must precede client distribution. Both API entries
  accept v5 and retain old encodings. No new service or transport dependency.
- 224 bundle/transfer tests pass in 18.75 s; extended retry tests pass 4/4 in
  4.07 s; factory regressions pass 3/3 in 1.88 s. Real PostgreSQL/API test passes
  in 7.94 s, switching v3/v4/v5 and running the actual desktop factory. Ruff and
  diff checks pass. Evidence: `flow-grouped-edits-*.xml` in task-local output.
- Complete independent-process 40,003-row v5 measurement passes integrity in
  71.74 s test time (`flow-grouped-edits-isolated-40000.xml`). Request 46,048 ms;
  decode 10,135 ms; wire 2,252,638 bytes; decoded 37,710,752 bytes. Prior same-scale
  v4 record was 3,634,279 / 53,840,760 bytes. Same-payload codec tests also prove
  reduction and identical roots; timings across runs are not a controlled A/B.
- Peak private growth: server 282,894,336 bytes (still above 256 MiB), client
  344,088,576 bytes (Qt excluded). The 15-second and full-client-memory acceptance
  remain unachieved. Remaining server costs include normalization 9,310 ms,
  bucket construction 6,336 ms and encoding 6,699 ms. V2 remains active, with no
  final Gate, migration, production mutation or release in this slice.


### Avoid repeated full-set joins when FLOW statistics are absent (2026-09-19)

- Followed the independently reproduced no-statistics timeout from the previous
  slice rather than treating fixture ANALYZE as a product fix. The previous
  complete plan estimated one leaf and nested-scanned the materialized sibling
  set for each actual leaf. Its read hit the unchanged 15-second SQL timeout.
- Pooled complete reads now set enable_nestloop=off locally in their existing
  repeatable-read transaction, alongside jit=off. Necessary lateral loops remain
  possible. There is no global planner change, source mutation or row limit.
- Added an explicit no-statistics 40,000-extra-row case to the retained complete
  endpoint test. It verifies both tables still have reltuples=-1 before loading;
  a single-connection pool also proves the planner setting restores after use.
  Ordinary legacy/root/profile small cases exercise the same restoration check.
- First complete no-statistics run passes integrity (96.23 s test time,
  `flow-no-statistics-set-joins.xml`): complete read 7,339.65 ms and whole request
  50,984.97 ms. Recorded plan uses a hash join for record_siblings. This resolves
  the reproduced timeout; it does not satisfy the 15-second complete-load goal.
- Final checks with the added statistics/restoration assertions pass 4/4 in
  106.83 s (`flow-set-join-scope-restoration.xml`). Ruff and diff checks pass.
  Source/update/ledger terminals, independent clients, full Qt memory and final
  performance remain open. No full Gate, migration, production write or release.


### Restore scale measurement and remove scalar freeze callbacks (2026-09-19)

- Restarted the existing disposable PostgreSQL container after verifying it was
  stopped; restored missing test roles without superuser/BYPASSRLS. No production
  changes, container replacement or cleanup. Initial migration failure was a
  missing `anon` role, not product performance.
- Reproduced a 15-second complete-read timeout. The fixture's ANALYZE ran under
  the unprivileged application role and silently left both seeded tables with
  reltuples=-1 and no pg_stats columns (confirmed independently with 4,000 rows).
  The fixture now analyzes committed rows using the matching shadow admin DSN,
  binds its isolated schema and asserts row estimates. Runtime role privileges
  and SQL timeout remain unchanged. The no-statistics timeout remains a product
  qualification gap; this fixture correction does not claim to fix it.
- Complete 40,003-row profiling passed in 130.30 s test time. Profiled request
  time was 82,010 ms, normalization 28,139 ms and decoding 20,612 ms. Profiles
  retained as `flow-server-normalize-sep19.prof` and `flow-client-decode-sep19.prof`.
  Recursive freezing accounted for millions of scalar callbacks. Native JSON
  scalars now pass directly through container traversal/column packing; nested
  containers still freeze recursively and existing immutable objects stay shared.
- Counterbalanced 8,000-row freeze-only probe: prior median 247.44 ms, current
  median 202.25 ms (`flow-scalar-freeze-ab.json`). This is a local CPU improvement,
  not a full-path performance claim. 118 transfer/contract cases pass in 7.81 s;
  142 bundle/hash/immutable-store cases pass in 14.93 s. Ruff and diff pass.
- New unprofiled separate-process 40,003-row measurement passes integrity in
  74.55 s test time (`flow-scalar-freeze-isolated-40000.xml`): request 48,354 ms,
  decode 12,042 ms, wire 3,634,279 bytes, decoded 53,840,760 bytes. Server peak
  private growth 283,721,728 bytes exceeds 256 MiB. Client growth 355,864,576 bytes
  excludes Qt. Full 15-second and full-client-memory acceptance are NOT achieved.
  This run is not a controlled comparison to the older 127,992 ms run: host
  state and fixture statistics changed. Only the freeze-only A/B isolates the fix.
- Remaining measured server stages: complete DB read 8,081 ms; input coverage
  3,700 ms; normalization 9,771 ms; parity hash 3,244 ms; bucket index 6,236 ms;
  content registration 3,782 ms; encoding 7,702 ms. Some stages overlap or nest;
  do not sum them as independent durations. No full Gate, migration or release.


### Resume full-FLOW CPU diagnosis (2026-09-17)

- Full 40,000-extra-row profile attempt did not enter product code: the local
  PostgreSQL fixture timed out connecting to its admin endpoint in 138.59 s
  (`flow-normalize-decode-profile-sep17.xml`). Docker's Linux engine was absent;
  started the existing Docker Desktop application, without recreating or
  deleting any container or data. This is environment setup time, not FLOW time.
- A 4,000-row synthetic fixture using the existing consumed-normalization
  contract completed under cProfile: 3,669,828 calls, 4.014 s. Cumulative CPU
  hotspots include row normalization 2.058 s, profile interning 0.619 s,
  presentation validation 0.551 s and column packing 0.360 s. This isolates
  Python processing only; it cannot qualify real-data performance or memory.
  Profile: `flow-normalize-synthetic-sep17.prof` in task-local evidence.
- The earlier full-scale profile paths no longer exist in pytest's temporary
  directory; retained JUnit timings remain available. New complete profiling
  must run after the local database is ready. No performance threshold changed.


### Bind preparation waits to connection and view generation (2026-09-17)

- Reproduced a stale source wait after transport disconnect and successful
  snapshot revalidation: the following notification was still coalesced as
  `source_flow_preparing`. Revalidation now clears the old connection's wait.
- Reproduced reuse of the recovery timer after the same scope began a new view
  generation. The binding now includes that generation; the old timer stops
  and its late callback cannot trigger a read in the replacement generation.
- Actual Speed/Payment endpoint sequences with controlled foreign-operation,
  gap, deadline and disconnect boundaries pass (4 cases, 80.11 s,
  `source-flow-wait-boundaries-fixed.xml`). Recovery envelopes in boundary
  tests retain baseline data deliberately; these are not concurrent database
  acceptance tests. Earlier fixture failures were missing recovery responses
  and an incomplete clock proxy; the subsequent disconnect failure reproduced
  the product defect before its fix.
- Four real Qt source-wait cases pass (25.50 s,
  `source-flow-wait-generation-fixed.xml`). Eleven runtime reconnection/cursor
  regressions pass (5.50 s, `source-flow-reconnect-regressions-fixed.xml`).
  The cursor fixture now uses the supported amount event and no longer stubs
  the legacy apply handler; all original cursor assertions remain.
- Source delta defaults stay off. Full-scale timings, independent clients,
  concurrent real writes and final publication failure recovery remain open.
  No production mutation, migration, final Gate or release in this slice.


### Coalesce prepared source progress before visible publication (2026-09-16)

- Confirmed the window normally schedules a read for each invalidation. Added a
  durable scope/base-root preparation event, in the same source transaction and
  behind the existing source-delta flag. Failed source writes roll it back too.
  The event carries no business rows and passes through scope filtering.
- Runtime validates preparation identity/digest/root before coalescing same-
  operation contiguous source/job events into local pending notifications. It
  does not advance authoritative cache state during the wait. Foreign events,
  gaps and expiry leave the coalescing path; final delta checks are unchanged.
- The window retains its verified display and starts one bounded recovery timer,
  bound to scope, operation, runtime and state. Progress cannot restart it.
  Successful source display cancels the timer and clears pending read-only state.
  Timeout invokes the existing verified recovery path, not a successful ACK.
- Speed/Payment prepared and legacy full-sequence cases passed 4/4 in 70.44 s
  (`source-flow-prepared-and-legacy-sequences.xml`). Three Qt tests passed in
  24.93 s (`source-flow-controller-wait-timeout.xml`): flat/grouped completion and
  actual timer expiry. Eight SSE scope-filter regressions passed in 12.56 s
  (`source-flow-preparation-scope-filter.xml`).
- Preparation rejection checks (wrong operation/digest and stale base) passed
  with the real Speed sequence in 24.08 s (`source-flow-preparation-rejection.xml`).
  Ruff and diff checks passed.
- Remaining qualification includes real interleaved operations/gaps/reconnects,
  source finalization refusal/failure through the complete window, independent
  clients and original full-scale performance. This is not release acceptance;
  source deltas remain off by default, with no production writes or full Gate.

### Remove complete-FLOW work from preceding import/job notifications (2026-09-16)

- Replayed the full real import sequence, rather than only its final delta:
  one source import, five projection completions and one source publication.
  Initial Speed case failed the no-complete-build guard on a preceding event
  (`source-flow-complete-event-sequence.xml`).
- Source-row and compute-job invalidations no longer request complete FLOW
  enrichment at the SSE endpoint. The desktop legacy row handler now admits
  only its four supported entity/field pairs before any manifest I/O or full
  inventory/copy work. This preserves delivery and normal invalidation behavior.
- Speed and Payment whole-sequence cases passed in 42.91 s
  (`source-flow-complete-event-sequence-fixed.xml`): all seven real endpoint
  frames decoded and delivered, no complete server reconstruction, no extra
  runtime manifest/snapshot reads, and the final verified cache root matches
  complete HTTP FLOW. These cases do not run the Qt window controller.
- Four retained legacy row-event cases passed in 3.82 s
  (`source-sequence-legacy-row-regression.xml`); Ruff and diff checks passed.
- Still required: prove/coalesce controller-scheduled refreshes on preceding
  invalidations, live interleaving/failure/permission changes, independent clients
  and original latency/memory thresholds. Source deltas remain disabled.

### Rebind unchanged display rows to verified candidate directories (2026-09-16)

- Source display activation now resolves candidate references from the successor
  for unchanged rows as well as changed rows. Each unique directory is parsed
  once; equality is cached by old shared object/source key. A changed row gets
  only a new presentation wrapper/raw mapping, retaining business cell mappings
  and edit permissions. Old generations and directories are not mutated.
- Both complete display bases reuse the same replacement wrappers and candidate
  objects. Missing/removed candidate sources follow the existing unavailable
  source parser; no local business lookup or permission route is introduced.
- The 17 real-window source/scalar cases passed in 80.61 s
  (`source-flow-grid-catalog.xml`). The new catalog-only case retains the row and
  persistent selection, shows the new option through the actual Grid candidate
  reader, retains the prior directory and performs no reset or complete reload.
- A 20-row/two-base sharing check passed in 15.82 s
  (`source-flow-catalog-sharing.xml`): one parse, one shared new directory,
  shared replacement wrappers, preserved old references/values/permissions and
  unchanged mutation revision. Ruff and diff checks passed.
- The full import notification sequence, larger mixed insert/delete selection
  behavior and performance thresholds remain unqualified. The feature stays off
  by default; no production write or full Gate occurred.

### Apply source structural changes to the visible FLOW grid (2026-09-16)

- The runtime now attaches a local verified display delta with source upserts
  and deletions. View authority verifies deletion membership, disjoint identities
  and resulting count before publishing the successor. Scalar markers retain
  their unchanged-shape restrictions.
- The controller builds new base lists from unchanged GridRow references plus
  only converted changed rows, removes deleted metadata, uses existing Qt row
  reconciliation and reapplies local presentation/footer binding. No model reset
  or complete view request is needed for the tested structural updates.
- Existing real-window entry tests plus source replacement cases passed 15/15
  in 47.94 s (`source-flow-grid-structural.xml`), covering flat, grouped, filtered
  and filtered-out display. Deletion to empty passed separately in 17.01 s
  (`source-flow-grid-empty.xml`). The tests check model-reset absence, selection
  invalidation only for removed rows, footer, regrouping and no extra view read.
- Real source SSE/cache tests also verify the emitted local display marker's
  upserts/deletions: 4 passed in 73.03 s (`source-flow-sse-display-marker.xml`).
  Empty-result fixture with both footer amounts zero passed in 17.25 s
  (`source-flow-grid-empty-footer.xml`); Ruff and diff checks passed.
- Still pending: candidate-directory rebinding for unchanged display rows,
  insertion/deletion mixtures retaining other selected rows at scale, complete
  import notification sequence and the original performance acceptance. The
  source-delta flag remains off; this is not full P5 completion.

### Connect source SSE verification and encrypted-cache activation (2026-09-16)

- Added source event validation for digest, deterministic event/audit identity,
  operation, scope, publication scope set and revision. The runtime activates
  the verified successor only if its cached base and authority epoch still match;
  duplicate covered events are ignored. The subscription emits the verified
  snapshot using the existing display notification contract.
- The initial cache tests exposed missing preference retrieval in the test
  reader; it now calls the same separate preference endpoint as the desktop.
  Corrected Speed test passed in 24.97 s.
- Testing real `/events` responses then exposed a production-path amplification:
  `enrich_flow_event` rebuilt complete FLOW for a source event that already had
  its immutable patch. All four guarded cases failed on that extra read
  (`source-flow-client-sse-cache.xml`). Source publications now skip that
  enrichment, like committed scalar receipts; scope filtering still runs.
- The first corrected HTTP test waited indefinitely for the long-lived stream
  to close. Its two verified launcher/worker processes were stopped; the test
  now uses the existing one-real-frame SSE wrapper with generator close.
  All four cases passed in 68.29 s (`source-flow-client-sse-cache-bounded.xml`):
  real endpoint/decoder/subscriber, no complete server reconstruction, one
  initial manifest/snapshot read only, changed encrypted-cache root, invalid
  identity rejection and duplicate-event no-op.
- Eight existing source/scalar SSE permission-filter cases passed in 12.81 s
  (`source-flow-sse-filter-regression.xml`); Ruff and diff checks passed.
- This does not yet qualify the entire import notification sequence, independent
  desktop convergence or incremental Grid insertion/deletion. No feature flag
  is enabled by this slice and no performance acceptance is claimed.

### Assemble client source FLOW candidates using the existing row store (2026-09-16)

- Extracted the verified candidate assembler used by scalar edits, and added
  source-patch binding checks for scope, operation, revision, sequence and bucket
  identity. Source candidates replace candidate directories and coverage in a
  separate payload, then verify all shared references and the complete root.
- Real Speed/Payment automatic-publication fixtures now compare client-assembled
  rows and directories with an independent complete HTTP read; unchanged rows
  retain object identity. Tampered shared content must fail without modifying
  the baseline. Initial four cases passed in 58.83 s
  (`source-flow-client-candidate.xml`). The eight existing scalar scope cases
  passed in 278.54 s (`source-flow-shared-assembler-scalar.xml`), including
  organization, selected projects, contracts and restricted/peer profiles.
  Final source cases, including invalid operation/revision/bucket/root rejection,
  passed 4/4 in 64.85 s (`source-flow-client-candidate-faults.xml`). Ruff and
  whitespace checks passed. No full Gate or production mutation was performed.
- Still unconnected: authenticated source-event dispatch, cache activation and
  Grid publication. `CloudViewAuthority._apply_flow_display_delta` currently
  requires unchanged row count and nonempty upserts; the controller's incremental
  path patches existing rows only. Source deletes/insertions must reach those
  paths atomically, including candidate-directory changes, before enabling the
  source-delta flag. Candidate construction alone is not end-to-end completion.

### Verify first source publication through the real compute runner (2026-09-16)

- Added four PostgreSQL entry-path cases for Speed and Payment sources, each
  exercising normal compute completion and two concurrent idle recovery drains.
  Unlike the earlier recovery cases, no direct/manual finalization occurs first.
- Each case verifies exactly one published source event, one upsert and one
  deletion, the captured complete baseline root, the durable successful task
  marker, and unchanged heads/events on a subsequent idle drain. The resulting
  context and root equal an independent complete HTTP FLOW read.
- `source-flow-first-worker-publication.xml`: 4 passed in 61.11 s. This is
  correctness evidence on the small fixture, not full-scale latency acceptance.
  Client source-event application, other scope profiles and the full performance
  requirements remain open; the source-delta feature stays off by default.

### Wire bounded source recovery into the existing compute runner (2026-09-16)

- Added a post-commit recovery step to the shared compute runner, covering API
  and worker/idle invocations. It selects ready prepared imports, respects explicit
  target operations, uses existing task output metadata for finalization status,
  and retains committed compute success on publication errors. Retry has a
  durable 30-second cooldown and sanitized error type. No additional scheduler,
  queue table or migration was introduced. The new protocol remains gated by
  `BUSINESS_SOURCE_FLOW_DELTAS`, off by default pending client qualification.
- The real idle-runner test injects failure, verifies compute status preservation,
  no attempt during cooldown, successful recovery and no new event on another
  idle drain (`source-flow-worker-recovery.xml`, Speed passed in 32.19 s).
- Adding project-task replay exposed a real dependency increment despite reuse
  of its prior output (`source-flow-worker-recovery-replay.xml`: Payment passed,
  Speed failed). Resolve persisted project output before acquiring write guards,
  as already done for vendor/supplier replay. Corrected Speed test passed in
  31.18 s (`source-flow-worker-project-replay-fixed.xml`), including unchanged
  task output detail, dependency rows and events across all three replays.
  Ruff and diff checks passed.
- These cases verify automatic recovery of an already-published operation;
  first publication through the enabled automatic runner, concurrent drainers,
  client consumption, lifecycle retirement and performance remain to qualify.
  No default enablement, final Gate or production mutation in this slice.

### Compose source finalization and recover committed events (2026-09-16)

- Added `finalize_source_flow` to compose verified loading, admission, differences,
  context preparation, head writes and event writes on one caller transaction.
  Missing preparation and failed admission return explicit non-success states.
  Retry recovery returns original event sequences instead of writing another head.
- Every event now declares the complete scope set for its atomic publication.
  Recovery validates that full set, preparation/content hashes, scope identities,
  operation/revision, event identities and actor binding. It does not require an
  old target root still to be current after subsequent legitimate publications.
- Real Speed and Payment tests commit through this entry and retry both inside
  the original transaction and from a new connection after a complete FLOW read:
  2 passed in 47.72 s (`source-flow-finalize-recover.xml`). Strengthened recovery
  fault tests reject corrupted hashes/actors and missing declared scope events
  even with a recomputed body hash: 2 passed in 47.34 s
  (`source-flow-finalize-recovery-faults.xml`). Complete-root parity remains active.
  Ruff and diff checks passed.
- Worker invocation/recovery scheduling, preparation retirement, desktop event
  consumption and broad/performance acceptance remain unfinished. No final Gate
  or production mutation in this slice.

### Append source events atomically and filter subscription scope (2026-09-16)

- Added deterministic per-scope source publication events bound to the verified
  preparation, scope and written target root. Replays compare both payload hash
  and complete event identity; mismatches fail explicitly. The helper uses the
  caller's head transaction and issues NOTIFY only for newly inserted events.
- Real source tests append/replay/read back events, reject changed hashes,
  actors, revisions and operations, and verify event removal together with head/
  digest rollback. Initial Speed case passed (`source-flow-outbox.xml`). Expanded
  run had Speed pass and Payment fail due to a test-only conditional exception
  import (`source-flow-outbox-replay-faults.xml`); fixed the import and Payment
  passed in 29.36 s (`source-flow-outbox-payment-corrected.xml`).
- SSE filters source patches before delivery according to selected project
  coverage and recomputes the outgoing digest. Actual SSE generator tests and
  existing scalar receipt regressions: 8 passed in 10.52 s
  (`source-flow-outbox-sse.xml`). Tests check absent foreign content, correct
  post-filter hashes and unchanged stored payloads. Ruff/diff checks passed.
- Source-worker finalization/recovery and desktop source-patch consumption are
  not connected yet; event/head helpers are not an enabled production path.
  Performance and broad scope acceptance, final Gate and rollout remain open.

### Persist prepared source roots and verify rollback (2026-09-16)

- Added a transaction-owned source scope writer. All scopes prepare against
  their admitted roots before any writes. Existing CAS/bucket writers persist
  only changed digests and heads, followed by current data-input hash binding.
  Returned patches include the changed rows, metadata and shared candidate/
  coverage bodies; no commit or notification occurs in this helper.
- Real Speed and Payment cases check persisted root/manifest/operation identity,
  changed data-input binding, old-preparation rejection and complete head/node
  restoration after rollback (2 passed, 47.75 s,
  `source-flow-persist-rollback.xml`). Added a failure injected after the head and
  digest writes but before final data-input binding; a nested PostgreSQL
  transaction restores every prior head/node (2 passed, 48.15 s,
  `source-flow-persist-failure.xml`). Whole-context and complete-root parity
  assertions remain active. Ruff and diff checks passed.
- This writer is not yet wired into the source completion worker, outbox or
  desktop source-patch consumer. Exactly-once recovery, cross-scope scenarios,
  outbox-failure rollback and independent-client convergence remain unfinished.
  No final Gate, performance acceptance or production mutation in this slice.

### Assemble source contexts and verify complete-read root parity (2026-09-16)

- Added source context preparation using the admitted heads, changed-record
  totals, current financial summaries/generation, FLOW rollups, shared candidates
  and coverage. Contract allocation scopes bind once per current project; no
  full leaf reload is used for that binding. The existing bucket patch preparer
  binds final counts, footer hashes and the target root.
- Initial whole-context parity failed because the source coverage reference
  retained its baseline version (`source-flow-context-parity.xml` and
  `source-flow-context-diff.xml`). Read current coverage in the owning transaction,
  reject incomplete coverage, and update its shared reference and returned body.
  Corrected context comparison passed for Speed/Payment (2 tests, 46.39 s,
  `source-flow-context-parity-corrected.xml`). The final stronger comparison also
  requires the computed target root to equal a real complete HTTP FLOW root:
  2 passed in 45.98 s (`source-flow-context-root-parity.xml`). Ruff/diff checks pass.
- These tests exercise source amount change and deletion in a populated project.
  Global/selected/multiple permission profiles, empty results, changed contracts,
  unavailable financial generations and finalizer/outbox/client integration still
  require verification. The preparer does not write a head or emit an event.
  Performance acceptance, final Gate and production rollout remain unfinished.

### Read current FLOW candidates on the publication transaction (2026-09-16)

- Added a transaction-owned candidate reader using existing complete-read rules.
  Master directories are read once and shared across scope results; contract
  directories are read once per distinct selection. No separate candidate
  normalization rules or persisted directory copy is introduced.
- Initial real-source parity tests failed because the assertion compared base
  catalogs to the complete payload, which additionally contains row-bound
  contract scopes (`source-flow-candidate-read.xml`, 2 failures). Preserved the
  full comparison and applied the existing row-contract binder first. Corrected
  Speed and Payment tests passed (2 tests, 45.33 s,
  `source-flow-candidate-bound-parity.xml`). They compare all candidate entries,
  check empty contract scope semantics and verify shared master object identity.
  Ruff and diff checks passed.
- This supplies current base candidates, not a finished publication context.
  Binding scopes for unchanged rows without scanning the complete FLOW, context
  generation, atomic source finalizer integration and client convergence remain
  required. No full Gate or production mutation in this slice.

### Derive source footer changes from complete affected records (2026-09-16)

- Source row differences now include before/after row counts, distinct source
  workflow counts and monetary totals for all leaves of the affected records,
  including unchanged siblings. Reuse the complete FLOW footer domain function
  for rounding and `(source_key,record_key)` deduplication; no additional database
  scan is introduced. Invalid/non-leaf aggregate image identities fail explicitly.
- Real Speed and Payment imports: 2 passed in 46.52 s
  (`source-flow-footer-delta.xml`). The original complete footer plus this small
  delta equals the next real complete footer for both amounts and distinct flow
  counts. A focused split/sibling contract also passed: changing 4,000 to 3,500
  leaves the sibling 6,000 intact, yields 9,500 recognized total, and counts the
  original 10,000 once. Same record keys from different sources remain distinct.
  Ramp amount/deletion regressions passed (2 tests, 33.41 s,
  `source-flow-footer-ramp.xml`). Ruff and diff checks passed.
- Current display context generation remains incomplete: source updates can
  also change shared supplier/cost-code/contract candidates, so preserving the
  old context blindly is not valid. Source finalizer integration, atomic publish,
  client application and performance acceptance remain outstanding.

### Lock unchanged source FLOW baselines after input admission (2026-09-16)

- Added `lock_source_flow_baselines`: the future source-finalizer transaction
  takes a non-writing organization fence before head locks, intersects dependency,
  source and projection admission, then locks heads in sorted scope-hash order.
  Both the captured root and captured data-input hash must still match. It does
  not increment dependencies, authorize financial writes or overwrite newer heads.
- Real Speed and Payment import chains passed (2 tests, 47.76 s,
  `source-flow-root-admission.xml`). Tests mutate the root or data-input hash
  within savepoints and require rejection, verify the original head is accepted
  after rollback, and check that dependency revisions remain unchanged. Following
  a real complete FLOW refresh and task replay, the old preparation is rejected
  because its head has already advanced.
- Current authoritative context/footer generation and atomic patch/outbox
  publication are still required; the source finalizer is not integrated yet.
  This short fence has not been performance-qualified. No final Gate or production
  mutation in this slice.

### Verify prepared source projection continuity (2026-09-16)

- Added a projection admission condition for the five source stages. Each stage
  must be successful and have its own persisted typed output; fingerprint and
  FLOW outputs must also match the source/batch. Current counters must equal the
  captured vector plus exactly those five publications. Replays reuse output
  versions and remain eligible; intervening publications or unrelated new
  counters invalidate the candidate rather than being absorbed into its delta.
- Verified current handlers reserve one transactional counter value for each
  fresh output, including supplier copy-forward and project publications. This
  helper reads only small task/output identities and counter rows.
- Real Speed, Payment and Ramp amount/deletion chains: 4 passed in 64.47 s
  (`source-flow-projection-continuity.xml`). Real Speed replay and fault tests:
  1 passed in 27.26 s (`source-flow-projection-output-faults.xml`). Faults cover
  changed FLOW/vendor/supplier/project counters, an unrelated counter, and each
  task claiming an output revision with no matching persisted typed output.
  Ruff and diff checks passed.
- Not yet source publication integration: the three input admission helpers
  still require a shared publication fence, current root/context checks and
  atomic root/outbox writes. No performance acceptance or final Gate claimed.

### Verify prepared source dependency and manifest continuity (2026-09-16)

- Added dependency admission over all five successful source stages. Each stage
  must reference the same immutable preparation, audit and source batch. Numeric
  per-key intervals must cover the captured-to-current dependency vector exactly;
  replay completion time is not an ordering signal. Missing evidence, gaps,
  duplicates and unexplained relevant changes cannot qualify a scope. Unrelated
  project changes do not invalidate a selected-project scope.
- Added source manifest admission against the original import event, validating
  its content digest, source identity, batch, row count, content root and hash
  schema. The baseline must equal the import's base revision; all other sources
  must remain unchanged. Ramp's retained legacy hash format is handled explicitly.
  This reads small manifests/events, not source record bodies.
- Real Speed, Payment and Ramp amount/deletion chains plus the dependency scope
  contract: 5 passed in 63.06 s (`source-flow-source-continuity.xml`). Additional
  real Speed fault injection: 1 passed in 25.29 s
  (`source-flow-source-continuity-faults.xml`). Missing/corrupt events fail explicitly;
  changed manifest revisions, batches, hashes, counts, formats and unrelated
  source additions reject admission. Savepoints restore each injected fault.
  Earlier dependency-only checks passed 4 real chains and 2 fault/scope cases
  (`source-flow-dependency-continuity.xml`,
  `source-flow-dependency-continuity-faults.xml`). Ruff and diff checks passed.
- These helpers are not yet wired into source completion publication. Projection
  continuity, current root/context admission, atomic root/outbox publication,
  client application and preparation retirement remain unfinished. No complete
  FLOW performance acceptance, final Gate or production changes in this slice.

### Record actual source-task dependency transitions and preserve replay (2026-09-16)

- Source tasks with an existing preparation now append a small preparation-bound
  dependency step to their existing output detail, in the same completion
  transaction. It records only the owning guard's actual global/project/comparison
  increments. Read scopes are not substituted for writes; absent or borrowed
  guards do not fabricate a transition. Existing output replay retains its prior
  step instead of erasing it or claiming another version increment. Row reading
  and normalization imports are lazy so this metadata path does not initialize
  complete-runtime machinery by itself.
- The real five-task source chains check these steps against the captured and
  final dependency vectors, with no foreign financial write claims. Ramp still
  preserves the other project's financial result. Speed replay tests additionally
  compare complete prior output detail, dependency rows and events.
- This revealed an existing source-vendor replay failure: the first event used
  resolved scope/counts held only in memory; the task row retained the pending
  scope (`source-flow-dependency-replay.xml`, event replay mismatch). Persist the
  resolved scope at completion, retaining strict event identity/hash comparison.
- An initial attempted fix wrote the current task row inside the handler and
  caused its separate progress connection to wait on that transaction. Verified
  the blocking PostgreSQL PIDs in the isolated test database and cancelled only
  the matching blocked query. Reverted that placement; the completion write now
  runs after all checkpoints/monitor shutdown. The failed/cancelled test remains
  recorded in `source-flow-dependency-replay-fixed.xml`; it is not passing evidence.
  Corrected real source/replay case passed (`source-flow-dependency-replay-commit.xml`).
- Related regression run had 21 passes and 5 test failures
  (`source-flow-dependency-final.xml`). Four new assertions incorrectly treated
  absent project dependency rows as foreign writes instead of revision zero;
  they now initialize the explicitly selected projects at zero and verify those
  transitions as well. The retained supplier SQL assertion selected an earlier
  source-validation query; narrowed its selector to the actual canonical fact
  read without removing any semantic assertions. All five corrected cases passed
  in 59.53 seconds (`source-flow-dependency-final-corrected.xml`). Ruff/diff checks
  passed; preserve both runs rather than describing the first as green.
- This supplies dependency-transition evidence only. Source/projection transition
  continuity, root/context admission, atomic delta publication and client apply
  remain open; no performance, full-Gate or deployment acceptance is claimed.
  A later consumer must validate each key's contiguous revision intervals rather
  than order steps by `finished_at`, which recovery/replay can change.

### Validate stored source preparations and derive bounded row changes (2026-09-16)

- Added operation/audit-bound preparation loading, checking compressed checksum,
  canonical JSON, source identity selection, scope identity/hash, input hash,
  image digests, unique row references and absence of orphan images. Missing
  preparation remains distinct from corruption; invalid content raises a sanitized
  read-model error rather than returning an empty successful patch. The loaded
  candidate is immutable and contains no claim about current input continuity.
- Added unpublished row comparison through the same source-scoped detail reader
  used at capture. Distinct project selections are read once each; unchanged rows
  are omitted, deletions retain their exact old images, and new/changed rows use
  current normalized data. No complete FLOW query is introduced by this helper.
- Extended actual source/Ramp refresh tests to load their persisted preparations,
  corrupt stored gzip/checksum/operation/image/input/reference bindings under
  rollback, then derive changed/deleted rows after the real task chain. Ordinary
  source upserts are compared by whole-row hash with a subsequent complete HTTP
  bundle; Ramp amount and retirement preserve the unrelated project's assertions.
- Final four real PostgreSQL/API/task-chain cases passed in 60.34 seconds
  (`source-flow-preparation-consumption-final.xml`), including six persisted
  corruption variants, wrong-audit rejection, absent preparation and restoration
  after each corruption rollback. Ruff and diff checks passed. The earlier read
  and comparison iterations also passed; this final run includes the shared
  transaction-owned normalization helper used by both capture and comparison.
- These helpers are not yet called by the production completion publisher. Its
  interleaving/version admission, authoritative context/footer, atomic head/event
  publication and preparation retirement remain required. No source-delta
  end-to-end, performance, full-Gate or production acceptance is claimed.

### Capture old FLOW images in actual source import transactions (2026-09-16)

- Wired ordinary full/delta source import and the separate Ramp reconciliation
  path into the preparation helper after audit creation, before overwrites,
  tombstones or manual rebases. Both callers already hold the source import gate.
  Inputs are exact changed source identities and comparison/read project scope,
  not an expanded financial write set. Missing migration 084 is a compatibility
  no-op; unchanged imports and absent/currently invalid read heads save nothing.
- Extended real source refresh integration: build a complete baseline through
  the HTTP API, change one source and remove another, check saved values/root
  against the old bundle, and retry the same request without duplicating data.
  Ramp amount and retirement cases also bind the old bundle while retaining the
  unaffected project's financial proof and amounts. Source-write fault injection
  verifies that an already-inserted preparation rolls back with sources, audit,
  revisions, dependencies, queued jobs and events.
- An initial Payment test reached all preparation assertions but failed a legacy
  supplier-repair expectation of a global revision increment. The existing
  deferred v2 repair intentionally stays scoped; the shared test now distinguishes
  that mode and asserts its explicit `vendor_input_repair`/scope-version markers.
  The legacy branch still requires its original increment.
- The first four real import cases passed (`source-import-flow-preparation-final.xml`).
  Final Ramp/ordinary rollback and old-schema compatibility cases: 7 passed in
  88.40 seconds (`source-import-flow-rollback-compat.xml`). Added whole-row digest
  assertions against the API bundle's persisted bucket index, not only value
  equality; all four source/Ramp cases passed in 56.73 seconds
  (`source-import-flow-exact-hash.xml`). Ruff and diff checks passed.
  Completion publication, transition admission, preparation retirement and client
  source-root delta application remain open. This is not end-to-end delta or
  performance acceptance; no production writes, cleanup or full Gate occurred.

### Persist operation-bound source FLOW before-images (2026-09-16)

- Added migration 084 and `source_flow_preparation.prepare_source_flow_images`.
  Under the caller's source import gate, it captures only valid existing read
  baselines and the changed source identities' old normalized rows. Distinct
  project selections use the existing transaction-owned source row reader;
  identical images share content-addressed references across read profiles.
  One gzip body is stored per operation, with its digest, audit reference and
  small root/input bindings. No second JSONB body, complete FLOW snapshot, or
  terminal dependency task list is persisted.
- Five real API-created scope heads in PostgreSQL share four distinct images
  for two leaves. The test checks exact root bindings, canonical source identity
  deduplication, compressed-body checksum, preservation after source mutation,
  duplicate-operation rejection, unrelated audit/operation rejection and removal
  on transaction rollback. Existing scalar ACK/SSE checks continue afterwards.
- Initial fixture run exposed the migration discovery ceiling at 083; extended
  the existing catalogue and fixture to 084. This was a test environment/schema
  setup failure, not a passing product path. The subsequent PostgreSQL case
  passed before the final added duplicate/identity assertions.
- Final existing migration-catalogue suite plus the real five-scope integration:
  51 passed in 75.01 seconds (`source-flow-preparation-final.xml`). Ruff and
  diff whitespace checks passed. These are focused checks, not the full Gate.
- This is a staged persistence primitive, not yet called by ordinary/Ramp import
  or consumed by the source completion publisher. Those hooks, transition
  validation, recovery/retirement and client application must be finished before
  source deltas are enabled. No production migration, cleanup, full Gate or
  performance acceptance is claimed.

### Capture FLOW baselines for explicit multi-project changes (2026-09-16)

- Generalized existing scalar baseline selection into `capture_flow_change_baselines`
  with an explicit project tuple. Scalar edits delegate to it with their one real
  project. Source change preparation can now capture the union of affected read
  scopes in one head-selection query without a shared-flow closure or an implied
  financial write set. Empty projects return no baselines and execute no SQL.
- Scope identities, role/profile bindings, deterministic head order, source/input
  hashes and per-selection generation checks remain unchanged. Selected organization
  heads qualify by project-set intersection; project heads retain their own event
  scope, not the whole requested batch. Duplicate requested projects/heads coalesce.
- Extended the existing five-head real API/PostgreSQL/runtime test to compare A,
  B and combined captures, and reject every old head after its FLOW input revision
  changes. The original scalar ACK/SSE/root/rollback checks still follow capture.
  Five-head and cross-profile integrations: 2 passed (`source-flow-baselines-final.xml`);
  malformed/empty scope checks: 4 passed (`source-flow-baselines-invalid.xml`).
  Ruff/diff checks passed; no full Gate or final generated-doc run yet.
- This prepares the multi-project baseline boundary; it does not persist source
  before-images or publish/apply source deltas across background tasks. Those
  steps, original performance thresholds and remaining V2 terminals remain open.


### Read source FLOW changes through one transaction-owned detail query (2026-09-16)

- Added `flow_source_patch_rows` beside the existing scalar row reader. It accepts
  stable (source_key, record_key) pairs and project selection, reusing exactly the
  existing authoritative FLOW detail SQL/normalization. It does not fetch a full
  snapshot, scan publication manifests, or add a paged user flow.
- Source pairs are canonicalized together (not independent IN lists), duplicate
  identities do not duplicate results, foreign-organization leaves remain absent,
  and empty source identities return no rows without SQL. The reader requires an
  owning transaction; authorization, before/after fences and outbox stay caller
  responsibilities. Missing/deleted sources yield no current images.
- Expanded the existing real PostgreSQL parity path. Both row-ID and source-pair
  readers match complete reads in organization/project/empty scopes and see typed
  writes inside their owning transaction. Each nonempty source call uses one
  detail query; the 10,000-history-row fixture retains index-based history lookup.
  `source-flow-reader-final.xml`: 2 passed. Added current-image checks for new
  leaves, moves between projects, source deletion and malformed-pair rejection:
  `source-flow-reader-membership.xml`: 6 passed. Ruff/diff checks passed.
  Final generated docs and full Gate remain reserved for stable product code.
- This is the required narrow image reader for source delta publication, not an
  activated source delta route. Persisting admitted baseline roots, publishing
  final source changes and applying their client delta remain outstanding, along
  with the original performance and business terminal requirements.


### Carry resolved source work counts into durable completion events (2026-09-16)

- Confirmed the outstanding source FLOW connection: projection completions carry
  invalidation scope, not source row/root patches. Scalar patches cannot cover
  source insertions/deletions/moves without a separate before/after publication.
  No source-to-FLOW incremental terminal is claimed in this change.
- Final vendor resolution already computes exact changed financial leaf IDs and
  financial/comparison project scopes. Their counts were retained in task scope
  but lost from completion events. New resolved scopes stamp work_counts_version=1;
  their events retain financial_changed_leaf_rows, write_project_count and
  comparison_project_count. Pending/unknown/legacy counts are not invented as zero.
- Only newly marked tasks emit the additive fields: old event payloads/hashes and
  strict replay matching stay unchanged. Public enqueue cannot supply this
  server-owned marker. Invalid changed-leaf counts fail explicitly.
- Added a real source refresh/compute/outbox assertion against stored resolved job
  scope. The old payload function reproduced KeyError(work_counts) in the correct
  deferred fixture (`source-counts-v2-red.xml`). Earlier setup attempts selected
  legacy mode/head tables and were corrected, not counted as product failures.
- Five existing/new source scenarios passed before the replay marker refinement
  (`source-counts-final.xml`). Financial head persistence, unchanged-input versions,
  deletion/restoration and source-content protections remain asserted. Final
  versioned implementation: 3 checks passed (`source-counts-versioned-final.xml`),
  including old-mode refresh, new resolved publication and unknown/invalid counts;
  Ruff/diff checks passed. Final generated docs and full Gate remain deferred.
- This implements part of P0 observability, not FLOW source-delta application or
  five-second acceptance. No defaults, migration, production or release changed.


### Bound partial source inventory reads to submitted identities (2026-09-16)

- Reproduced both inventory reads returning 1,000 rows for a partial import with
  only two existing submitted identities and one new identity
  (`partial-inventory-red.xml`: expected [2,2], actual [1000,1000]).
- `compare_source_inventory` now limits active source identities and fingerprints
  by submitted stable record keys for incremental imports. Snapshot imports keep
  the complete identity set for deletion detection. Revision, source xmin, content
  hash and inventory-root validation are unchanged; no source body is read here.
- The real PostgreSQL regression proves [2,2] returned rows for partial import,
  [1000,1000] for snapshot, 998 explicit deletions only in snapshot, and re-upload
  when an existing source has changed since its fingerprint. These are database
  result-row counts, not physical page/tuple scan statistics.
- Inventory HTTP permission/replay and desktop hash parity plus the new regression:
  10 passed (`partial-inventory-fixed.xml`); Ruff/diff checks passed. Existing
  differential refresh through financial publication also passed
  (`partial-inventory-refresh.xml`, 1 test). No public behavior change or final
  generated-document/full-Gate run in this slice.
- Source-to-FLOW root delta publication remains incomplete. This fix addresses
  partial-import comparison only, not the full-snapshot 200-change end-to-end
  five-second requirement, and does not activate any rollout default.


### Reduce repeated Python dispatch in FLOW sibling-vector checks (2026-09-16)

- Profiled a fixed 4,000-row, 150-extra-column encoding fixture. Shared-vector
  collection and reference lookup repeatedly dispatched a Python generator/type
  check for each sibling string. Replaced these checks with the native string
  descriptor via `sum(map(str.__len__, value))`; non-string/nested/custom values
  remain inline or excluded from the catalog. No wire format or limits change.
- Rejected an identity-cache prototype: equal vectors may be separate objects,
  and the experiment did not establish a benefit. No such cache remains.
- Serial old/new/new/old stage CPU, eight iterations on identical input:
  5640.625 / 3953.125 / 3875 / 5328.125 ms (about 29% lower for the changed stage).
  Full encode CPU was noisy: 1750 / 1468.75 / 1609.375 / 1406.25 ms, so no material
  end-to-end improvement is claimed. Decoded bytes were identical at 2,461,947.
- Existing plus non-string/nested vector contracts: 207 passed
  (`flow-vector-native-final.xml`); Ruff passed. An additional impostor regression
  preserves rejection of arbitrary objects comparing equal to catalog strings.
  It and the real PostgreSQL/separate-process complete transport path passed
  (`flow-vector-api-final.xml`, 2 tests). No public behavior changed; generated
  documentation and the full Gate remain reserved for the final stable candidate.
- This diagnostic fixture is not full-scale acceptance. The last complete FLOW
  result still misses the 15-second requirement; host resource anomaly, complete
  path cost, true client rendering and other V2 requirements remain outstanding.


### Advance existing FLOW heads across permission profiles (2026-09-16)

- Reproduced stale server authority hidden by matching client roots: an editor's
  mutation advanced its own organization head but left the already-loaded admin
  head unchanged (`flow-peer-profile-head-red.xml`). Shared read content let SSE
  appear correct without proving persisted convergence.
- Capture now selects affected current-protocol heads across stored permission
  profiles in the same organization, retaining exact scope identity/hash and
  data-input fences. Source-filtered and unrelated read selections are excluded.
  Existing per-head locks/publication and financial authority remain unchanged.
- Persist every admitted head, then coalesce only identical content transitions
  for transport. Storage delta counters, row-write counts and profile scope hash
  do not multiply the same payload. Notification-only refresh differences choose
  the oldest admitted event floor; exact base/target roots and revisions remain
  mandatory. No mutation authorization is granted by matching read content.
- Added an editor-to-admin case with independent account caches and baseline API
  reads. It asserts both database heads advance after consecutive edits, actual
  SSE converges without complete FLOW reads, and failed outbox writes roll back.
  The new case passed in `flow-peer-profile-final.xml`; that run's mixed-scope
  case hit an intermediate syntax error, corrected before the new case ran.
  Its separate rerun passed (`flow-peer-profile-mixed.xml`), retaining all five
  scope receipts and existing rollback checks. Ruff and diff checks passed.
- Broader performance/fan-out limits, real two-desktop verification, remaining V2
  work, default activation and release are still pending. No production changes.


### Verify scalar organization FLOW across separate editor accounts (2026-09-16)

- Added a non-admin editor case to the existing real PostgreSQL/API/FLOW scalar
  test. Legacy `project_ids` remain edit scope: organization reads still include
  `deferred-peer`, following the existing shared-business read contract.
- Two bearer identities (`editor` and `peer`) obtain their own complete baseline
  through the API. Their runtimes, account-bound manifests and encrypted-cache
  files are separate. Consecutive note, amount, code, dynamic inclusion and vendor
  edits converge through the actual outbox and HTTP SSE response, without another
  complete FLOW read. Exact roots, local display updates and rollback assertions
  remain in the same path. Authentication itself is the test auth backend.
- The other-account case does not replay the actor's ACK as the peer's mutation;
  existing same-account cases retain the late-ACK-after-SSE assertion.
- `flow-two-editor-accounts.xml`: 1 passed; final identity assertions plus the
  same-account contract/late-ACK path: 2 passed (`flow-peer-identity-final.xml`).
  Ruff and diff checks passed. This establishes same-role, same-edit-
  scope account convergence in the API/runtime integration fixture, not different
  permission profiles or two running Qt desktops. No product default, production,
  performance acceptance or release change is implied.


### Verify five concurrent FLOW scope heads and share equivalent input reads (2026-09-16)

- Extended the real scalar integration path to retain five heads simultaneously:
  implicit/explicit project, unfiltered organization, selected single project and
  selected multiple projects. All five receipts are required on consecutive edits;
  project-root ACK/SSE, independent cache convergence, full-root parity and injected
  outbox rollback retain their existing assertions.
- The test exposed no byte overflow for this fixture: note 65,497 bytes, amount
  68,698, cost code 68,417, inclusion 70,377 and supplier 70,357, each below
  131,072 bytes (`flow-mixed-scopes.xml`). This bounds these five heads/fixture only;
  it is not a guarantee for arbitrary numbers of cached selections or long text.
- Capture now keys generation reuse by the effective project selection, since
  project A implicit/explicit and organization selected-A read the same project
  input identities. Financial-summary reuse also normalizes implicit project A
  to explicit A while retaining the scope key; organization summary bindings are
  not interchanged with project bindings. No reuse crosses a transaction.
- The same five-head real PostgreSQL/API/client path passed after that change
  (`flow-mixed-scopes-shared.xml`). Ruff passed. No formal latency claim on the
  resource-anomalous host, no default activation, production mutation, full Gate
  or release. Remaining V2 requirements and wider fan-out qualification persist.


### Carry scalar FLOW deltas through explicit organization project selections (2026-09-16)

- Real PostgreSQL reproduction: an organization FLOW opened with explicit
  project_ids returned zero matching scalar patches. After scope admission was
  added, the existing before-image check rejected borrowing the unfiltered
  organization cursor image. The client receipt verifier and SSE receipt filter
  then independently exposed assumptions that organization scope meant no project
  selection. These failures were repaired rather than bypassing root checks.
- Capture now includes registered source-unfiltered organization heads containing
  the edited project with matching organization, role, authorization identity and
  protocol. Generation reads and financial summaries bind the actual selection.
  Selected row images use the existing singleton reader; single-project selection
  reuses the already-read project image. Unneeded unfiltered images are avoided.
- Receipt verification admits canonical explicit selections containing the edited
  project and continues to validate unique scopes, operation/revision/root/buckets,
  exact upserts and authority. The old three-hardcoded-scope count assumption is
  removed; payload/fan-out qualification across many simultaneous heads is still
  required before default rollout, not claimed by these fixtures.
- SSE retains an organization summary receipt only if all its selected projects
  are authorized to the organization subscriber. Full-organization totals are
  still removed from narrower subscriptions; filtered event hashes are recomputed.
- Five real PostgreSQL/API/runtime scenarios passed (`flow-selected-scope-final.xml`):
  project, unfiltered organization, contract edit, one selected project, multiple
  selected projects. They retain sequential edits, outbox-failure rollback, exact
  full-read parity, ACK/SSE and late-ACK convergence in independent caches, no full
  download between edits and each exercised ACK below 128 KiB. Six scoped SSE
  checks passed (`flow-selected-sse-scope.xml`); Ruff passed.
- No formal latency qualification on the resource-anomalous host. Root/atomic
  defaults remain staged; different authorization profiles, source-filter deltas,
  project moves, large scope fan-out, remaining P0-P9 business terminals, final
  Gate and release remain incomplete. No production mutation or migration.


### Encode stored FLOW columns through shared position plans (2026-09-16)

- Complete encoding still called Mapping.get and membership per cell despite
  stored immutable arrays. It now uses a construction-local itemgetter plan per
  shared layout, including a stable missing-field vector. The cache retains at
  most 256 layouts; overflow and ordinary dictionaries remain lossless. Shared
  vectors, edits, frame bounds and end/EOF/hash checks are unchanged.
- 203 focused transfer/bundle checks passed (`flow-indexed-columns.xml`), with
  exact decompressed wire equality to dictionary encoding, absent versus null,
  zero/one columns, reordered layouts and cache overflow. A guarded packed value
  rejects per-cell lookup during the new projection. Ruff passed.
- Controlled 40,000 iterations / 150 fields, old/new/new/old projection CPU:
  6,140.625/234.375/250.0/6,156.25 ms (`flow-indexed-columns-timing.json`). This
  isolates projection work and is not an end-to-end qualification.
- Independent real PostgreSQL/HTTP complete 40,003-row verification passed
  (`flow-indexed-columns-full.xml`). Encoding wall/CPU 21,678.1/19,546.9 ms;
  complete result 127,992.42 ms. Server/client private growth 281,706,496 /
  358,330,368 bytes. Still no 15-second or 256-MiB server acceptance.
- During this run Windows reported 1,410,716 KiB free virtual memory and
  2,097,016 KiB free physical memory. Live service lookup identified running
  AppXSvc PID 25728 with 37,802,770,432 private bytes. This resource-anomalous
  run is functional/diagnostic evidence only, not performance calibration;
  the service was not stopped or changed. Software overhead remains unresolved.
- No production writes, migration, full Gate or release; P0–P9 remain active.


### Preserve validation while removing repeated structure canonicalization (2026-09-16)

- Investigated edit-template JSON fragment reuse in bucket hashing with unchanged
  canonical hashes. The first 8,000-row CPU comparison was slower (reference
  1,140.6/1,218.8 ms, fragments 1,421.9/1,453.1 ms). Reusing variable fragments
  removed that clear regression but produced no stable material gain (reference
  1,328.1/1,265.6 ms, fragments 1,296.9/1,234.4 ms). Removed the experiment;
  the bucket hash implementation and schema remain unchanged.
- The retained change canonicalizes each presentation structure value once when
  the top-level and values entries reference that exact object. Its validity is
  still checked; differing objects still receive the full conflict comparison.
  Tests prove aliased invalid lists fail, alongside existing schema, parent,
  identity and divergent-mirror checks. No row, field or authority check is omitted.
- Normalization/full-bundle checks: 189 passed; Ruff passed
  (`flow-single-structure-validation.xml`). Controlled 8,000-row validator-only
  CPU runs prior/current/current/prior: 453.125/281.25/421.875/468.75 ms
  (`flow-single-structure-timing.json`). The small real PostgreSQL independent
  server/client full-transfer path also passed (`flow-single-structure-postgres.xml`).
  This is a limited stage improvement,
  not evidence that the 132-second full-path result now meets 15 seconds.
- No production mutation, protocol migration, final Gate or release. Complete
  V2 performance and business terminals remain outstanding.


### Construct complete FLOW edit templates at the authority boundary (2026-09-16)

- Consumed normalization now collects the existing `_flow_mutations` rules and
  constructs expanded `_descriptor` objects only for distinct fixed templates.
  Ordinary callers still use the same expanded route factory. The original
  per-row construct/copy/normalize/validate/compact cycle is removed from this
  trusted server producer; decoder and publication validation remain unchanged.
- Bindings preserve leaf identity/revision, project, contract override revision,
  allocation assignment revision and option-source identity. Raw flow amount
  remains read-only. Tests compare complete canonical authority to the ordinary
  path across allocation/override, option sources and changing row identities.
  Three rows produce seven full templates, not 21 expanded route descriptors.
- Focused checks: initial normalization/transfer 107 passed; final normalization
  with new parity cases 50 passed; Ruff passed. Three real PostgreSQL project,
  organization and contract edit/context convergence scenarios passed
  (`flow-direct-authority-edits.xml`).
- Independent complete 40,003-row end/EOF/content validation passed
  (`flow-direct-authority-full.xml`). Normalization wall/CPU: 25,355.9/23,484.4 ms
  versus 33,934.8/30,156.3 ms in the immediately preceding coverage-stream run.
  Complete result: 132,415.85 ms versus 141,991.73 ms. These are individual
  diagnostic runs, not P95 acceptance. Other stages vary and remain expensive.
- Server private growth 283,725,824 bytes (270.58 MiB); client 357,679,104 bytes
  (341.11 MiB), excluding live Qt/Grid. Memory is essentially unchanged and
  server/latency targets still fail. Local fixture only; no production changes,
  migration, final Gate or release. Broader P0–P9 completion remains unproven.


### Stream source coverage validation without retaining all bodies (2026-09-16)

- Instrumented the complete payload boundary's source coverage, financial summary,
  scope identity and canonical hash. The prior independent 40,003-row run located
  a 176,623,616-byte coverage growth peak, not an unmeasured gzip/candidate spike.
- Coverage now consumes and releases converted source rows individually while
  preserving fingerprints, vendor/batch revisions, failed-job checks, zero-leaf
  proofs and exact source counts. Cursor ownership closes on failures and early
  consumer exit. Driver result buffering remains; this is not a server cursor.
- Query timing excludes time suspended in the consumer. It still includes driver
  conversion/fetch work and is not claimed as PostgreSQL-only execution time.
- Focused evidence: 11 real PostgreSQL coverage/deleted-source checks passed
  (`flow-coverage-stream-postgres.xml`). 49 read-adapter checks passed (`flow-coverage-stream-read-model-final.xml`),
  covering conversion,
  connection ownership, source failure, consumer failure and deterministic timing.
- Independent complete 40,003-row HTTP/end/EOF verification passed
  (`flow-coverage-stream-full.xml`). Coverage growth was 50,061,312 bytes
  (47.74 MiB); total server growth 283,131,904 bytes (270.02 MiB), client growth
  358,137,856 bytes (341.55 MiB). Complete response: 3,634,286 compressed bytes,
  53,840,760 decoded bytes. The server still exceeds the 256 MiB limit; client
  measurement excludes live Qt/Grid acceptance.
- Complete request took 141,991.73 ms, versus about 53 seconds in the earlier
  retained-binding run. Unchanged normalization, hashing and encoding stages also
  increased substantially. This run proves no latency improvement and does not
  qualify performance. Cause of the timing increase remains unestablished.
- Local fixture only; no production write, migration, final Gate or release.


### Encode retained edit bindings without per-row re-expansion (2026-09-16)

- The shared edit representation was expanded again by catalog/binding encoding.
  The encoder now reads retained tuples directly, validates each unique template
  through the existing descriptor checker, and reuses its catalog index. Custom
  bindings (including variable field overrides) keep the ordinary path. Original
  amount routes remain rejected. No new wire schema or authority exception.
- `.codex/flow-retained-binding-encoding.xml`: 198 encoding/transfer contracts
  pass. `.codex/flow-retained-binding-wire.xml`: exact decompressed body equality
  against ordinary descriptor encoding passes; descriptor expansion count equals
  unique template count instead of rows times editable fields.
- `.codex/flow-retained-binding-full.xml`: independent PostgreSQL/HTTP complete
  40,003-row test passed. Encoding 9,510 ms / 9,359 CPU ms versus the previous
  11,565 / 11,562.5 sample. Total request 53,455.53 ms, still over 15 seconds.
  Server private growth 377,741,312 bytes and client 357,961,728; server remains
  above 256 MiB. This is not P95 acceptance.
- Complete payload took 28,143 ms, while read was 9,483 ms, normalization
  11,141 ms and candidates 62 ms. Approximately 7.5 seconds still belongs to
  other payload work (coverage/status/complete validation); do not attribute
  it to the network. Next measurement must separate these remaining calls.
  No final Gate, production mutation, migration or release in this slice.

### Avoid unused subject-display work for FLOW (2026-09-16)

- FLOW previously computed all cost-code display aliases then discarded the
  first 17 subject/budget fields. It now requests only the flow subset from the
  same shared rule implementation. Legacy display behavior and full cost-code
  callers remain unchanged; no amount or recognition algorithm was duplicated.
- `.codex/flow-display-subset.xml`: 52 checks plus 7 subtests pass, including
  a 16-case parity matrix across exact display, detail/group, cleared recognized
  code and legacy/current contract. Modern FLOW is forbidden from reading the
  unrelated 17 display fields, while every returned field matches full-reference
  output. Ruff passed.
- `.codex/flow-display-subset-postgres.xml`: small real PostgreSQL/HTTP complete
  transfer passed with separate processes; this is compatibility evidence only.
- Controlled 40,003-call CPU comparison, subset/reference/reference/subset:
  1,031.25 / 1,171.88 / 1,171.88 / 1,031.25 ms. This fixture shows only about
  140.63 ms saved. It does not solve the multi-second overall bottleneck and
  must not be described as a full performance pass. Full-scale timing was not
  repeated solely for this small change; the prior unmet acceptance stands.
- Documentation impact is an implementation/performance note only; visible
  behavior and protocols are unchanged. No production work or final Gate.

### Attribute normalization CPU and previously unmeasured payload work (2026-09-16)

- Extended the existing opt-in isolated-stage instrumentation to cover the
  complete payload coroutine and dropdown candidate assembly, plus a bounded
  20-entry cProfile summary for explicitly named synchronous stages. Output is
  function names/counts/timing only. No production path or behavior changed.
- `.codex/flow-normalization-cpu-profile.xml`: real 40,003-row HTTP/PostgreSQL
  transfer passed with all seven stage samples complete. Profiling intentionally
  adds substantial overhead, so neither latency nor memory qualifies acceptance.
  The candidate directory took 63 ms; it is not the main latency target.
- Profiled normalization made approximately 53.3 million calls (51.0 million
  primitive). Its business row normalization was 40,003 calls; profile included
  280,021 edit-template key derivations, approximately 3.92 million freezing
  calls, 1.32 million profile deep-comparison calls and 1.12 million structural
  canonicalization calls. Visible aliases computed the broader cost-code display
  surface before FLOW selected its subset. These are concrete repeated-work
  targets; financial/hash checks must remain intact.
- cProfile output also contains concurrent event-loop/thread-wait frames, with
  inclusive times exceeding the stage wall time. Do not sum those numbers or
  treat them as exclusive business CPU attribution. Function counts and direct
  stage sampling guide the next controlled optimization.
- Complete payload peak private bytes 779,264,000 versus normalization sample
  peak 711,413,760. Manifest inspection found small metadata extraction, not
  whole-row copying. Remaining inter-stage peak attribution is unresolved;
  it must not be reported as a proven manifest or candidate-directory bug.
  No final Gate, deployment or completion claim.

### Store server FLOW values in shared layouts (2026-09-16)

- Replaced consumed complete-FLOW per-row values dictionaries with immutable
  `FlowColumnValues`: one field-position mapping per distinct layout plus each
  row's frozen value tuple. The layout directory is bounded at 256, with lossless
  original-dictionary fallback. Normal non-consumed callers are unchanged.
  This avoids false dict-subclass behavior; mapping, bounded JSON and canonical
  hash adapters explicitly recognize the representation. Wire schema unchanged.
- `.codex/flow-column-values-normalization.xml`: 30 checks pass. The two new
  large-text/missing-field contracts verify all relevant hashes and complete v4
  roundtrips against ordinary dictionaries. `.codex/flow-column-values-transfer-final.xml`:
  197 encoder/decoder/transfer cases pass. `.codex/flow-column-values-inventory.xml`:
  2 diagnostic contracts pass; retained layout dictionaries/cell tuples are
  counted, without expanding whole rows or logging business content.
- `.codex/flow-column-values-edits.xml`: three real PostgreSQL project,
  organization and contract edit cases pass, including scalar ACK/SSE content
  convergence against complete reads and retained-cache mutation handling.
- `.codex/flow-column-values-full.xml`: 40,003-row independent server/client
  PostgreSQL HTTP path passed. Server private growth 376,262,656 bytes
  (358.83 MiB), versus 447,225,856 before layout packing. Normalization
  growth 53,350,400 bytes (50.88 MiB), versus 183,738,368 previously.
  Read 9,201 ms, normalization 11,140 ms, bucket index 6,348 ms,
  registration 4,173 ms, encoding 11,565 ms. Complete request 54,492 ms,
  client decode 11,723 ms and private growth 358,428,672 bytes.
- This is a substantial measured server allocation reduction, not a latency
  pass. The 256 MiB and 15-second limits remain unmet. Client layout packing
  is not enabled by this server change. No final Gate, migration or release.

### Attribute retained normalized objects (2026-09-16)

- Added bounded `_flow_object_inventory` to the existing staging collector,
  enabled only through `COSTFLOW_INVENTORY_FLOW_OBJECTS=1` with stage-memory
  diagnostics in the retained real HTTP test. It counts unique identities and
  shallow sizes by type, walks actual compact bindings instead of materializing
  edit descriptors, and emits no business values. The 2,000,000-object limit
  returns explicit incompleteness rather than treating a prefix as complete.
- `.codex/flow-object-inventory-contract.xml` passed: shared binding counted
  once, descriptor expansion forbidden, private text absent from output and
  limit exhaustion explicit. `.codex/flow-object-inventory-full.xml` passed
  all 40,003 rows and protocol validation; inventory completed for 1,640,512
  unique retained objects. Inventory adds its own memory/time; this run is
  categorically not performance qualification.
- Exact normalized object footprint: 282,330,947 bytes (269.25 MiB), excluding
  allocator overhead. Of this, shallow per-row `values` dictionaries alone
  occupy 133,129,984 bytes (126.96 MiB), and top-level row dictionaries
  33,282,496 bytes (31.74 MiB). All ordinary dictionaries total 171,540,512
  bytes; strings 43,706,215; lists 14,114,096; frozen dictionaries 16,006,656;
  compact edit mappings 11,520,864; retained binding tuples 22,401,680 bytes.
- This disproves small presentation objects as the dominant remaining target.
  The next substantive change must share fixed value-field layouts and retain
  value arrays while preserving every mapping/canonical/authority consumer.
  Row storage, not truncating text or omitting complete data, is the target.
  Actual process peak still requires separate non-inventory measurement after
  that change. No product, production or default activation changes this slice.

### Release mirrored presentation profile references (2026-09-16)

- Normalization mirrors structural fields inside `values`. Sharing only the
  top-level profile left some original per-row objects retained by that mirror.
  The interner now replaces both references only when they point to the exact
  same original object. Divergent values remain untouched for validation.
- `.codex/flow-profile-aliases.xml`: 10 profile/JSON-distinction checks pass,
  including weak-reference proof that a repeated original object is released
  and a divergent mirror is preserved. `.codex/flow-profile-alias-normalization.xml`:
  30 normalization/contract checks pass with canonical parity retained.
- `.codex/flow-profile-alias-full.xml`: real independent-process 40,003-row
  HTTP/PostgreSQL transfer passed. Normalization growth 183,738,368 bytes,
  versus 191,873,024 previously; whole-server private growth 447,225,856 bytes
  (426.51 MiB), versus 444,198,912 previously. No overall peak improvement
  is claimed. Read 8,429 ms, normalization 9,410 ms, bucket index 5,690 ms,
  registration 3,987 ms, encoding 10,389 ms. Client total 49,570 ms, decode
  12,629 ms; private growth 357,105,664 bytes. Samplers completed.
- Stage deltas alone do not explain retained allocation or allocator reuse.
  Next diagnosis needs bounded object/field allocation inventory; further
  repeated small sharing changes without such attribution are insufficient.
  Full memory/latency acceptance, final Gate and release remain incomplete.

### Release driver dictionaries during row conversion (2026-09-16)

- `_fetchall` held `cur.fetchall()` (all driver dictionaries) while constructing
  another complete converted list. Both active-transaction and pooled reads
  now iterate the cursor, preserving conversion, exception/metrics behavior and
  cursor ownership. Results remain complete; the libpq result buffer is not
  eliminated and no user-facing pagination was introduced.
- `.codex/flow-driver-list-red.xml`: four new lifetime/failure cases failed on
  the old full-list branch. `.codex/flow-driver-list-green.xml`: all 45 read
  model checks pass after the change, including raw row release before end,
  date/decimal conversion, failures and correct cursor/connection closure.
- `.codex/flow-driver-iteration-full.xml`: 40,003-row independent-process real
  PostgreSQL/HTTP transfer passed, all stages sampled successfully. Read-stage
  private growth 201,011,200 bytes (191.70 MiB), down from 282,390,528 bytes
  (269.31 MiB). Read wall time 8,593 ms versus 8,867 ms in the prior run.
- Whole-server private growth was 444,198,912 bytes (423.62 MiB), higher than
  the previous 415,211,520 despite less read-stage allocation. The peak remained
  normalization (191,873,024 stage growth); no whole-server memory gain is
  claimed. Normalization 9,893 ms, bucket index 5,863 ms, registration 4,355 ms,
  encoding 9,836 ms. Request-to-complete 50,994 ms, decode 13,002 ms, client
  private growth 357,912,576 bytes. These individual runs are not P95 evidence.
- Next work remains normalization representation/retention and profile CPU;
  stage-local improvement does not satisfy the 256 MiB server or 15-second
  full-load requirements. No production write, migration or final Gate.

### Locate server peak and share bounded presentation profiles (2026-09-16)

- Added opt-in `COSTFLOW_MEASURE_FLOW_STAGE_MEMORY=1` to the retained independent
  process PostgreSQL/HTTP fixture. Five actual server stages record wall/process
  CPU and bounded memory samples; no payload capture or new runner. The parent
  checks all five stages were observed and sampling completed. Production is
  unaffected. Small diagnostic `.codex/flow-stage-memory-small.xml` passed.
- `.codex/flow-stage-memory-full.xml`: full 40,003-row baseline passed. Read
  8,978 ms, normalization 8,733 ms, bucket index 6,718 ms, registration 5,011 ms,
  encoding 11,862 ms. Server private growth 451,690,496 bytes; sampled maximum
  occurred during normalization. Total request 53,645 ms; decode 13,122 ms.
- Consumed normalization now interns immutable presentation profiles under
  existing bounded catalog limits. Only presentation fields are shared, never
  row identities/business values. Ordinary callers retain mutable independent
  results. Unknown/large/capacity-exceeding profiles remain unchanged.
- `.codex/flow-server-shared-profiles.xml`: 30 normalization/contract checks
  passed. `.codex/flow-server-profile-contracts.xml`: 9 wire roundtrip/capacity/
  immutability/JSON-distinct-value cases passed. Canonical output equality and
  real shared-object identity are both asserted.
- `.codex/flow-server-shared-profiles-full.xml`: 40,003-row transfer passed.
  Server private growth 415,211,520 bytes (395.98 MiB), 34.79 MiB below the
  measured baseline. Normalization stage growth 125,960,192 vs 175,890,432
  bytes. However normalization took 11,367 ms (+2,634 ms); total 55,209 ms
  versus 53,645 ms. This is a memory improvement with additional CPU work,
  not a latency improvement or performance acceptance. Read 8,867 ms, bucket
  index 6,526 ms, registration 4,115 ms, encoding 11,582 ms; client decode
  13,991 ms and private growth 357,318,656 bytes. All samplers completed.
- Next bottlenecks: profile comparison CPU and complete database result
  materialization (read stage alone added 282,390,528 private bytes). Server
  256 MiB / 15-second full latency targets remain unmet. No final Gate,
  generated-doc sweep, production migration or release in this slice.

### Compact generated server edit routes during normalization (2026-09-16)

- Complete-FLOW normalization previously retained generated full descriptor and
  payload dictionaries until encoding ended. It now compacts each owned row as
  produced using the same immutable mapping representation as the decoder.
  Templates are shared only within this construction; unknown descriptor
  extensions remain lossless original mappings. No protocol/authority change.
- `.codex/flow-server-compact-routes.xml`: 30 normalization/contract tests pass;
  owned/raw row release and canonical equality against ordinary normalization
  are checked, alongside shared template identity. The 4 extension cases in
  `.codex/flow-server-route-extensions.xml` verify unknown/null descriptors and
  nested variable payloads remain intact and compact payloads detached.
- `.codex/flow-server-compact-full.xml`: independent server/client real HTTP
  PostgreSQL test passed for all 40,003 rows. Server sampled private growth
  451,256,320 bytes (430.35 MiB), RSS 445,857,792. Previous comparable run
  private growth was 484,040,704 bytes: approximately 31.27 MiB reduction,
  not the full descriptor-retention estimate. Other stages dominate peak too.
- Client private growth 356,978,688 bytes; request-to-verified-result
  55,664.84 ms, transfer/wait 42,125.90 ms, decode 13,538.94 ms. Wire gzip
  3,634,238 bytes; decoded 53,840,764. Both memory samplers completed and
  children exited normally. Run-to-run latency differences are not a P95 claim.
- Server 256 MiB and cold 15-second thresholds remain unmet; full Qt/Grid
  and repeated-operation client memory are unqualified. Next diagnosis must
  locate stage-specific peak allocation rather than assume edit dictionaries
  explain the remaining memory. No production write, migration or final Gate.

### Retain compact client edit bindings (2026-09-16)

- The decoder previously expanded every shared edit template into a descriptor
  and payload dictionary for every row/field. It now retains immutable template
  references, identities/revisions and variable payloads. Normal mapping access,
  JSON, copying, equality and validation expose the original descriptor values;
  protocol and canonical hash semantics are unchanged. String-only equal
  variable payloads share one object within a row; other JSON types stay distinct.
- `.codex/flow-lazy-edit-final.xml`: 128 decoder/complete-frame/hash/template
  tests passed. `.codex/flow-lazy-edit-ui.xml`: 13 retained-row and local
  ACK/SSE repaint cases passed. `.codex/flow-lazy-edit-postgres.xml`: 3 real
  PostgreSQL project/organization/contract cases passed, including compact wire
  decoding, authoritative validation, scalar commits, cached delta application
  and independent runtime convergence. These are not a live two-desktop trial.
- `.codex/flow-lazy-edit-isolated.xml`: independent-process 40,003-row transfer
  passed. Client private growth 357,330,944 bytes; server 484,040,704 bytes.
  Request 87,857.30 ms, transfer/wait 68,634.32 ms, decode 19,222.98 ms. The
  server and cold latency remain over budget; run-to-run timing is variable.
- `.codex/flow-lazy-edit-comparison.xml`: same cached complete body, fresh
  clients in compact/expanded/expanded/compact order, identical content roots.
  Client private growth: 355,180,544 / 475,684,864 / 474,382,336 /
  357,806,080 bytes. Compact retention saves approximately 114 MiB against
  the expanded reference. CPU: 14,437.5 / 12,015.625 / 11,843.75 / 11,562.5 ms;
  no general CPU speedup is claimed. The opt-in diagnostic reference expands
  mappings in its child process only and retains all authoritative verification.
- Decoder-only compact growth is below 384 MiB in this fixture, but excludes
  Qt/Grid activation and repeated-operation retention; full client acceptance is
  still pending. Server representation and cold complete-load cost remain next
  measured bottlenecks. No default root activation, production mutation,
  migration, release, generated-doc sweep or final full Gate in this slice.

### Independent server/client full-FLOW measurement (2026-09-14)

- Extended the retained PostgreSQL test module with spawned Uvicorn and HTTP
  collector processes. Both use the shipping API/decoder and existing fixture
  authority. The parent seeds PostgreSQL and receives summaries only; no full
  body crosses the process-control pipe. Shared seeding replaces the original
  duplicated fixture setup. Loopback sockets/processes are task-owned and closed.
- `.codex/flow-isolated-small.xml`: small complete transfer passed with normal
  server/client exits. `.codex/flow-isolated-full.xml`: 40,003-row transfer passed
  full end/EOF verification and unique row-count checks; all three PIDs differ.
- Fresh server sampled growth: RSS 477,011,968 bytes (454.91 MiB), private
  484,646,912 (462.20 MiB). Fresh client collector sampled growth: RSS
  494,030,848 (471.14 MiB), private 497,348,608 (474.31 MiB). Both exceed the
  respective 256/384 MiB requirements. This is an explicit performance failure,
  despite the functional transport test passing.
- Real loopback HTTP request-to-verified-result: 60,586.77 ms, transfer/wait
  48,426.99 ms and decoder wall portion 12,159.78 ms as collected. Decoded
  body 53,840,764 bytes, gzip 3,634,231. The 15-second target is still unmet.
  These independent-process timings must not be conflated with earlier
  TestClient in-process observations or a shaped-network P95 qualification.
- Server/client memory samplers completed; both processes exited with code 0.
  `.codex/flow-isolated-shared-seed.xml`: the retained in-process small case
  passed after fixture consolidation. Ruff and diff checks passed.
  Next optimization must reduce native/normalized authority representation and
  decoder retained objects on both sides, not merely improve the SQL estimate.
- No Qt/Grid acceptance, final Gate, production change or release. Test-only
  structure and diagnostic docs do not require product symbol regeneration.

### Full-transfer process-memory evidence (2026-09-14)

- Extended the existing staging complete-FLOW collector with bounded process
  sampling. It retains baseline, sampled peak, end and growth only, targets a
  20 ms interval, and reports incomplete sampling explicitly. RSS is recorded
  on every platform; private bytes are included when available. Metadata is
  preserved in the existing sample report, not a separate runner.
- `.codex/flow-memory-collector-final.xml`: 6 tests passed, covering success,
  truncated transfer, scope mismatch, deadline, deterministic peak accounting
  and sampling failure. All tested paths stop the sampler thread. Initial
  test-edit indentation error was corrected before the successful run.
- `.codex/flow-memory-complete.xml`: 40,003-row real PostgreSQL complete API/
  decoder test passed, with 3,235 memory samples. Baseline RSS/private bytes:
  249,098,240 / 483,999,744; sampled peaks: 703,864,832 / 945,926,144;
  end: 701,734,912 / 943,763,456; growth: 454,766,592 / 461,926,400.
- This is explicitly collector_process scope. TestClient serves the API in
  that same process, so these observations combine API/decoder allocations
  and allocator retention. They do not certify the independent 256 MiB server
  or 384 MiB client budgets. Process separation is the next measurement step.
- Request-to-result 115,001.86 ms is still far above the complete-load target.
  Available system physical memory during the run was about 2.35 GiB; this
  run is diagnostic evidence, not a formal P95 calibration.
- Ruff and diff checks passed. Only collector/tests/docs changed; no product
  symbol regeneration was required. No final Gate, production change or release.

### Consume native FLOW rows during normalization (2026-09-14)

- Complete FLOW construction now transfers ownership of its details list into
  normalization. Each processed native dictionary is replaced by its normalized
  row; the final result reuses the list rather than retaining both collections.
  Ordinary callers remain non-mutating. A failed consumed candidate must be
  discarded; identity/count/hash checks still precede publication.
- `.codex/flow-consumed-normalization.xml`: all 30 contract runtime tests
  passed. A weak-reference check proves processed native rows are released
  before the last row is normalized; output equals the ordinary reference.
  Invalid input containers, malformed rows and duplicate identities still fail.
- `.codex/flow-consumed-normalization-full.xml`: 40,003-row real PostgreSQL
  API/complete decoder test passed. Decoded bytes 53,840,764; gzip 3,634,232.
  Read 20,352.03 ms, normalization 15,107.49 ms, encoding 20,110.92 ms,
  client decoding 26,416.95 ms; in-process request 115,840.69 ms.
- This establishes collection reuse and full-result correctness, not measured
  peak-memory compliance or latency acceptance. Full server/client memory
  limits and the 15-second complete-load target remain unresolved.
- Ruff and diff checks passed. DEVELOPMENT documents ownership/failure rules;
  no final generated-symbol refresh, Gate, production change or release.

### Actual SQL plan and canonical field evaluation (2026-09-14)

- `.codex/flow-actual-plan.xml`: 40,003-row API/decoder test passed; actual SQL
  execution 9,200.339 ms. Contract subplan's rounded per-loop time totals about
  480 ms, sibling aggregate about 756 ms. Most additional elapsed time appears
  at the final output-expression node; this rejects contract lookup as the
  primary bottleneck in this fixture. The process handle disappeared after
  completion; the completed JUnit was read back (zero failures/errors).
- Complete scans now form canonical field values once in an ordered array and
  length-prefix those values through ordinality. The previous implementation
  repeats each field expression for byte length and content. The canonical
  field order, UTF-8 byte lengths and optional allocation suffix are unchanged;
  paged and other readers retain the reference expression.
- `.codex/flow-canonical-once-parity.xml`: all 3 real PostgreSQL full/reference
  parity cases passed, covering organization, project and empty scope.
- `.codex/flow-canonical-once-comparison.xml`: full 40,003-row path passed.
  Same-snapshot current/prior/prior/current SQL times: 9,932.638 / 11,536.027 /
  9,449.250 / 9,196.140 ms. The improvement is modest, not a major latency fix.
  All four scans returned 40,003 rows under the unchanged 15-second SQL limit.
- Diagnostic request-to-result 157,051.85 ms includes four extra EXPLAIN
  executions. Normalization 14,607.50 ms, encoding 20,953.17 ms and client decode
  25,679.81 ms remain substantial. This is not production/P95 acceptance.
- Focused Ruff/diff checks passed. No production change, final Gate or release.

### Active-source cardinality and controlled SQL comparison (2026-09-14)

- Replaced COALESCE on the active-source column in the complete code-input
  scan and FLOW detail join with the equivalent zero-or-NULL predicate. This
  retains legacy NULL semantics and permits ordinary column statistics.
- `.codex/flow-source-active-comparison.xml`: 40,003 rows passed the real
  PostgreSQL/API/complete decoder path. Same-snapshot current/prior/prior/current
  EXPLAIN ANALYZE observations, all under the unchanged 15-second SQL limit:
  current 9,620.788 / 11,190.082 ms; prior 9,503.033 / 10,699.376 ms.
  There is NO demonstrated latency improvement from this change alone.
- Estimated final rows changed from 200 to 40,003 (second current 40,002).
  Temporary blocks read/written decreased from 4,440/5,041 to 3,212/3,812.
  Both variants returned all 40,003 rows. This establishes improved cardinality
  and less spill, not a proven explanation of the earlier timeout.
- Diagnostic request-to-result was 154,107.86 ms, including the four added
  EXPLAIN executions. Decoded bytes 53,840,764, gzip 3,634,238. This is not a
  production latency/P95 observation and is far from full acceptance.
- Added a deleted-source/residual-leaf fixture to the existing complete versus
  paged parity oracle. Initial two failures were the expected sibling-CTE count
  after adding that fixture; final result exclusion already passed. The count
  now explicitly includes the residual leaf while final rows must exclude it.
- `.codex/flow-source-active-parity-final.xml`: all 3 cases passed (organization,
  project and empty scope), preserving canonical parity, tombstone exclusion,
  foreign-scope exclusion and the existing shared-work assertions. Ruff passed.
- No timeout relaxation, pagination change, production mutation or final Gate.

### Owned normalization validation and full-scale SQL timeout (2026-09-14)

- The server normalizer now validates its freshly created row/value collection
  without copying it again. The validator's default still returns detached
  row/value dictionaries; immutable FlowRowStore retention remains separately
  guarded. Both modes run identical identity, structure and hierarchy checks.
- `.codex/flow-owned-validation.xml`: 26 contract runtime tests passed,
  including copied/owned parity and duplicate identity, missing parent,
  conflicting structure and unsupported schema rejection. Input preservation
  is checked on success and failure. Focused Ruff and diff checks passed.
- `.codex/flow-owned-validation-small.xml`: the real PostgreSQL complete FLOW
  API/decoder path passed (profiles-small).
- `.codex/flow-owned-validation-full.xml`: the 40,003-row run FAILED before
  normalization. PostgreSQL cancelled the detail SQL at its existing 15-second
  statement timeout (complete-read stage 15,212.91 ms). The limit was not raised.
  This is not a successful full-scale or performance acceptance result.
- The captured estimated plan predicts 200 final rows for this 40,003-row
  fixture and includes a correlated contract-entry aggregate with supplier
  lookups. Investigate actual execution/cardinality and repeated work next;
  estimated costs alone do not establish which node caused the timeout.
- No final Gate, generated-symbol refresh, production change or release.

### FLOW normalization: bounded candidate binding (2026-09-14)

- FLOW source selection now retains references rather than copying every raw
  dictionary. Contract candidate binding is consumed one row at a time by
  normalization; its existing public list-returning API remains compatible.
  Each row is copied before enrichment, and the shared candidate catalog is
  built once. Empty-source authority is captured before iterator conversion.
- This removes the complete candidate-bound intermediate row collection; it
  does not yet remove native fetchall or the final normalized collection.
  Full-result validation, version binding and source values remain unchanged.
- `.codex/flow-normalize-stream.xml`: 88 passed, 3 failed. The failures are
  analysis SQL-text assertions. Loading HEAD's runtime normalization module
  in memory reproduces all three (`flow-normalize-baseline-debt.xml`); they
  remain verification debt and were not weakened or removed.
- `.codex/flow-normalize-stream-pg.xml`: real PostgreSQL complete-bundle
  profiles-small path passed. New lazy candidate test checks one-pass input,
  unchanged source values and parity with the list API.
- `.codex/flow-normalize-contract.xml`: all 16 contract attribution runtime
  tests passed. Focused Ruff and diff whitespace checks passed.
- No new full-scale timing or memory claim, final Gate, generated docs,
  production mutation or release is attached to this slice.

### Stream cold-body gzip encoding through the existing shared construction

- The actual complete snapshot GET now supplies an optional chunk sink to the
  existing encoder. A bounded two-chunk bridge sends its first compressed bytes
  before encoding finishes while the encoder retains the same canonical gzip
  body for RuntimeSnapshotCache. Concurrent joiners and cache hits reuse that
  existing construction/body, rather than starting another encoder.
- Root/data registration is performed against the existing input fence before
  bytes are emitted. There is no database transaction held across socket writes.
  EOF is withheld until the loader/cache construction completes. The NDJSON
  protocol, content roots, end-frame checks and decoded/encoded caps are unchanged;
  cold streamed responses omit Content-Length, warm compressed responses retain it.
- Request cancellation or disconnect, including failure to send response headers,
  detaches and drains the bounded consumer buffer. It does not cancel the shared
  cache build. Mid-encoding failure leaves no completed cache entry or successful
  stream termination; a subsequent attempt can build successfully.
- Real threaded encoder tests hold construction after its first chunk, proving
  delivery before completion and rejection of an incomplete prefix. They cover
  normal completion, body/header disconnect with a concurrent joined reader,
  injected encoder failure/no cache and successful retry, plus early input-fence
  rejection. `.codex/flow-live-transfer-suite.xml`: 269 related transfer, codec
  and event tests passed. `.codex/flow-live-small.xml`: real PostgreSQL complete
  API/factory small case passed. Full 40,003-row result is recorded separately in
  `.codex/flow-live-full.xml`: 40,003 rows passed; 53,840,764 decoded bytes /
  3,634,232 compressed bytes. In-process request-to-result was 115,479.05 ms,
  read 23,711.26 ms, normalization 12,919.21 ms, registration 10,533.80 ms,
  encoding 18,472.38 ms and client decode 25,702.09 ms. Final focused disconnect
  checks, including ASGI 2.3 task-group cancellation, passed 6 cases in
  `.codex/flow-live-cancellation-final.xml`. Ruff/diff checks passed.
- Boundary: only a cold body construction overlaps encoding and delivery. Root
  bootstrap can use this path; a legacy cold manifest which constructs a body
  still warms it before GET. Native fetchall, full normalization/root preparation
  and legacy manifest construction remain further work. The in-process full API
  collector buffers ASGI responses, so it is not evidence of real-network latency
  improvement or the 15-second target. Default root activation, remaining P0-P9,
  final Gate/generated docs, migration and release remain incomplete. No production
  writes, resource configuration, migration or cleanup in this slice.

### Reuse consecutive bounded FLOW row display profiles

- The retained current full-scale profile (`.codex/flow-next-profile-summary.json`)
  identifies row-profile construction as a separate encoder cost: 40,003 canonical
  profile-key constructions, 8.537 s cumulative profiled build time. The encoder
  already emits a bounded shared dictionary; its construction still reprobed and
  serialized identical neighboring configurations.
- Reuse only the previous admitted candidate's key after structural equivalence
  and exact JSON scalar-type comparison. The pointer references an existing
  bounded candidate, not a second growing cache. Catalog size/byte/node limits,
  singleton remapping, arbitrary inline fallback and content/root checks remain.
- Python equality alone is insufficient: false/zero, integer/float and signed
  floating zero must remain distinct. Added complete v4 wire roundtrips for those
  cases, including nested lists. The initial strict-compare-first implementation
  regressed alternating profiles and was replaced with a native inequality fast
  exit before the strict comparison.
- `.codex/flow-profile-reuse.xml`: 127 codec tests passed before the inequality
  fast exit. Final focused profile checks in `.codex/flow-profile-reuse-final.xml`:
  15 passed. Same-process 40,000-row old/new/new/old fixture comparison retained
  byte-equivalent catalogs/references: repeated old 1533.79/1565.98 ms, new
  767.56/777.94 ms; alternating old 1377.66/1396.85 ms, new 1454.79/1347.86 ms.
  Raw final observations: `.codex/flow-profile-reuse-ab-final.json`; the rejected
  preliminary comparison remains `.codex/flow-profile-reuse-ab.json`.
- Extended the existing complete FLOW diagnostic with `server_profiles_ms` and
  opt-in `profile_input_rows/profile_key_calls` from that stage's profiler. This
  records actual full-fixture reuse without adding a production counter or a
  parallel benchmark framework. Full diagnostic result:
  `.codex/flow-profile-reuse-full.xml`: one real 40,003-row API case passed;
  only 2 calls to `profile_key` (previous full profile: 40,003). Profiled profile
  construction was 7,679.48 ms; total request 118,867.98 ms, native read
  21,973.57 ms, encoding 23,208.07 ms and decode 24,655.86 ms. Payload bytes were
  53,840,764 decoded / 3,634,243 compressed. Only profile construction was under
  cProfile; the whole-path result remains far over 15 s and is not a calibrated
  before/after comparison. Ruff/diff checks passed.
- Still structurally incomplete: `materialize()` normalizes and hashes all rows,
  then `encode_flow_bundle()` builds the complete compressed bytes before
  `flow_bundle_response()` starts chunking them. This does not overlap database
  consumption, encoding and client decoding. Reuse is a local improvement, not
  completion of the planned one-scan/encoding and memory pipeline. Full P0-P9,
  15-second acceptance, default root activation, final Gate and release remain
  incomplete. No production/resource configuration, migration or cleanup.

### Avoid recursively freezing reconstructed edit templates per FLOW row

- A fresh 40,003-row profiled run on `1ccf9edd` exposed 8,120,908 calls
  (including recursive calls) to `freeze_flow_value` during client decode;
  its cumulative profiled time was 21.824 s. Templates were validated/shared
  on the wire, then expanded into mutable descriptors and recursively frozen
  again for every leaf. Server bounded-JSON probing and normalization remain
  separate significant hotspots.
- The profiled collection exceeded the existing collector deadline and failed
  (`.codex/flow-next-profile.xml`); it is diagnostic evidence, never a complete
  transfer success or performance pass. The deadline was not increased. Compact
  function statistics are retained in `.codex/flow-next-profile-summary.json`.
- Decoder reconstruction now directly wraps known validated scalar template,
  entity and revision fields in immutable descriptors. Only variable payload
  content traverses recursive freezing. Nested payloads, collection mutation
  protection, exact body/root verification and EOF activation rules remain.
- `.codex/flow-edit-freeze.xml`: 123 codec tests passed, including added complete
  encode/decode nested-payload immutability and detachment checks. A same-process
  old/new/new/old probe over 40,000 seven-field fixture bindings measured old
  4474.03/4284.23 ms, new 2480.68/2102.05 ms with equal values; raw observations
  are `.codex/flow-edit-freeze-ab.json`. This isolates reconstruction plus freeze,
  not full loading or GUI latency.
- Host observation: available physical memory 2,201,592 KiB; committed
  65,775,742,976 of 68,597,944,320 bytes. No service or resource configuration
  changed. These conditions do not qualify as a formal performance baseline.
- Full unprofiled correctness/timing evidence is recorded separately in
  `.codex/flow-edit-freeze-full.xml`: 40,003 rows passed, decoded 53,840,764 bytes,
  compressed 3,634,246 bytes. Request-to-complete-result was 121,454.10 ms,
  client decode 29,887.70 ms, native read 24,984.42 ms, normalization 15,422.04 ms,
  server encoding 17,931.68 ms, bucket indexing 9,717.34 ms and registration
  8,132.53 ms. No complete-path speed improvement is established. Ruff/diff
  checks passed. Full 15-second/384-MiB acceptance, default
  root activation, remaining P0-P9 work and final Gate/release remain pending.

### Advance implicit organization FLOW roots over existing project events

- Capture the actor-compatible implicit organization head alongside the two
  existing project selections. Admission still checks the head identity,
  complete baseline root, data inputs and financial generation under the existing
  write guards. Reading organization metadata does not expand financial writes.
- Publish an exact organization row image, aggregate metadata and bucket/root
  successor for supported same-project notes, amounts, codes, inclusion, supplier
  and contract edits. The organization cursor is bound to the authoritative leaf
  organization; all other row fields must agree with the project image. A client
  checks organization/cache identity before activation. New organization receipts
  use `flow_scope_patch.v2`; existing project receipts retain v1.
- ACK and SSE select the changed project's existing notification. Organization
  subscribers use the exact admitted complete base root to bridge project-specific
  predecessor sequences; unrelated or missing baselines still reconcile. No new
  global notification or finance fan-out was added.
- The actual `/events` entry now avoids full FLOW enrichment for scalar commits.
  Before serialization, project subscriptions and differently selected organization
  subscriptions lose organization receipts/totals; the transmitted content hash is
  recomputed over the scoped payload. Durable events remain unchanged.
- Expanded the existing real PostgreSQL test to two independent cached runtimes
  for organization FLOW as well as project FLOW. It reads the real bounded events
  endpoint and decodes SSE through the real adapter parser, forbids a complete
  event read, checks repeat edits without complete GET, malformed receipts,
  rollback of leaves/financial versions/roots, duplicate SSE/late ACK, local display
  authority and equality with an independently reread full root/context. Simultaneous
  project and organization heads produce three correctly routed receipts within
  128 KiB. Scope filtering tests verify no organization-total leakage or mutation
  of stored authority.
- Evidence: `.codex/flow-org-all-heads.xml` (3 PostgreSQL cases),
  `.codex/flow-org-events-all.xml` (86 event tests), with final scalar identity
  validation in `.codex/flow-org-final.xml`. Ruff and diff checks are recorded
  during this slice. These are correctness checks, not performance acceptance.
- Still pending: explicit organization/project-filter and source-filter variants,
  project moves/source root deltas, default bucket-root activation, actual Qt org
  entry acceptance, full-size timing/memory, remaining P0-P9 terminals, final
  generated docs/Gate and production-equivalent migration/release. No production
  writes, migrations, builds, signing or cleanup in this slice.

### Publish real contract association and clearing through FLOW roots

- Added `attributed_contract` to the same-project FLOW root publication and
  receipt path, retaining allocation/assignment OCC and the existing financial
  algorithm. Project movement remains outside this same-project path.
- Extended the existing PostgreSQL fixture with an optional pre-publication
  seed hook, so the dedicated contract case starts from a genuinely calculated
  baseline containing a 100-unit contract and allocation, rather than editing
  an empty association. Other callers retain the original fixture behavior.
- The contract case associates the leaf, injects outbox failure on clearing,
  then successfully clears using current assignment revisions. It verifies
  actual contract ID/display, unchanged original amount/code and split amount,
  rollback including contract override records, financial/root/leaf state,
  independent runtime ACK/SSE convergence without full reads, and final full
  FLOW root/context equality. Existing cases continue to test their fields.
- `.codex/flow-contract-root.xml` passed the initial contract path; final
  combined evidence is `.codex/flow-contract-root-final.xml`. Ruff passed.
  No full-scale performance or release claim: organization roots, project
  moves/source deltas, default root activation, remaining P0-P9 terminals,
  final Gate/docs generation and deployment remain incomplete. No production
  changes, migrations or resource cleanup in this slice.

### Publish recognized supplier changes through project FLOW roots

- Added `recognized_vendor_name` to the existing same-project scope capture,
  guarded publication and client receipt path. It uses the existing supplier,
  financial and candidate rules; no second matching or costing algorithm.
- Real PostgreSQL test now includes A-to-B-to-A, injected outbox failure,
  independent cached runtimes consuming ACK/SSE without full downloads, and
  final independent complete-root/context equality. It checks the recognized
  name and authoritative supplier ID, unchanged original payee, and unchanged
  other-source supplier rows including xmin physical versions.
- Unknown supplier input is explicitly rejected by the existing authority
  rule. The test preserves that rule and verifies split rows, revisions,
  projected leaves, FLOW heads, financial heads and other-source suppliers are
  unchanged. It does not fabricate an identity or auto-create a supplier.
- `.codex/flow-vendor-verified.xml`: 2 real PostgreSQL scenarios passed,
  retaining note/amount/code/inclusion sequences and organization read parity.
  Ruff passed. Organization-root publication, project moves/contracts/source
  increments, performance acceptance, default root activation, final Gate/docs
  generation and release remain incomplete. No production changes this slice.

### Publish dynamic-cost inclusion and fix FLOW normalization overriding leaf decisions

- Added `include_in_dynamic` to same-project FLOW root delta publication and
  client receipt verification, using existing synchronous financial computation.
  FLOW keeps all leaves, including those excluded from cost; this change does
  not grant an organization root patch or alter source facts.
- A new real PostgreSQL case initially failed: after setting a leaf to `no`,
  organization complete FLOW returned 503 because normalized content differed
  from the SQL content hash. SQL had correctly applied the leaf override, but
  display `_effective_in_dynamic_token` recalculated from the source override
  and status and changed it back to `yes`. Re-enabling hid that defect.
- Native rows now explicitly mark their resolved inclusion field. Display uses
  its strict yes/no value and preserves `_source_include_in_dynamic`; unresolved
  legacy/domain inputs still use the existing source/status rule. Invalid
  resolved values fail instead of silently falling back. Integrity validation
  remains unchanged. Updated the query-runner fixture to include the resolved
  column which real SQL always returns.
- Real PostgreSQL verifies cost decreases at the first `no` ACK by the edited
  leaf contribution, before changing it back; raw flow amount/source flag and
  complete row count remain unchanged. Consecutive no/yes, outbox rollback,
  independent runtime ACK/SSE convergence and full-read parity pass, along with
  preceding note/amount/code cases. Organization complete reads remain valid
  while the leaf is excluded, rather than checking only after re-enabling it.
- `.codex/flow-dynamic-final.xml`: 2 real PostgreSQL scenarios;
  `.codex/flow-dynamic-display-final.xml`: 18 tests plus 7 subtests for display,
  invalid values and read-model behavior. Ruff passed. New private row metadata
  changes candidate row bodies; root-mode rollout still requires fresh verified
  baselines in its deployment rehearsal, and remains disabled by default.
- Overall P0-P9, other fields/org/source deltas, performance limits, final Gate,
  docs generation and release remain incomplete. No production write, schema
  migration, service restart or deployment in this slice.

### Publish recognized code deltas and retain selection across FLOW groups

- Added `recognized_cost_code` to the same-project FLOW scope delta path and
  client receipt validation. It reuses the existing authoritative financial
  calculation and current summary/context publication, rather than computing
  only a cell label. Other fields and organization roots remain pending.
- The real PostgreSQL test performs consecutive code edits, injected outbox
  failure and rollback, ACK/SSE convergence with two independent caches, and
  independent full-read root/context equality. It asserts actual server output
  contains code plus English description, `state=user` and USER_EDITED color.
  Existing note/amount sequences and organization read parity still pass.
- Qt code-edit scenarios exposed a real identity defect: a grouped child's ID
  included its cost-code hash, so changing code removed/reinserted the same
  leaf and invalidated its persistent selection. Grouped child IDs now depend
  only on canonical leaf identity; parent headers still depend on the code.
  The existing one-leaf/one-bucket contract prevents duplicate display IDs.
- Qt ACK/SSE cases verify the new group and English label, edit color, preserved
  persistent selection, no model reset, no blank publication and no complete
  download; grouping off/on retains the updated data. Source and split amounts
  remain unchanged in these code-only cases. Backend and Qt are separate
  integration layers here, not a claimed production GUI/network acceptance.
- `.codex/flow-code-root-final.xml`: 2 real PostgreSQL scenarios;
  `.codex/flow-code-qt-fixed.xml`: 12 Qt scenarios, including retained amount,
  filtering and grouping cases. Ruff/diff checks passed. Full-scale performance,
  default root activation, remaining P0-P9 terminals, final Gate/docs generation
  and release remain incomplete. No production writes or migration this slice.

### Publish same-project recognized amounts through the FLOW root delta path

- Extended the previously note-only scope baseline/locking/publication path to
  `split_amount`. Capture before write guards; accept only exact admitted
  project roots; source/project ownership, OCC and full financial computation
  remain in the existing mutation transaction. No queued approximation added.
- Amount publication reads the newly published financial summary in its transaction
  through the same scoped provider as complete FLOW, updates financial contract,
  scope status, rollups and accurately rounded footer, and binds the new
  financial generation into the data fence. Notes retain their zero-financial
  path. Membership and raw source amounts are preserved for both fields.
- Client receipt verification accepts the added amount case, retaining all
  scope, row, operation, version, hash, event and shared-context checks.
  Runtime ACK and an independent cached runtime's SSE converge without a full
  GET; late ACK and duplicate event handling remain covered.
- Real PostgreSQL test now verifies two consecutive notes and two consecutive
  amount edits. Each pair has an injected outbox failure between successes;
  exact leaf, root head/node, financial version/head/seal state is unchanged
  after rollback. The final incremental context and root equal independently
  rebuilt complete FLOW; financial footer deltas sum exactly and responses
  remain below 128 KiB. Organization read parity remains separately tested;
  organization roots are not newly patched by this change.
- Evidence: `.codex/flow-amount-root-consecutive-project.xml` passed; final
  project/org cases recorded in `.codex/flow-amount-root-final.xml`. Small
  contract evidence does not establish 200ms/5s/15s or full-scale memory limits.
  Root activation, remaining fields/org/source changes, full P0-P9 acceptance,
  final Gate/docs generation and release remain incomplete. No production
  mutation, migration, signing or infrastructure changes in this slice.

### Activate complete bundle transport in the desktop factory and its manifest path

- `build_cloud_runtime` now enables complete FLOW bundle transport and v4 shared
  row descriptors. Root/bucket financial delta flags remain off pending their
  remaining cross-layer terminals; this is transport activation, not completion
  of P3/P5 or performance acceptance. Matching server must precede this client.
- The real factory/API/PostgreSQL test first failed: its manifest did not
  negotiate the bundle, so it still required a successful project financial
  publication before downloading FLOW. Manifest negotiation now carries the
  same bundle/encoding as the body and shares its representation cache key.
  Legacy callers retain their existing path. Invalid combinations return 400.
- Session and transport retries preserve manifest negotiation. Tests exercise
  actual factory construction, streamed HTTP bodies, separate preferences,
  corrupt-final-frame failure without redownload, real API/PostgreSQL reads,
  runtime integrity/cache activation and immediate memory reuse. No domain
  reads, snapshot validation or runtime loading are stubbed in the PostgreSQL
  case; only sockets use the existing ASGI test transport.
- Focused evidence: `.codex/flow-factory-terminal.xml` 174 passed, including
  real PostgreSQL and the full codec/transfer test modules;
  `.codex/flow-factory-negotiation.xml` 10 passed for invalid negotiation,
  legacy contract isolation and factory configuration. Ruff passed.
- Resource audit before this slice: available memory 1,761 MiB, committed
  65,444,454,400 / 68,597,944,320 bytes, AppXSvc PID 25728 private bytes
  37,313,728,512. Earlier 52.38s vs latest 122.07s complete tests slowed across
  SQL read, normalization, bucket hashing, encoding and decoding, not solely
  SQL. This observation does not prove causation or justify relaxing thresholds.
  No service restart, machine configuration or production mutation performed.
- No new full-scale performance claim: formal 15s/200ms/5s and memory limits
  remain unfulfilled, and cold non-root manifests may still construct their
  complete cache entry. Small real-entry correctness evidence is not full-scale
  acceptance. Overall P0-P9, final Gate/docs generation, migration/recovery,
  independent-client financial convergence and release remain incomplete.

### Disable JIT locally for the native complete FLOW read transaction

- Extended the existing same-snapshot diagnostic with
  COSTFLOW_COMPARE_FLOW_JIT=1: on/off/off/on, preserving 15s timeout and restoring
  the original setting inside each savepoint. Both modes must have completed
  samples, and the setting is checked afterward. Actual 40,003-row results:
  on 11,605.63 ms plus one timed-out trial; off 10,100.93/10,646.09 ms. Completed
  on compilation cost 1,033.99 ms. No broad P95 claim follows from these samples.
- Native _flow_projection_transaction now uses SET LOCAL jit=off only for
  complete_scan inside its existing repeatable-read read-only transaction.
  Query-runner/financial write paths and ordinary paged reads are unchanged;
  no database-wide or connection-wide default was altered.
- Current source passed full 40,003-row HTTP plus populated/empty project-scope
  parity cases. Assertions check JIT off during actual complete SQL. The three
  parity cases reran with backend PID equality and JIT on afterward, proving
  restoration on the same pooled physical connection. Four distinct product
  integration cases; the initial JIT diagnostic is separate evidence.
- Full request measured 122,068.51 ms with reader 21,064.54 ms. The local SQL
  comparison supports the narrow adjustment, but the whole path remains severely
  above 15 seconds; no end-to-end speed improvement or host-cause claim is made.
- JUnit .codex/flow-jit-snapshot-ab.xml, .codex/flow-local-jit-off.xml and
  .codex/flow-jit-connection-restore.xml. Ruff/diff checks passed. Final Gate/docs
  generation, runtime activation, remaining P0-P9 terminals and release remain
  incomplete. No production writes, schema migration or infrastructure change.

### Verify history prefilter against its prior SQL in the same snapshot

- Added opt-in COSTFLOW_COMPARE_HISTORY_FILTER=1 to the existing full API test.
  It derives the prior SQL by removing exactly the introduced EXISTS predicate,
  then runs current/prior/prior/current EXPLAIN ANALYZE in the same read-only
  repeatable-read transaction. Savepoints preserve the snapshot if a statement
  times out; both variants must have completed samples. The existing 15s timeout
  is unchanged. This diagnostic adds four reads, so its full-run duration is not
  a normal user-path performance measurement.
- Full 40,003-row test passed. Current SQL execution 12,652.64/12,497.65 ms;
  prior 13,555.55/13,465.58 ms. Current temp read/write blocks 4,440/5,041 versus
  prior 4,932/7,811. All four runs returned 40,003 rows without timeout. Thus the
  previous cross-run slowdown is not evidence of this predicate regressing SQL:
  the controlled comparison shows a modest ~0.9s benefit and fewer temp writes.
- JIT compilation totaled 895.86-1,241.51 ms across these samples; it explains
  some overhead, not most of the remaining SQL time. No claim about its removal
  improving performance has been made or implemented. End-to-end 15s remains
  unmet, and unrelated stage/host variation still needs independent evidence.
- Evidence .codex/flow-history-same-snapshot-ab.xml (1 real complete test).
  Ruff/diff checks passed. Tests/diagnostics only, no product change this slice.
  Overall P0-P9, final Gate/docs generation, runtime activation and release remain
  incomplete. No production mutation or infrastructure changes.

### Filter history candidates by matching typed keys before materialization

- Complete history target construction retains its materialized boundary but
  uses EXISTS against the shared history-key set before retaining candidates.
  Matching still uses the same kind/identity equality; history identity DISTINCT
  and ordering are unchanged. Unrelated candidate identities no longer occupy
  the full intermediate table. This applies to populated/sparse/empty history,
  not a special empty-fixture bypass.
- Rejected an initial NOT MATERIALIZED-only experiment: semantic tests passed
  but the 40k EXPLAIN run hit the existing 15s statement timeout. That experiment
  is not in the final source. No timeout or acceptance threshold was relaxed.
- Current source passed complete 40,003-row HTTP plus three populated/empty-scope
  legacy parity cases. Added EXPLAIN cardinality assertions: organization history
  targets contain exactly 10 matching keys, project scope 8, instead of five
  candidates per unrelated leaf. The first test bound omitted the shared project-2
  leaf; its two valid bindings were accounted for, with the exact org count now
  asserted. History text/duplicate/source-row-record matching tests remain intact.
- Four distinct current-source integration cases passed. The final three parity
  cases reran with the candidate bound and passed. Full run read 21,259.11 ms and
  complete request 114,643.98 ms: this does NOT establish end-to-end improvement
  and still severely fails 15s. Candidate reduction is verified separately from
  latency; do not attribute the slower whole-run timing to an unverified cause.
- JUnit .codex/flow-history-prefilter.xml and
  .codex/flow-history-candidate-bound-final.xml. Ruff/diff checks passed. Overall
  goal and P4 performance, runtime activation, final Gate/docs generation,
  migration rehearsal and release remain incomplete. No production writes.

### Profile current complete reader and explain the history candidate expansion

- Existing COSTFLOW_PROFILE_FLOW_STAGES now accepts selected comma-separated
  stage labels; value 1 retains all-stage profiling. The current-v4 full reader
  profile recorded 27.26 million calls: DB wait 6.79s, _row_dict 6.71s inclusive,
  _json_value 6.68s inclusive, _flow_detail 6.38s inclusive. These profiler times
  include profiling overhead and are not additive or unprofiled acceptance.
- Added opt-in COSTFLOW_EXPLAIN_FLOW_READ=1 to the existing full SQL test. This
  performs one extra read-only EXPLAIN ANALYZE in the same repeatable-read scope;
  the resulting whole-request time is diagnostic only, not a normal load time.
  Its additional compact execution plan contains node kinds, relation/index
  names, times, rows, loops and buffer counts, without expressions/parameters.
- The 40,003-row case passed. SQL execution in this run was 13,549.56 ms with
  profiling/buffer instrumentation and host variability; zero shared disk read
  blocks, 4,932 temp blocks read and 7,811 written at the root. Root/parent buffer
  counts and timings are inclusive and must not be summed over descendants.
- Concrete avoidable expansion: flow_history_targets materializes 200,015
  identity candidates (five per leaf), although flow_history_keys is empty.
  flow_history_logs returns zero rows after ~1,577 ms and temp sorting. Next
  allow history matching to constrain candidate work rather than materializing
  every candidate first; validate both populated history and empty history,
  source/row/record identity matches and duplicate-history semantics. Do not
  bypass history or add an empty-fixture-only shortcut.
- Evidence: .codex/flow-read-current-profile.xml and
  .codex/flow-read-execution-plan.xml; each real full test passed. Ruff passed.
  Diagnosis/test changes only: this does not fix the SQL yet or satisfy 15s.
  Overall P0-P9, final Gate/docs generation, runtime activation, migration and
  release remain incomplete. No production changes.

### Release native complete SQL rows while deriving FLOW details

- Complete reads previously retained both the fetched native dictionaries and
  a separately built full details list until return. They now compute the same
  SQL-derived inventory checksum/footer first, then replace each owned fetched
  row with its derived detail. Later count/rollup checks use the captured small
  inventory result. Paged/filtered compatibility paths retain their behavior.
- The full-scale real API test asserts the returned details collection has the
  same identity as the collection inspected for SQL checksum/footer derivation.
  This verifies reuse rather than merely deleting a local name after duplication.
  The existing source-to-normalized checksum and final bucket-root checks remain.
- 12 read-model regressions plus real PostgreSQL cross-project patch/full-read
  parity and the complete 40,003-row HTTP test passed (14 tests). Full run read
  10,419.11 ms, normalization 6,764.65 ms, complete request 52,382.03 ms. Decoded
  body remains 53,640,718 bytes. This proves collection reuse and semantic parity,
  not a measured separate-process peak-memory or P95 improvement; 15s still fails.
- JUnit .codex/flow-reuse-native-unit.xml and .codex/flow-reuse-native-rows.xml;
  Ruff/diff checks passed. Remaining SQL conversion, normalization, client decode
  and final runtime activation need work. Final docs generation/Gate, migration
  rehearsal and release are pending. No production changes or deployment.

### Skip obsolete-node scanning on first FLOW registration

- The scope-locked absent-head branch now returns immediately after its first
  insert. It no longer builds the full identity parameter list and scans newly
  inserted nodes to delete supposedly old rows. The immediate FK proves no old
  nodes existed. Existing-head replacement retains the deletion query.
- Extended real PostgreSQL assertions reject that DELETE on first registration;
  a later complete baseline explicitly removes one node, preserves every other
  node's physical version and leaves the peer scope unchanged. Small and 40,100
  node cases pass along with actual HTTP profile negotiation (3 tests, 41.52s).
- Full-node initial registrations measured 3,908.21/3,989.36 ms versus preceding
  3,980.88/4,067.68 ms. This is a modest scan reduction, not a demonstrated full
  load/P95 improvement. No new complete 40k business-payload timing was needed
  for this branch: the full-node database path and small real HTTP path cover
  this change. The prior full-load result remains far above 15 seconds.
- JUnit .codex/flow-initial-no-prune.xml; Ruff/diff checks passed. Continue with
  the larger read/normalization/decode costs. Overall goal, desktop activation,
  final Gate/docs generation, migration rehearsal and release remain incomplete.
  No production writes, cleanup or deployment.

### Skip conflict-update arbitration for proven first FLOW registration

- Under the existing scope advisory lock, an absent head proves that its nodes
  cannot already exist because of the immediate FK. That first-registration
  branch now uses ordinary INSERT. Existing baselines and patches retain the
  original ON CONFLICT UPDATE with content-distinct predicate. FK/RLS, uniqueness,
  scope/version checks, transactions and unchanged-row no-op behavior remain.
- Full-node focused test: two 40,100-node scope registrations measured
  3,980.88/4,067.68 ms versus preceding 5,504.00/5,365.73 ms. Both small/full-node
  cases passed scoped updates, physical-version no-op and rollback checks.
- Real full HTTP 40,003-row case passed: node write 3,931.49 ms, registration
  4,246.97 ms, complete request 53,029.70 ms. Data advancement before notification
  delivery also passed. Four distinct focused/real-PG cases; Ruff/diff checks
  passed. JUnit: .codex/flow-node-insert-only.xml and .codex/flow-insert-only-api.xml.
- The optional EXPLAIN cursor accepts the internal first-registration flag and
  supports ordinary INSERT plans that omit the ON CONFLICT inserted counter;
  full persisted-state assertions remain in the integration path. No constraints
  or financial semantics were relaxed. Separate timing runs are not P95 evidence.
- First full-load performance still fails 15 seconds. Desktop activation and
  remaining P0-P9 terminals, final docs generation/Gate, migration/release remain
  pending. No production mutation or deployment in this slice.

### Attribute bulk hash writes with PostgreSQL EXPLAIN and shorten the feedback loop

- Existing full API test now optionally uses COSTFLOW_EXPLAIN_CONTENT_WRITE=1
  to execute the actual first node write once through EXPLAIN ANALYZE. It records
  scalar planning/execution/buffer/trigger counts, not SQL parameters or business
  bodies. The diagnostic asserts no conflicting tuples and returns actual
  inserted count, preserving the production call's first-registration result.
- Full 40,003-row test passed: node-write wall 5,336.23 ms; PostgreSQL execution
  5,035.51 ms, planning 6.41 ms, 40,003 inserted nodes, four shared read blocks.
  FK trigger work was 1,587.45 ms across 40,003 calls. Thus database execution is
  the dominant portion here; FK checks explain part, not all, of that execution.
  No constraint was disabled. Full request remained 54,930.60 ms and fails 15s.
- Extended the existing scoped index/patch/rollback test with 40,000 additional
  nodes, retaining real PostgreSQL, two independent scopes, unchanged-row
  physical-version checks, identical-registration no-op, and rollback checks.
  Small and full-node cases pass in 33.06 seconds together, reducing the next
  write-strategy feedback cycle relative to the ~101-second full FLOW test.
  A fixture-only list/context error in the first expanded run was corrected by
  constructing a real FlowRowStore; both cases passed afterward.
- Evidence: .codex/flow-content-write-explain.xml and
  .codex/flow-content-node-only-final.xml. Ruff/diff checks passed. This is
  diagnosis/test work, not a product speed fix; next compare insertion strategies
  while retaining FK/RLS, scope locking, OCC and no-op semantics. No production,
  migration, release or final Gate. Overall P0-P9 remains incomplete.

### Account for complete FLOW root and registration latency (overall incomplete)

- Extended the existing full PostgreSQL/API test with payload construction,
  normalized source-parity hashing, server/client bucket-index construction,
  registration, input fences, head reads, index persistence and node-write
  timing. No parallel runner or business behavior change. Async wrappers await
  the original calls; payload construction and persistence are inclusive parent
  stages, so their child durations must not be added a second time.
- Two full 40,003-row negotiated-v4 runs passed. Latest result: complete payload
  23,316.81 ms (read 10,985.03, normalize 6,055.38, normalized parity hash 1,891.07
  are contained stages), server bucket index 4,905.21 ms, encoding 8,512.78 ms,
  registration 5,584.52 ms, client decode 11,978.28 ms (including client bucket
  index 4,253.42). Complete request 54,608.67 ms, still fails the 15-second target.
- Registration now has measured attribution: node-write call 5,309.55 ms within
  persistence 5,557.00 ms. In-registration input fences measured 3.54/2.90 ms,
  head-lock reads 3.86/2.52 ms. Thus this fixture's unexplained registration time
  is concentrated in the bulk node insert/upsert path, not long head lock waits
  or input-fence queries. This does not yet distinguish PostgreSQL execution,
  JSON adaptation, index/constraint work or transport inside that call.
- Next investigate that exact bulk write with PostgreSQL execution evidence,
  preserving scope/foreign-key/RLS/OCC protections and unchanged-row no-op
  semantics; do not replace it with a speculative lock or network workaround.
  Remaining complete-payload time also needs attribution. Full-run host and
  in-process limitations remain; no production/P95/memory qualification.
- JUnit: .codex/flow-full-stage-accounting.xml and
  .codex/flow-registration-stage-accounting.xml. Ruff/diff checks passed.
  Tests/diagnostic documentation only; final source-shape generation and full
  Gate remain deferred to the final candidate. No production changes or release.

### Avoid recomputing every v4 row profile during emission (overall incomplete)

- Profile catalog construction now retains a signed-short reference per row;
  singleton/unadmitted profiles use -1 and remain inline. A final index remap
  preserves catalog ordering when earlier candidates are singletons. Emission
  reuses those references and precomputed field positions instead of rebuilding,
  bounding and serializing each row's profile a second time. At 40,000 rows the
  reference vector occupies 80,000 bytes; no business values are duplicated.
- Same 40,000-row description fixture, five samples: catalog plus reference
  generation median 951.69 ms before and 546.79 ms after. This is an isolated
  diagnostic, not a complete load or P95 acceptance measurement.
- 119 distinct bundle tests passed, including singleton-before-shared binding;
  real PostgreSQL negotiated v4 complete 40,003-row test passed (120 total).
  Encoding measured 8,024.41 ms versus prior 9,948.97 ms; full in-process request
  54,286.36 ms versus 58,803.74 ms. Other stages varied: read 10,879.46 ms,
  normalize 6,247.17 ms, decode 12,106.56 ms. These separate full runs do not
  isolate every source of timing variation or establish P95. Decoded body remains
  exactly 53,640,718 bytes; gzip 3,646,602 bytes. JUnit:
  .codex/flow-profile-singlepass.xml and .codex/flow-profile-singlepass-40000.xml;
  the additional singleton test passed separately.
- Ruff/diff checks passed. Full-load 15-second target remains unmet. Desktop
  activation, other package terminals, final Gate, migration rehearsal and
  production delivery remain incomplete; no deployment or production writes.

### Wire explicit v4 row-profile HTTP negotiation (overall implementation incomplete)

- Snapshot requests may explicitly select normalized-row-arrays.v4 through
  X-CostFlow-Flow-Row-Encoding. Unsupported encodings and requests without the
  complete bundle protocol fail visibly. Unspecified requests retain v3. The
  materialization cache key includes encoding; response Vary includes its header.
- HttpxCloudRuntimeAdapter has an opt-in profile flag requiring complete bundle
  support. Every streamed attempt, including session/transport retries, carries
  negotiation. The decoder checks the actual header frame and rejects silent
  downgrade before accepting a candidate. Existing end/EOF/root checks remain.
- 118 bundle tests and 51 existing transfer tests passed. Real PostgreSQL tests
  passed for a small current-presentation scope and the full 40,003-row scope
  (171 total). Small-scope requests alternate v3/v4 against the same service to
  verify cache separation, and reject invalid/non-bundle negotiation. The first
  small test failed because it expected FastAPI's nested error shape; it was
  corrected to assert the application's existing top-level code response.
- Negotiated native server v4 measured read 10,531.40 ms, normalization 7,256.56
  ms, encoding 9,948.97 ms, decoding 12,667.69 ms, and complete in-process request
  58,803.74 ms. Body 53,640,718 bytes; gzip 3,646,618 bytes. This remains far above
  15 seconds and does not establish a speed improvement over v3. Host/resource
  and in-process measurement limitations remain; no P95 or separate memory pass.
  JUnit: .codex/flow-profiles-negotiation-pg-final.xml,
  .codex/flow-profiles-negotiation.xml, .codex/flow-profiles-transfer-regression.xml.
- Ruff and diff checks passed. The desktop build_cloud_runtime factory still
  uses existing defaults; capability rollout/default activation is pending.
  No production write, migration, signing, deployment, final Gate or final docs
  generation occurred. Continue removing per-row encode/decode work and wire
  the verified runtime activation before claiming a P4/P5 user terminal.

### Add optional bounded v4 shared row-description codec (overall implementation incomplete)

- Implemented normalized-row-arrays.v4 as an explicit encode option; default
  remains v3. A shared data-only row profile may contain a fixed allowlist of
  display/permission-description fields. Row/entity IDs, mutation descriptors
  and per-row targets/payloads remain outside the profiles. Profiles reconstruct
  the exact prior normalized row before its existing content/root verification.
- Catalog construction is bounded to 256 profiles, 8 KiB conservative size per
  profile and 256 KiB aggregate profile JSON. Unique, oversized and over-capacity
  profiles stay inline. Decoder validates allowed fields, catalog bounds,
  duplicates, integer references and null placeholder targets, then shares
  immutable profile values. This changes representation, not server authority.
- 110 focused bundle tests passed, covering v3 default behavior, canonical/root
  parity, immutable reuse, identity injection, duplicate/missing catalogs,
  malformed references, target collisions, altered revisions, oversized content
  and capacity fallback. Current-v4 real PostgreSQL 40,003-row results were also
  re-encoded/decoded with the optional codec and compared in full (111 cases).
- That codec comparison reduced decoded body from 69,560,311 to 53,640,718 bytes
  and gzip from 3,990,787 to 3,646,598 bytes. Decode measured 12,188.64 ms versus
  12,056.67 ms for the ordinary response, so no decode speedup is claimed. The
  optional encode took 15,048.58 ms on the already frozen client payload; this
  is not comparable to server encoding of native inputs. Ordinary API request
  remained 53,080.24 ms. JUnit: .codex/flow-profile-codec-40000.xml.
- HTTP feature negotiation, encoding-specific cache selection and runtime
  advertisement are NOT wired yet; server requests still emit v3. This is an
  intermediate codec implementation, not an enabled P4 terminal or performance
  acceptance. Same-input and negotiated end-to-end measurements remain required.
  Ruff/diff passed; final Gate, production/migration and release were not run.

### Measure full-population FLOW representation components (overall implementation incomplete)

- Added opt-in COSTFLOW_FLOW_REPRESENTATION_STATS=1 diagnostics to the existing
  current-v4 full-scale test, outside user-path timing. Counts inspect all
  40,003 rows and emit only aggregate byte/count measurements, not business
  values or identities. Component reconstruction reuses the production vector,
  row-array and edit-binding functions rather than estimating from sample rows.
- Two real PostgreSQL full-population runs passed. The first found 28 row fields,
  88 value fields, 4,640,348 dense slots, zero absent slots and zero present null
  values. Exactly repeated top-level/value fields contributed 3,257,992 JSON
  value bytes (600,045 occurrences), only about 4.7% of the decoded body. This
  rules out missing/null padding and simple structural duplication as sufficient
  explanations for the remaining approximately 70 MB representation.
- The component run measured row descriptor arrays 24,837,028 bytes, business
  value arrays 18,288,537 bytes, edit bindings 24,726,172 bytes, absent-index
  containers 280,021 bytes and vector-reference containers 280,033 bytes. These
  are individual JSON component sizes, not additive exact wire accounting for
  all separators/header/dictionary framing. Entire decoded body was 69,560,311
  bytes; request-to-result 53,597.94 ms. JUnit: .codex/flow-components-40000.xml.
- The next protocol work should target row descriptions and edit bindings,
  preserving row-specific target/OCC/permission differences. Their measured size
  does not imply all of them are redundant. Do not silently extend existing v3
  encoding or truncate business values; any incompatible compact representation
  needs explicit client/server negotiation and old-client coverage.
- Ruff/diff passed. This checkpoint changes diagnostics only and demonstrates
  no product speedup. V2 implementation, clean-host thresholds, final Gate and
  release remain incomplete; no production mutation or migration was performed.

### Share immutable empty FLOW metadata containers (overall implementation incomplete)

- Native empty dictionaries/lists/tuples were repeatedly frozen into separate
  objects, including duplicate empty style/option containers in each row and its
  values. Freeze now reuses one immutable empty dictionary and one immutable
  empty list. These objects contain no account/business data; nonempty values
  and custom container subclasses retain existing recursive isolation semantics.
- The new contract test first failed identity sharing, then passed immutable
  mutation rejection, source-edit isolation and custom-length subclass content
  preservation. One hundred bundle tests and the current-v4 real PostgreSQL
  40,003-row complete case passed (101 distinct cases); Ruff/diff passed.
- Full decoded bytes stayed 69,560,311 with complete hash/end validation. This
  run measured decode 12,398.65 ms and request 53,485.65 ms, compared with the
  preceding 13,273.32/56,556.00 ms sample. These single samples on the anomalous
  host do not establish P95 or causal whole-path improvement. The eliminated
  empty allocations are proven, but separate client/server peak memory has not
  been qualified. JUnit: .codex/flow-current-v4-empty.xml.
- Complete loading still exceeds 15 seconds substantially. Encoding probes,
  nonempty representations and other V2 work remain; no final Gate, migration,
  deployment or production mutation was performed.

### Reduce per-descriptor edit-template key allocation (overall implementation incomplete)

- The measured encoding hotspot built (field-name, value) tuples for every
  fixed descriptor field in both catalog and binding passes. Replaced these
  internal dictionary keys with fixed-position values, validating present fields
  as strings in the same pass. Absence has an internal None marker; explicit
  non-string values still take the lossless inline compatibility path. Serialized
  template descriptors and per-row entity/revision/payload bindings are unchanged.
- Five diagnostic 10,000-row catalog samples had median 205.82 ms before and
  119.78 ms after. These repeated fixture rows isolate catalog cost only and
  are not the full-scale acceptance result. Ninety-eight existing bundle tests
  plus a new absent/empty/invalid optional-value distinction test passed.
- Real PostgreSQL current-v4 40,003-row complete case also passed (100 distinct
  focused/integration cases total). Encoding measured 7,232.50 ms versus the
  preceding 8,018.07 ms baseline; decoded bytes remained exactly 69,560,311.
  However normalization measured 8,394.91 ms and overall request 56,556.00 ms,
  so no overall speedup or performance acceptance is claimed. Host/in-process
  measurement limitations remain. JUnit: .codex/flow-current-v4-template.xml.
- Ruff/diff passed. The retained change removes demonstrated local allocation
  cost while preserving wire behavior; complete loading is still far above
  15 seconds. Other V2 paths, clean-environment thresholds and final Gate/release
  remain incomplete. No production mutation or migration was performed.

### Profile complete FLOW and distinguish current presentation from compatibility (overall implementation incomplete)

- Corrected the preceding measurement scope: complete-api-40000-root negotiated
  root/bucket transport but omitted X-CostFlow-Presentation-Contract, so its
  57,456 ms result measures legacy presentation compatibility. Added a separate
  complete-api-40000-current case on schema 083 that sends the same current
  presentation header as the runtime and asserts the returned v4 contract.
  Existing compatibility cases remain intact.
- Extended the existing stage wrappers with opt-in cProfile files using
  COSTFLOW_PROFILE_FLOW_STAGES=1; JUnit records their paths. Normal tests do not
  enable profiling. Added the client bundle-reader stage to existing timing.
  The profiled legacy full case passed (154.78 s test wall time). Profiles show
  28.4 million normalization calls, including 40,003 legacy display-alias calls;
  encoding spends heavily in bounded subtree probing and edit-template keys;
  decoding made 8.84 million freeze_flow_value calls. Profile timings include
  instrumentation overhead and are not acceptance measurements.
- The unprofiled current v4 complete case passed with 40,003 rows and verified
  end: request 54,533.59 ms, read 11,264.01 ms, normalization 6,249.39 ms,
  encoding 8,018.07 ms, decode 12,821.88 ms. Body sizes were 3,990,787 compressed
  and 69,560,311 decoded bytes. JUnit: .codex/flow-current-v4-40000.xml.
- Tried native-scalar-container batch freezing; 101 focused bundle tests passed,
  but the same unprofiled complete v4 case measured request 55,495.08 ms and
  decode 13,111.87 ms (.codex/flow-current-v4-freeze.xml). This did not demonstrate
  improvement, so the product change and its implementation-specific tests were
  removed. Only the useful profiling and current-protocol coverage are retained.
- Ruff/diff passed. No product performance improvement is claimed from this
  checkpoint. Further hotspot isolation is required; host-memory and in-process
  measurement limitations remain as recorded below. Whole V2, 15-second full
  loading, other thresholds, final Gate and release remain incomplete. No
  production change or migration was performed.

### Re-measure complete 40,003-row FLOW after display-path repairs (overall implementation incomplete)

- Ran the existing real PostgreSQL complete-api-40000-root case at source
  44f2606c. The isolated fixture and complete response passed: 40,003 rows,
  verified end/EOF, exactly one server and one independent client bucket build,
  and retained canonical hash parity. Test wall clock was 105.56 seconds;
  fixture setup and the separate reference-hash comparison are outside the
  recorded request-to-result duration. JUnit: .codex/flow-current-40000.xml.
- Recorded request-to-result 57,456.39 ms, complete read 11,360.20 ms,
  normalization 6,562.45 ms, compact wrapper 0.03 ms, bundle encoding 7,907.49 ms,
  and client decode/verification 13,675.78 ms. The collector's transfer field
  was 43,780.61 ms and includes waiting for server response preparation in this
  in-process HTTP fixture; it is not evidence of a 43-second network transfer.
  Compressed body: 3,891,118 bytes; decoded body: 69,440,258 bytes.
- This contradicts complete-load performance acceptance: the path remains well
  above 15 seconds even though it is complete and functionally consistent.
  Service normalization/encoding and client decoding need deeper CPU profiling;
  recorded server substages are not an exhaustive partition of server time.
  The result does not support blaming bandwidth or claiming UI-only repairs
  solved full-load latency. The test does not measure actual Qt grid application.
- Host svchost PID 25728 still had 37,128,183,808 private bytes when sampled.
  This run is diagnostic, not a clean-host P95 benchmark. Server and client run
  in one Python process, so its sampled memory cannot qualify either separate
  memory cap. No host service, production data, migration or release was changed.
  Other V2 implementation, clean-environment performance and final Gate remain
  incomplete; retain all original thresholds.

### Keep post-increment FLOW presentation current, including empty filters (overall implementation incomplete)

- Extended actual Qt grouping-toggle coverage after ACK/SSE. Four cases exposed
  user-visible errors: flat delivery left a stale grouping source, and an empty
  filtered source was treated as absent so regrouping restored the whole base.
  Test setup now explicitly disables hide-parent mode so the flat delivery path
  is truly exercised instead of inheriting a persisted display preference.
- Unfiltered successful delivery now refreshes the presentation source for both
  flat and grouped layouts. The source retains the existing canonical working
  list without duplicating every reference. Regrouping falls back to the base
  only when the source is absent, never for a valid empty list.
- Fourteen distinct focused Qt cases passed, with the nine increment cases
  additionally rerun after strengthening their flat/group/flat round trip and
  footer assertions. They retain latest leaf/group/footer amounts, empty results,
  persistent indexes before explicit control changes and no extra business GET.
  Ruff/diff passed. Other V2 implementation and full-scale qualification remain
  incomplete; no final Gate, migration or production mutation was performed.

### Patch complete FLOW display bases by verified row positions (overall implementation incomplete)

- Reproduced replacement of both controller base lists in eight root ACK/SSE
  cases, including grouped, filtered and filter-exclusion display. Negotiated
  complete FlowRowStore snapshots now supply their existing identity-position
  index to preflight both mutable display bases before grid/base writes.
- The preflight checks complete counts, unique changed identities and each
  target position's current identity. Only after both bases pass are changed
  positions replaced. Unchanged row objects and both list objects survive.
  Legacy snapshots retain their existing identity-scan compatibility path;
  malformed bases fall through the established authority invalidation route.
- A real 40,000-entry FlowRowStore fixture with display lists that reject
  iteration proves one position read per base for one changed row. Wrong second
  base identity and duplicate-change tests reject before base mutation. Thirteen
  focused Qt/preflight/control tests passed, with Ruff/diff green. The fixture
  measures this operation's shape, not whole-editor latency or full-data memory.
- RowStore candidate creation, formatting, grouped/filter display and other
  remaining V2 paths still require further work and full-scale qualification.
  No final Gate, migration, deployment or production mutation was performed.

### Count complete FLOW without materializing temporary tuples (overall implementation incomplete)

- Found two count-only consumers traversing and temporarily copying the whole
  snapshot into tuples: local completeness checks and download scope binding.
  Both now use the validated row sequence's length directly. Existing state,
  cursor and total-count checks remain in place.
- A 40,000-entry sized fixture that rejects iteration first reproduced the
  unwanted traversal. It now passes both consumers, wrong-total rejection and
  verified-empty handling. Thirteen focused Qt count/filter/control/ACK/SSE
  checks passed, with Ruff/diff green. This is a count-path contract check, not
  a full-business-data performance benchmark.
- Single-row increments still reconstruct both controller base-row lists, and
  complete display copies and full-scale qualification remain outstanding. No
  full V2 completion, final Gate, migration or production change is claimed.

### Index local selection ancestor traversal (overall implementation incomplete)

- Replaced both repeated whole-working-set ancestor loops (row identity and
  record identity selection) with the shared pure retain_row_ancestors helper.
  It builds a parent index once, visits each newly retained identity once, and
  returns original row references in original order. Display isolation still
  happens after selection. Missing/cyclic parent chains terminate without
  creating synthetic rows; authoritative identity validation remains upstream.
- A 40,000-row, 32-level fixture bounds identity reads independently of timing
  and verifies complete ancestor retention and reference preservation. Boundary
  coverage includes missing parents, cycles and empty selection. Fourteen
  hierarchy/cascade tests and thirteen Qt filter/control/increment tests passed
  (27 focused cases); the Qt path now also exercises record selection with a
  retained parent and no extra download. Its visibility preference is explicitly
  configured so hiding parents does not mask the retention assertion.
- Ruff/diff passed. This removes depth-times-full-table selection scans, not
  all filtering scans or mutable display representations. Whole V2, full-scale
  timing/memory, final Gate and release qualification remain incomplete. No
  production or migration change was performed.

### Isolate FLOW display values after header selection (overall implementation incomplete)

- Header-only local filtering still deep-copied excluded payloads after the
  preceding identity-filter optimization. Reproduced this through the Qt local
  repaint entry. Header filtering/sorting and hierarchy projection read input
  rows without mutating them; import flash was the mutating pre-filter step.
- Added opt-in result isolation to the existing header coordinator: select
  first, deep-copy its result, then apply import flash. Local FLOW uses this
  path. Other callers retain their prior isolation/order. Color filters still
  read cell backgrounds, while import flash modifies row background only.
- Fourteen Qt checks passed, including value/color header selection, excluded
  payload copy rejection, retained nested-value isolation, import highlight
  isolation, ACK/SSE/filter/group behavior and visible failure preservation.
  Twelve existing hierarchy/cascade/financial-filter tests also passed (26
  focused cases total), with Ruff/diff green. The color fixture was corrected
  to use the existing normalized uppercase filter-color representation.
- Unfiltered display isolation, hierarchy projection copies, repeated ancestor
  scans and complete-scale performance acceptance remain outstanding. This is
  not full P5 or V2 completion. No final Gate, migration or production mutation.

### Copy selected FLOW payloads after identity filtering (overall implementation incomplete)

- Reproduced unnecessary copying through the actual project/source/status
  filtering controller: an excluded row's payload still entered deepcopy before
  its identity was removed. Moved private display cloning after the read-only
  row/record selection and ancestor retention boundary. Header filtering,
  import flash, financial display binding and edit overlays still receive
  isolated mutable display rows; the verified base remains unchanged.
- The existing Qt filter test now rejects any deepcopy of its excluded payload
  and mutates a retained nested display value to verify deep isolation. It also
  retains its source/status/project filter and zero-extra-download assertions.
  Thirteen presentation/filter/increment tests passed, plus two existing visible
  failure and snapshot-preservation checks (15 focused cases). Ruff/diff passed.
- This reduces copies to the identity-selected working set. Header-only filters
  and unfiltered views still copy that whole set; selection scans, grouping and
  complete GridRow representation remain unresolved. No full-scale memory or
  timing claim, final Gate, migration or production change is included.

### Remove duplicate leaf copies in combined FLOW display controls (overall implementation incomplete)

- Traced mutable display operations before removing copies: import flash and
  edit overlays mutate GridRows, so the filtered base-copy boundary cannot
  simply be removed without replacement isolation. Combined hide-parent and
  cost-code-group controls, however, deep-copied each retained leaf twice.
- Hiding parents now retains leaf references when grouping immediately follows;
  grouping still creates one private display child per leaf. Ungrouped hiding
  retains its existing copy isolation. No financial, identity or filter rule
  changes were introduced.
- The existing Qt presentation test first failed its new one-copy-per-leaf
  assertion, then passed with original-data isolation, raw code preservation,
  stable derived identities and exact group totals intact. Twelve focused Qt
  presentation, local-control and ACK/SSE incremental cases passed, plus Ruff
  and diff checks. This removes one allocation layer only; full filtered-copy,
  grouping scans and all-scale performance qualification remain outstanding.
  No final Gate, migration, deployment or production mutation was performed.

### Preserve filtered grouped FLOW models during increments (overall implementation incomplete)

- Reproduced modelReset through the active-filter coordinator for both verified
  ACK and SSE updates. The separate grouped presentation fix did not cover this
  caller. Forwarded the incremental flag through the existing filtering entry
  into local row application; compatible FLOW models now use stable-identity
  reconciliation, with the existing reset path retained for layout/schema changes.
- Nine Qt incremental cases cover legacy events, flat/grouped root ACK/SSE,
  active header filtering/sorting and changes that leave the selected filter.
  They check no modelReset or business reload, correct row/group/footer values,
  persistent selection when retained and removal of empty groups when excluded.
  Excluded rows remain in the complete verified RowStore at the target revision.
  Three existing local filter/presentation controls also passed: 12 focused
  tests total, with Ruff and diff checks passing.
- The local filtered path still deep-copies mutable GridRows and scans its
  working set for filtering/grouping. This checkpoint does not remove those
  costs or establish full-scale timing/memory acceptance. Controlled amount
  delta fixtures do not expand the production root producer beyond its current
  supported fields. Remaining V2 implementation, final Gate and release are
  incomplete; no migration or production change was performed.

### Preserve grouped FLOW models on verified incremental repaint (overall implementation incomplete)

- Reproduced a final UI amplification: the grouped FLOW repaint rebuilt its
  display rows then used apply_authoritative_rows, causing modelReset even
  after a verified one-row increment. Legacy grouped events and new root ACK/SSE
  grouped cases all failed the no-reset test; flat cases already passed.
- The verified incremental caller now requests same-schema model preservation.
  When view columns, matrix state and flat/group layout agree, the controller
  uses the existing stable-identity reconciliation interface. The existing
  fallback remains for actual schema/layout changes and ordinary control
  initialization. No new financial or grouping algorithm was added.
- Five real Qt controller cases passed: legacy grouped event plus new root
  flat/grouped ACK and SSE. They assert correct leaf/group/footer values, no
  modelReset, a valid persistent leaf index and retained collapsed groups.
  Twenty structural/span/outline tests and two local grouping/filter-control
  regressions also passed (27 distinct focused cases). Ruff/diff checks passed.
- This removes the full Qt reset at the end of grouped incremental delivery;
  computing grouped display rows still scans the working set. Active filtering
  has a separate repaint path and remains to be optimized. No claim of bounded
  grouping time, four-million-cell memory performance or full user-visible
  selection/scroll coverage is made. Other V2 work, full-scale acceptance and
  final Gate/release remain incomplete. No migration or production change.

### Retain immutable FLOW rows during initial UI validation (overall implementation incomplete)

- Removed two temporary row-copy layers from negotiated complete FLOW UI
  validation. The row validator can retain an immutable row after checking all
  editable fields, revisions, mutation descriptors and row actions. The
  presentation validator can retain the complete FlowRowStore while checking
  identities, structural fields, source/record bijection and parent ordering.
- These retained paths require immutable FLOW inputs. They are not a wire trust
  flag and do not bypass any existing checks. Mutable/legacy inputs keep their
  existing normalized-copy behavior; other view validators still use the same
  domain-specific hierarchy rules. The runtime's complete root verification
  still precedes UI validation.
- New tests initially failed on the missing retained interface. They now prove
  row/store identity preservation and rejection of mutable input, self-parent
  hierarchy and unsupported edit operations. Initial root loading and subsequent
  ACK/SSE display continue sharing the original verified values, including exact
  native revision representations, instead of allocating legacy display copies.
- Thirty-eight focused UI/Qt/contract checks plus two real PostgreSQL/API cases
  passed (40 distinct cases). The database cases retain their complete-read
  oracle, consecutive note edits, cache/event convergence, rollback and changed
  row-only UI publication checks. Ruff/diff passed.
- This removes repeated business-row objects during validation, not its needed
  full-data validation pass or its small identity indexes. No full-scale memory
  reduction or P95 claim is made without measurement. Grid conversion, controller
  base scans, grouped/filter presentation, other scalar/organization/source
  paths and final V2 qualification remain incomplete. No migration, production
  change, generated-doc pass or final Gate in this checkpoint.

### Remove full-model identity scans from flat row edits (overall implementation incomplete)

- Fixed two reproduced GridModel defects: every same-shape row replacement
  rebuilt an identity map by scanning all rows, and a batch with a valid first
  row followed by an invalid/missing/duplicate identity left the first row
  changed without a dataChanged signal. Both focused repros failed before repair.
- Identity lookup is now maintained at structural publication: set_state,
  set_rows, equal-shape replacement, append and authoritative reconciliation.
  Ordinary row replacement and row_for_id reuse it. Legacy duplicated synthetic
  identities keep their loading/first-match lookup behavior, but cannot accept
  ambiguous authority patches. Structural reconciliation disables the lookup
  while changing order, then installs its final map.
- The complete incoming patch is validated before any model row assignment or
  signal. Valid batches retain existing indexes and emit only affected-row role
  notifications. An indexed row whose identity drifted outside publication is
  rejected instead of writing into the wrong position.
- Twenty structural/outline/span/widget tests and four real Qt cloud-entry
  regressions passed (24 distinct cases). The new 40,000-row fixture forbids
  iteration over the existing model during an edit and edit lookup; updates
  succeed while unchanged objects remain shared. Additional cases cover invalid
  batch no-drift and index freshness across append/move/delete/reset/replacement.
  This proves the bounded lookup behavior, not V2 end-to-end performance.
- The repository's staged-source Ruff lane passed with zero added diagnostics;
  the standalone entire-file check still reports pre-existing Grid lint debt.
  No adjacent mass-formatting was performed. Diff check passed.
- Controller base-grid reference scans, grouped/filter presentation rebuilds,
  initial presentation normalization, other scalar/organization/source paths
  and real-scale performance qualification remain incomplete. No migration,
  production change, generated-doc pass or final Gate in this checkpoint.

### Publish verified FLOW increments into the desktop view (overall implementation incomplete)

- Fixed an actual initial-display incompatibility: the public UI authority
  validator previously compared every envelope with the legacy canonical JSON
  hash, rejecting negotiated FLOW roots. It now verifies the complete root
  envelope for that protocol while retaining row/presentation, scope, count,
  footer and independent-preference validation. After validation it retains the
  exact immutable RowStore, not legacy copies that stringify row revisions.
  Preference-only updates also preserve this business root.
- Added a local typed FlowDisplayDelta carrying the verified target envelope,
  exact base root and changed rows. HTTP decoders do not accept this marker.
  Runtime ACK and scoped event delivery supply it after cache activation. The
  desktop state checks active scope, baseline, event identity, unchanged shared
  preferences and each changed row against the target store, then publishes
  that same store without scanning/normalizing all unchanged rows again.
- The existing controller incremental entry now accepts this local type. It
  builds GridRows only for the changed rows and uses the existing flat-grid
  replacement/role update path. The mutation completion branch accepts the
  already committed FLOW display instead of scheduling another complete view
  load. Existing legacy event behavior remains available.
- Two real PostgreSQL/API cases passed with initial root UI validation,
  preference-root preservation, consecutive actual note receipts, separate
  ACK/event caches and UI state publication. An observer confirms one row
  validation per note and identity sharing with the target RowStore. These
  cases retain their rollback, full-read oracle and no-extra-download checks.
- Three Qt cases passed through the existing event/display methods: legacy
  grouped update plus root-protocol flat SSE and ACK display entry. Flat root
  updates show the correct leaf/footer values, emit no modelReset, retain a
  persistent model index and reuse the target RowStore. The Qt fixture uses
  controlled verified envelopes; it is not production or a real-scale GUI run.
  Another 34 public UI contract regressions passed, for 39 distinct focused
  cases. Ruff/diff checks passed.
- Remaining amplification is explicit: legacy validation still makes temporary
  row copies at initial load; controller base-grid collections and flat-model
  identity lookup still scan references; grouped/filtered refresh still uses
  broader presentation rebuilding. Selection/scroll/color requirements across
  all edit fields and all views need full entry testing. Organization/scalar
  field expansion, source delta cutover and scale/performance acceptance remain
  incomplete. No migration, generated-doc pass, final Gate or production change.

### Activate note FLOW roots through client ACK and scoped events (overall implementation incomplete)

- The real runtime submit and scoped subscription paths now consume the note
  FLOW scope patches, validate their operation/leaf/project/revision/publication
  bindings, and assemble candidates over the exact complete base root. Shared
  context subtrees are retained only when their references match. Native footer,
  row checksum and full envelope bindings are checked before activation.
- Added explicit requested `project_ids` to the new scope patch: default and
  explicit project selections can have identical business roots but distinct
  server heads. The client selects the matching requested scope. No organization
  row image is manufactured from a project image.
- Activation reuses the encrypted bucket cache and checks both its base root
  and event cursor inside SQLite's write transaction. In-memory installation
  also checks scope invalidation epoch and baseline object identity. An SSE
  installed before a late ACK remains valid only if that exact target was
  already verified and no intervening invalidation occurred.
- Exact server-admitted base roots can bridge notification-only cursor gaps in
  FLOW, as already done for verified project roots. Other event consumers retain
  their own cursor. Different roots, missing/invalid scope bindings and corrupted
  target hashes cannot certify the candidate. No full manifest/body request is
  needed for these accepted note patches.
- Two real PostgreSQL/API cases passed, including two consecutive note edits,
  actual persisted event payloads, separate runtime/cache instances for ACK and
  subscription, late ACK and duplicate event behavior, both project-selection
  variants, malformed receipt rejection, target-root corruption, and the existing
  transactional rollback/full-read oracle. Both runtime adapters remain at one
  initial manifest and body fetch. Their transport fixtures feed actual database
  receipts; this is not two desktop processes or production SSE/network evidence.
- Twenty-three cache regressions passed plus a new real SQLite cursor-race test:
  a concurrently advanced disk cursor rejects the candidate and retains old
  encrypted blocks/head. Total 26 distinct focused cases passed. Ruff/diff pass.
- UI still receives a complete verified snapshot notification on the new SSE
  path; Qt local repaint and selection/scroll preservation need end-to-end work.
  Other scalar fields, organization FLOW roots, source updates, missing-event
  recovery, production-scale time/memory qualification, final docs/Gate and
  release remain incomplete. No migration, production write or deployment here.

### Publish project FLOW roots inside real note transactions (overall implementation incomplete)

- The scalar remark path captures existing current-user project FLOW heads
  before acquiring its own write guard, admits their exact registered data
  fences after the FLOW publication counter lock, and publishes exact row,
  timestamp, rollup and summary changes within the authoritative transaction.
  Only existing unfiltered project scope variants are supported here; organization
  scopes and financial edits do not reuse project row images or note semantics.
- The head's data fence is re-sealed after the note's actual publication. A
  subsequent note can build on that committed root without an intervening
  complete FLOW GET. Notification allocation remains outside the data fence;
  receipts use the existing enclosing-event binding. Stale optional heads
  produce no scope patch; they never certify an incremental success.
- Added project-scoped `flow_scope_patches` to the existing hashed ACK/outbox
  payload. Shared dictionaries stay referenced, and the same native summary
  builders and exact normalized leaf images are used. No new financial version
  or separate cost algorithm is introduced for notes.
- Two real PostgreSQL/API cases passed on schema 083. The project case applies
  two successive actual note receipts with no complete GET between them, then
  compares the resulting context and root against an independent complete read.
  Injected outbox failure after root writes restores FLOW heads, digest nodes,
  typed rows and projected leaves. Existing ACK integrity validation and the
  128 KiB fixture response bound pass; this is not real-scale latency evidence.
  The organization case preserves exact native-image and financial-edit parity.
- Five existing schema-077 atomic tests passed for notes, amount changes and
  project moves, including failure and idempotency coverage. Ruff/diff checks
  passed. Tests remain focused; final generated docs and Gate have not run.
- Client validation/automatic activation of the new scope patch is still to
  be connected. Cold manifest metadata is still invalidated by a root patch;
  organization scopes, other scalar fields, source deltas, independent clients,
  memory/performance qualification and the remaining V2 work are unfinished.
  This checkpoint changes no production data or deployment and adds no migration.

### Reconcile a mutation's own dependency increment during FLOW admission (overall implementation incomplete)

- FLOW data-baseline admission can now receive the caller's newly acquired
  non-global write guard. It verifies the guard's connection, transaction,
  exact versions and held-write identity, then reconciles only its selected
  project/comparison bookkeeping increments against the registered input vector.
  A baseline value must advance by exactly one; earlier competing increments
  remain stale. Untouched absent/zero representations are retained unchanged.
- The original registered root/fence must still match. Source manifests,
  projection versions, read-only dependencies and financial-generation binding
  are not rewritten or ignored. A preheld guard is rejected by this new entry;
  callers cannot use an ambiguous earlier lock acquisition as proof of their
  own increment. The existing unguarded read-only validation remains available.
- The real patch preparer forwards this guard and counts its validation query.
  The existing SQL observer verifies actual statement counts, including the
  small input read; no new body scan, dependency write or commit is introduced.
- Twelve focused PostgreSQL/API cases passed across old/new schemas, project/org
  scopes and ready/unavailable finance. Real guards permit their own increment,
  reject a previously advanced dependency and an extra projection publication,
  and restore fixture state on rollback. Legacy compact patch/rollback tests
  remain passing. Ruff and diff checks passed. The simulated intervening
  dependency is not claimed as independent-client concurrency acceptance.
- Actual scalar/source integration still must capture its baseline before
  input mutation and follow source/project/publication-before-content lock
  ordering. Complete context/root publication and client activation remain
  incomplete, as do scale/performance acceptance and final Gate/release.
  No migration, generated-doc pass or production change in this checkpoint.

### Admit FLOW patch baselines by registered and current data inputs (overall implementation incomplete)

- The patch preparer accepts a server-captured `FlowContentRead` and checks its
  exact scope, registered root/data fence and current projection/source/
  dependency inputs before using the persisted context. A matching digest root
  cannot bless data published since that root was registered. Missing pre-083
  data fences are rejected by this entry; legacy calls retain their old contract.
- Pure notification movement leaves this data check valid. Authorization,
  financial readiness, dependency guards and ACK/SSE event continuity remain
  separate caller obligations; this helper is not an alternative permission or
  freshness mechanism. Its extra small input query is counted in the patch's
  SQL and read-row metrics, without loading digest buckets for metadata-only work.
- Twelve distinct focused cases passed, followed by eight API cases with the
  added real-preparer/count/scope assertions. Registered real project/org bundles
  in ready/unavailable financial states survive notification-only movement but
  reject a new committed projection while their old root is still in the table.
  A metadata-only prepared candidate uses the baseline root and rejects another
  role's scope; no fictional financial mutation is published by that test.
  Existing compact receipt/envelope and rollback cases remain passing. Ruff
  and diff checks passed; old and new PostgreSQL schemas were exercised.
- The actual scalar/source producer still needs to place this admission around
  its own dependency-version increments and assemble the entire target context
  and root in the owning transaction. Do not wire it after those increments and
  mistake the operation's own version change for a stale external writer.
  No direct full-cache activation, performance acceptance, final Gate,
  generated-doc pass, production migration or release is claimed.

### Separate registered FLOW data-input identity from delivery state (overall implementation incomplete)

- New additive migration 083 stores one nullable 64-character `data_input_hash`
  per complete FLOW scope head. It stores no source payload, record inventory,
  task list or project proof copy. Existing heads start without this fence.
- A successfully fenced full registration computes `flow_data_inputs.v1` from
  scope identity, the existing projection/source/dependency identities and
  financial generation. Pending/delivered notifications remain in the original
  input hash and before/after checks; they are not interpreted as data changes.
  The new digest is an input identity, not standalone readiness or authorization.
- The same registration transaction writes the new field only when different.
  Compatibility detection uses the existing small input query. Pre-083 schemas
  continue the original read path and cannot advertise a missing data fence.
  New root writes without a revalidated data fence clear it in the same head
  update. Failed registration and injected outbox failure preserve the prior
  head/fence through rollback; old protocols and old migration files are intact.
- Sixteen real PostgreSQL/API cases passed across 080/083: project/org reads,
  ready/unavailable finance, notification-only stability, a new publication
  changing the data digest, fenced-registration races and compact patch rollback
  with receipt/envelope delivery. Fifty existing shadow-gate checks also passed
  (66 focused cases total). Ruff and diff checks passed.
- Migration 083 ran only in test-owned local schemas. No production migration,
  physical disk reclamation, full Gate, generated-doc pass or release is claimed.
  The scalar/source producers still need to validate and advance this data
  fence while assembling the complete context/root; clients must still verify
  their scope and event/version continuity before activating an incremental cache.

### Emit precise project FLOW footer changes from scalar commits (overall implementation incomplete)

- Real scalar ACK/project events now carry `project_flow_footer_delta.v1`:
  decimal-string changes to displayed split and original FLOW amounts, plus
  leaf membership count. It consumes the already-captured before/after leaf
  and the server's existing same-source membership result; no extra SQL or
  complete-row scan is added.
- Full/unfiltered and filtered footers share the extracted split-cent helper
  with the delta producer. Existing semantics remain: each split uses half-even
  cent precision; each source amount uses the existing half-up cent rule and
  is counted once per scope. Sub-cent values are not rounded after subtraction.
- Moving one leaf subtracts/adds its split locally. Original amount changes only
  when that source leaves/enters the particular project. A project's delta is
  explicitly not an organization aggregate: sources shared across selected
  projects require scope-specific membership when constructing the org patch.
- Client verification checks the project binding, decimal representation and
  membership delta against the same ACK's upsert/delete identity. Existing
  envelope hashing and project event filtering cover the new fields.
- Nineteen focused cases passed: two real API note/amount project and org bundle
  comparisons; five atomic note/amount/move, idempotency and rollback cases with
  before/after project footer equality and malformed-delta rejection; twelve
  native read/money cases including sub-cent ties, negative original amounts,
  shared-source movement and 4000-to-3500 independent split adjustment. Ruff and
  diff checks passed. No timing threshold is claimed from these fixtures.
- Complete FLOW scope-root publication and direct cache activation are still
  incomplete. These project-local inputs must not be treated as a complete org
  patch or activated without verified scope/root/version metadata. No final
  Gate, generated-doc pass, migration, production write or release.

### Publish affected FLOW rollups in real scalar ACK and scoped events (overall implementation incomplete)

- Scalar publication now reads authoritative FLOW totals for the old/new leaf
  projects in its existing transaction and includes each project's own
  `flow_rollup_after` in the hashed delta. The fields are the existing complete
  reader's project ID, raw split sum, visible leaf count and maximum leaf output
  revision. No finance is approximated from previously rounded totals.
- The transaction-owned reader accepts explicit project identities; empty means
  no query, not all projects. A nonempty call makes one parameterized aggregate
  query over only those projects, using the existing partial project index.
  Organization complete reads share the same SQL/formatting, retaining their
  existing projection-error translation. Source joins also bind organization.
- The client validates owner, nonempty count, finite amount and publication
  revision, rejecting a missing total when an edited leaf remains. Project
  event filtering naturally retains only its own rollup; the top-level ACK
  does not gain an organization-wide total or another scope's row payload.
- Fifteen focused cases passed: two real API project/organization bundle
  comparisons for note/amount edits; five atomic note/amount/move, event,
  idempotency and rollback cases with malformed rollup rejection; one real
  exact-read query/count/scope check; seven existing native read-model cases.
  The mutation envelope remains under the existing 128 KiB fixture assertion.
  Ruff and diff checks passed; this is not a 200 ms or full-scale measurement.
- Rollup authority is now emitted by the real mutation path. Complete FLOW
  scope-baseline admission, complete context/root production and direct client
  activation still remain. No final Gate, generated-doc pass, migration or
  production change; overall V2 remains incomplete.

### Rebind complete FLOW logical identity when constructing bucket deltas (overall implementation incomplete)

- Real scalar-edit bundle comparisons exposed a missing delta-context update:
  `bind_compact_flow_patch_context` rebound row checksums but retained the old
  `base_logical_hash` and native `output_revision`. Advancing data revision with
  those stale fields cannot yield the same root as a complete authoritative read.
- Complete native reads and compact delta binding now share the existing
  `flow_projection.logical.v1` calculation. Its canonical schema and encoding
  are unchanged. Negotiated independent-revision patches update the native
  revision, complete base count and logical identity alongside row checksums;
  server-filtered query contexts are rejected by this complete-only path.
- Four PostgreSQL checks passed: real project/organization note and amount
  commits compared against complete bundles, plus persisted compact delta and
  outbox rollback cases. Seven native read-model checks and three bucket/context
  bundle checks passed (14 total). Ruff and diff checks passed.
- The parity test deliberately takes the other target metadata from a separate
  full read, then proves stale logical bindings are repaired. It does not pretend
  to construct all financial/rollup metadata from the mutation. Scope baseline
  admission, complete mutation-context production, actual FLOW ACK/SSE root
  publication and cache activation remain required. First-edit whole-record
  materialization also remains: it protects legacy topology retirement and
  cannot be narrowed without preserving that source/identity behavior.
- No full-scale benchmark, final Gate, generated-doc pass or production change.

### Decouple complete FLOW cache freshness from notification delivery (overall implementation incomplete)

- A real PostgreSQL registration reproduction rejected a newer independent FLOW
  revision when the notification cursor had not advanced. Complete registration
  now permits a strictly newer numeric data revision at the same cursor, while
  retaining expected-root CAS and rejecting data/cursor regression or revision
  schema downgrade. Legacy event-bound roots keep their prior ordering rules.
- Extending the real complete-bundle API test exposed another stale path: its
  memory-cache key used delivered events and financial generation but omitted
  the already-available source/projection input fence. A newly committed FLOW
  publication could therefore return the prior complete bundle until delivery.
- Negotiated root requests now capture the existing small input fingerprint
  before cache lookup and include it in the key. The same capture is reused for
  full-read registration, whose before/after source and event checks remain.
  This adds a small identity read on cache hits, not a full data scan; cold
  manifest requests still use their independent persisted-head verification.
- Twelve distinct focused cases passed (13 executions across the two final
  runs): project/organization API reads with finances ready/unavailable, a new
  data publication before delivery, monotonicity/schema rejection, existing
  scoped digest rollback, real note/amount bundle parity, and registration race
  rejection. Metadata-only generations and later delivery preserve row xmin.
  Ruff and diff checks passed. Initial red/API failures were retained locally.
- These changes remove stale full-cache reuse and the registration ordering
  failure. They do not yet produce scalar/source FLOW root deltas or prove
  no-full-GET editing, real-scale latency, independent-client convergence, final
  Gate or release. No production data or deployed protocol defaults changed.

### Bind scalar ACK and events to the actual FLOW publication time (overall implementation incomplete)

- The scalar writer now obtains `created_at` with `INSERT RETURNING` in its
  existing FLOW publication statement. It adds no read query and does not use
  the independently generated project presentation timestamp as FLOW identity.
- ACK and project-filtered events carry `flow_publication_binding.v1` with the
  committed FLOW output revision and ISO timestamp. The client verifies the
  timezone and agreement with every included project FLOW identity revision.
  Older responses without this optional binding retain compatibility.
- Real complete-bundle comparisons first exposed a space-versus-T datetime
  serialization mismatch. The writer now uses the same ISO representation as
  the full read model, preserving byte-for-byte hash inputs.
- Two PostgreSQL/API project and organization cases passed; five atomic edit,
  event, idempotency and rollback cases passed, including rejection of rehashed
  conflicting revisions and timezone-free timestamps. Eighteen existing FLOW
  worker checks passed. Ruff and diff checks passed (25 focused checks total).
- This supplies a required metadata input; it does not yet publish complete
  FLOW scope-root patches or activate full-cache deltas. No full-scale timing,
  final Gate, generated-doc pass, production migration or release is claimed.

### Stabilize automatic warnings and declare scalar FLOW normalization scope (overall implementation incomplete)

- A real edit followed by complete bundle reads exposed an unrelated sibling
  row changing on the first note edit. The FLOW reader used an empty warning
  value until a manual split record existed, ignoring the published automatic
  warning flags. First-edit materialization then made the same flags suddenly
  appear. The shared detail SQL now falls back to the published leaf flags;
  explicit manual flags retain precedence. This preserves warnings rather than
  suppressing them or treating representation drift as financial changes.
- Scalar `flow_leaf_change.v1` now declares its project normalization scope and
  presentation contract. The client verifies this declaration with row identity.
  A project image must not be used directly for an organization root: the native
  cursor binding differs, and contract visibility can differ too. An independent
  exact organization read is verified against the organization bundle instead.
- New real bundle/API checks explicitly negotiate current presentation v4.
  Earlier diagnostic requests omitted that header and therefore used legacy
  formatting; those failures were not treated as current-protocol row parity.
  Current project/organization checks each perform real note and amount commits,
  retain a sibling's nonempty automatic warning, verify only the intended leaf
  changes and record changed metadata paths without business payloads.
- Eleven publication/read cases passed; three atomic cases then passed covering
  note success, injected outbox rollback, project movement and rehashed wrong-scope
  image rejection. Ruff and diff checks passed. The context evidence identifies
  time, FLOW/logical revisions, rollups, footer hashes/amounts, financial bindings
  and status bindings as required update inputs. It is not root publication from
  the edit itself: these checks deliberately fetch complete results as references.
- Actual scope-root mutation producers, cache activation without full GET,
  source-update integration, scale/independent-client acceptance and final release
  remain incomplete. No full Gate, generation pass or production change.

### Keep available financial summaries in negotiated complete FLOW (overall implementation incomplete)

- Real PostgreSQL/API cases exposed HTTP 400 for both project and organization
  complete bucket-row requests after financial publication: the data-revision
  binder accepted only `scope_status_flow_only.v1`, rejecting the normal ready
  financial summary. Earlier complete-FLOW checks used unavailable finances and
  did not cover this state.
- The binder now verifies each supported summary with its existing validator.
  Ready summaries must also match the exact financial contract scope, revision
  and hash before rebinding the FLOW data revision. Financial values, their
  revision and the shared contract object are retained. No financial query or
  recomputation is introduced; unavailable finances remain explicitly unavailable.
- Four real complete-bundle API cases passed across both financial states and
  both scopes. They also reject a rehashed wrong financial revision, a missing
  ready contract and an unavailable summary carrying a contract. Notification-only
  changes retain the data root and physical digest nodes. Initial two ready-state
  failures and successful receipts are retained in task-local logs.
- Root publication for actual scalar/source changes, full-cache activation,
  scale performance, independent-client acceptance and final Gate/release remain
  incomplete. This reader fix is not evidence of their completion.

### Publish exact FLOW row images through real scalar ACK and events (overall implementation incomplete)

- The existing atomic scalar mutation now reads its exact project-scoped FLOW
  before image before the typed write, and its after image after authoritative
  FLOW/financial publication in the same transaction. Both use the existing
  shared detail SQL and runtime normalizer; no complete FLOW read is added.
- Each existing project delta carries `flow_leaf_change.v1`: stable row/project
  identity, base/target row hashes and the normalized after row. A source-project
  deletion carries no destination row. These immutable images travel through
  the existing hashed ACK, filtered event and idempotent retry record. The
  existing client verifier checks identity, ownership, hashes and deletion shape.
- Independent complete reads matched the before/after hashes across two real
  note commits and an amount edit. Twelve real atomic edit cases passed, covering
  every scalar field, cross-project event isolation, retries, rollback after
  outbox failure, malformed image rejection and the existing 128 KiB response
  bound. A subsequent 14-case run added independent complete-row/hash parity
  for every successful field and retained both existing ACK/event ordering
  variants. Two cases then passed with an added row/manual-revision consistency
  guard, including deliberately stale row content with recomputed hashes.
  In total 15 distinct focused cases passed; reruns are not additional cases.
  Ruff and diff checks passed. These checks do not establish full-scale latency
  or independent-client acceptance.
- This is a project-scoped row image, not an organization-scoped complete delta.
  It must not activate a complete FLOW cache by itself. Scope-specific context,
  root publication, sibling changes, shared metadata, real row-store activation,
  source-update producers and final performance/release qualification remain open.

### Bind exact and complete FLOW contract details to the same scope (overall implementation incomplete)

- A real PostgreSQL regression reproduced a project-scoped exact row exposing
  the name, supplier and amount of a contract belonging only to another project.
  The shared FLOW detail query now uses the existing contract-ledger visibility
  rule: the selected scope owns the header or a live allocation line. Out-of-scope
  references remain unresolved IDs. Organization-wide authorized reads and
  legitimate shared allocation headers remain available.
- Nine focused PostgreSQL cases passed, covering exact/complete normalized row
  and canonical-hash parity, foreign-project rejection, shared allocation and
  organization reads, plus existing supplier precedence and indexed history
  reads. Forty-one existing read-model tests and three focused complete/legacy
  reader parity cases passed. Ruff and diff checks passed. An overly broad
  parity selection also included the unchanged organization-wide 40k comparison;
  it was interrupted, not counted as passed. Its log is retained separately.
  No active test database connections remained after focused checks finished.
- This fixes an actual reader boundary needed before mutation delta wiring. It
  does not claim ordinary ACK/SSE integration, independent-client convergence,
  full-scale timing, final Gate, production rehearsal or release completion.

### Prepare FLOW data commits before notification delivery (overall implementation incomplete)

- A failing PostgreSQL check demonstrated that `prepare_flow_content_patch`
  required a future delivered cursor, which is unavailable inside the financial
  transaction. It now accepts explicit `event_sequence=None` only for negotiated
  bucket rows with independently bound, matching numeric data revisions. The
  target data generation must strictly advance; legacy/event-suffixed,
  ambiguous and stale generations are rejected before digest publication.
- These commits retain the head's last delivered cursor and use the existing
  root/revision/delta-sequence CAS for transaction ordering. Their immutable
  `flow_content_delta.v2` receipt declares `event_binding="envelope"` and has
  no target `event_sequence`: the eventual ACK or SSE envelope supplies its
  real delivered cursor. No outbox allocation ID is represented as a delivered
  cursor, and no notification publisher runs within the financial transaction.
  Existing v1 receipts retain their original cursor checks and shape.
- PostgreSQL verification covers rollback after a simulated outbox failure,
  two consecutive data changes before delivery, client row-store application,
  and later complete registration at a newer delivery cursor. The latter keeps
  both physical digest rows and the already advanced delta sequence unchanged.
  Five focused publication/API cases passed; the two transaction variants were
  rerun successfully after adding malformed/stale generation assertions.
- This is a publication component result, not a completed ordinary mutation
  path. Scalar/source callers still need to produce scope-authorized normalized
  rows and metadata, publish them in their owning transaction, and route v2
  receipts through real ACK/SSE consumers. Existing freshness metadata is still
  invalidated when a digest-only patch commits. Final performance, independent
  clients, Gate, rehearsal, protocol cutover and release remain incomplete.

### Separate FLOW data generation from notification delivery (overall implementation incomplete)

- A real complete-bundle API test reproduced a no-data-change root transition:
  appending one project notification changed revision `1` to `flow:1:1`.
  Bucket-row responses now declare `flow_projection_revision.v1`, keep the
  published numeric FLOW generation as data revision, and retain notification
  ordering in the envelope's independent `event_sequence`. Legacy responses
  keep their existing revision representation.
- The first repair exposed a second binding in `scope_status_summary`. The
  existing flow-only summary validator first verifies the old identity; the
  existing builder then rebinds its count and scope to the data generation.
  Footer rebinding still goes through the bucket-row publisher. Shared
  dictionaries and rows are not traversed or copied by this metadata step.
- Bucket-row publication scope identity includes the revision schema, so
  previously staged heads are not silently reinterpreted. A new complete
  registration with the same manifest and a newer delivery cursor updates
  only its small head/freshness metadata. It preserves digest rows and delta
  sequence; older cursors and mismatched baselines still fail.
- Real PostgreSQL/API checks passed for both project and organization scopes:
  the event cursor advances, but data revision, complete context, content root,
  row values and physical digest-row versions do not change. Existing scoped
  digest publication and rollback checks also passed (**6 cases total**).
  Malformed generation/cursor strings have explicit rejection tests.
- Final focused protocol/runtime/API regression: **407 passed**, two existing
  large-scale cases excluded from this functional run. The real API/desktop
  encrypted-cache and reopen path also passed (**1 case**). Ruff and whitespace
  checks passed. No production, cleanup or full Gate action was performed.
- This removes a prerequisite conflict for transactional FLOW deltas. The
  ordinary scalar/source producer, its outbox/ACK/SSE routing and independent
  client convergence remain incomplete. It is not proof that a normal edit
  avoids complete downloads, nor a performance acceptance or default cutover.

### Align assigned-contract FLOW row representations (overall implementation incomplete)

- A real PostgreSQL comparison found that exact FLOW rows, normalized without
  the full candidate directory, differed from fully loaded rows: SQL JSON
  retained a null method and an integer amount, whereas the candidate catalog
  supplied an empty string and a floating display amount. Missing contracts
  also retained extra null fields. Equal-looking rows could therefore produce
  different bucket hashes and fail incremental activation.
- `_flow_detail` now uses the same assigned-contract display representation:
  unresolved references carry their identity and unresolved state; resolved
  entries normalize nullable text and the existing floating display amount.
  This does not change stored contract values or financial Decimal arithmetic.
- Assigned-contract SQL now follows the directory's exact supplier precedence:
  valid manual ID, valid direct ID, normalized name (vendor-ID tie break), then
  raw name. A stale manual ID can no longer suppress a valid direct supplier.
  Migration `082` indexes the existing trim/case name identity and tie break;
  it is an additional secondary index, not a new copy of the vendor directory.
- Focused PostgreSQL checks compare complete normalized rows and canonical
  hashes for raw, named, direct, manual and stale-manual suppliers, including a
  missing contract. The named case includes 10,000 unrelated suppliers and
  checks the actual query plan uses the new index. These checks cover assigned
  contract presentation; they do not prove full authorized-scope candidate
  changes, the actual scalar ACK/SSE path or its timing.
- Final focused results: **8 PostgreSQL cases passed** (five representation
  variants plus three complete-reader parity cases); **91 read-model and
  shadow-gate regression checks passed**. Ruff and diff whitespace checks
  passed. The index migration ran only in isolated local test schemas.
- Ordinary scalar/source publication still needs the complete FLOW scope/root
  producer and commit-versus-delivery cursor binding. No default protocol
  cutover, production migration, full-scale performance acceptance, final Gate
  or release was performed in this slice.

### Exact transactional FLOW rows and indexed history lookup (overall implementation incomplete)

- Added `PostgresReadModelProvider.flow_patch_rows` for transaction-owned
  readers. It reuses the complete FLOW detail SQL and `_flow_detail`, reads
  only explicit leaf IDs in the supplied organization/project scope, and does
  not read output heads, event cursors, full inventories, footer aggregates or
  source-record bundles. Empty identities return no rows; malformed scopes and
  non-transaction-owned use fail explicitly. It does not claim a complete view
  or replace the caller's authorization and publication fences.
- A real PostgreSQL test compares exact rows with independently complete
  results for organization, two project scopes and an empty scope. It observes
  an uncommitted recognized amount/code update, preserves the source amount and
  the other project's row, and excludes foreign/missing identities. Each exact
  read executes one SQL statement. This is a row-producer prerequisite, not
  proof that the scalar mutation endpoint now publishes a complete FLOW delta.
- `EXPLAIN ANALYZE` exposed an additional amplification: with 10,000 history
  rows, two selected leaves caused two sequential history scans (about 8.1 ms
  per loop in that failing local run). Migration `081` adds secondary indexes
  for reference, payload row ID and payload record ID. The same check then
  used a bitmap heap scan with no filtered history rows; the whole exact query
  measured 3.259 ms execution and 8.271 ms planning. These small-fixture times
  are neither a full edit P95 nor a production performance qualification.
- New PostgreSQL contract passed. The initial broader runs failed with
  `MemoryError` and a pytest output `OSError`; no green result was inferred.
  Serial read-model/shadow-gate regression then identified two stale mocks of
  the old snapshot table. Their SQL fixtures now follow the current version-head
  plus legacy-read relation, retaining persisted totals/revisions and the ban
  on live summary aggregation. The final regression passed **91 tests**.
  Serial complete-reader parity retry passed **3 PostgreSQL cases** with 1,010
  added rows, retaining all prior full-versus-page content and scan assertions.
  The 40,000-row performance case was not rerun under the host memory anomaly.
- Migration `081` has run only in an isolated local test schema. Ordinary
  scalar/source ACK and SSE producer integration, commit/delivery cursor
  binding, complete-size memory/performance, independent clients, final Gate,
  rehearsal, default cutover and production release remain open. No production
  or system-service change, cleanup or full Gate was performed for this slice.

### Persist compact FLOW context for transactional patches (overall implementation incomplete)

- A failing minimal check confirmed that the previous context still embedded
  full shared candidate catalogs. Negotiated bucket-row bodies now identify
  `flow_context_refs.v1`: all shared subtrees, including unknown fields, contribute
  hash references; mutable version/state/footer/financial-summary fields remain
  available. Presence and empty containers remain distinct. Immutable shared
  values memoize their canonical hash, avoiding rehashing on metadata-only changes.
- Payloads without this marker retain the existing context representation. The
  staged row-bucket scope identity includes the context schema, so earlier heads
  are not overwritten under a different meaning. Runtime/decoder verification
  still reconstructs and validates the full content root from actual body values.
- Migration 080 adds nullable `edit_context` only for compact contexts. Verified
  complete registration stores it; legacy heads keep null. No candidate catalogs,
  source records or business leaf bodies are copied into this column.
- Patch preparation can load the base context from its locked head. It reads only
  touched digest buckets, then binds the resulting row checksum into the small
  footer/context and recomputes the context/root without rebuilding a full index.
  CAS persistence updates the context with the changed digests in the caller's
  transaction. Manifest freshness metadata remains invalidated until publication
  supplies the exact new input fence; no stale-ready manifest is manufactured.
- Four actual PostgreSQL/API integrations passed with migration 080
  (`.codex/flow-compact-context-api.xml`). A separate PostgreSQL-to-client candidate
  check read only two SELECTs, wrote one head plus one changed digest, omitted
  a 1,000-option private catalog from the persisted context, matched an independent
  complete result and preserved the old context/root on injected outbox failure
  (`.codex/flow-compact-context-transaction.xml`).
- Transfer/cache/migration regression: 369 passed, two large cases excluded
  (`.codex/flow-compact-context-regression.xml`). Unknown-context-field tampering
  and unsupported context schemas are rejected. Ruff and whitespace checks pass.
- Still open: hook actual scalar/source financial transactions to FLOW scope
  patches and outbox/ACK/SSE application, qualify full-scale timing/memory and
  cross-client convergence, default cutover, final Gate and production-equivalent
  release/recovery rehearsal. Migration 080 has run only in local fixture schemas.

### Versioned bucket row checksums for complete bundles and incremental candidates (overall implementation incomplete)

- Added explicit `X-CostFlow-Flow-Row-Hash: flow_row_buckets.v1` negotiation,
  requiring complete FLOW root authority. Old root and legacy requests keep their
  existing flat-checksum contracts. The adapter defaults remain off and preserve
  negotiation through session/transport retry; a silent server downgrade fails.
- `FlowBucketIndex.row_content_hash` commits the row count and 256 bucket hashes
  under `flow_row_buckets.v1`. The new `flow_footer.bucket.v1` footer names this
  algorithm and binds the same row digest. Presentation and paging checksums are
  updated from these digests, then the final context/root is bound without another
  row pass. Ordinary candidate changes reuse unaffected buckets and row objects.
  Footer binding accepts the small verified manifest, so a transaction need not
  load all digest nodes or construct a complete index just to update this binding.
- Source-to-normalized flat checksum validation still runs once on the server.
  Negotiated client decode validates the body/end/EOF, full row bucket index,
  authoritative root and footer/row digest bindings without a legacy flat hash.
  Cache verification checks the same bindings. Complete root cache reopening
  bypasses legacy page reconstruction and duplicate complete-cache loading.
- Durable scope identity includes the negotiated row checksum schema only for
  the new mode. Existing scope hashes/heads are untouched; new and old roots
  cannot overwrite one another. Registration verifies mode and row digest binding.
  No migration or production mutation was needed for this compatible identity.
- Four PostgreSQL/API integrations passed (`.codex/flow-bucket-row-api.xml`).
  The subsequent actual runtime/DPAPI reopen test passed with one initial body
  GET, no reopened body GET and no client flat-row hashing
  (`.codex/flow-bucket-row-cache-reopen.xml`). These are small functional fixtures.
- Transfer/cache regression: 313 passed, two large cases excluded
  (`.codex/flow-bucket-row-regression.xml`). Thirteen focused checksum, candidate,
  corruption, downgrade and retry checks passed (`.codex/flow-bucket-row-protocol.xml`).
  API contracts: 77 passed (`.codex/flow-bucket-row-api-contracts.xml`), including
  rejection of unknown row checksum schemes and requests lacking root authority.
- Still required: actual scalar/source transactions publishing FLOW patches and
  ACK/SSE activation, full-scale 15s/memory and edit/import qualification, default
  cutover, final Gate and release/recovery rehearsal. Candidate equivalence is
  not evidence that the ordinary edit business terminal already uses this path.

### Remove discarded complete-input encoding and legacy prewarm (overall implementation incomplete)

- The dedicated complete runtime input reader no longer JSON-encodes the whole
  native payload for `canonical_hash`, which the runtime normalizer discards.
  Legacy page readers retain that contract. SQL row checksums, normalization
  parity checks, final envelope/root, body digest and end/EOF validation remain.
- Complete snapshot and manifest endpoints no longer await the old organization
  page-cache warmup, regardless of presentation contract. Their own consistent
  complete read still validates source readiness. A real API test exposed this
  prewarm while checking discarded encoding; it had performed an extra inventory
  scan before the requested complete scan. Non-complete legacy entry is unchanged.
- Five PostgreSQL checks passed: complete reader equality with legacy pages for
  organization/project/empty scopes, and both complete bundle authorities
  (`.codex/complete-flow-native-checksum.xml`). The reader test forbids the native
  encoder specifically during complete reads. After removing prewarm, both API
  paths passed while legacy warmup was forbidden
  (`.codex/complete-flow-no-page-warmup.xml`). API/read-model regression: 80 passed
  (`.codex/complete-flow-read-regression.xml`).
- No 40k performance qualification: current host free physical memory was
  1,465,920 KiB and free virtual/commit capacity 1,550,444 KiB. The host resource
  anomaly remains unresolved; no services/settings were changed. Full performance,
  FLOW transaction deltas and all remaining plan terminals are still required.

### Cold FLOW manifests and one-transfer bootstrap (overall implementation incomplete)

- Migration 079 adds the existing small manifest projection, its digest and an
  input-fence digest to scoped FLOW heads. It stores no business rows or shared
  candidate catalogs. Complete registration binds these fields to the verified
  root, source/dependency/event identities and financial generation. Digest-only
  patches invalidate this header until exact presentation metadata is supplied.
- Root manifest reads use a read-only repeatable-read transaction over the head
  and small input identities. Missing, changed or corrupted headers return
  `404 runtime_flow_manifest_missing`; this endpoint never builds the full body.
  Existing scope validation and financial readiness semantics remain in force.
- Only that exact FLOW response permits the runtime to fetch one atomic complete
  root bundle. Root/content/scope validation and the existing authority epoch
  fence precede shared cache activation. Other HTTP failures and legacy bundles
  cannot enter this bootstrap path. Legacy negotiation is unchanged.
- Four real PostgreSQL/API integrations passed with migration 079, including
  cold manifest reads while complete readers are forbidden, stale dependencies,
  exactly one initial client complete GET and real Windows DPAPI reopening:
  `.codex/flow-cold-manifest-postgres.xml`. The subsequent fault checks cover
  corrupted metadata and unknown scopes (`.codex/flow-cold-manifest-faults.xml`).
- Client, API, transfer and migration regression: 345 passed, one 40k cache
  performance case excluded (`.codex/flow-cold-manifest-regression.xml`). These
  small functional checks do not establish the full-scale performance limits.
- Still open: actual ordinary edit/source FLOW delta production and application,
  replacement of legacy flat hashes in delta presentation metadata, full-scale
  timing/memory/concurrent-writer qualification, final Gate and release rehearsal.
  Root protocol remains opt-in; migration 079 has only run in local test schemas.

### Register complete FLOW API reads under an input fence (overall implementation incomplete)

- Root-negotiated snapshots and manifests now use the real PostgreSQL repository
  to capture input identities before construction and register the already-built
  index after encoding. Legacy/non-root requests do not take this path. The same
  index is reused; registration does not hash or read FLOW business rows again.
- Each input check is one SQL statement over projection/source heads, relevant
  project/comparison dependency versions, scoped delivered event heads and exact
  pending event IDs. Pending IDs cover lower-numbered late commits. No source
  rows or record proofs are read into this fence or copied into published heads.
- Registration takes the existing organization dependency gate with write=False
  only after construction/encoding, then checks inputs, CAS-registers digests,
  and checks delivery state again before committing. The initial scope advisory
  lock precedes its head lock. No dependency version, financial value or compute
  task is written. Changed input/event identities reject registration and keep
  the previous baseline; failed builds are not admitted to the runtime cache.
- Real API + PostgreSQL checks passed for project and organization scopes,
  including complete gzip decoding, stored-root equality, warm snapshot/manifest
  reads without physical rewrites, and an injected dependency write between
  encoding and registration returning 503 without replacing the prior baseline.
  The root-small API/runtime/DPAPI test now uses real repository/event delivery
  and migration 078 too. Four selected integrations passed:
  `.codex/flow-root-registration-api.xml`.
- API/bundle regression: 158 passed, 1 large-row-store performance case
  deselected (`.codex/flow-registration-api-regression.xml`). Ruff/diff checks
  passed. The Windows real-API fixture explicitly uses the supported Selector
  loop for psycopg rather than the TestClient default Proactor loop.
- The 40,003-row root fixture now includes actual digest registration, so its
  future end-to-end timing cannot omit these writes. It has NOT been rerun or
  qualified. The short registration gate temporarily excludes participating
  writers; its 40k-row hold time and concurrent edit P95 must be measured and
  brought within the unchanged plan limits. No performance conclusion follows
  from these small integrations.
- Still open: cold manifest reads from small durable heads with freshness
  binding, actual scalar/source transaction root deltas and ACK/SSE application,
  full-scale performance/memory, final Gate, rehearsals and release. New root
  negotiation remains opt-in; no production mutation occurred.

### Durable scoped FLOW digest baselines (overall implementation incomplete)

- Added migration `078_flow_content_indexes.sql` and registered it with the
  existing migration discovery entry. Tables retain scope identities, manifest
  heads and row digests only; no raw/recognized business rows, candidate catalogs,
  dictionaries or transfer bodies are copied. RLS follows the existing business
  role/local-organization contract. Existing applied migrations were untouched.
- Added `flow_content_publication.py`. Scope identity binds organization, role,
  authorized project IDs, selected projects/sources and presentation contract.
  Full registration is idempotent; replacement requires its exact prior root and
  a newer event sequence. Index/context mismatches and late full reads fail.
  Source/dependency readiness and user authorization remain the caller's duties;
  this head must not be treated as proof that current sources are ready.
- Patch preparation locks the selected head and reads only touched digest
  buckets; verified before-images use the shared algorithm. Persistence CASes
  revision, event, delta sequence and root, then writes actual changed digests.
  Metadata-only publication updates the head even with zero changed rows. There
  are no internal commits; financial/outbox callers retain atomicity.
- Real PostgreSQL fixture explicitly runs migration 078 and verifies physical
  writes: one changed digest plus head, no unrelated scope/row writes; insertion
  and deletion; metadata-only head writes; identical registration with zero
  writes; stale patch/full-read rejection; digest failure and simulated later
  outbox failure rollback; full re-anchoring without digest rewrites; local-org
  RLS rejection. Evidence: `.codex/flow-content-persistence-postgres.xml` (1
  integration scenario passed). This is digest persistence, not yet a real
  ordinary-edit-to-FLOW publication terminal or two-client acceptance.
- Existing migration/bundle regression: 150 passed, 1 large-row-store performance
  case deselected (`.codex/flow-content-migration-regression.xml`). Ruff/diff
  checks passed. No production migration, disk cleanup, protocol default switch,
  full Gate or release was performed.
- Next integration still required: register fenced full FLOW reads, publish
  scoped root changes in actual source/scalar transactions and outbox, expose
  small ready heads/deltas and apply through the actual ACK/SSE client route.
  Do not widen writes to unrelated projects or treat a digest-only test as proof
  of the P3/P4/P5 performance and synchronization requirements.

### Shared server bucket patch calculation for FLOW (overall implementation incomplete)

- Investigation confirmed that complete FLOW root construction has no server
  incremental patch calculation entry; its index is currently built during the
  full transfer. Project publication already verifies touched digest buckets and
  server before-images. Extracted that existing algorithm into the shared FLOW
  hash module; project publication continues through the same wrapper/schema.
- Added `prepare_flow_bucket_patch` for an explicitly scoped FLOW base/target
  context. It consumes only the manifest, complete touched hash buckets and
  changed rows, verifies all before-images, and returns the new root/manifest,
  changed bucket digests and changed row digests. It supports insertion,
  replacement, deletion and metadata-only root changes without a full index
  rebuild. It does not grant permission or claim transaction completion.
- Tests start with actual encoded/decoded bundles and compare incremental row
  store targets to independently rebuilt complete bundles. Four change kinds
  match; fourteen corrupt/conflicting baseline cases fail without mutating input
  buckets. Existing project patch contracts use the extracted implementation.
  Focused selection: 26 passed (`.codex/flow-server-bucket-patch.xml`).
- Real local PostgreSQL publication tests: 2 passed, including scoped physical
  writes, before-image rejection, stale/no-op publication fences and rollback
  after injected persistence failure (`.codex/shared-bucket-patch-postgres.xml`).
  Related bundle/project facts/runtime regression: 279 passed, 1 large-row-store
  performance case deselected (`.codex/shared-bucket-patch-regression.xml`). Ruff
  and diff checks passed. These checks do not qualify complete-scale performance.
- Still required: durable authorized FLOW hash baselines, binding their updates
  to source/edit transactions and outbox, and applying their deltas through the
  real client ACK/SSE path. Existing runtime snapshot cache stores compressed
  bundles plus metadata, not this mutable publication baseline. Metadata-only
  root changes must also CAS their head even with zero row writes. No migration,
  protocol default, production data or release was changed in this checkpoint.

### FLOW root metadata cursor and cache identity (overall implementation incomplete)

- Reproduced three failures through the real runtime/cache path: the lightweight
  cache manifest dropped `content_hash_schema`; FLOW root metadata SSE events
  did not persist their consumed cursor; an older manifest read decrypted and
  could evict a valid snapshot after its metadata cursor advanced.
- Cache manifest reads now preserve the stored hash protocol. A mismatching
  protocol/cursor is a cache miss before decryption, not grounds to delete the
  current snapshot. Complete verified FLOW root stores can retain metadata-only
  cursors using the existing conditional SQLite update; no row blocks, hashes,
  content revisions or financial values change.
- SSE tests exercise consecutive and duplicate metadata events and verify
  unchanged row object identity, unchanged encrypted blocks, no HTTP requests,
  no whole-table encoding/protection and persistence through restart. Invalidated
  authority, an unapplied business event, another account and closed runtimes do
  not advance this cursor. Real Windows DPAPI tests cover reopen after a cursor
  advance and an intervening stale reader.
- Focused checks: 12 passed (`.codex/flow-root-metadata-cursor.xml`). Related
  runtime/project-facts/bundle regression: 323 passed, 3 large-performance cases
  deselected, 1 warning (`.codex/flow-root-cursor-regression.xml`). Ruff and diff
  checks passed. Windows available commit was 1,033,080 KiB during this run;
  there is no new complete-scale performance qualification or relaxed limit.
- This fixes cache/event prerequisites, not business-row delta publication.
  The server still needs authoritative FLOW bucket deltas and the consumer
  still needs the ordinary edit/source-event path; root negotiation remains
  opt-in. Full P0-P9 acceptance, generated docs, final Gate, production-equivalent
  rehearsal and release remain open. No production or resource cleanup occurred.

### FLOW root client verification, manifest and encrypted cache (overall implementation incomplete)

- The runtime now accepts the explicit FLOW root schema only for complete FLOW.
  Verification requires an immutable, independently indexed FlowRowStore bound
  to the requested scope/revision, current payload metadata, count, state,
  presentation contract, paging identity and footer. Mutable replacement rows,
  changed metadata and malformed identities fail before replacing a cache head.
- Existing encrypted bucket persistence handles the root schema. Tests cover
  one-bucket updates plus head (two protection calls), stale-base rejection,
  atomic rollback, account isolation, missing-block rejection and reopening
  through actual Windows DPAPI. Runtime/cache/warm reads are tested with legacy
  whole-snapshot hashing forbidden; unchanged warm reads do not contact the API.
- Manifest requests can explicitly negotiate the same root as the complete
  bundle; the existing root cache entry supplies both. Added adapter option
  `flow_root_enabled` (default false, requires complete bundle transport). The
  capability is preserved through session registration and safe transport retry.
  Legacy JSON manifests keep their original shape. No desktop default switched.
- Real local PostgreSQL root-small path now traverses the API manifest and
  stream using HttpxCloudRuntimeAdapter, activates through HttpCloudRuntime,
  reopens a DPAPI-protected disk cache and reopens memory without network calls.
  All passed with legacy whole-snapshot hashing forbidden. Evidence:
  `.codex/flow-root-api-runtime-cache.xml`. This three-row integration is not a
  replacement for the failed 40,003-row performance/memory qualification.
- Focused root/cache checks: 18 passed; combined root/negotiation/retry checks:
  33 passed. Related client/bundle regression: 234 passed, 3 large-performance
  cases deselected (`reopen_complete_flow`, `large_row_store`) while available
  Windows commit remained only 1,425,576 KiB initially and 1,590,152 KiB after
  checks. No performance limit was relaxed. Ruff and diff checks passed.
- Ordinary FLOW mutation and source-event delta/SSE consumers still need their
  root-authority path connected before enabling the option by default. Complete
  scale, two independent client convergence, memory targets, final Gate,
  generated docs, migration/rehearsal and release remain open.

### Explicit FLOW root authority: server/decoder preparation (overall implementation incomplete)

- Added opt-in `X-CostFlow-Flow-Root: flow_bucket_root.v1` only alongside the
  complete `flow_bundle.v1` snapshot request. Unsupported roots, non-bundle,
  partial and non-FLOW requests fail. The cache key separates root and legacy
  canonical variants at the same scope/revision. Legacy requests stay unchanged.
- Root mode builds one server bucket index and reuses it during encoding. Its
  content hash explicitly declares `flow_bucket_root.v1`; it does not masquerade
  as `snapshot_canonical.v1`. The decoder still verifies full row identity,
  legacy business-surface hash, frame digest, end/EOF and an independently built
  bucket index, but avoids legacy whole-snapshot canonical encoding in root mode.
  Prepared-index scope/context/count mismatches fail before publication succeeds.
- Added rejection contracts for schema downgrade, scope/revision/dictionary and
  row OCC-binding changes even after the body digest is recomputed. The API test
  exercises both schema variants in one cache and verifies neither is rebuilt or
  confused on repeated requests. Tests cover unknown-schema rejection and legacy
  fallback; no default desktop negotiation/cache behavior was switched yet.
- Focused transfer/bundle checks: 104 passed; API/bundle selection: 68 passed;
  final root/cache-isolation selection: 11 passed. Two real PostgreSQL small paths
  (legacy and root) passed. Ruff/diff checks passed. The root PostgreSQL fixture
  forbids both server and decoder legacy whole-snapshot hashing and requires
  exactly two bucket constructions (server plus independently verified client).
- The 40,003-row root run FAILED with `MemoryError` during normalization, before
  root construction; it provides no performance result. Evidence:
  `.codex/complete-flow-api-40000-root-authority.xml`. Afterwards Windows reported
  1,327,168 KiB available commit and 2,188,616 KiB available physical memory;
  AppXSvc PID 25728 held 34,699 MiB private memory and StorSvc PID 11408 1,840 MiB.
  No service was stopped or system resource setting changed. Do not qualify
  timings under this resource anomaly or treat it as proof of acceptable software
  memory use. Server/client memory targets and a complete successful rerun remain.
- Next required integration: manifest negotiation, verified encrypted cache,
  runtime activation/reopen and delta/SSE consumers must accept and verify the
  explicit FLOW root before enabling desktop default negotiation. This checkpoint
  only prepares dual server/decoder support; it does not complete P4/P5 or V2.
  No final Gate, generated docs, migration or release performed.

### Shared template construction and vector field layouts (overall implementation incomplete)

- Removed unused per-binding template dictionaries from the measured bundle
  preparation path. Every descriptor still validates its fields, entity identity,
  revision and static value types. Only a new template key materializes its wire
  descriptor; first-occurrence key ordering and unknown legacy inline fallback
  remain lossless. No cross-request cache or retained row-binding copy was added.
- Vector-capable field positions are now computed once for the bundle schema.
  Row arrays load values once and look up shared vectors only for these positions,
  rather than checking every ordinary scalar column on every row.
- A same-process 4,000-row real-authority fixture compared the prior commit's
  encoder with the template change: 0.813/0.922 s versus 0.714/0.728 s, identical
  501,580-byte gzip output. This is a focused comparison, not overall acceptance.
- Added a protocol contract for a late template variant and an unknown legacy
  descriptor. All 96 transfer/bundle tests and nine focused template contracts
  passed; Ruff/diff checks passed. The real 40,003-row PostgreSQL/API test also
  passed, including the independent old-encoder hash oracle and verified EOF.
- Final complete fixture: 69,439,996 decoded bytes, 3,890,152 gzip bytes;
  read 12,538.01 ms, normalize 6,845.38 ms, canonical 8,365.43 ms,
  bundle 13,897.33 ms; server/transfer wait 54,299.20 ms plus client decode
  27,424.69 ms = 81,723.88 ms. Evidence:
  `.codex/complete-flow-api-40000-template-layout.xml`. Prior bundle time was
  15,817.33 ms; host variability still limits whole-path attribution.
- The full 15-second target is not met. The remaining expanded canonical
  representation, other server stages, actual network/Grid/memory and 438-project
  qualification remain open. No final Gate, generated docs, migration or release.

### Server bundle preparation measurement and bounded frames (overall implementation incomplete)

- Extended the retained 40,003-row PostgreSQL/API fixture with actual wall-clock
  stages for complete SQL/provider read, normalization, compacting, canonical
  hashing and bundle encoding. Timers wrap real calls without replacing their
  results or removing checks; the complete user-path timer remains independent.
- Before this change, measured stages were 13,312.42 ms complete read,
  7,648.73 ms normalization, 8,912.66 ms canonical hash, 17,325.56 ms bundle;
  total request/decode 90,532.87 ms. Evidence:
  `.codex/complete-flow-api-40000-server-stages.xml`.
- Bundle frames now use the existing 4096-node bounded whole-fact probe, with
  unchanged 64 KiB encoded-piece cap. Native scalars in the shared bound check
  bypass repeated container/subclass checks; subtype handling remains intact.
  A new real bundle contract verifies one C encoding for a nested ordinary row,
  bounded encoding for a long Chinese remark and lossless verified decoding.
- Temporary bundle cProfile showed 69,906,572 calls: bound checking 18.841 s,
  560,042 edit-template parses 8.037 s, row arrays 6.944 s, bucket construction
  5.976 s, and gzip compress calls only 0.071 s (instrumented values, not latency
  qualification). Removed the profiler. Evidence:
  `.codex/complete-flow-api-40000-bundle-profile.xml`. Next structural targets
  are repeated template preparation and expanded representations used by hashes.
- Final unprofiled complete path: 40,003 verified rows, 69,439,996 decoded bytes,
  3,890,108 gzip bytes; 85,006.56 ms total, 57,404.40 ms server/transfer wait,
  27,602.16 ms decode. Stages: read 12,841.14, normalization 7,177.78,
  canonical 9,963.14, bundle 15,817.33 ms. Old/new encoders on the same complete
  payload still produced identical hashes (15,907.92/11,471.90 ms). Evidence:
  `.codex/complete-flow-api-40000-frame-scalar-bound.xml`.
- All 250 focused runtime/transfer/bundle checks and the real PostgreSQL path
  passed; Ruff/diff checks passed. Host timing variability remains, and this
  one-project fixture does not qualify the 15-second, 438-project, network,
  Grid or memory requirements. No final Gate, generated docs, migration or release.

### Bounded whole-fact canonical encoding (overall implementation incomplete)

- Extracted the existing conservative JSON allocation bound for reuse by the
  server and client. Server publication retains its 256-node probe; snapshot
  canonical hashing uses a 4096-node probe so ordinary nested facts reach one
  C encoder call instead of repeated child probes/token iteration. Encoded
  pieces remain at most 64 KiB; oversized nested facts and long text split into
  bounded pieces. Sorted keys, Unicode bytes, numeric-key compatibility, errors,
  circular-reference rejection and all content hashes remain unchanged.
- Native JSON scalars now return directly from immutable-value construction;
  nested containers and existing immutable objects keep their original behavior.
- Focused runtime/transfer/bundle tests: 249 passed. After the scalar fast path,
  14 affected immutable/store/canonical checks passed. Ruff and diff checks pass.
  Added an allocation-bound contract and retained the complete PostgreSQL
  fixture's same-payload old-encoder hash oracle; no protocol/hash waiver.
- Real PostgreSQL/API/decoder result: 40,003 rows, verified end and EOF,
  69,439,996 decoded bytes, 3,890,158 gzip bytes. Total user-path fixture time
  87,882.01 ms = 59,005.76 ms server/transfer wait + 28,876.26 ms decode/verify.
  The prior encoder-only run was 85,458.92 ms; host variability prevents assigning
  whole-path differences entirely to this change. Both remain above 15 seconds.
- On the exact same complete immutable payload in the final process, the old
  encoder took 14,897.85 ms and the new encoder 11,707.49 ms (about 21% less),
  producing identical hashes. This comparison runs after user-path timing and
  does not hide verification inside a setup phase. Evidence:
  `.codex/complete-flow-api-40000-bounded-and-freeze.xml` and
  `.codex/complete-flow-api-40000-whole-fact-canonical.xml`.
- This is a local one-project complete-data fixture, not the required 438-project
  production-equivalent/network/Grid/memory qualification. Server construction,
  redundant canonical representations and remaining client work still need
  reduction. No final Gate, generated-doc pass, migration or release performed.

### Canonical encoder candidate rejected (overall implementation incomplete)

- Tested sharing the existing bounded-subtree encoder with snapshot canonical
  hashing. All 248 focused runtime/transfer/bundle checks passed, including five
  new exact-byte and invalid-input contracts. Real PostgreSQL/API decoding also
  verified all 40,003 rows through EOF with unchanged canonical bytes.
- The candidate did not improve the complete path: 105,856.68 ms total,
  67,188.14 ms transfer/server wait and 38,668.54 ms decoding; decoded body
  69,439,996 bytes, gzip 3,890,159 bytes. Evidence:
  `.codex/complete-flow-api-40000-bounded-canonical.xml`. These uncontrolled
  in-process fixture timings remain above the required 15 seconds.
- A same-process 2,000-row nested-value comparison also regressed: existing
  token encoder 0.742/0.969 s versus candidate 1.278/1.185 s, equal 5,929,591
  encoded bytes. Repeated conservative subtree traversal was not a useful
  optimization for this shape. Removed the candidate and shared-helper
  extraction; no production encoder change remains from this experiment.
- Retained five canonical byte/rejection regression contracts; all five passed
  again against the original implementation. Further stage profiling is needed;
  no performance acceptance, final Gate, migration or release is claimed.
- Follow-up temporary cProfile around the real 40,003-row decoder completed:
  358,820,900 calls and 155.657 seconds under profiling. Snapshot canonical
  hashing accounted for 111.600 seconds and 34,043,164 JSON tokens; recursive
  immutable-value construction 20.929 seconds, legacy business hash 9.205,
  bucket/store construction 5.533, JSON loads 3.290, gzip decode 0.815. These
  instrumented durations locate work, not unprofiled latency acceptance.
  Evidence: `.codex/complete-flow-api-40000-decoder-profile.xml`. Removed the
  temporary profiler and restored the fixture's diagnostic 180-second timeout.
  Next target is bounded whole-fact canonical encoding without repeated subtree
  scans, followed by immutable representation construction; preserve byte parity
  and all existing complete-body/root checks.

### Real 40,003-row API-to-decoder path and scoped SQL repair (overall implementation incomplete)

- Extended the existing PostgreSQL/API integration case through the retained
  staging collector and actual complete-bundle decoder. The large fixture has
  40,003 leaves and 40,002 source workflows in one project; it is not the required
  438-project production-equivalent dataset. Source fingerprints and supplier
  outputs are prepared by the existing workers before asserting input coverage.
- The original scoped complete query ran beyond three minutes without lock
  waits; the single over-budget fixture reader was explicitly cancelled, and
  the test failed. An independent unchanged 15-second SQL guard and EXPLAIN then
  reproduced the failure. Recursive ancestor expansion and a multi-key rejoin
  estimated the final 40,003-row result as one row. Removing recursion alone
  still failed because forced CTE materialization lost useful statistics.
- Complete project-scoped FLOW now filters leaf facts using an inlineable CTE.
  It does not expand ancestors or rejoin their identities to the leaf table.
  Shared sibling data and legacy readers retain their existing semantics. The
  large query passes its 15-second SQL guard. Subsequent source-coverage failure
  exposed missing fixture preparation; worker preparation repaired the fixture,
  not the production completeness checks.
- Large functional integration now passes: 3,890,153 actual gzip bytes,
  69,439,996 decoded bytes, and all 40,003 rows verified through EOF. In-process
  request-through-result time is **93,860.57 ms**, including 61,664.62 ms in the
  request/response-read phase (server construction included by TestClient) and
  32,195.96 ms decoding/verification. This is far above the 15-second target.
  It has no real network or Grid drawing, is not a resource-controlled benchmark,
  and must never be reported as performance acceptance. Preflight free physical
  RAM was about 2.4 GiB on this machine.
- Four additional real PostgreSQL scoped/org/empty and legacy parity cases pass;
  Ruff passes. Remaining work includes reducing normalization/encoding and
  repeated verification costs, FLOW scalar deltas, the other V2 terminals and
  final qualification. No production writes, full Gate or release occurred.

### Collect negotiated complete FLOW with measured wire bytes (overall implementation incomplete)

- The existing staging request collector now accepts `response_protocol:
  "flow_bundle.v1"` for a business GET to `/runtime/snapshots` with
  `view_key=flow`, `complete_flow=true` and an explicit `scope_key`. It negotiates
  gzip and uses HTTPX raw streaming through the production bundle verifier;
  it never calls whole-response read/text/JSON methods for this protocol.
- Raw compressed bytes are counted from actual received chunks. The production
  decoder optionally reports decoded byte count only after complete verification.
  Samples include operation ID, compressed/decoded bytes, complete row count,
  end verification, transport wait and decode/verification elapsed time, and
  total request-through-result time. Body content and credentials are not emitted.
- When this protocol is used as `large_transfer`, a successful reference-network
  acceptance requires at least 40,000 verified rows, measured bandwidth >=20 Mbps
  and RTT <=100 ms, with a fixed 15,000 ms transport-and-verification budget.
  Weak-network size-based evidence remains separately labeled by profile.
  This subpath does not measure Grid drawing and cannot by itself prove the
  full user click-to-queryable-page target.
- 122 collector/bundle checks passed, followed by five focused checks adding
  deadline and missing-network-evidence rejection. Actual HTTPX streaming tests
  reject truncated gzip and wrong scope, verify EOF, count raw bytes without a
  Content-Length header, and forbid whole-response reads. Small fixtures verify
  instrumentation only; the separate acceptance policy rejects them as scale
  evidence. No real-server V2 performance result is claimed.
- No new runner or production mutation was introduced. Remaining FLOW delta
  publication, other V2 terminals, full Gate, docs generation and release remain
  unfinished.

### Include JSON decode in existing client timing evidence (overall implementation incomplete)

- `_LiveHttp.request` in the retained staging collector stopped its clock before
  JSON decoding. It now returns request-through-validated-object elapsed time,
  separately records transfer and decode milliseconds, and carries the same
  request operation ID into large-transfer sample evidence. Network-size budgets
  now compare against the complete request result rather than the shorter time.
- The regression first observed 125 ms instead of the simulated 375 ms total
  (125 ms transfer plus 250 ms decoding). It now passes. All 64 collector tests
  pass after updating a stale login assertion from hardcoded 2.2.2 to the actual
  build version; the emitted version behavior was not changed. Ruff/diff passed.
- This fixes the existing JSON collector's timing only. Negotiated FLOW bundle
  collection, actual compressed-byte counting, complete row activation/Grid and
  the final end-to-end V2 thresholds still require qualification. No separate
  runner, production execution, final Gate or generated-doc pass was introduced.

### Linear newline search across large FLOW frames (overall implementation incomplete)

- The client streaming reader restarted newline search at the beginning of
  each unfinished frame on every decoded chunk. Long remarks or dictionary
  frames therefore caused repeated searches over their already examined prefix.
  Search now begins at the previous buffer length; after consuming a complete
  line it resumes at the next frame's beginning. Frame bytes and hashes are
  unchanged, and no business text is truncated.
- A real gzip roundtrip containing a 400,000-character Chinese remark first
  failed the bounded-search contract: 1,218,514 decoded bytes incurred 12,411,508
  searched bytes. The repaired path searches each decoded byte at most once and
  reconstructs the same complete payload. All 94 bundle/transfer checks passed,
  including incomplete end/trailer, duplicate identities and content-root failures.
  Ruff/diff checks passed. This proves removal of redundant scanning, not overall
  40,000-row latency or memory acceptance.
- FLOW scalar publication and the remaining V2 terminals remain unfinished;
  no production mutation, final Gate, generated-doc pass or release occurred.

### Bound and coalesce gzip input fragments (overall implementation incomplete)

- The shared gzip iterator previously called zlib for every JSON fragment.
  It now buffers at most `CHUNK_BYTES` (256 KiB) of input, appends ordinary small
  fragments directly, and splits only fragments crossing that boundary. The
  stream remains one gzip member with the same decoded bytes and final trailer.
- The regression first failed on the old path's oversized compressor input.
  Its 80,001 input fragments now produce four bounded compression calls while
  preserving the complete decoded body. All 93 transfer/bundle tests passed,
  including malformed/truncated streams, content roots and final-frame checks.
  Ruff/diff checks passed after correcting the new test's import placement.
- A local synthetic 40,000-row fragment sample exposed a slower first draft;
  removing its per-fragment memoryview loop reduced compression from about
  67–69 ms to 22–24 ms in two alternating samples. Compressed bytes increased
  from 62,004 to 63,365 in this highly repetitive sample. These are compressor
  microbenchmarks only, not total FLOW performance or representative network
  measurements. No full-scale acceptance threshold is declared satisfied.
- Full FLOW scalar publication/incremental activation and the other V2 business
  terminals remain open. No final Gate, generated-doc pass or release occurred.

### Profile-guided SQL scalar conversion fast path (overall implementation incomplete)

- A temporary cProfile probe around the 40,004-row complete reader found
  3,120,354 `_json_value` calls and 21,442,484 `isinstance` calls. Ordinary SQL
  scalars traversed UUID/date/Mapping checks before reaching their final branch.
  With profiling overhead, `_row_dict` accumulated 15.56 seconds and the reader
  31.95 seconds; these are hotspot evidence, not normal latency measurements.
  Main SQL EXPLAIN execution was 4,980.04 ms. The full legacy parity comparison
  passed; its separate slow reads brought this diagnostic test to 645.72 seconds.
- `_json_value` now handles null, text and exact native numeric/bool values
  first. Existing JSON-text parsing, raw string whitespace, Decimal/date/UUID,
  mapping and trusted JSONB behavior remain. `_row_dict` no longer makes an
  intermediate dictionary copy before constructing the converted output.
- Twelve read-model contracts, four scalar/JSONB conversion contracts and three
  real PostgreSQL full-reader/legacy parity paths passed after the change. Ruff
  passed. The temporary profiler was removed rather than retained in normal
  tests. Its local diagnostic XML remains under the preserved `.codex/` folder.
- No post-change full-scale end-to-end performance, production migration,
  deployment, final Gate or release is claimed. FLOW delta publication and the
  remaining V2 acceptance work remain open.

### Full-scale database read evidence and legacy inventory retention (overall implementation incomplete)

- Expanded the existing PostgreSQL complete-reader parity check to 40,004
  authorized leaves. Before fixture ANALYZE, the planner estimated about one row
  and the detail query exceeded its unchanged 15-second timeout. Updating only
  fixture-owned source/leaf/history statistics made the complete read succeed.
  This initial failure is not evidence of the production database's statistics.
- Before the retention fix below, the 40,004-row complete reader took 13,535.74 ms
  using three SQL statements; EXPLAIN ANALYZE measured the detail SQL at 4,762.15
  ms plus 30.93 ms planning. Every row, complete hash, counts, footer and rollups
  matched the legacy reader. The whole test took 306 seconds because it also
  iterated the legacy comparison pages. This is database-layer evidence only:
  API normalization/encoding, transfer and client activation remain additional.
- Complete reads were also retaining full legacy canonical-text and encoded
  inventories in the provider. They now calculate the same digest/footer without
  retaining those arrays or populating the legacy cache. Old paged consumers
  retain their own original cache behavior. Three real PostgreSQL complete/legacy
  parity paths passed after this fix, with a new no-retained-cache assertion.
  A 40,000-row digest contract also passed, preserving hashes and exact totals
  while returning no retained text/encoding inventory. Ruff passed.
- No post-fix full-scale latency improvement or memory target is claimed. The
  complete-scale acceptance case remains in the existing suite; no new runner,
  production mutation, timeout increase, final Gate or release was performed.
  FLOW scalar ACK/SSE still needs an independent server FLOW-root publication
  contract; project content roots cannot be substituted for it.

### Avoid a duplicate full FLOW byte inventory on reopen (overall implementation incomplete)

- `load_cached_complete_snapshot` no longer eagerly encodes and retains a
  whole-table byte inventory for legacy delta processing. The legacy event path
  still builds and validates that inventory when it actually needs it. Immutable
  base rows, completeness/scope validation and old event compatibility remain.
- The new runtime-entry regression failed at the eager inventory call before
  the fix. A fixture first lacked `result_content_hash`; that was corrected to
  exercise the real validated entry. The runtime module then passed 148 checks.
- Expanded reopening checks passed for 400 and 40,000 rows, preserving the exact
  base row object, issuing no additional manifest/body requests, and retaining
  no legacy inventory. The test also validates the subsequently requested legacy
  inventory against the authoritative complete hash. The 40,000-row runtime
  reopen measured 125.48 ms in this local single sample; it excludes Grid drawing,
  is not a P95 benchmark and does not prove overall page performance acceptance.
- Ruff/diff checks passed. Full FLOW bucket ACK/SSE delivery, production-scale
  qualification and the remaining V2 work are still open. No production writes,
  final Gate, generated-doc pass or release occurred.

### Complete FLOW independent of unavailable project finance (overall implementation incomplete)

- Only negotiated `flow_bundle.v1` may publish independently verified complete
  FLOW while project financial inputs are unavailable. Source coverage, revision,
  count, final content hash and complete transport validation remain required.
  Ready financial reads retain the existing generation fence. Legacy JSON and
  other financial views retain mandatory financial availability.
- The new revision-bound flow-only status carries no financial contract or fake
  zero totals. Client display and main-window language refresh explicitly render
  financial unavailability while retaining the authoritative workflow count.
- API suite: 72 passed, including rejecting a financial generation that becomes
  ready during the read without its initial fence, then successfully retrying.
  The real PostgreSQL/API/bundle-decoder/display path passed
  with three leaves from two workflows and no project financial publication;
  legacy rejection and unknown-scope rejection were checked. The latter initially
  expected 403 incorrectly: the existing runtime read contract rejects unknown
  scopes with 400, independently of write permissions. That assertion now checks
  the exact existing error code. No permission behavior was changed.
- Three focused display/main-window tests and 77 scope/bundle checks passed.
  Ruff and diff checks passed. No complete
  40–50k client/server memory, latency or independent-client qualification is
  claimed from these small fixtures. Full FLOW edit bucket deltas and the other
  remaining V2 terminals still require implementation and qualification.
- No production mutation, final Gate, generated-doc pass, migration or release.

### Avoid detail expansion in organization financial summaries (overall implementation incomplete)

- Organization reads now use the same independent-head/publication reader as
  explicit project scopes. The per-code body is removed before applying display
  overlays; it is no longer expanded by the compatibility view only to be
  discarded afterward. Explicit scopes retain indexed project predicates,
  while organization reads retain exact complete publication-count validation.
  Legacy storage uses its compatible snapshot branch.
- The organization reader contract first failed because it still selected the
  old full-detail view. All 28 financial-consistency checks now pass. Three real
  PostgreSQL authority/publication checks passed, including direct equality of
  every returned summary body against the compatibility view. A fourth check
  follows project-note API edit, worker publication and undo and verifies the
  organization reader sees the current display note while financial identity
  remains unchanged. A missing asyncio test import was corrected before that
  final check passed. Ruff/diff checks passed.
- No complete-scale latency target is claimed from these correctness tests.
  FLOW financial-readiness separation, bucket ACK/SSE integration, remaining V2
  business terminals and final qualification remain open. No final Gate,
  generated-document pass, deployment or release occurred.

### Read scoped financial summaries from selected heads (overall implementation incomplete)

- `financial_summary` previously fetched every project financial body and then
  selected requested projects in Python. Explicit scopes now read only selected
  independent heads, joined to their matching current publication and display
  overlay. Summary expansion excludes per-code bodies first. Legacy storage
  remains readable through its scoped snapshot branch; unscoped organization
  reads retain full manifest-count verification. Existing readiness checks are
  unchanged, and missing requested projects still fail rather than become zero.
- The reader contract first failed because it did not use project heads. All
  27 financial-consistency tests now pass. A real PostgreSQL test with two
  published projects confirms the selected request performs one query returning
  one project row with the same money and financial revision as organization
  authority; missing-project rejection also passes. Repeated-note reopen and
  edit passed, plus the existing real financial-contract and shared fact-packet
  publication tests (four PostgreSQL checks in total). Ruff/diff checks passed.
- This removes scoped over-reading but does not separate FLOW readiness from
  financial availability. That protocol/display change, full FLOW delta binding,
  complete-scale qualification and the other V2 terminals remain open. No
  production change, final Gate, generated-document pass or release occurred.

### Remove duplicate complete-FLOW byte-count serialization (overall implementation incomplete)

- The dedicated complete reader's intermediate payload was serialized solely
  to estimate bytes, before normalization and final publication encoding. This
  repeated the whole table and measured a representation different from the
  compact wire bundle. The extra pass is removed; final encoders retain their
  actual decoded/encoded capacity limits before returning a cacheable body.
- An existing direct-reader regression first failed on the intermediate
  serialization and now passes without it. Count/hash and no-page/no-cursor
  rejection remain enforced. API negotiation checks now force both decoded
  and compressed limits for bundle and legacy complete responses: each rejects
  with 503, and restoring capacity produces a valid complete response, proving
  the failed transfer was not cached as success. Six focused API checks and
  all 92 transfer/bundle tests passed; Ruff and diff checks passed.
- Full FLOW ACK/SSE bucket authority still needs end-to-end binding. Inspection
  also found the common runtime builder calls `financial_summary` for FLOW;
  this dependency requires explicit separation while preserving the footer's
  financial availability/version semantics. It is not fixed by this change.
  Complete-scale latency/memory, full Gate and release remain unqualified.

### FLOW replacement-only store updates (overall implementation incomplete)

- `FlowRowStore.prepare_delta` previously inspected every unchanged row identity
  and rebuilt its complete position mapping for a one-row replacement. A guarded
  existing regression reproduced that read. Replacement-only candidates now copy
  the reference vector for atomic isolation, replace known positions and share
  immutable identity/position/order indexes. Insert/delete candidates retain their
  separate order-building path; root, bucket and scope checks remain unchanged.
- All 52 existing bundle/store checks passed. A new 40,000-row/100-replacement
  regression verifies original-version isolation, index and unaffected-object
  sharing, and convergence with a fresh full bucket calculation. After GC the
  replacement phase retained 337,648 traced Python bytes, peak 719,161 bytes.
  Initial-store construction and native/Qt memory are excluded, so this is not
  the complete-client 384 MiB acceptance or real user-entry performance evidence.
- Ruff and diff checks passed. The full FLOW scalar ACK/SSE binding is still
  pending: the existing runtime's legacy delta path retains canonical-blob
  processing, while this verified bucket-store candidate method is not yet that
  end-to-end path. No claim of P4/P5 completion, full Gate or release is made.

### Reuse unchanged financial rule preparation (overall implementation incomplete)

- A 40,000-added-source/438-project PostgreSQL regression selected the target
  project's 91 added leaves and retained its three existing leaves. EXPLAIN
  reported 94 source row visits, about 2.24 ms planning and 2.01 ms execution.
  The same test checks exact paid amounts/counts and an upper bound on source
  row visits. This rules out an organization-wide source scan for this fixture;
  it does not qualify a whole edit, a large individual project, or full FLOW.
- Before/after edit calculations previously parsed unchanged workbook budget,
  dictionary, overrides and contracts twice. A focused contract reproduced
  two budget preparations instead of one. `compute_project_financial_pair`
  now prepares those common inputs once per call and evaluates both variants
  through the same implementation used by full recomputation. There is no
  process cache or approximate financial algorithm. Each result retains a
  separate allocation mapping; the captured inputs remain unchanged.
- All 34 financial-domain tests passed. The PostgreSQL run passed 24 cases;
  two stale missing-leaf message assertions were corrected to the already
  committed authority error and both passed individually. Atomic commit,
  outbox rollback, idempotency and contract/manual-lock cases remain enforced.
  Real Grid edits, Ruff and diff checks passed.
- Final Grid body samples were note/code/supplier/amount 430/539/557/561 ms;
  statement counts remain 112/151/153/151. These samples do not establish a
  stable end-to-end speedup or meet the 200 ms target. Remaining project-wide
  financial work and repeated authority/display reads are still open. No final
  Gate, generated-doc pass, deployment or release was performed.

### Combine exact source and ownership scope reads (overall implementation incomplete)

- `_expand_scope` now obtains explicit source number/Ramp identity in the
  membership statement, including sources with no projected or manual leaf.
  This removes a second read of the same source identities. It does not remove
  the post-lock ownership derivation or the cross-project ledger closure.
- The existing real membership contract first failed with three statements
  instead of two, then passed after the combined read. The candidate locking
  test now covers both present and absent leaves for numbered and Ramp sources.
  All 25 dependency-scope PostgreSQL tests passed; real Grid edits also passed.
- In the same four-edit Grid probe, statement counts changed from
  note/code/supplier/amount 114/153/157/155 to 112/151/153/151. Transaction body
  samples changed from 436/576/516/529 ms to 390/616/510/512 ms. This proves
  fewer queries, not a stable latency improvement or the 200 ms acceptance.
  No concurrent test workload ran during either Grid probe. The remaining
  authority/display reads and transaction work still require optimization.
- Ruff and diff checks passed. No production change, full Gate, generated-doc
  pass or release occurred; overall V2 requirements remain open.

### Bound source-job evidence expansion (overall implementation incomplete)

- Project input coverage now selects source jobs by exact `(source, record)`
  identity before expanding their JSON references. Migration 077 adds a pure,
  deterministic pair-token function and a GIN access index over existing job
  evidence. No source facts or historical decisions are rewritten. Empty or
  malformed explicit scopes never become legacy project-wide scopes.
- Job status materialization excludes the large record arrays. This matters
  with fresh statistics: PostgreSQL may estimate one record and use nested
  loops. Repeated status checks must not reread a bulk request's entire body.
  Latest-job order, failed/cancelled status and coalesced-job validation remain.
- The large regression still uses its 8-second SQL timeout. With 4,002 records,
  four related 14,000-reference jobs and two unrelated jobs of the same size,
  EXPLAIN confirmed four selected status rows and 56,000 expanded references;
  the extra 28,000 unrelated references were not expanded. The GIN index was
  actually used. Final observed index lookup was 685 ms and expansion completion
  about 954 ms; these are fixture measurements, not V2 latency acceptance.
- Fixture index size was 3,153,920 bytes against 4,945,484 bytes of uncompressed
  job-scope JSON; the separate legacy-scope index added 8,192 bytes. These are
  added index storage, not reclaimed disk. Direct index
  updates avoid a pending-list read backlog; real import write cost and index
  build/recovery remain part of the production-equivalent qualification.
- Coverage and migration/catalog checks: 59 passed. A populated schema-076
  migration test verified rollback removes new objects, replay is safe and job
  content/status/physical row identities remain unchanged. Pair collisions,
  Unicode, duplicates and malformed references have explicit contracts.
  Final shape with both indexes passed all nine coverage tests. A further
  focused legacy contract passed: a failed legacy job blocks its two records,
  while changing that job to an explicit empty scope blocks neither. The small
  fixture planner still chose a sequential scan for legacy jobs; availability
  of the partial index is not proof of its use at production scale.
- Real Grid edits passed. Source refresh regression: 52 passed plus one stale
  query-count assertion (3 actual, 2 expected), subsequently corrected and
  passed individually. Cold fingerprint lookup is a real third read; no-write
  preview and exactly-one-row update assertions remain. The full source run
  took 540 seconds and was not repeated; this is test duration, not user latency.
- Migration 077 is registered and exercised only in isolated test schemas.
  Deploy it before the new reader. Old application readers can retain the
  additive objects on rollback. No production migration, cleanup, final Gate,
  release or generated-document pass occurred; full V2 qualification is open.

### Remove duplicate display identity joins (overall implementation incomplete)

- Project display reads now join scoped identity directly to canonical facts,
  instead of joining the same persisted leaf again between those two inputs.
  Canonical facts already enforce leaf membership and carry the same source,
  record, row, organization and revision fields.
- Exact edit reads additionally filter the canonical singleton directly by
  organization/project/source/record/row. They no longer build an independent
  selected-leaf scope and join that row back to itself. Full-project hierarchy
  selection and sibling membership queries remain in their original roles.
- Read-only EXPLAIN samples for the exact display path moved from roughly
  8-10 ms planning to 3.25/6.40 ms, with 0.89/1.53 ms execution. This is a
  narrow local observation, not a qualified P95 or end-to-end improvement.
- Thirteen real PostgreSQL scalar/identity/atomicity checks passed, including
  exact-vs-complete row equality and wrong project/source/record rejection.
  Two canonical-interface checks, two real project-publication checks and
  the real four-edit Grid entry passed. The publication checks cover subject,
  supplier, fee and payment output plus atomic failure/shared-directory reads.
- Ruff/diff checks passed. No production changes, final Gate, generated docs
  or release occurred. Full V2 implementation and performance qualification
  remain incomplete; this does not replace the 200 ms/5 s/15 s requirements.

### Separate database planning from connection latency (overall implementation incomplete)

- Added a bounded `SELECT 1`/fetch probe to the existing projection collector
  and real Grid/atomic-edit measurements. It records warmup count, sample
  count, median, P95 and total time outside the business timer. It measures
  driver/transport/scheduling plus trivial execution, not pure network RTT.
  Business totals are retained unchanged; no probe value is subtracted.
- Windows Grid samples on the local Docker PostgreSQL path reported probe
  medians 1.29-1.91 ms and transaction bodies 384-587 ms. A temporary Linux
  container using the same local PostgreSQL had a 0.256 ms probe median.
  Eight existing atomic-edit cases passed there, with transaction samples
  195-307 ms. Most still exceed 200 ms: neither environment establishes P95
  acceptance or the complete-scale performance requirements.
- The first Linux attempt exposed an unrelated autouse fixture importing Qt
  for every server test (eight setup errors, not business failures). The
  dialog-suppression fixture now returns only when PyQt6 is absent. Real Qt
  imports/fixtures still fail if unavailable, and installed-but-broken Qt
  errors remain visible. Seven Windows Qt worker/Grid checks passed.
- Read-only EXPLAIN measurements now emit only planning/execution milliseconds
  and returned-row counts. Display singleton samples spent 8-10 ms planning
  and about 1 ms executing. Separating the singleton financial canonical CTE
  from outer joins reduced its observed planning/execution from 3.07/1.25 ms
  to 2.23/0.68 ms; this is a small fixture observation, not a latency guarantee.
- Thirty-three collector checks and thirteen final PostgreSQL scalar/identity/
  idempotency/rollback checks passed. Temporary containers were removed on
  exit. The existing images and older containers were preserved. Evidence is
  under `.codex/v2-linux-roundtrip-20260913` and the adjacent Grid JUnit files.
- No production mutation, final Gate, release or generated documentation pass
  occurred. Remaining work includes reducing expensive query planning and
  serial transaction roundtrips, then qualifying the complete V2 workloads.

### Exact display-leaf reads and statement attribution (overall implementation incomplete)

- Extended the existing real Grid/PostgreSQL edit measurement with SQL hashes,
  relation names, counts and execution time; no SQL parameters or business
  payloads are recorded. This separates the transaction bridge's generic
  `query` calls into inspectable statement shapes.
- Before the change, the two display reads per edit accounted for 36-50 ms
  in the local fixture. Both computed canonical fields for an entire source
  record despite requesting one leaf. They now bind canonical inputs to the
  target row and omit ancestor recursion for exact reads. Source identity,
  project checks, sibling project membership and full-project reads remain.
- The real PostgreSQL contract compares each exact sibling read to the same
  row in a complete project result. Thirteen focused checks passed, including
  atomic edits, idempotent retries, outbox-failure rollback and identity checks.
  The real four-edit Grid entry also passed without full snapshot reload/reset.
- No stable latency improvement is established: row-only fixture transactions
  still measured 472-610 ms; subsequent no-ancestor correctness runs overlapped
  another test process and are not performance benchmarks. SQL counts remain
  114/153/157/155 for note/code/supplier/amount. This narrows unnecessary work
  but does not meet the 200 ms service target or complete the broader plan.
- Ruff and diff checks passed. No production writes, migration, release, full
  Gate or generated-document pass were performed; final candidate work remains.

### Financial baseline header/body read (overall implementation incomplete)

- Combined latest-publication header and requested financial bodies into one
  consistent SQL statement. The lateral body read is conditional on revision
  change. Unchanged revisions preserve the verified immutable baseline object
  and return no financial payload; changed and empty-project cases are explicit.
- Fourteen publication-input checks passed. The independent-version contract
  additionally checks one SQL per call, object reuse/no body for unchanged
  versions, refreshed bodies after revision drift and empty-project behavior.
  The final lateral form passed the real four-edit Grid/PostgreSQL entry.
- Including the preceding exact-leaf change, measured SQL counts are now note
  114, code 153, supplier 157 and amount 155. Local transaction body samples were
  356-566 ms and still fail the intended service target; no P95 or production
  acceptance is claimed. Ruff/diff checks passed. No production mutation,
  final Gate or generated-document pass.


### Single-statement financial leaf reads (overall implementation incomplete)

- Added mutually exclusive exact-row scope to the shared canonical financial
  CTE. read_financial_edit_leaf now resolves identity and authoritative values
  in one SQL instead of a separate identity lookup followed by record-wide
  input. Initial identity count and final output uniqueness remain checked;
  raw/source and manual override semantics still use the same canonical CTE.
- Twelve PostgreSQL atomic edit/retry/rollback cases and sixteen canonical/
  financial-contract checks passed. A new real PostgreSQL check verifies one
  SQL per read, two independently retained sibling amounts, no internal count
  leaking into domain values, and rejection of absent/wrong-organization rows.
  Ruff/diff checks passed. No complete latency qualification was rerun or claimed.
- This removes one round trip per leaf read; the larger publication/input read
  amplification still remains. No production mutation, full Gate or generated
  documentation pass.


### Classification and note scope reads (overall implementation incomplete)

- Classification/note-only mutation batches skip candidate-specific source and
  ledger reads during scope expansion. Their old/manual project ownership and
  exact source-record fences remain. Candidate-changing fields and mixed batches
  retain normal candidate expansion; inconsistent flags reject rather than
  silently omit required protection. Split-row notes now use the same explicit
  classification-only rule as cell-state notes.
- All 23 dependency-scope checks and the real four-edit Grid/PostgreSQL probe
  passed. The membership test additionally proves one ownership SQL, no ledger
  scan, unchanged project/source scope and empty candidate keys. Ruff passed.
- Relative to the prior checkpoint, note/code lose another four SQL calls:
  121 to 117 and 160 to 156. Supplier/amount remain 160/158. Local transaction
  timings still exceed target and vary; reduced counts are not a latency pass.
  Financial/publication repeated reads remain the next bottleneck. No production
  mutation, final Gate or generated-document pass.


### Reuse already-held dependency protection (overall implementation incomplete)

- acquire_scope now exposes its existing verified same-transaction lock reuse
  as an internal guard flag. lock_mutation_scope skips its second derivation
  only when the covering locks were held during the first derivation. Initial
  acquisition retains the post-wait ownership read. Version comparison,
  expansion rejection, project permission and typed locks remain unchanged.
- All 23 dependency-scope checks passed, including real concurrency/transaction
  cases. A new check proves two reads on first acquisition, one on reuse,
  rejected expansion and two again in a new transaction. The real four-edit
  Grid/PostgreSQL entry also passed; Ruff and diff checks passed.
- That exact probe's SQL counts fell by six per edit: note 127 to 121, code and
  supplier 166 to 160, amount 164 to 158. _expand_scope SQL calls fell 15 to 12.
  Timing remains variable and above target; no performance qualification is
  claimed. Next targets remain redundant candidate/project reads and repeated
  financial/publication inputs. No production mutation, final Gate or generated
  documentation pass.


### Edit latency probe and SQL amplification (overall implementation incomplete)

- Existing real Grid/PostgreSQL test now records per-operation numeric timings,
  JSON encoding byte counts and SQL execution caller counts in JUnit suite
  properties. It records no request/response body or SQL parameters. Pool warmup,
  repository commit, business transaction body, ACK parse, immediate Grid
  feedback and edit-to-authoritative-display remain distinct. These are local
  fixture samples, not P95 or full-scale/network acceptance; JSON bytes are not
  observed HTTP wire bytes. The production P0 collector still needs completion.
- Initial local sample: 665-772 ms from edit to authoritative display, 556-665 ms
  repository commit including pool startup, request+response about 12-16 KB.
  Warm-pool follow-up still showed 478-631 ms transaction bodies; pool startup
  was 9-32 ms. Another counted run found 127 statements for a note, 166 for code
  and supplier, 164 for amount, with SQL execute waiting dominating body time.
- Caller attribution identifies `_expand_scope` at 15 SQL calls for every edit,
  `projects` at six, `read_financial_edit_leaf` at four; financial reads/publication
  also repeat. These counts identify the next inspection targets, not permission
  to remove OCC, authorization or dependency validation. The UI/protocol fix has
  not achieved the required 200 ms service target.
- Instrumented real-entry test and Ruff passed. No full Gate, generated docs or
  production mutation. SQL execute timing includes driver/server wait and does
  not claim engine rows read or isolate pure computation.


### Real Grid to PostgreSQL edit entry (overall implementation incomplete)

- Added a Qt/PostgreSQL test entering GridModel.setData for four consecutive
  edits: remark, recognized cost code, recognized supplier and split amount.
  The real controller/worker/runtime parses each actual repository commit and
  installs its root. It does not stub the edit or completion callback.
- Each completion binds the displayed source root to its committed database
  receipt, with no new complete snapshot download and no main-model reset.
  Code renders as `01-00-0000 General`, moves to its new group identity and has
  an edited background; supplier and amount render their committed values.
- Seven worker/Grid checks passed, including this PostgreSQL entry. Ruff and
  diff checks passed. The test uses a transport adapter, known scoped server
  user and no SSE listener; live HTTP/auth/SSE, failed user-entry behavior and
  performance qualification remain separate requirements. No final Gate,
  generated-document pass or production mutation was performed.


### Last-supplier removal and restoration evidence (overall implementation incomplete)

- Extended the real PostgreSQL/two-runtime chain from three to seven edits:
  remark, amount, remark, sole supplier B's dynamic-cost exclusion/restoration,
  then B-to-A and A-to-B recognition changes. Both ACK/metadata arrival orders
  pass. Each step checks exact supplier bodies and authority keys, server/client
  root parity, independent-client convergence and encrypted-cache reopening.
- Both adapters retain one complete download each. Changed bucket writes remain
  exact. Supplier/authority membership changes additionally update one protected
  reference-layout row; the old scalar-only row-count assertion was corrected
  to assert this specific structural write and unchanged unrelated blocks.
- Two parametrized PostgreSQL chains passed (25.63 seconds for the test run,
  not user operation latency). Ruff and diff checks passed. This closes the
  last-supplier fixture gap; real Qt edit-to-database-to-display entry, production
  equivalence and full-scale acceptance remain open. No production mutation.


### Supplier and dynamic-cost content coverage (overall implementation incomplete)

- Same-project recognized-vendor and dynamic-cost edits now publish complete
  supplier/master-route node changes together with leaf/source, financial,
  comparison and metadata changes. Old/new supplier identity lookup and active
  peer membership are project-scoped. Shared suppliers survive an edited leaf;
  an added supplier obtains the same master/route representation as full facts.
- Client scalar root verification derives supplier nodes from its actual
  candidate. Existing root, publication, revision and before-image checks remain.
- Twelve PostgreSQL scalar commit cases were exercised: eleven passed initially;
  the new dynamic-cost rollback case exposed a success-only restoration branch
  in the test, corrected and passed on focused recheck. Added rollback assertions
  compare content heads and physical content-node rows, alongside financial,
  typed-write, FLOW, dependency and audit rollback. The first assertion query
  used operation_id instead of last_operation_id; corrected, then all four
  content/financial rollback cases passed.
- Forty-four scalar client verification checks passed; Ruff and whitespace
  checks passed. Last-supplier removal, combined runtime/Qt entry and full-scale
  timing still need qualification. No production mutation or final Gate.


### ACK-before-metadata checkpoint (overall implementation incomplete)

- Reproduced the second edit returning zero candidates when ACK sequence 6
  preceded edit-history sequence 5 and the cached cursor remained 4. Root-bound
  receipts now bridge that ordering only after exact base root, publication and
  delta-sequence verification plus complete target-content verification. Legacy
  receipts and actual business-base mismatches still defer without activation.
- Real PostgreSQL three-edit chains pass both arrival orders. Two independent
  runtime/cache instances converge after each edit, retain one full download
  each, and handle duplicate business events. Faults in each of the three base
  identities leave the durable cache unchanged. Test adapters deliver actual
  committed ACK/event bodies; this is not live-network/Qt performance evidence.
- Both PostgreSQL cases and 68 focused runtime scalar/gap/metadata/pending checks
  passed; Ruff and whitespace checks passed. No production mutation, final Gate
  or generated-document pass. Other fields, integrated user-entry timing and
  full-scale qualification remain open under the complete V2 plan.


### GUI request-accounting regression checkpoint (overall implementation incomplete)

- Source freshness initialization remains a real organization-scoped request.
  Business-view regression counters now exclude that metadata request while
  retaining the full request log. Refresh blockers likewise wait only for a
  subsequent business request; metadata no longer blocks the first view load.
- All 20 failures from the previous 308-case run passed on focused recheck.
  Nine worker and request-isolation checks also passed, including the explicit
  single metadata request assertion and committed-root grid reconciliation.
  Ruff and diff whitespace checks passed. The entire 308-case selection was not
  repeated, and this is not a full product Gate or performance qualification.
- This checkpoint changes test accounting only. No product behavior was disabled,
  no production mutation occurred, and no generated documentation was rebuilt.


### Scalar display identity checkpoint (overall implementation incomplete)

- Scalar completion and applied SSE callbacks now schedule the existing worker
  with an expected committed root. State publication verifies that exact source
  root; the worker skips forced manifest/last-known/sibling preparation. Matching
  scope/grid/context uses Grid reconciliation. The real loaded-window test enters
  the mutation-completed callback with an injected already-committed generation:
  the remark updates, zero main-model resets, no new manifest or body request.
  This isolates UI handoff; it is not a combined PostgreSQL-to-Qt edit test.
- Six project-grid worker checks passed. Wider GUI regression recorded 288
  passes and 20 failures: 17 count the initialization source_metadata request as
  a business load; three blocking fake runtimes use len(all scopes)>1 to block
  their first business view after that metadata request. These remain explicit
  test debt, not an all-green gate. Rechecking the three timeouts still failed;
  code inspection identifies their unseparated fake request counters. Production
  metadata refresh was not disabled to make those assertions pass. No final Gate
  or performance qualification has run. Full view-row preparation still needs
  profiling/affected-row optimization, and late metadata ordering remains open.

- GridModel/Grid now expose authoritative identity reconciliation for row
  insertion/removal/movement and complete role changes, without main-model
  reset. A leaf moving down through unchanged rows uses one Qt move. Real Qt
  tests preserve selected persistent identity and collapsed groups, reject
  duplicate target identities before mutation, and check full-role signals.
  Seventeen grid/outline/span tests passed. Controller completion wiring remains
  pending; this is not a finished edit UX or a latency qualification. Direct Ruff
  on the legacy grid reports existing modernization debt; use the retained
  touched-source delta gate rather than rewriting unrelated grid code.

- Same-project business SSE deltas now reuse ACK verification and cache commit,
  binding operation/client mutation/project and scope sequence. A previously
  applied ACK or later verified cursor suppresses duplicate invalidation.
  The event exposes local candidate/applied fields for the controller; wire
  data does not assign them. Two independent runtime/cache instances passed a
  real PostgreSQL three-edit chain, one using parsed ACKs, the other actual
  retained event bodies, with convergent roots and one full download each.
  Duplicate events on the initiating runtime also passed. The transport was
  supplied by test adapters, not a live network or Qt UI. Initial fixture error
  conflated a contiguous event predecessor with a non-contiguous visibility
  proof; corrected to the production decoder's distinction. ACK-before-metadata
  compensation, GUI local apply and performance qualification remain pending.

- Consumed metadata notices now advance the retained verified project event
  cursor in memory and SQLite without rewriting business buckets. This fixes
  the stale cached cursor after a history notification. The PostgreSQL sequence
  test consumes actual history events before subsequent ACKs and now activates
  all three edits with one complete project download. Unknown business gaps and
  pending publication still cannot advance this cursor. Ten focused stream
  gap/pending checks passed after limiting this project-facts path to its actual
  persisted immutable store; PostgreSQL and Ruff passed. The combined runtime
  run had 224 passes and two pending-state failures before that correction.
  ACK-before-notice replay, business SSE activation and GUI application remain
  incomplete; this fixture delivery is not a real-network performance result.

- Single-edit runtime ACK processing now invalidates before deriving candidates,
  then commits root-verified candidates against the unchanged memory object and
  authority epoch, retaining the new memory/cache generation as validated.
  Focused runtime tests passed (79). The PostgreSQL result-parser/runtime test
  confirms first-edit activation without another project download. It also
  exposed a real remaining gap: each edit publishes a subsequent `__org__`
  edit-history refresh, so the next project's previous_scope_sequence is ahead
  until that metadata event is consumed. The test explicitly expects deferral
  for those later ACKs; it does not call the continuous ACK path complete.
  Metadata-event bridging, SSE activation, GUI apply and performance are pending.

- Root-backed project facts now pass their explicit hash schema through unpack,
  native view construction, normalized view construction and source-authority
  validation. Mutable dictionaries cannot claim root authority. Legacy missing
  schema stays canonical; unknown explicit schemas fail. A test forbids hashing
  the complete project on this path while allowing independent dictionary checks.
  The actual PostgreSQL three-edit cache-reopen chain also produces ready cost
  code views from each restored root. View suite: 115 passed after fixing the
  legacy duck-typed source boundary; runtime suite passed in the preceding
  combined run; focused PostgreSQL and Ruff passed. This removes a prerequisite
  failure for ACK activation but does not yet wire HTTP/SSE dispatch or GUI apply.

- VerifiedSnapshotStore now has an explicit consecutive-project-candidate
  commit entry with an in-transaction active key/event/root comparison. Root
  algorithm identity is stored separately from the digest, and reopening keeps
  the original full-publication anchor and advancing content delta sequence.
  Root activation without its base remains rejected. The real PostgreSQL
  three-edit test commits each candidate, reopens the cache and continues;
  replaying the old base fails, and an interrupted protection operation leaves
  the prior envelope recoverable. Envelope event sequences in this cache test
  are supplied by the fixture, not an exercised HTTP/SSE dispatcher.
  Runtime/view regression: 262 passed; focused PostgreSQL path passed; Ruff
  passed after a test closure binding correction. HTTP ACK/SSE dispatch, GUI
  application and performance qualification remain incomplete.

- Complete canonical project snapshots now use the existing cache entry points
  to persist protected content buckets, layout and the small protected head in
  one transaction. Reopening reconstructs ProjectFactStore before canonical
  envelope verification. Preferences remain separately protected. Scope cleanup
  includes project buckets/layout; old root formats use their compatible path.
  The project-view and runtime suites passed (262 tests); a subsequent focused
  legacy-format check also passed, as did Ruff. Cache reopen, mid-protection
  rollback and scoped clearing use the actual VerifiedSnapshotStore entry.
  Incremental-root activation remains guarded; this does not qualify ACK/SSE/UI
  convergence, production encryption or the V2 performance thresholds.

- Protected project layout persistence and canonical reconstruction now preserve
  source/leaf order, supplier/financial/comparison order and empty containers.
  Layout contains references, not a second business-value copy. Its hash is
  returned in the cache head; unchanged layouts are not rewritten. The real
  PostgreSQL successor chain reconstructs each stored generation exactly and
  rejects missing leaves or a layout bound to another account. This still uses
  a test protector; production cache-head integration and UI activation are
  pending. Identity-layout construction still scans lists and is not a measured
  P3/P5 performance result.

- The project bucket cache helper now writes only changed canonical buckets in
  the caller's SQLite transaction, with publication/sequence/account binding.
  Complete reads reject missing buckets, wrong identities and content differing
  from the authenticated root. They return immutable nodes and the verified
  index; they do not activate an envelope or reconstruct display ordering.
- The real PostgreSQL three-edit successor test passed with SQLite persistence:
  initial 256 buckets, subsequent writes exactly matching the committed changed
  bucket set, byte-identical untouched buckets and zero writes for a no-op.
  Injected protection failure rolls back prior writes. Missing-bucket and altered
  content recovery fail explicitly. The compression/protection callback uses
  the existing test protector, so this is not a production encryption claim.
  Protected-head integration, restart reconstruction and UI activation remain
  pending; the root-envelope disk activation guard remains unchanged.

- ProjectFactStore can now retrieve canonical source, leaf, supplier,
  comparison, financial, authority and metadata nodes by their indexed key.
  Each returned node is checked against its retained hash. Metadata splitting
  uses the same declared paths as full encoding. Auxiliary position indexes
  are refreshed on successors, without retaining another copy of node values.
- Eighteen focused content/store checks and the real PostgreSQL three-edit
  successor chain passed, including equality between indexed reads and full
  encoding for every node in changed buckets. The direct lookup test disables
  complete content enumeration. This provides the data-access prerequisite for
  encrypted changed-bucket writes; those writes and restart recovery are not
  implemented by this checkpoint. No cache/UI activation or performance claim.

- Verified scalar candidates now retain a successor ProjectFactStore with the
  original full-transfer publication revision and advancing content delta
  sequence. The next candidate uses that binding instead of assuming sequence
  zero or treating its current financial revision as the transfer anchor.
  Same-project successors preserve identity maps and reject replacement of
  unrelated frozen leaf/source objects. The internal constructor is called
  only after candidate node/root verification; it is not a deserialization API.
- A real PostgreSQL chain (remark, amount, remark) passes without materializing
  or reopening any project packet after the initial baseline. Each successor
  root/sequence matches the server, full packet bytes stay unchanged, stale
  replay and unrelated-leaf alteration are rejected, and candidate verification
  runs with complete-content enumeration disabled. Eleven focused store/scalar
  contracts passed. This is candidate evidence, not actual GUI activation or
  performance qualification; encrypted persistence and ACK/SSE cache/UI commit
  still remain pending.

- Snapshot manifests now name their digest algorithm: legacy
  `snapshot_canonical.v1` remains the default; `project_bucket_root.v2` verifies
  only sealed ProjectFactStore content with matching project/org/revision.
  Unknown/malformed algorithms, plain mutable payloads, wrong scopes and use
  of a root as a legacy digest are rejected. Root verification does not invoke
  whole-JSON hashing. Manifest parsing preserves the explicit algorithm.
- The new root envelope is a staged contract, not an activated edit path.
  Existing disk-cache records cannot persist its algorithm/sequence yet, so
  root-envelope persistence explicitly fails before writing. Encrypted delta
  persistence and source/view-authority consumers must be connected before
  enabling root-based cache activation. Continuous-edit sequence binding is
  still required. The 147 runtime tests, focused root-envelope cases and Ruff
  passed; no performance, release or whole-plan completion is claimed.

- The client candidate path now derives source/leaf, old/new authority-route,
  financial, comparison and metadata node changes for same-project amount,
  code, remark and contract edits. `ProjectFactStore.prepare_content_index`
  validates before-images and touched buckets against the committed receipt,
  preserving untouched hash buckets by identity. Candidates retain the sealed
  target index; the cache is not activated yet. Full-transfer baselines use
  delta sequence zero; missing/newer bases take the existing recovery path.
- Four real PostgreSQL scalar cases passed with full-content enumeration
  forbidden during candidate verification. Their incremental indexes match
  independently computed full candidate roots; modified candidate values are
  rejected. Code reassignment required deriving separate old/new authority keys,
  which the regression exposed and the implementation now handles. Four pure
  insert/update/delete/no-op checks and 13 project runtime checks passed; Ruff
  passed. Root-authority envelope binding and atomic ACK/SSE cache/UI activation
  remain incomplete, as do other fields and the full V2 performance qualification.

- Complete verified v3 project packets are now retained as `ProjectFactStore`
  on fresh and disk-cache activation. Nested values, identity maps and content
  indexes reject ordinary mutation; repeated activation reuses the same store.
  Scalar baseline/source lookup uses its indexes. A test forbids iteration of
  the frozen lists while verifying a leaf baseline, proving that lookup does
  not scan the project. Legacy format adapters explicitly thaw their own copy.
- Verification: 115 project-view checks, 13 project runtime checks, then 21
  content/index checks and 34 scalar checks after the final index changes
  passed; the focused no-scan cache check and Ruff passed. Existing byte hashes
  remain unchanged. This is not full-size memory or latency qualification.
  Full-load validation/index construction still needs consolidation; candidate
  lists and legacy digest paths still require replacement before final P5
  acceptance. No ACK/SSE candidate has been activated by this checkpoint.

- Client scalar receipt validation now checks the committed operation, supported
  root schema, integer revision/sequence transition, canonical bucket numbers,
  digests and no-op consistency. A bounded manifest verifier reconstructs the
  announced target from the verified base and 256 bucket hashes. Four pure
  update/insert/delete/no-op cases cover corrupted bindings, scope, counts,
  hashes and sequences. Four real PostgreSQL scalar paths compare the receipt's
  reconstructed manifest with the independently assembled complete candidate;
  all passed. Ruff passed.
- This verifies the announced transition, not arbitrary candidate bytes.
  Desktop activation still needs an immutable verified base/index, candidate
  touched-node verification, and an explicit root-authority schema through
  SnapshotEnvelope/source-authority checks. Existing `_verify_snapshot` uses
  the legacy canonical whole-packet digest; a bucket root must never be inserted
  into that digest field and claimed to be the same algorithm. ACK/SSE sequence
  handling and atomic cache/UI replacement remain required.

- Same-project amount, recognized cost-code, remark and contract edits now
  produce the shared transactional content-root patch. The real PostgreSQL
  commit test starts with an existing complete packet and compares the ACK
  root, persisted head and independently assembled client candidate.
- Pure remarks previously loaded an empty cost-code dictionary because they
  correctly have no financial write projects. A shared dictionary-only read
  now preserves descriptions and dictionary references without loading or
  recalculating project financial inputs.
- The prior 7-pass/1-failure cache regression now passes all eight original
  PostgreSQL cases (`.codex/scalar-display-identity-postgres.xml`). Remark writes
  advance a separate project display revision; admission and final publication
  bind it without changing the financial seal or allocating financial versions.
- Migration 076 extends the immutable packet key with its content hash. All
  head readers bind the exact hash; publishing a new display packet never
  overwrites the previous canonical bytes. Existing current/previous retention
  now selects exact packet identities rather than retaining unlimited packets
  with the same financial version. Old zero-display targets keep their hashes.
- Repeated-note coverage passes: reopen after each of two notes, then change an
  amount, preserving prior bytes, two-packet retention, note financial heads
  including xmin, and peer financial heads after the amount edit. It exposed a
  second mismatch: batch FLOW identity used the financial head revision in
  deferred mode. Batch and singleton readers now use the physical FLOW revision
  in that mode and retain legacy eager behavior. Both modes pass identity tests.
- Four focused PostgreSQL integration paths passed, including a newer note
  committed during old packet preparation (old packet is never published),
  HTTP cached reads across financial revisions, and atomic/scoped publication.
  Three materializer interruption paths also passed; 31 pure target/identity
  contracts passed. Fixture setup/count failures were corrected without
  relaxing business assertions.
- Amount and remark outbox-failure checks both passed; the display dependency
  row rolls back with the typed edit, FLOW publication and financial state
  (`.codex/display-outbox-rollback-postgres.xml`). Ruff passed.
- Migration 076 has only run in disposable local fixture schemas. Old servers
  that join packets solely by financial revision cannot be rollback candidates
  after same-revision display writes start: deploy hash-bound readers first and
  qualify a reader-compatible rollback before enabling those writes. No
  production migration, physical cleanup, final Gate or release was performed.
- ACK/SSE desktop activation, other edit fields, performance and the remaining
  V2 packages are still pending. Whole-packet refresh on reopening is a fallback,
  not a substitute for the required local incremental edit path.

| Package | Status | Required terminal |
| --- | --- | --- |
| P0 | In progress | Scope/download RED; full-size measured counters |
| P1 | In progress | Exact changed-output write scope; source diff protocol; no stamp-only UPDATE |
| P2 | Shared proofs and version publisher implemented; qualification in progress | Shared proof references; independent immutable project versions; compatible readers |
| P3 | Staged scalar commit/deltas and canonical client financial baseline connected; desktop delta/root application pending | Atomic financial edit and bounded authoritative ACK/SSE |
| P4 | Single detail query and staged cached NDJSON/HTTPX validation connected; sharing and qualification pending | One consistent FLOW scan; complete gzip NDJSON; one streaming decode |
| P5 | Staged row store, bucket persistence and local candidate commits connected; ACK/SSE/UI activation pending | Single row store, 256-bucket roots, local display changes |
| P6 | Pending | Independent analysis_enabled; archive and restore manual content |
| P7 | Pending | Candidate fetch, editable reconciliation, atomic accounting, formatted Excel |
| P8 | In progress | Session, navigation, source timestamps, supplier directories, metrics |
| P9 | Pending | Focused checks, production-equivalent rehearsal, final gate, immutable release |

No production changes, final Gate, production migrations or performance claims have been
made. Each status requires evidence; a passing pure helper test does not satisfy
PostgreSQL, real UI, independent clients or the full-scale timing requirements.

## First real scalar amount root commit checkpoint, 2026-09-13

- Eligible v2 scalar preparation now point-reads the old display leaf before
  typed writes and reuses transaction-bound contract inputs afterward. The
  shared encoder derives canonical source/leaf/active-authority node changes,
  retaining inactive leaf facts and excluding their display route.
- The real same-project `split_amount` path now combines all four node groups
  and commits content-root CAS in the financial/audit/outbox transaction. Its
  existing scoped receipt carries `project_content_delta.v1`; the complete
  transfer anchor is retained. This is not yet enabled for other edit fields.
- Nine real PostgreSQL scalar paths passed; the saved-ledger amount edit checks
  that the union of every server node change equals the complete desktop
  candidate difference. ACK target root, stored manifest, sequence and metadata
  match a full canonical root of that candidate. Twelve encoding/root checks
  also passed. No whole project body is read for node preparation.
- A subsequent real PostgreSQL injection after event insertion verified that
  root, typed leaf, financial heads and event writes roll back together. The
  same request can then succeed. Same-key retry assertions also ensure no
  second publication or root sequence advance.
- Evidence: `.codex/scalar-leaf-nodes-postgres.xml`,
  `.codex/scalar-leaf-encoding.xml`, `.codex/scalar-amount-root-postgres.xml`,
  `.codex/scalar-amount-root-rollback-postgres.xml`. Ruff/diff checks passed.
  No migration, production deployment or final Gate occurred. Supplier/move
  node coverage, other-field roots, desktop activation, two-client terminals
  and full-scale performance remain incomplete; this does not complete P3/P5.

## Financial and comparison root-node preparation checkpoint, 2026-09-13

- Real scalar publication now derives financial summary/cost-code node changes
  from its existing authoritative before/after values. Complete publication
  and incremental preparation share the same node encoder. Exact unchanged
  financial values are retained for display-only edits; publication row
  identity is bound separately from immutable financial content versions.
- Saved-ledger refresh keeps changed comparison before-images from the old
  rows it already reads. It includes insertion/deletion membership and the
  comparison-summary hash node, preserving decimal strings. The internal job
  and publication retain these changes without extra SQL or larger ACKs.
- Seventeen focused node/root checks and nine real PostgreSQL edit paths
  passed; Ruff/diff checks passed. The real saved-ledger edit compares both
  node groups against the complete desktop candidate's actual before/after
  content nodes, including before-images and deleted identities. Pure checks
  cover financial update/insert/delete/no-op and comparison amount/membership
  changes with exact Decimal conversion.
- Evidence: `.codex/scalar-business-nodes.xml` and
  `.codex/scalar-business-nodes-postgres.xml`. Leaf/source and edit-authority
  node preparation still must join these groups before complete root CAS and
  ACK/SSE activation. No migration, production change, final Gate, generated
  docs or performance terminal was claimed in this slice.

## Shared edit metadata transition checkpoint, 2026-09-13

- Real scalar preparation now reads/locks only eligible v2 former/target
  project metadata heads, ordered by project. Internal publication derives the
  eight binding-node changes from this small baseline without reading a full
  project packet. This adds one bounded head query to staged preparation.
- Server and desktop use `advance_project_edit_metadata` for the transition.
  It rejects inconsistent project/FLOW/native versions, missing nodes, foreign
  scope, invalid timestamps/count deltas and regressing versions/counts. The
  desktop compares its independently leaf-derived flow count with the result.
- 188 client checks and nine real PostgreSQL edit paths passed; Ruff passed.
  The real saved-ledger edit captures the actual server publication result and
  verifies that its metadata nodes equal the desktop complete candidate's
  transition. Pure checks cover distinct-record count changes -1/0/+1 and
  malformed/stale/foreign baselines without altering the original values.
- Evidence: `.codex/scalar-metadata-shared.xml` and
  `.codex/scalar-metadata-shared-postgres.xml`. No new migration in this slice.
  Complete leaf/financial/comparison/authority node assembly and root CAS must
  still be wired before ACK/SSE cache activation. No production change, final
  Gate, generated-doc run or end-to-end performance claim occurred.

## Small edit metadata baseline checkpoint, 2026-09-13

- Migration 075 adds nullable metadata to the existing content head. Verified
  full v2 publication stores only eight declared mutable version/time/FLOW
  binding nodes, enabling later edit preparation without decompressing the
  project snapshot. Source, financial and candidate bodies remain excluded.
  Existing heads are not rewritten; v1 publication clears unsupported metadata.
- Incremental preparation retains this bounded map and checks changed entries
  against the verified before-images. CAS updates metadata, root and sequence
  together. Equal full publication still avoids physical UPDATEs.
- Twelve focused checks and two real PostgreSQL publication paths passed. The
  PostgreSQL fixture verifies metadata below 4 KiB, leaf+timestamp target parity,
  metadata/root/node rollback after injected writes, and v1 clear/v2 restoration.
  A subsequent focused PostgreSQL tamper case also passed: a changed stored
  timestamp under an unchanged root is rejected and rolled back.
- Fifty migration-catalog checks and Ruff/diff checks passed; catalog evidence
  is `.codex/project-edit-metadata-catalog.xml`.
- Evidence: `.codex/project-edit-metadata.xml`,
  `.codex/project-edit-metadata-postgres.xml`,
  `.codex/project-edit-metadata-tamper-postgres.xml`. This is bounded storage
  preparation, not the completed scalar activation or performance terminal.
  Migration 075 ran only in disposable local schemas; production, final Gate,
  generated docs and end-to-end qualifications remain outstanding.

## Granular project metadata root checkpoint, 2026-09-13

- Identified that the v1 presentation-context node contains complete dropdown
  directories: a timestamp-only change would hash that entire node again.
  New full publications now bind `project_bucket_root.v2`, splitting declared
  metadata maps into version/native-field/candidate-source/view nodes. Empty
  container markers preserve all content identity. No business field is lost.
- Original v1 layout, verification and incremental preparation remain readable.
  Migration 074 widens only the root-schema constraint; existing roots are not
  rewritten. The local PostgreSQL test exercises v2 publication, v1 index read
  compatibility and v2 restoration with obsolete-node removal scoped to project.
- Twelve focused tests, 102 migration-catalog/FLOW checks and three real
  PostgreSQL paths passed; two focused invalid-manifest checks passed after
  hardening malformed/unknown schema handling. Ruff/diff checks passed.
  A 3,000-candidate fixture needs under 1 KiB of changed node bodies for two
  metadata changes under v2, versus over 100 KiB under v1. This is protocol
  work-size evidence, not end-to-end timing or full-FLOW qualification.
- Evidence: `.codex/project-root-v2.xml`, `.codex/project-root-v2-catalog.xml`,
  `.codex/project-root-v2-postgres.xml`, `.codex/project-root-v2-invalid-manifest.xml`.
  Migration 074 ran only in disposable local schemas. Complete scalar root-node
  assembly, authoritative root publication/desktop activation, production-like
  rollback and all performance terminals remain outstanding.

## Complete scalar display candidate checkpoint, 2026-09-13

- Real staged scalar commits now return a small project publication/FLOW/time
  binding obtained from the existing financial reads. No additional query or
  project financial version is needed for the binding itself.
- The desktop preparation path now assembles the complete candidate packet:
  sources/leaves, suppliers, authority, comparisons, canonical financial row
  and native/version metadata. It retains immutable unchanged subtrees, rejects
  incomplete/stale/mismatched bindings, and removes the old root manifest.
  No locally computed digest is used as authority or cache activation.
- 183 client checks, eight real PostgreSQL scalar paths and one saved-ledger
  PostgreSQL path passed. The latter exercises all five existing display
  builders using the actual committed edit, verifies cost 130.75, exact leaf
  amount "35.75", payment events against SQL and immutable packet state.
  Its initial failure compared a canonical decimal string with a float; the
  assertion was corrected without changing the financial protocol.
- Evidence: `.codex/scalar-project-candidate.xml`,
  `.codex/scalar-project-candidate-postgres.xml`,
  `.codex/scalar-complete-candidate-postgres.xml`. Ruff/diff checks passed.
  Complete server root-node assembly/publication, ACK/SSE cache activation,
  outgoing membership handling, UI terminals and memory/timing qualification
  remain pending. No production migration/deployment or final Gate occurred.

## Domain before-image root guard checkpoint, 2026-09-13

- Root preparation now requires server-derived canonical before-images, matching
  every affected existing node to the persisted index. A valid root alone
  cannot authorize a patch calculated from stale values. Omission explicitly
  asserts a new node; duplicate/unrelated images and false presence fail.
- Validation reuses the touched buckets, with no added SQL, business-body read
  or full packet decode. Empty patches still need only the scoped head read.
- Ten focused root tests and one real PostgreSQL transaction test passed;
  Ruff and diff checks passed. Evidence: `.codex/project-root-before-images.xml`
  and `.codex/project-root-before-images-postgres.xml`. The database test rejects
  a wrong financial before-image under the correct root and retains committed
  physical-row, peer-isolation and fault-rollback assertions.
- Complete scalar node assembly and desktop activation remain pending. The
  source membership field is also consumed by ledger cross-project warnings;
  it has not been dropped to bypass the outgoing-event permission boundary.
  No production change, final Gate or performance qualification occurred.

## Transactional root CAS checkpoint, 2026-09-13

- Migration 073 adds a delta sequence and last operation identity to content
  heads. Publication revision/transfer hash continue to identify the full
  snapshot anchor; advancing an incremental root does not invent a new full
  packet digest. Full publication resets the delta sequence and operation.
- Preparation returns an immutable, scope-bound patch. Persistence compares
  publication revision, delta sequence and base root before advancing the head,
  then changes only named nodes. Empty patches verify the baseline with zero
  writes. Transaction ownership stays with the financial/outbox caller.
- Real PostgreSQL tests verified one-node writes (one head plus one node),
  stale normal/empty rejection, immutable preparation, sequence 1 then 2,
  unchanged peer nodes, full-baseline reset and legacy index retirement. Fault
  injection after node writes restored the committed head and node state.
  An initial test failure was a shadowed test variable; it was corrected.
- 102 migration/FLOW checks and 10 root-index/scalar PostgreSQL checks passed;
  Ruff/diff checks passed. Evidence: `.codex/project-root-cas-catalog.xml` and
  `.codex/project-root-cas-scalar-postgres.xml`. Migration 073 ran only in local
  fixture schemas; prior executed migrations were not edited.
- Root persistence is not yet invoked by the real scalar mutation path: all
  canonical node changes and version metadata must first be assembled and
  checked against the actual edit baseline. Financial/outbox coupling, desktop
  activation, production-equivalent rollback and performance acceptance remain.

## Bounded target-root preparation checkpoint, 2026-09-13

- `prepare_project_content_patch` locks the requested project head, verifies its
  expected root and reads only the buckets touched by server-generated node
  upserts/deletes. It returns actual hash-row/total returned-row counts and SQL
  statement count, not organization/table cardinality.
- Shared root preparation validates the baseline scope/root and every touched
  bucket before replacing hashes. It rejects missing/corrupt buckets, wrong
  project, repeated updates and absent deletions. Equal node bodies generate no
  physical hash updates or changed-bucket entries. Target roots match complete
  canonical recomputation for updates, insertions and deletions.
- 183 project/candidate/FLOW checks passed. Two real PostgreSQL publication
  checks passed, including a one-node patch reading only its bucket and matching
  the complete candidate root. A final focused PostgreSQL rerun confirmed an
  empty patch reads only the head (one SQL row/statement, zero hash rows).
  Evidence: `.codex/project-bucket-patch-contracts.xml`,
  `.codex/project-bucket-patch-postgres.xml`,
  `.codex/project-bucket-empty-patch-postgres.xml`.
- This prepares a target only; it neither changes the stored head nor reports a
  user edit as complete. Coupling all canonical node changes, committed version
  metadata, target-root persistence and outbox in the scalar transaction remains
  required before desktop activation. No final Gate or performance acceptance.

## Persisted project content-index checkpoint, 2026-09-13

- Migration 072 adds current project content heads and per-node hashes with
  `(org_id, project_id, bucket_id, node_key)` access, database-checked bucket
  identity and local-organization RLS. It stores no repeated business bodies.
  Migration catalog and fixture latest/production-OCC ceiling now include 072;
  executed prior migrations were not edited.
- Existing complete publication persists the validated root/index in its own
  transaction. Node UPSERTs skip equal hashes; head UPSERTs skip identical
  bindings. Retired nodes are removed only within that project. Legacy output
  removes its unsupported index and cascades its derived nodes, preserving peers.
- Real PostgreSQL verification commits the baseline before checking physical
  xmin, proving an equal replay does not UPDATE nodes. An injected failure after
  index writes rolls back project heads, full snapshots and indexes. The peer
  project is unchanged. Nine additional real scalar paths passed with schema 072.
- 102 migration-catalog/FLOW checks and 10 PostgreSQL index/scalar checks passed;
  Ruff/diff checks passed. Evidence: `.codex/project-content-index-catalog.xml`
  and `.codex/project-content-index-scalar-postgres.xml`. Earlier two full
  publication checks also passed before strengthening the cross-transaction test.
- Migration ran only in fixture-owned local PostgreSQL schemas. Incremental
  target-root advancement, client activation, storage/performance qualification,
  production-equivalent migration/rollback and final Gate remain pending.

## Complete project bucket-root checkpoint, 2026-09-13

- Added `project_bucket_root.v1`, reusing the existing 256-bucket hash engine
  under a separate schema. The existing FLOW manifest/hash algorithm is
  unchanged. Complete staged v3 publication binds this manifest after final
  financial/native revisions; canonical transfer hashing still covers the full
  packet, including the new manifest. Legacy v2 conversion omits the v3 root.
- Stable nodes cover source records, leaves, financial facts/summary, supplier
  masters, comparisons, edit authority and remaining scope/metadata components.
  Leaves reference source identities rather than positional source indices.
  Scope identity is in root context; account preferences remain independently
  verified and outside shared project content.
- 180 focused project, candidate-publication and FLOW bucket checks passed.
  Source-array reordering preserves the root; changed amounts, authority,
  dictionary and scope fail the old manifest. Incremental node updates match a
  complete root while retaining untouched buckets. Nine real PostgreSQL scalar
  paths passed, including verification of a newly published v3 root.
- Evidence: `.codex/project-bucket-root.xml` and
  `.codex/project-bucket-root-postgres.xml`. Ruff/diff checks passed.
- This establishes complete publication baselines only. Server node-hash
  persistence, transactional target-root advancement, client activation and
  full-scale timing remain required. Complete publication currently builds the
  node index in a separate pass; no incremental performance or final Gate claim.

## Unrecognized scope authority checkpoint, 2026-09-13

- Complete project authority now includes one stable read-only unrecognized
  header even before the first unmatched leaf appears. Standard dictionary
  headers retain their existing manual-override descriptors and revisions.
- Scalar receipts carry the same server-built header, allowing older complete
  caches without that group to admit an incoming unmatched leaf. The client
  only admits the exact read-only identity/shape; no query or new edit route is
  added. Amount, code, exclusion, move and supplier authority parity is retained.
- 205 focused project view/runtime/candidate-publication checks passed,
  including missing-old-header and forged-writable-header cases. Nine real
  PostgreSQL scalar paths passed with the header in the verified candidate.
  Evidence: `.codex/scalar-header-runtime.xml` and
  `.codex/scalar-header-postgres.xml`. Ruff/diff checks passed.
- Complete project component/version/root binding and atomic GUI/cache
  activation remain pending. A candidate still must not be promoted based only
  on its locally computed JSON hash. No final Gate, production write,
  generated-doc pass or full-scale performance acceptance.

## Compact metadata directory-refresh checkpoint, 2026-09-13

- Inspection found `prepare_project_candidates` still indexed legacy
  `native.scope_status_summary`, absent from compact v3 packets. It now expands
  verified metadata through the shared reader before retaining the FLOW count
  and revision; immutable fact bytes and row authority remain reused.
- Candidate publication tests now cover v2 and compact v3, including canonical
  byte-span reuse, exact hashes, unchanged financial revisions and independent
  FLOW revision (7 while the project publication advances from 9 to 10).
  All 38 checks passed.
- Four real PostgreSQL/API rename/delete paths passed with both protocols,
  without rebuilding unrelated project costs or edit authority. Financial
  values, leaves, authority and FLOW identity stay unchanged; two independent
  API clients see the updated directory and matching content hashes.
- The first v3 integration attempt still requested v2 and hit the retained
  one-query manifest assertion during compatibility conversion. The v3 case
  now negotiates v3; query-count and body-free manifest assertions are preserved.
  Ruff/diff checks passed. Evidence: `.codex/canonical-candidate-publication.xml`
  and `.codex/canonical-candidate-postgres.xml`.
- Complete scalar project component/root binding and GUI/cache activation are
  still pending. No final Gate, production write, generated-doc pass or
  full-scale performance acceptance.

## Incremental edit-authority checkpoint, 2026-09-13

- Full and scalar supplier publication share the server route builder. Checked
  supplier masters now carry both existing lookup aliases and their current
  OCC descriptors; outgoing project patches contain no destination routes.
- Candidate authority removes the prior cost-code detail key, binds the new
  server-issued row key/revision, removes excluded/moved rows and prunes unused
  supplier aliases. It rejects foreign supplier routes, mismatched revisions
  and missing baseline authority. No client mutation routes are invented.
- Six amount/code/exclude/move/vendor/foreign-route cases compare candidate
  authority with complete server construction. Initial supplier validation used
  `update`; inspection confirmed the existing route uses `upsert`, and the
  validator now preserves that operation plus row-scoped OCC.
- 165 project view/runtime checks and nine real PostgreSQL scalar paths passed,
  including an actual saved-ledger candidate through authority preparation.
  Ruff/diff checks passed. Evidence: `.codex/scalar-authority-runtime.xml` and
  `.codex/scalar-authority-postgres.xml`.
- Complete project component/root binding and GUI/cache activation remain
  pending, including admission of any newly needed scope-header authority.
  Contract links are a project directory retained under predecessor/context
  checks; scalar leaf edits do not modify that directory. No final Gate,
  production mutation, generated-doc pass or performance acceptance.

## Canonical contract display checkpoint, 2026-09-13

- Split the existing contract display builder at its authority boundary:
  contract recognition/allocation stays on the server; the unchanged formatting
  and paid display aggregation use those allocations and canonical flow leaves
  in the shared project view service. Final financial facts remain server-owned.
- New v3 scopes store `project_contract_allocations.v1` inputs instead of stale
  duplicated `contract_displays`. Verified unpack reconstructs display values;
  v2 conversion restores the original shape. Unmarked old scopes remain readable.
- 156 project view/runtime checks passed. Three new cases verified commitment
  100 with paid display 90/110/80, subsequent leaf-only changes, v2 restoration,
  duplicate display rejection and no client-side contract recognition. Four
  existing contract attribution/scope checks and nine real PostgreSQL scalar
  publication paths passed. Ruff passed; trailing whitespace was corrected.
- Evidence: `.codex/contract-display-runtime.xml`,
  `.codex/contract-display-candidate.xml`, `.codex/contract-display-legacy.xml`,
  `.codex/contract-display-postgres.xml`. Complete scalar project root/authority
  and GUI activation remain pending. No production mutation, final Gate,
  generated-doc pass or full-scale performance acceptance.

## Incremental supplier master checkpoint, 2026-09-13

- Full publication and scalar edits share the bounded supplier master reader.
  Vendor changes, project moves and dynamic membership edits check at most the
  current active leaf's supplier. Other scalar fields add no master query/body.
- `project_supplier_delta.v1` identifies the checked vendor and its current
  master, including explicit absence. Outgoing project receipts contain an
  empty patch, without destination supplier information.
- Immutable candidates retain still-referenced masters, install the checked
  master and prune unused/inactive references. Missing, foreign and duplicate
  receipt identities fail validation. These candidates are not yet activated
  as complete project snapshots; final root/component and GUI binding remain.
- Nine supplier candidate checks cover changed/shared/retired/inactive/moved
  suppliers, retained metadata and rejection cases. The broader project view
  and runtime lane passed 156 checks; nine real PostgreSQL scalar paths passed,
  including current supplier query parity and dynamic re-enable receipts.
  Ruff passed after import formatting and binding the test callback variable.
- No production mutation, schema migration, final Gate, generated-doc pass or
  performance acceptance. Evidence: `.codex/scalar-supplier-runtime.xml` and
  `.codex/scalar-supplier-postgres.xml`.

## Incremental FLOW count identity checkpoint, 2026-09-13

- Scalar receipts now carry a project-scoped distinct-record count change and
  committed FLOW revision. Ordinary edits emit zero count change without an
  extra query. Cross-project moves query only sibling membership for the one
  source record and the two affected projects: a source leaves the old count
  only with its last leaf and enters the destination count only with its first.
- Client candidates verify baseline distinct source counts against the complete
  retained leaves, including inactive flows and excluding off-process costs.
  They verify the new count against the leaf candidate and commit delta before
  retaining immutable FLOW identity metadata. Schema, scope, integer and revision
  mismatches fail or require baseline revalidation.
- Found and corrected an existing publisher mistake that replaced the true FLOW
  revision in footer identity with the financial publication revision. The
  publisher now preserves its captured FLOW identity while separately binding
  the current financial contract.
- 171 project/runtime/status checks passed and nine real PostgreSQL scalar paths
  passed. The saved-ledger case checks the baseline's actual database FLOW
  revision and binds the post-edit candidate count/revision. Cross-project tests
  assert current-scope-only count patches and first/last sibling semantics.
- Complete target roots, remaining project components and atomic GUI/cache
  activation remain pending. No final Gate, production write or performance
  acceptance.

## Canonical financial metadata checkpoint, 2026-09-13

- The existing currency, financial-contract and scope-status rules now live in
  database-free shared service modules. Business API modules retain compatible
  exports; the server and desktop use the same builders, error classes, hashes,
  warnings and currency checks rather than separate financial definitions.
- Staged v3 native metadata marks financial contracts as derived from canonical
  project values. It retains the small FLOW count/revision identity, omitting
  repeated financial-contract and status-summary bodies. The final publisher
  binds its authoritative values before compacting; desktop view construction
  and v2 conversion expand both bodies from those exact values. Duplicate or
  unknown compact representations fail verification.
- 210 project, runtime, currency, financial-consistency and scope-status checks
  passed; nine real PostgreSQL scalar paths passed. New checks prove exact
  old/new metadata equality and v2 restoration, then change canonical totals
  and financial revision and verify the financial contract/status hash update
  together while the unchanged FLOW identity remains intact. Existing tests
  were adapted for decoded legacy inputs and the current financial snapshot
  read view, keeping their scope, amount and query-count assertions.
- FLOW identity changes, remaining components, complete target roots and
  GUI/cache atomic activation still need integration. No production write,
  final Gate, generated-document pass or performance acceptance.

## Source-indexed leaf candidate checkpoint, 2026-09-13

- Complete packing and scalar receipts now use one source/leaf field splitter.
  ACK project patches carry the committed source record. After existing scope,
  leaf, financial, dictionary, contract, comparison and presentation checks,
  runtime candidates prepare immutable project leaves and source references.
- Candidate preparation reuses a shared source, rejects changed raw fields or
  ambiguous identities, adds incoming records, removes outgoing leaves, and
  retires unreferenced sources while remapping affected indices. Original
  cached packets remain unchanged. Legacy packets lacking the complete leaf
  baseline retain revalidation rather than guessing insertion identities.
- 143 project-view/runtime checks passed; a further seven targeted source
  cases passed after adding raw-change/wrong-identity/duplicate guards. Nine
  real PostgreSQL scalar paths passed; saved-ledger editing now composes the
  financial, comparison, normalized leaf and source-indexed candidates from
  an actual complete baseline. Ruff/diff checks passed.
- Cross-project tests caught destination IDs leaking through source membership
  in the former project's SSE. That event now omits the source patch while the
  initiating authorized ACK retains it. The original no-destination-identity
  assertions still pass. Complete source updates for former-project subscribers
  remain work; their partial candidates cannot activate a complete generation.
- Target roots, remaining project components and atomic GUI/cache activation
  remain pending. No final Gate, production write or performance acceptance.

## Inactive leaf baseline checkpoint, 2026-09-13

- The project baseline audit found that excluded flow leaves disappeared from
  canonical project packets, preventing a later re-enable edit from finding its
  previous leaf revision. Staged v3 publication now obtains active and inactive
  project flow leaves in the same scoped query and marks the packet
  `leaf_scope=all_project_flows.v1`. Inactive leaves remain baseline data only.
- Financial presentation, contract displays, displayed scope codes and view
  authority still use active flows. Unpacking filters inactive leaves for
  displays after verifying their identities; payment grouping also excludes
  them. v2 conversion removes the new marker and inactive display leaves while
  preserving valid source references. Older unmarked packets retain their
  prior behavior.
- 139 project-view/runtime checks passed, including inactive baseline retention,
  unchanged financial values, exclusion from displays and v2 output, and
  admitting the subsequent re-enable receipt against its retained revision.
  A synthetic fixture lacked explicit active flags and was corrected to model
  the canonical SQL output; no production inclusion rule was loosened.
- Nine real PostgreSQL scalar paths passed. The inclusion path publishes the
  excluded leaf, verifies identical independent-client views and cost 95, then
  re-enables it atomically with no queued job and validates the receipt against
  the retained inactive revision. Ruff and diff checks passed.
- This closes a prerequisite for complete project leaf patching, not the
  remaining root, source-reference update or GUI/cache activation work. No
  performance acceptance, production write, final Gate or generated-doc pass.

## Payment events from canonical leaves checkpoint, 2026-09-13

- Staged project publication now marks flow payment events as derived from its
  existing canonical leaves, skipping the separate grouped canonical-flow SQL
  scan and duplicate persisted flow payment events. Only off-process payment
  events remain in the payment fact list. Legacy publishers/readers preserve
  their existing full event representation.
- Project detail reads carry the exact canonical payment code and dynamic
  override grouping fields. The shared desktop function uses the original
  grouping dimensions and date parser, sums Decimal leaf amounts before the
  original display rounding, and preserves refunds, excluded leaves and
  undated-flow behavior. Payment display and v2 conversion expand the compact
  event representation from verified leaves.
- 168 widget/project/runtime checks and nine real PostgreSQL scalar paths
  passed. The saved-ledger test proves complete compact events equal the
  existing SQL result, then replaces only the edited leaf and proves its events
  equal post-commit SQL. Focused checks cover sub-cent grouping, distinct manual
  dynamic groups, negative amounts, invalid dates, duplicates and NaN rejection.
  Ruff and diff checks passed.
- Whole-project roots and GUI/cache activation remain pending. Off-process
  payment mutations still require their own publication path. No full-scale
  performance acceptance, production write, final Gate or generated-doc pass.

## Canonical payment context checkpoint, 2026-09-13

- The project snapshot audit found four duplicate payment financial-context
  maps that could retain old values after a canonical financial patch. The
  existing server conversion now lives in shared `project_fact_payment` and
  reads explicit authoritative financial rows without database access. The
  server reader calls the same conversion; amount ownership, pending locks,
  sparse dictionary rendering and legacy uncategorized labels are unchanged.
- Staged v3 project facts omit these maps and mark their financial context as
  derived from `project_values.v1`. The payment view reconstructs them from
  the verified complete project's canonical financial rows and dictionary.
  v2 conversion restores the original full payment shape. Old unmarked packets
  remain readable; duplicate canonical/payment amount maps are rejected.
- 167 widget, project-view and project-runtime checks passed. Coverage includes
  exact old/new payment context equality, v2 round-trip, deriving new displayed
  totals from changed canonical values and duplicate rejection. Three existing
  widget fixtures named the superseded rollup relation; they now match the
  current financial read view, retaining their amount/contract assertions.
- Nine real PostgreSQL scalar-edit/publication paths also passed, including
  current v3 publication and saved-ledger annotations. Ruff and diff checks
  passed. No production write, final Gate or generated-document pass.
- Payment timeline events still need incremental identity/update integration.
  Whole-project roots and atomic GUI/cache activation remain pending. This is
  not completion of P3/P5 or a performance acceptance result.

## Scoped ACK and client baseline checkpoint, 2026-09-13

- Mutation ACKs now carry the retained delivery receipts for every scope in
  that mutation, bounded by its final delivered cursor. This metadata remains
  outside the immutable authoritative body/hash. SSE exposes the same durable
  per-event predecessor; legacy NULL predecessors remain explicit.
- The HTTP adapter validates and retains immutable scope receipts. Staged
  scalar candidate preparation requires exactly one matching project receipt
  with its predecessor at or before the cached complete snapshot cursor, and
  its target event after that cursor. Missing/legacy/wrong-project receipts,
  earlier missing events and already-contained events defer to revalidation.
  Malformed sequence values fail verification. Existing financial, leaf,
  dictionary, contract and comparison hash checks remain required.
- 79 project-runtime tests and 218 API/transport tests passed. Fourteen real
  PostgreSQL paths passed, including multi-scope partial delivery with matching
  ACK/SSE predecessors, notification expiry with identical idempotent retry,
  commit ordering, scalar edits, rollback and saved-ledger annotation updates.
  The first added cross-scope test passed a pool as a DSN; it was corrected to
  use the event store's explicit shared-pool parameter. Ruff passed.
- This prepares correctly ordered candidates; it does not yet activate complete
  project roots, replace the GUI refresh path, or prove timing acceptance. No
  production write, final Gate or generated-document pass.

## Scoped delivery predecessor checkpoint, 2026-09-13

- Migration 071 adds durable per-scope delivery heads and nullable predecessor
  metadata to notifications and retained mutation receipts. The existing
  post-commit delivery transaction assigns predecessors, including earlier
  same-project and organization events within a batch. Independent project
  events do not advance a project's predecessor. Business writers retain their
  existing concurrency; source allocation IDs are not used as commit order.
- A fixed migration history floor conservatively covers already-expired events.
  If an older server delivers events without maintaining scope heads, the next
  new publisher advances that floor to the observed delivery boundary. Old
  receipts remain unbound rather than receiving invented history.
- Five real PostgreSQL event paths passed, including out-of-order source-ID
  commits, partial multi-scope delivery, retained receipts, independent scopes,
  old-server recovery and a real 070-to-071 migration after the existing 050
  rollback rehearsal. Nine real scalar-edit paths and 65 migration-tool tests
  passed. Ruff passed. Initial failures identified separate fixture/catalog
  version ceilings and the legacy permission-rehearsal setup; these were fixed
  without weakening runtime column permissions or transaction assertions.
- This checkpoint persists ordering metadata only. ACK/SSE exposure, client
  predecessor consumption and whole-project delta activation remain pending.
  Migration 071 ran only in fixture-owned local PostgreSQL schemas. No final
  Gate, production write, generated-document pass or performance acceptance.

## Complete comparison baseline checkpoint, 2026-09-13

- Staged v3 project facts now persist a single full comparison baseline and
  omit duplicated per-leaf annotation bodies. Scope loading supplies every
  saved annotation, including non-visible/excluded leaves. Unpacking verifies
  the comparison hash and restores leaf associations; v2 conversion reproduces
  the old inline representation. Old packets without the shared baseline
  remain readable. The existing hash function is shared unchanged with desktop.
- Scalar candidates apply upserts/deletes to this baseline and verify the
  computed complete target comparison hash before retaining immutable results.
  Missing deletion identities and incorrect target hashes fail; this replaces
  merely retaining a base-bound comparison patch. Whole-project/GUI activation
  still requires the remaining scope integration.
- 130 runtime/display tests and 60 read-model tests passed; 9 real PostgreSQL
  scalar paths passed. The saved-ledger path first publishes and reads the
  complete v3 baseline, edits a split, applies the receipt locally and verifies
  the exact server target comparison hash. Legacy conversion, hidden annotations,
  duplicate representation and corrupted hashes are covered. Ruff passed.
- Architecture notes updated. No final Gate, production write or performance
  acceptance; overall V2 remains in progress.

## Scalar grouped-comparison delta checkpoint, 2026-09-13

- Scalar comparison refresh captures the actual changed annotation identities
  returned by the shared batch writer, with before/after comparison hashes.
  Its project-scoped ACK/SSE now includes changed sibling annotations and
  deletions, not just the directly edited leaf's annotation. Ordinary background
  publications do not retain this additional scalar receipt payload.
- Client financial candidates retain the immutable comparison patch only when
  its base hash matches the cached project comparison context. Scope, duplicate
  identities, finite money representation and agreement with the edited leaf's
  displayed annotation are checked. A stale comparison context defers candidate
  preparation. Complete target-root verification and GUI activation remain work.
- Seventy runtime checks passed; after adding finite-money validation, all 36
  scalar runtime cases passed again. Eight real scalar PostgreSQL paths passed,
  and the saved-ledger path passed after correcting a test's event-store import.
  That path proves ACK/SSE equality, both affected sibling identities, no peer
  annotation in the patch, and hashes equal to full persisted before/after data.
- Ruff/whitespace passed. No full Gate, deployment or performance acceptance.

## Ledger annotation physical-write checkpoint, 2026-09-13

- Found and removed a shared write amplification in `store_comparisons`: it
  previously marked every active project annotation deleted and then performed
  an upsert per result. One scoped SQL statement now retires missing identities
  and upserts only new/changed bodies, returning actual changed identities.
  Duplicate input identities fail before mutation. Restore and empty-result
  behavior remain explicit; unrelated projects are not touched.
- Unchanged bodies retain their original physical version, including across
  a ledger revision advance. Readiness remains bound by the current comparison
  input/content publication seal. Monetary scale remains part of comparison
  equality to preserve the existing hash representation.
- Eighteen real PostgreSQL paths passed. Direct storage evidence checks xmin
  for unchanged rows, removal, restore, duplicates and empty replay. The real
  scalar/ledger path now also proves that editing the Recipient A payment group
  updates its mismatch while Recipient B's annotation and xmin stay unchanged.
  Ruff/whitespace passed; architecture notes explain the retained row revision.
- This reduces annotation SQL/write amplification; it is not an end-to-end
  performance pass or completed GUI activation. Final Gate/deployment pending.

## Scalar leaf baseline checkpoint, 2026-09-13

- Financial hashes alone cannot fence delayed display-only receipts: two
  successive remarks may have identical costs. Candidate preparation now
  requires the cached leaf's exact base output revision and immutable source
  identity. Incoming project moves require the leaf to be absent. Delayed,
  duplicated or unbound legacy transitions defer to full verification instead
  of preparing an old row over a newer one; malformed transitions fail.
- Sixty-six runtime cases and eight PostgreSQL scalar paths passed. The real
  remark case materializes and reads the committed generation through two
  independent providers: its unchanged financial reference still matches,
  while replaying that receipt's leaf transition is correctly rejected.
  Source identity mismatch and invalid revision types also fail verification.
- Ruff and whitespace checks passed. Complete root/cache/GUI activation and
  the remaining V2 packages are still required. No performance claim, final
  Gate or production write was made.

## Display-only scalar candidate checkpoint, 2026-09-13

- Scalar receipts without a financial delta now include a small reference to
  the current unchanged financial values when available. The client verifies
  its cached body hash and financial revision before retaining those values
  together with the new normalized display row and edit authority. In
  particular, remark edits no longer disappear from candidate preparation
  solely because they produce no financial write.
- This is a scoped read, not a new financial version or calculation job. The
  extra read is omitted for projects already carrying a financial patch.
  Stale cache references yield no candidate; malformed or contradictory
  financial references fail verification. Old receipts remain readable.
- Sixty-one runtime checks and eight real scalar PostgreSQL paths passed.
  The remark path asserts its exact prior financial hash/revision, new remark
  and absence of a financial patch; existing unchanged-version, no-queue,
  rollback and idempotency assertions remain. Ruff/whitespace passed.
- Complete project/root and GUI activation, performance acceptance and final
  Gate remain outstanding. No production mutation or release occurred.

## Scalar final display row checkpoint, 2026-09-13

- Scalar publication now returns the changed leaf normalized by the same
  display function as complete project reads. Contract label construction is
  shared too. Its ledger annotation is read after comparison publication in
  the same transaction, indexed by organization, project and leaf identity.
  No whole ledger or contract directory is added to the ACK.
- The runtime verifies this row against the receipt's raw display inputs and
  matching cached dictionary/contract context, checks annotation identity and
  edit authority, and retains immutable display/authority alongside the exact
  financial candidate. Malformed labels or a foreign leaf's annotation fail
  verification. Whole-project/root and GUI activation remain pending; this
  candidate does not advertise a partial snapshot as complete.
- Fifty-seven runtime checks and eight scalar PostgreSQL cases passed. A
  further real saved-ledger case passed: the initial 50 payment matches its
  flow; editing one split raises the flow group to 60.75 and the same scalar
  commit returns the persisted mismatch annotation with no queued job.
  The new fixture initially omitted the financial leaf baseline; it now uses
  the existing baseline publisher, retaining that production guard.
- Receipt/full-project normalized row parity passed. Atomic rollback,
  idempotency, unchanged sibling amounts, project moves and the 128 KiB ACK
  bound still pass. These fixture results do not establish performance limits.
- Another 116 project display/read-model checks passed after sharing contract
  labels. Ruff and whitespace checks passed. No final Gate or production write.

## Ledger refresh scope checkpoint, 2026-09-13

- Unchanged ledger reimport now treats a pending V2 rollup as covering the
  project only when its explicit financial write set contains that project,
  or it has a valid explicit global reason. Empty financial scopes, comparison
  candidates, source batch IDs and another organization's jobs cannot suppress
  a needed comparison publication. Legacy tasks retain their prior semantics.
- Twelve PostgreSQL readiness checks passed, including a twelve-case scope
  matrix. Four real ledger PostgreSQL paths then passed, including unchanged
  reimport with a missing publication and an unrelated empty V2 job: exactly
  the ledger project receives a refresh, without another financial change.
  Refund totals, idempotency and manual deletion preservation still pass.
- The first added reimport assertion compared QueuedJob objects with strings;
  it was corrected to inspect job types and persisted audit-bound project IDs.
  No product guard was disabled. Ruff passed. Full P7 UI/accounting extensions,
  final Gate and performance qualification remain outstanding.

## Scalar contract display context checkpoint, 2026-09-13

- The original project contract read/reconciliation now has one shared entry.
  Scalar publication reads only its before/after project scopes through this
  entry and emits a small `project_contract_context.v1` reference. New v3 facts
  carry and verify the same reference over their contract display rows, including
  supplier/name/effective allocations and project labels. No contract list is
  copied into every receipt, and financial allocation rules are unchanged.
- Runtime candidate preparation requires matching contract context as well as
  dictionary and financial baselines. A legitimate newer context retains
  revalidation; malformed/wrong-project references are rejected. Old v3 reads
  remain available; v2 conversion drops the additional context member.
- Client/view/analysis checks: 171 passed in 23.72 s
  (`.codex/scalar-contract-context-client.xml`). Eight real PostgreSQL scalar
  cases passed in 29.52 s (`.codex/scalar-contract-context-postgres.xml`), retaining
  receipt-size, OCC, rollback, peer and materialized-readback checks. A separate
  real contract fixture passed in 6.04 s (`.codex/scalar-contract-context-scopes.xml`):
  editing another project's allocation leaves this reference unchanged, while
  changing the shared supplier changes it without redistributing this project's
  amount. The fixture uses the retained production OCC trigger and increments
  the mutation revision; it does not disable that guard.
- Ruff/whitespace passed. Comparison state, target roots, event order and atomic
  desktop activation remain open, as do the other unfinished V2 packages. No
  final Gate, full-scale performance result or production action is claimed.

## Scalar dictionary context checkpoint, 2026-09-13

- New v3 project facts and scalar ACK/SSE share a `cost_code_dictionary.v1`
  content reference over the same selected dictionary columns, ordered by stable
  code. Display/translation/sort metadata participate; input row order does not.
  The reference is small and does not copy the dictionary into each edit.
- Project fact reads verify the reference against their own dictionary. Runtime
  scalar candidate preparation additionally requires the receipt's dictionary
  reference to equal its verified cached baseline. A legitimate newer dictionary
  yields no candidate and retains revalidation; malformed references fail
  verification. This prevents matching financial values from hiding a stale
  dictionary context. Contracts/comparisons and complete roots still need their
  own binding before local activation.
- Existing v3 packets without references remain readable, but cannot satisfy a
  new scalar dictionary reference. v2 conversion removes the additional member
  and preserves its prior shape. No historical bytes/hashes are rewritten.
- Client/view regression: 108 passed in 13.46 s
  (`.codex/scalar-dictionary-context-client.xml`). Coverage includes changed and
  malformed receipt references, dictionary-content mismatch even with a newly
  computed outer packet hash, stable row ordering and old-format compatibility.
  Eight real PostgreSQL scalar/OCC/outbox cases passed in 29.49 s
  (`.codex/scalar-dictionary-context-postgres.xml`); materialized v3 facts and the
  actual scoped receipt carry identical references. Ruff/whitespace passed.
- No full-scale timing, final Gate, deployment or complete-delta activation is
  claimed. The V2 goal and remaining packages remain open.

## Shared leaf display normalization checkpoint, 2026-09-13

- The retained project-reader normalization now lives in shared
  `normalize_project_flow_input`; complete project reads call it directly. It
  preserves original source values, recognized code grouping/descriptions,
  manual states, exact amounts, contract attribution parsing and comparison
  annotations. The function does no database access, recognition or financial
  computation. Callers must supply the relevant dictionary, current contract
  entries and comparison annotations explicitly.
- The real PostgreSQL scalar receipt is now normalized with the verified
  project's context and compared directly with its materialized v3 leaf. This
  proves the raw edit input can follow the same transformation as a full read;
  it does not establish current context/root bindings for desktop activation.
- View/read-model checks: 114 passed in 8.35 s
  (`.codex/shared-leaf-normalization-views.xml`), including malformed contract
  rejection, exact raw/recognized amounts and replacement of an obsolete
  comparison annotation with explicitly supplied current state. Eight real
  PostgreSQL edit/OCC/outbox cases passed in 29.94 s
  (`.codex/shared-leaf-normalization-postgres.xml`). Ruff/whitespace passed.
- Remaining P3/P5 work includes binding all display-context versions, complete
  target roots, event order and atomic local view/cache activation. No partial
  candidate is reported as a complete authoritative generation. No final Gate,
  generated-doc pass, performance acceptance or production mutation occurred.

## Scalar leaf edit authority checkpoint, 2026-09-13

- Scalar receipts now include `project_leaf_authority.v1`, generated through the
  same detail-row builder and server-only mutation normalizer as complete project
  facts. It binds the display group key, manual row revision, each supported leaf
  route and the contract allocation picker reference. No candidate catalog is
  copied, no original amount edit route is added, and an old project in a move
  receives no destination descriptor.
- Client verification keeps presentation identity separate from write identity:
  the existing display descriptor is a `projection_row` keyed by the grouped
  detail, while its write routes target the stable `split_row`. Both bindings,
  project, operation, row OCC and permitted field set are checked. Invalid
  destination descriptors, revisions and original-amount routes are rejected.
  The first strengthened test exposed this existing identity distinction; the
  producer was kept compatible rather than changing complete-view identities.
- Eight real PostgreSQL scalar/OCC/outbox cases passed in 29.38 s
  (`.codex/scalar-leaf-authority-postgres.xml`). The actual materialized v3 packet
  contains exactly the ACK descriptor, including contract assignment revisions.
  The existing amount, source, peer, scoped-event and ACK-size assertions remain.
  Sixteen runtime-entry verification cases passed in 6.77 s
  (`.codex/scalar-leaf-authority-client.xml`); full project view/runtime regression
  passed 101 cases in 13.28 s (`.codex/scalar-leaf-authority-views.xml`). Ruff and
  whitespace checks passed; existing deprecation warnings remain.
- Shared input normalization, complete root/event binding and atomic desktop
  activation remain open. These descriptors do not mark a partial packet ready
  or remove revalidation. No final Gate, full-size timing, production flag or
  deployment changed.

## Scalar project display input checkpoint, 2026-09-13

- The narrow financial leaf previously omitted the raw/project display inputs
  and manual OCC revision needed for a client row update. The project reader's
  existing flow query is now shared through `read_cost_scope_flow_rows`. Normal
  project reads retain their original filtering and fields. Scalar commits bind
  one project and one `(source_key, record_key, row_id)` at both the canonical
  input and recursive seed, obtaining the same display input without reading
  every project row and slicing the result afterwards.
- Staged scalar ACK/SSE carries `project_flow_input.v1` presentation input for
  the destination project only. A move's old project receives null display
  input. Rows excluded from dynamic cost are still returned for the edit receipt
  so the client can remove their financial display without losing the committed
  source/leaf identity. Complete raw source JSON is not copied into this input.
- Client verification binds its project, row/source identity, leaf output
  revision, amount and manual/OCC revision to the committed leaf. This is a
  display input, not a new permission grant or a complete activated view packet.
  Shared normalization, permission/template updates and whole-scope roots remain
  required for final ACK/SSE application.
- Eight real PostgreSQL scalar/OCC/outbox cases passed in 29.45 s
  (`.codex/scalar-display-leaf-postgres.xml`). The targeted input equals the
  complete project query; a wrong source cannot select the row by row ID alone.
  Existing raw-source, peer-version, scoped-event, financial-value and 128 KiB ACK
  assertions remain. Client/project/analysis contracts: 156 passed in 15.29 s
  (`.codex/scalar-display-leaf-client-views.xml`).
- Broadening the analysis regression exposed a stale metrics fixture still
  matching the retired organization rollup table. Its SQL matcher/assertions now
  bind the already-used per-project current financial reader; metric value,
  scope and cursor assertions remain intact. Ruff/whitespace passed. No final
  Gate, performance acceptance, migration or production change is claimed.

## Pending edit display checkpoint, 2026-09-13

- Tracing the actual desktop completion path found that pending/ACK overlays
  replaced Cost Code labels with the bare submitted token and emitted a repaint
  for the entire table. Shared dropdown payloads now expose indexed label lookup;
  both direct Grid edits and retained overlays preserve code plus description
  while submitting the original semantic code. Only changed overlay cells emit
  display/edit/semantic-role notifications; a repeated unchanged overlay emits
  none. This does not relabel a pending financial generation as completed.
- Fourteen actual-window pending edit/OCC/failure/retry checks passed in 17.85 s
  (`.codex/scalar-overlay-display.xml`). Dropdown, delegate and clipboard checks:
  32 passed in 7.23 s (`.codex/scalar-overlay-grid-regression.xml`).
- Two real desktop windows over loopback HTTP/SSE and production-OCC PostgreSQL
  passed in 20.05 s (`.codex/scalar-overlay-desktops.xml`), verifying the label,
  semantic submission, unchanged original authority and eventual peer readback.
  An initial failure exposed an outdated object-identity assertion: a contiguous
  SSE can replace the envelope with the same revision/body and a later cursor.
  The test now checks unchanged revision/hash/full payload before publication
  and requires a changed content hash afterwards; it retains financial, peer,
  original-source and OCC checks.
- Staged Ruff comparison passed with zero added diagnostics; a plain full-file
  Ruff scan still reports 90 pre-existing diagnostics in Grid. No unrelated
  lint rewrite or suppression was added. Whitespace checks passed.
- This fixes immediate label and repaint behavior, not full scalar financial
  activation. ACK/SSE leaf/templates, authoritative grouping/colors/aggregates,
  complete roots, performance qualification and remaining packages stay open.
  No final Gate, generated documentation pass or production mutation occurred.

## Client scalar financial verification checkpoint, 2026-09-13

- The actual `HttpCloudRuntime.submit_mutation` path now verifies staged scalar
  response hashes, operation identity, submitted leaf/field and project ownership.
  From a unique cached v3 baseline it prepares immutable financial candidates,
  applying exact replacements/deletions and cost-code positions, then checking
  the target revision and full financial value hash. It performs no financial
  arithmetic and does not download a complete view to verify that candidate.
- A stale financial base yields no candidate. Invalid operation/body/target
  bindings fail visibly through snapshot verification. Candidate creation does
  not activate a partial project packet, rewrite its cached authority or remove
  existing invalidation; leaf/template/scope-root and ACK/SSE application still
  need implementation before ordinary edits can avoid full revalidation.
- Eight runtime-entry checks passed in 5.85 s, including bad hashes, mutation,
  row, field, cost position and stale bases (`.codex/scalar-financial-client.xml`).
  Eight real PostgreSQL scalar transaction cases passed in 28.91 s; the client
  applies the actual scoped event patch and reproduces the published values,
  including project moves (`.codex/scalar-financial-client-postgres.xml`).
  Combined project/runtime regression: 183 passed in 25.09 s
  (`.codex/scalar-financial-client-runtime-regression.xml`). Ruff and whitespace
  checks passed; existing deprecations remain. No full-scale performance,
  independent GUI convergence, final Gate or production claim is made.

## Canonical financial baseline checkpoint, 2026-09-13

- `scalar_edit.v1` hashes full project financial values, but v2 fact packets removed
  `financial_by_cost_code` and carried transformed display facts instead. The
  client therefore could not verify that ACK baseline. New `project_facts.v3`
  retains canonical financial values once and omits the duplicate `scope.facts`.
  The existing financial-to-display projection was moved unchanged into shared
  client/server display code; no second financial calculation was introduced.
  Its financial schema constant now has one shared definition.
- Staged `BUSINESS_SCALAR_EDIT_MODE=atomic_v1` publications write v3. The API can
  serve v3 or convert to v2/v1 for existing readers. Client adapter negotiation is
  explicit via `project_facts_schema="project_facts.v3"`; the default remains v2.
  Current v2 packets remain readable, but cannot become canonical delta baselines
  merely by relabeling their schema. No historical snapshot is rewritten.
- Real PostgreSQL scalar commit, financial publication and runtime materialization
  prove the v3 baseline value hash equals the ACK target value hash. Two provider
  readers assemble identical views; actual API v2/v3 requests receive their
  respective shapes, and v3 preserves that same authoritative hash. The final
  focused path passed in 9.59 s (`.codex/canonical-financial-baseline-api.xml`).
  The earlier eight scalar repository/OCC/outbox cases passed in 28.47 s
  (`.codex/canonical-financial-baseline-postgres.xml`).
- Financial/view contracts: 50 passed in 9.31 s
  (`.codex/canonical-financial-baseline-views.xml`). Four old/new view results are
  equal apart from the explicit source schema; duplicate financial displays,
  stale revisions, wrong projects and missing baselines are rejected. Client
  project-view/cache contracts: 35 passed in 10.67 s
  (`.codex/canonical-financial-baseline-client.xml`), including all five v3 views
  from one download. Runtime regression: 140 passed in 17.66 s
  (`.codex/canonical-financial-baseline-runtime-regression.xml`).
- API/event regression: 69 passed in 12.02 s
  (`.codex/canonical-financial-baseline-api-regression.xml`). Ruff and whitespace
  checks passed. Existing asyncio-policy and Starlette/httpx deprecations remain.
- This removes a required baseline-format obstacle, not the remaining delta
  implementation. ACK/SSE leaf, permission/template, event-order and whole-scope
  root application, final protocol defaults and performance qualification remain
  incomplete. No production flags, migrations, final Gate or deployment changed.

## Encrypted FLOW block-cache checkpoint, 2026-09-13

- The existing verified SQLite cache now stores staged `FlowRowStore` payloads
  in 256 compressed/protected bucket blocks, one protected identity-order block
  and a small protected head. It does not create per-row owner INSERT/SELECT
  records for the complete bundle or persist a second complete body. Legacy
  readers remain available. Account/organization/view/scope cache keys bind each
  protected block; count, identity order and the complete bucket root are verified
  during reconstruction before the ordinary snapshot verifier accepts the cache.
- A candidate commit can provide its expected base root. The existing transaction
  checks that root against the current protected head, writes only changed buckets,
  reuses unchanged order bytes and atomically switches the head. Failed head writes
  roll back earlier block writes. Read transactions hold one SQLite snapshot for
  head and blocks. Scope clearing and legacy schema invalidation include the blocks.
- Actual SQLite fixture with 400 rows: initial protection calls are 258 (256 buckets,
  order and head); a single-row delta uses two calls (changed bucket and head).
  A SQL trigger confirms exactly one block INSERT; the order ciphertext is identical.
  Stale-base retries preserve the current version. Injected head failure restores
  all old block bytes and old values. Another account remains readable after clearing
  the first account; incomplete coverage is rejected.
- Bucket identities now select only changed rows for persistence, with no scan of
  all row values. The row store retains its immutable identity order and order hash
  across updates that do not insert/delete rows; neither is rebuilt by the cache.
- Existing runtime regression: 139 passed in 17.23 s,
  `.codex/flow-block-cache-runtime.xml`. Focused block checks including real Windows
  DPAPI protection, process-object reopen and exact readback: 4 passed in 3.22 s,
  `.codex/flow-block-cache-dpapi.xml`. No real multi-account Windows login switch or
  full-scale latency/memory claim. ACK/SSE does not yet invoke these candidate
  commits, and legacy in-memory content blobs remain pending replacement.
- After removing whole-store traversal, a guarded iterator proves the actual
  cache delta commit cannot scan all FLOW rows. Four focused cache checks passed
  in 3.01 s (`.codex/flow-block-cache-no-scan.xml`); 52 codec/row-store checks passed
  in 6.23 s (`.codex/flow-block-cache-row-order.xml`). Ruff/whitespace passed.

## Immutable FLOW row store checkpoint, 2026-09-13

- The staged streaming decoder now freezes each completed row and shared metadata
  once, retaining JSON-compatible read-only containers. Its returned payload owns
  a `FlowRowStore` with identity positions and the verified bucket index; the HTTPX
  public snapshot adapter retains that same store. Copy/deepcopy share these
  immutable values. Ordinary nested mutation fails rather than changing a verified
  base. This is application isolation, not a sandbox against Python base mutators.
- `prepare_delta` verifies the base root, unchanged scope/schema, target root and
  changed bucket hashes before returning a separate candidate. Updates, insertions
  and deletions retain unaffected row objects. Input drafts are frozen separately;
  later draft mutation cannot alter a candidate. Event order, permissions, OCC and
  cache/outbox activation still belong to the runtime and are not bypassed here.
- UI row and presentation validators retain immutable business-value dictionaries
  after performing their existing validation. Legacy mutable inputs keep defensive
  copies. The actual 250-row Grid/candidate test now also passes through these two
  validators and asserts every business-value dictionary retains base identity.
- Codec/transfer/API regression: 159 passed in 16.17 s,
  `.codex/flow-row-store-api.xml`. Isolated validator/Grid regression: 16 passed
  in 6.02 s, `.codex/flow-row-store-validator-grid.xml`.
- Remaining: default protocol switch, persistent encrypted block cache, replacing
  legacy content blobs, ACK/SSE activation, display-format/metadata copies and full
  performance/independent-client qualification. No final Gate or production write.
- Broader isolated `test_cloud_view_authority.py` run is not green: its initial
  paged-presentation expectation failed because initialization also reads
  `source_metadata`. Re-executing the committed validator/presentation modules
  reproduced the same failure (`.codex/flow-row-store-baseline-failure.xml`).
  That expectation now explicitly includes the required timestamp restoration
  while still rejecting additional requests during local display operations.
  The next run reached 39 passed and another old scope-count expectation failed
  in `test_same_view_project_scope_uses_exact_cache_or_loads_once`, for the same
  additional metadata request (`.codex/flow-row-store-view-authority-corrected.xml`).
  Both discovered expectations now explicitly require that one metadata read;
  their isolated rerun passed (2 in 8.08 s,
  `.codex/flow-row-store-initialization-expectations.xml`). The rest of the module
  after the second stopped run has not been qualified; no whole-module pass is
  claimed. Final codec checks passed (52 in 6.23 s,
  `.codex/flow-row-store-final-codec.xml`), including shared metadata identity and
  valid insertion/deletion candidates. Ruff and whitespace checks passed.

## Bucket hash index and complete-bundle validation checkpoint, 2026-09-13

- Added `flow_bucket_root.v1`: SHA-256 row identity selects one of 256 buckets;
  each bucket hashes sorted identity/complete-row-hash pairs. The root binds
  bucket hashes/count and scope, revision, shared metadata/dictionaries/summary.
  Legacy full-table hashes and transient preferences are not dependencies of the
  new root. Existing canonical hashes are still independently checked on loads.
- The staged bundle advertises its bucket schema and includes the manifest in
  its end frame. Readers require an exact matching manifest when advertised;
  older unadvertised bundles remain readable. No candidate returns before EOF.
- Copy-on-write hash updates retain untouched buckets and serialize only changed
  rows. A 40,000-row functional fixture compares insert/update/delete with a full
  rebuild, counts only touched bucket recomputation, and makes original rows
  unreadable before applying the delta. Conflict/invalid-value failures preserve
  the committed index; scope, permissions, revisions and raw values bind roots.
- This does not activate delta roots in the desktop cache or remove legacy
  content blobs. Complete decoding currently validates then discards the index;
  row-store retention and ACK/SSE/cache wiring remain required. No full-scale
  latency, memory, independent-client or final Gate qualification is claimed.
- Focused codec, transfer and actual API regression: 153 passed in 16.13 s,
  `.codex/flow-bucket-final-focused.xml`; Ruff and whitespace checks passed.
  The existing Starlette TestClient/httpx deprecation warning remains.

## Shared dropdown lookup index checkpoint, 2026-09-13

- Grid preparation already shared candidate catalogs but scanned every option for
  every editable cell. Each shared catalog now builds label and label/value indexes
  once. A lookup compares the original candidate positions across both indexes,
  preserving first-match semantics rather than giving display labels new priority.
  Blank values, duplicate labels and cross-matching labels/values keep old behavior.
- Actual cloud Grid construction test uses 250 rows and 1,000 vendor options. After
  index construction a guarded options list rejects iteration; all 250 semantic
  edit values still resolve and every row references the same candidate payload.
  A separate oracle comparison covers duplicate and empty-value precedence.
- Contract/runtime regression: 15 passed in 5.31 s,
  `.codex/flow-dropdown-index-contract-regression.xml`. Isolated candidate/editor
  regression: 18 passed in 5.69 s,
  `.codex/flow-dropdown-index-editor-regression.xml`. Ruff/whitespace passed.
- No full-array deepcopy was removed without establishing row/draft isolation.
  The P5 row store, copy-on-write display boundary, bucket roots and full-size
  UI latency/memory qualification remain pending. No final Gate or deployment.

## FLOW edit-template sharing checkpoint, 2026-09-13

- The staged `normalized-row-arrays.v3` wire format stores fixed edit descriptors
  once in an edit-template dictionary. Each row carries template references,
  entity IDs, expected revisions and dynamic payload bindings. Static payload field
  names/options routes stay in templates; row/project/assignment identities remain
  explicit. Original amount edit routes are rejected by the new bundle encoder.
- Template restoration accepts only declared data fields, no expression/evaluation
  mechanism, validates reference/binding shapes and rejects duplicate field routes
  or payload overrides of fixed field keys. FLOW and full payload hashes are checked
  after exact descriptor restoration. Unrecognized legacy descriptor shapes remain
  lossless inline; no unknown field is silently discarded.
- Real `runtime_row_authority` sample: 100 rows share seven templates while every
  row's ID, distinct revision, project and contract assignment revision roundtrips
  exactly. Negative tests change entity/revision, duplicate/out-of-range references,
  fixed payload keys and template definitions, recompute the transport digest, and
  still fail verification. Readers retain v1/v2 row-array compatibility.
- Combined stream, transfer and runtime API regression: 141 passed in 14.87 s,
  `.codex/flow-edit-template-regression.xml`; Ruff/whitespace passed.
- Client restoration still expands each descriptor dictionary for legacy consumers;
  lazy edit profiles/single row store, remaining style sharing, bucket roots and
  complete-scale qualification are pending. Default protocol selection unchanged;
  no full Gate, deployment or production mutation.

## Source amount editing boundary checkpoint, 2026-09-13

- Template inspection found `_flow_mutations` still publishing an original
  `flow_amount` override route. Removed that descriptor from the shared FLOW and
  cost-code detail authority builder, including its unused sibling write-scope
  construction. `editable_fields` and `field_revisions` derive from the remaining
  descriptors; recognized `split_amount` still targets the exact leaf and revision.
- Updated existing authority, real parent-dialog and PostgreSQL/client expectations
  to enforce the V2 boundary instead of the retired source-amount editing affordance.
  Admin parent dialogs also keep original amount read-only and recognized amount
  editable. This code does not modify persisted source or historical overrides.
- Mutation contract regression: 67 passed in 4.75 s,
  `.codex/flow-source-readonly-regression.xml`; isolated Qt parent-dialog suite:
  10 passed in 4.85 s, `.codex/flow-source-readonly-dialog.xml`; real PostgreSQL →
  HTTP → runtime cache → Qt path: 1 passed in 10.98 s,
  `.codex/flow-source-readonly-postgres-client.xml`. Ruff/whitespace passed.
- This is the current runtime editing-route boundary only. Historical amount
  override presentation and compatibility write APIs still need explicit V2 audit;
  do not claim original-value semantics are fully qualified from these tests.
  Shared edit-template encoding remains the next implementation work, along with
  other outstanding packages. No final Gate, production migration or deployment.

## Shared FLOW identity vectors checkpoint, 2026-09-13

- The staged bundle emits `normalized-row-arrays.v2`: repeated string lists in
  `record_row_ids`, `record_project_ids` and `project_ids` live once in a shared
  vector dictionary. Row/value arrays carry explicit checked references; missing
  and null remain distinct. Unique vectors remain inline to avoid gratuitous
  dictionary overhead. Both row-array v1 and v2 are accepted by the client reader.
- Decoder references resolve only to the allowlisted identity-list fields, with
  ordered unique indices and range/type checks. Shared lists reject ordinary
  mutations and preserve identity through copy/deepcopy, so matching leaf/row/value
  locations reuse one list without silently mutating other rows. Full payload and
  FLOW hashes still verify after restoration; no authority fields are omitted.
- Controlled sample: 100 leaves reuse 200 sibling IDs plus project IDs; each sibling
  string appears once on wire and decoded body is under 10% of the original JSON
  sample. This is structural evidence, not full-size production memory acceptance.
- Stream/vector suite: 24 passed in 4.49 s, `.codex/flow-shared-vectors-final.xml`.
  Server/legacy regression: 108 passed in 13.08 s,
  `.codex/flow-shared-vectors-regression.xml`. Ruff/whitespace passed. Tests reject
  out-of-range/duplicate references, references aimed at nonidentity fields,
  dictionary tampering and duplicate dictionary entries even with a rebuilt frame
  digest; the authoritative content hashes cannot be bypassed by that digest.
- Edit templates, column/style sharing, single row store, bucket roots, direct
  database-cursor encoding, GUI convergence and complete-scale qualification remain
  pending. Production/default protocol selection remains unchanged; no final Gate.

## FLOW bundle streaming client checkpoint, 2026-09-13

- Added a strict streaming gzip/NDJSON decoder: bounded compressed and decoded
  byte totals, single gzip member/checksum/EOF, strict UTF-8 and JSON object keys,
  ordered header/dictionary/rows/end frames, exact array widths and missing masks,
  unique stable row keys, count/body digest and existing FLOW/payload content hashes.
  It returns no candidate until the underlying input iterable is exhausted.
- `HttpxCloudRuntimeAdapter(flow_bundle_enabled=True)` connects the real HTTPX
  stream/iter_raw path. Successful bundles never call response read/text/json.
  Existing expected-account headers, one session registration retry, cancellation
  and read transport retry remain; integrity errors never trigger a second full
  transfer. Error bodies are capped at 64 KiB. MemoryError is not decoded again.
- Independent preference reading follows a verified bundle and checks scope/view
  before attaching preferences. Default construction remains legacy until the
  remaining desktop/representation qualification is complete.
- Initial stream/legacy runtime regression: 151 passed in 15.70 s,
  `.codex/flow-bundle-client-regression.xml`. Final stream suite after added EOF,
  byte-limit and session-retry cases: 17 passed in 4.05 s,
  `.codex/flow-bundle-client-final.xml`. Ruff/whitespace passed.
- Tests use the server encoder with HTTPX streamed responses; they cover Unicode,
  split UTF-8/gzip chunks, missing/null, truncation after complete end JSON, extra
  gzip members/frames, duplicate identities, malformed widths/masks, forged digest
  and content, wrong frame order, and a transport that fails after yielding all
  bytes. A guarded HTTPX response raises if full read/json is attempted.
- Not completion: the decoder currently reconstructs normalized row dictionaries;
  P5 single-store/bucket roots and server direct cursor encoding remain pending.
  No real GUI/two-client qualification, full-size performance, final Gate or deploy.

## Negotiated FLOW bundle server checkpoint, 2026-09-13

- `/runtime/snapshots` accepts `X-CostFlow-Flow-Bundle: flow_bundle.v1` only for
  complete FLOW without a cursor and with gzip accepted. Unsupported combinations
  fail before construction. Existing authentication, scope resolution, publication
  guards and snapshot validation remain in the actual request path.
- New response: one gzip NDJSON body with header, shared payload metadata,
  row-array frames and end frame. Field names/order appear once in the header;
  missing-index arrays distinguish absent fields from explicit null. End carries
  actual count, existing complete-content hash and SHA-256 of exact preceding
  frame bytes. Encoding has compressed/decoded size bounds.
- Cache construction encodes this protocol directly and stores only its gzip body
  plus small manifest metadata. Repeated negotiated requests stream those bytes
  without re-encoding, decompressing or injecting preferences. Legacy JSON uses
  a separate protocol cache identity and remains compatible.
- User preferences are fetched independently from authenticated
  `/runtime/flow/preferences` using the same requested scope validation and existing
  user preference reader. The bundle header declares that resource; cached bodies
  contain no request-specific preferences.
- Regression: 108 passed in 13.83 s, `.codex/flow-bundle-regression-final2.xml`.
  Tests exercise the real negotiated API entry, exact cached reuse, old protocol,
  preference auth/readback, Unicode/nested values, missing/null and byte-limit
  failure without a success end frame. Initial test failures exposed the existing
  gzip-only cache and omitted preference separation; both were addressed. The
  unauthenticated test now supplies version headers to reach auth behind the
  existing upgrade middleware.
- This is a server-side staged protocol, not P4 completion: clients do not request
  it yet. Streaming EOF/digest verification, template/sibling wire deduplication,
  canonical row-store/bucket roots, cursor-to-encoder construction without full
  normalized materialization and full-size performance qualification remain pending.
  No final Gate, deployment or production changes.

## Complete FLOW sibling aggregation checkpoint, 2026-09-13

- Complete FLOW gathers unique authorized source-record identities and aggregates
  sibling row/project arrays once per `(org_id, source_key, record_key)`. The main
  detail query joins these aggregates instead of running two sibling subqueries
  for every leaf. Bounded/exact compatibility readers retain their existing path.
- Scope filtering still selects visible leaves, while same-record sibling identity
  arrays retain their previous semantics. A leaf's recognized project is never
  borrowed from its sibling, and foreign-organization identities remain excluded.
- PostgreSQL fixture contains 1,014 organization leaves (1,013 project leaves),
  1,012 source records, a cross-project split and a foreign-organization collision.
  EXPLAIN ANALYZE asserts the sibling aggregation executes once with 1,012 groups.
  Org/project/empty results match legacy rows, hashes, rollups and footer values.
- Focused PostgreSQL: 3 passed in 32.12 s, `.codex/flow-sibling-final.xml`.
  Read regression: 12 passed in 6.72 s, `.codex/flow-sibling-read-regression.xml`.
  Ruff and whitespace checks passed; no final Gate or production changes.
- Wire-level sibling sharing, streaming encoding, client single-store application
  and full-size timing/memory qualification still remain to complete P4/P5.

## Complete FLOW source-code text sharing checkpoint, 2026-09-13

- The complete query collects distinct `(org_id, source code text)` inputs and
  materializes their parsed dictionary displays once. Leaves join these displays
  instead of repeatedly splitting and looking up the same source text.
- Both complete and compatibility paths use the same SQL parser: short-code
  normalization, separators/order, unknown text and source-field precedence retain
  existing semantics. The query does not write source fields or recognized codes.
- Real PostgreSQL EXPLAIN ANALYZE with 1,013 leaves and three distinct source texts
  proves the token expansion function executes three times. Org/project/empty
  scopes match legacy detail rows, complete hash, footer and rollups. Explicit
  examples cover short format, mixed known/unknown codes and description fallback.
- Final PostgreSQL: 3 passed in 30.95 s, `.codex/flow-code-text-final.xml`.
  Read-model regression: 12 passed in 5.83 s,
  `.codex/flow-code-text-read-regression.xml`; Ruff/whitespace passed.
- This shares parsing by complete source text; a token reused across different
  texts can still be looked up more than once. Cross-text token sharing, sibling
  grouping, streaming bundle and full-scale memory/latency qualification remain
  pending along with the other outstanding V2 packages. No final Gate/deployment.

## Complete FLOW history batch checkpoint, 2026-09-13

- Complete scans expand history identities and authorized leaf identities once in
  materialized CTEs, join them by typed identity, deduplicate by history primary
  key per leaf and aggregate in the existing timestamp/source-key order. The full
  detail query joins the resulting logs. Legacy bounded/exact reads retain their
  existing history semantics.
- Real PostgreSQL fixture: 1,013 leaves, 10,004 history records; overlap between
  reference/row/record matches does not duplicate an entry, separate histories with
  equal text remain separate, shared-record history reaches both leaves, and
  unrelated history does not leak into rows. Organization/project/empty scopes
  match legacy rows, hashes, footer and rollups on the same complete fixture.
- EXPLAIN ANALYZE asserts both the base history relation and expanded history CTE
  are scanned at most once. Initial SQL still rescanned the CTE 1,013 times;
  materializing the leaf keys before joining fixed that measured defect. One slow
  isolated fixture query was cancelled after verifying its task schema/connection;
  no production query was touched. An attempted fixture-only deletion of unrelated
  history was denied by existing permissions and removed; final tests retain all
  10,004 history records and do not weaken immutable-history permissions.
- Final PostgreSQL checks: 3 passed in 28.36 s,
  `.codex/flow-history-batch-final2.xml`. Read-model regression: 12 passed in 5.65 s,
  `.codex/flow-history-read-regression.xml`. Ruff/whitespace passed.
- No full-scale P4 qualification, final Gate, migration or deployment. Streaming
  encoding, source-token batching and all outstanding plan packages remain active.

## FLOW contract attribution join checkpoint, 2026-09-13

- Removed the organization-wide `jsonb_object_agg` attribution CTE from both
  organization and project FLOW queries. Each leaf joins the persisted attribution
  directly on `(org_id, row_id)`, covered by the existing primary key in migration
  039. No schema change or production mutation is required for this code change.
- Manual nondeleted assignment overrides still take precedence. Missing attribution
  still yields empty contracts and revision zero. A foreign organization row with
  the same row ID cannot provide assignment data.
- Real PostgreSQL complete/read parity tests now assert automatic assignment,
  manual precedence, missing assignment, foreign-organization isolation and absence
  of the aggregate lookup. Unit keyset-query fixtures now locate cursor parameters
  from the cursor clause rather than assuming the removed CTE's parameter count.
- Focused result: 16 passed in 17.62 s,
  `.codex/flow-attribution-read-final.xml`. Ruff and whitespace checks passed.
- Full-scale performance, stream encoding, token/history batching, desktop storage,
  remaining packages and final qualification remain pending. No full Gate/deployment.

## Complete FLOW database read checkpoint, 2026-09-13

- Complete runtime construction now prefers the dedicated PostgreSQL complete reader.
  It uses one repeatable-read, read-only transaction and one unbounded detail query;
  the existing bounded page readers remain compatibility interfaces.
- The full-content inventory and footer reuse that query's ordered records instead
  of issuing the same complex detail query again. This path bypasses stale shared
  inventory caches, preserves scope/revision/count/hash validation and rejects any
  incomplete reader result. JSON size checking uses encoder chunks rather than
  allocating a second complete encoded body.
- Real PostgreSQL tests cover organization, project and empty scopes with 1,013
  rows, compare every row plus rollups/footer/hash against legacy reads, and assert
  exactly one complex detail query and no separate inventory query. Builder tests
  reject bad count/hash/cursor/completion/size and prohibit page fallback.
- Focused result: 15 passed in 17.32 s, `.codex/complete-flow-single-read-final.xml`.
  Initial two failures were missing published project heads in the legacy-mode
  fixture; the final fixture explicitly selects the planned deferred publication
  mode. No publication readiness assertions were removed from production code.
- Transfer/runtime regression: 105 passed in 13.76 s,
  `.codex/complete-flow-runtime-regression-final.xml`. The first run exposed an
  older analysis test runner that recognized only the retired financial table;
  it now recognizes the current read view while retaining the body assertions.
- Still pending: streaming cursor/NDJSON encoder, SQL join and token improvements,
  removal of normalized/Grid copies, 256-bucket protocol, full-size memory/timing.
  This is not P4 performance acceptance or production deployment.
- Client scalar delta work must first provide an exact canonical financial baseline:
  existing compact project facts retain transformed summaries, not the complete
  financial body covered by the new delta hash. Do not treat them as interchangeable.

## Scoped scalar response and event delta checkpoint, 2026-09-13

- Added `scalar_edit.v1` committed deltas to the saved mutation response and
  durable event path. Each project receives mutable leaf upserts/deletes and
  changed financial values/cost facts with reconstruction positions and financial
  body hashes. Unchanged full project bodies are not sent. The old metadata
  receipt no longer duplicates the leaf body. Code descriptions, resolved supplier
  display values, manual state, warnings and actual remarks are read from server
  authority for the delta.
- Events are projected to their actual owning scope, including note edits with
  no financial write project. An A-to-B move gives A only removal and A's financial
  changes; neither B's identity/name nor B's leaf is present. B receives an insert
  with a null base leaf revision. Response and scoped event payloads agree after
  the existing commit-ordered delivery mechanism and idempotent replay.
- Real repository tests reconstruct each published financial body from its
  prior body plus the delta and verify the target hash. Eight initial cases passed
  in 27.54s (`.codex/scalar-scoped-delta.xml`); final enriched field checks are in
  `.codex/scalar-scoped-delta-final.xml`. Eleven retained event-gap/input/staging
  cases passed in 25.28s (`.codex/scalar-event-read-regression.xml`). The fixture
  response remains below 128 KiB. These are not P95 measurements.
- Financial-body hashes are explicitly separate from future FLOW bucket roots.
  No desktop delta consumer, live two-client convergence or final performance
  qualification is claimed. The production flag stays unchanged; no final Gate,
  production write or release. DEVELOPMENT.md documents the staged protocol.

## Staged scalar repository entry checkpoint, 2026-09-13

- `BUSINESS_SCALAR_EDIT_MODE=atomic_v1` now connects forward single-leaf updates
  through the existing `commit_mutation` entry: idempotent replay first, prepared
  dependency guard before row locks, existing OCC/typed/history writes, scalar
  FLOW and financial publication, then retained audit and durable change events.
  The successful scalar path queues no required rebuild jobs. Its persisted
  `authoritative.financial_commit` carries the committed generations and leaf;
  retries return the identical authoritative receipt without a second cost.
- Real repository cases cover amount, code, supplier, dynamic inclusion, note,
  contract clearing and A-to-B project movement. Clearing retains the existing
  assignment-revision requirement. Movement changes only A/B financial amounts.
  Stale revisions and unauthorized project requests fail without further writes.
  Injected event-write failure rolls back manual, FLOW, financial and audit writes.
  The measured fixture ACK is below 128 KiB; this is not the full performance
  acceptance or independent-client delta qualification.
- Eight repository cases passed in 27.04s before the additional peer/raw-value
  assertions. The final nine cases passed in 31.29s (including the retained
  default-path contract regression): `.codex/scalar-repository-final.xml`. Contract OCC
  evidence is `.codex/scalar-repository-contract.xml`. Ruff and diff checks pass.
- The production configuration is unchanged. The switch is documented in
  DEVELOPMENT.md; SSE still emits scoped invalidations, desktop delta consumption
  is pending, and batch/history paths retain their existing implementation.
  P3 remains incomplete. No final Gate, production migration, signing or release.

## Scalar edit transaction orchestration checkpoint, 2026-09-13

- Added `prepare_scalar_edit` and `publish_scalar_edit` around the established
  domain and publisher seams. Preparation derives scope from the typed request,
  verifies current sealed baselines with the shared batched status reader,
  locks publication inputs and captures the authoritative old leaf and financial
  inputs. No client-provided old value or predicted new leaf is trusted.
- The caller applies its existing typed mutation between preparation and
  publication. Publication derives the actual after leaf, publishes FLOW and
  source fingerprints, calculates the shared financial patch and publishes
  financial proofs/versions in that same transaction. Current source tokens are
  read for changed projects; returned financial values are read back from the
  published generation, including the publisher-assigned financial version.
- Same-value edits reseal any advanced input vector without allocating a new
  immutable financial body. A stale/unsealed baseline is rejected before the
  typed mutation. The repository still must own authorization, OCC, idempotency,
  history, audit, outbox and transaction commit.
- Seven focused real PostgreSQL cases passed in 22.28s: amount change, same
  amount, same code and the four established scalar rollback/baseline cases
  (`.codex/scalar-edit-orchestration.xml`). Additional preparation fence evidence
  is in `.codex/scalar-edit-preparation-fences.xml`. Ruff and diff checks passed.
- These entry points are ready for repository integration; the actual API
  dispatch and ACK/SSE are not connected yet. This is not completion of P3 or
  its latency acceptance. No production mutations, final Gate or release.

## Mutation and publication read-fence checkpoint, 2026-09-13

- Publication preparation needs additional project source/candidate reads. The
  previous `candidate_write` representation would promote these additional
  read keys to dependency writes. Added optional internal
  `write_dependency_keys` and `DependencyScope.with_read_dependencies` to retain
  the mutation's exact write keys while expanding its read fence. Existing jobs
  keep the prior None semantics; project/comparison writes remain separate.
- Publication snapshots can bind an internally derived `_edit_mutation_scope`.
  Preparation and final acquisition both derive the same expanded fence and
  retain the existing version and financial-baseline checks. Cross-organization,
  out-of-fence and mismatched financial scopes are rejected.
- The scalar PostgreSQL transaction now derives its scope from an actual typed
  mutation, acquires the publication fence, and invokes the existing accounting
  mutation lock entry before typed/leaf/FLOW/financial writes. The nested lock
  does not expand the scope or advance versions again. Database assertions
  verify exactly the original write keys change, each by one; additional read
  keys do not change. Existing atomic rollback assertions remain intact.
- Focused dependency/scalar run: 23 passed and 3 repr assertions initially
  failed because the new public name contains `_keys`. The assertions now check
  exact private cache field names; all 3 plus the new scope contract passed
  (4 passed, 4.15s). Thus all 26 selected cases passed across these runs.
  Evidence: `.codex/scalar-mutation-dependency-regression.xml` and
  `.codex/scalar-scope-contracts.xml`. Ruff and whitespace checks passed.
- Actual mutation API dispatch, authoritative ACK/SSE and client consumption
  remain unfinished. This checkpoint establishes the compatible lock sequence
  needed for that dispatch; it is not an API or performance completion claim.
  No production writes, final Gate, generated documentation or release.

## Scalar FLOW and financial generation checkpoint, 2026-09-13

- Added `publish_scalar_flow_edit` to join scalar typed/leaf edits to the
  existing FLOW counter and output publication. The full worker and scalar
  transaction share `_publish_flow_output`; one edited leaf publishes a one-row
  generation without rebuilding or rebinding sibling leaves.
- The scalar path reads the exact record's stored financial input baseline,
  updates it and its resolved output hash with the existing source-difference
  functions, and rejects missing baselines or differences on sibling identities.
  It requires this deployment's record writer guard. This prevents a later source
  import from comparing against an obsolete pre-edit fingerprint.
- Extended the real typed/leaf/financial transaction test to use this FLOW
  publisher. Both FLOW and financial generations commit together; post-financial
  failure rolls back FLOW output, typed rows, leaf changes and fingerprints.
  Corrupt/missing baseline cases roll back. Unchanged fingerprints retain both
  content and physical tuple versions. The active project's sealed financial
  status remains ready after the successful generation.
- 21 real PostgreSQL cases passed in 54.55s, including the retained deletion/
  restore FLOW worker regressions and four scalar transaction cases
  (`.codex/scalar-flow-real-regression.xml`). All 75 leaf projection tests passed
  in 6.12s (`.codex/scalar-flow-shared-writer.xml`); Ruff and diff checks passed.
- The production mutation route and outbox/ACK/SSE are still pending. These
  tests establish an internal joint publication transaction, not a finished
  desktop edit path or P95 qualification. No final Gate, generated docs,
  production writes or release took place.

## Scalar financial publication transaction checkpoint, 2026-09-13

- Full financial preparation now delegates its coverage/identity/metadata and
  retained-size checks to `prepare_financial_publication_from_values`. A scalar
  patch can enter this same proof and immutable version publisher without
  repeating full financial calculation. Protected scope is mandatory; foreign
  projects and ambiguous empty scoped replacements are rejected.
- The real transaction test initially failed with `vendor.current_rows=1`:
  staging a new leaf generation left its record supplier match bound to the old
  generation. Scalar staging now verifies the prior match, source batch, payee,
  recognition schema and record guard, and advances only that record's required
  leaf binding. Supplier identity/body/output generation and unrelated supplier
  physical tuples remain unchanged. A stale match fails and rolls back rather
  than being accepted as current.
- Real typed amount edit 25 to 35.75, projected leaf update, financial proof and
  version publication execute in one PostgreSQL transaction. Published cost is
  130.75 and paid amount 95.75; financial status is ready. The independent peer's
  financial head and physical version, and source amount 50, stay unchanged.
  Failure after publication rolls back typed rows, leaves, financial heads and
  outputs. Manual/leaf failure and stale supplier cases also verify rollback.
- Six focused PostgreSQL cases passed in 17.36s; eight retained publication
  checks (proof tampering, post-write fences, capacity and disjoint publication)
  passed in 27.25s. Evidence: `.codex/scalar-financial-publisher.xml` and
  `.codex/scalar-shared-publication-regression.xml`. These are test-suite elapsed
  times, not edit performance measurements.
- This is the internal transaction integration seam. The production mutation
  route, FLOW head/outbox/ACK/SSE and client application are not connected yet;
  P3 remains incomplete. No full Gate, generated docs, production mutation,
  release or performance acceptance was performed.

## Financial patch publication values checkpoint, 2026-09-13

- Extracted `project_financial_detail_values` from the current full publisher.
  Full preparation and `financial_patch_values` now use the same cost-code,
  budget-allocation, row-count, currency and overrun/surplus representation.
  The edit adapter also reuses `_summary_values` for summary money, area metrics
  and payment ratios, retaining prior project metadata and note text.
- The adapter emits only financially changed projects, requires a matching
  current-schema prior body and explicit current source-token mapping, and leaves
  assignment of financial revision to the atomic publisher. Missing/old project
  baselines must use initial publication; no speculative body is manufactured.
- Real PostgreSQL edit input tests compare every resulting field with a fresh
  `prepare_project_rollup_inputs` result, both automatically and with parent
  incurred=275/pending=33 manual locks. Prior bodies remain unchanged. Two cases
  passed in 8.12s (`.codex/financial-patch-values-postgres.xml`); 62 domain tests,
  Ruff and whitespace checks passed.
- This completes representation preparation, not the full mutation terminal.
  Version/proof/outbox publication and ACK/SSE must still join the typed/leaf
  transaction before activating the route. No final Gate, performance acceptance
  or production release was performed.

## Transactional projected leaf staging checkpoint, 2026-09-13

- Added `write_projected_leaf_edit`: validates the existing write dependency
  guard, locks and checks the prior projected version and expected typed manual
  revision, derives the leaf with shared scalar/tree rules, then updates only
  that physical leaf. Amount transfer uses Decimal. Financial project writes
  must be covered by the held scope (notes keep their nonfinancial scope).
- Three real PostgreSQL cases call the existing `apply_split_row_mutation`,
  including its first-edit automatic materialization and version checks, then
  stage the projected leaf. Success, failure after typed write and failure after
  leaf write passed; both tables roll back on failure. Unchanged projected peers
  retain amounts and xmin, and raw source amount stays unchanged. A mismatched
  manual revision is rejected before the leaf update.
- `.codex/staged-leaf-edit-transaction.xml`: 3 passed in 9.77s. Initial test
  requests were corrected to supply the required mutation ID and published base
  revision; no request/OCC assertion was relaxed. Ruff/whitespace passed.
- This is an internal staging function, not a successful endpoint: it does not
  publish FLOW heads, financial versions, proofs or outbox events. The production
  mutation route remains unchanged until those pieces commit atomically. First
  edit still uses existing manual-tree materialization. P3/P9 completion and
  performance, final Gate and production release are not claimed.

## Guarded server leaf input checkpoint, 2026-09-13

- `read_financial_edit_leaf` resolves a unique stable row ID to its source,
  then reads canonical facts within that exact source scope. It captures project,
  code, amount, dynamic membership, vendor/allocation identity and projected/manual
  revisions. Contract attribution follows the same explicit-override-first join
  as the full financial loader; an explicit empty association remains empty.
- `load_financial_inputs` requires the existing matching transaction guard to
  cover organization, affected projects and the source record. It validates the
  guard and compares a fresh complete server leaf against the captured before
  image before loading financial inputs. No client amount/scope hint replaces
  the authoritative before image. This is read-only preparation, not publication.
- Real PostgreSQL capture/patch/fresh-read comparison passed (6.45s), including
  missing guard, changed leaf, missing row and explicit-empty contract precedence:
  `.codex/financial-edit-capture.xml`. The 62 contract/financial-authority checks,
  Ruff and whitespace checks also passed.
- Still required: integrate typed mutation, direct leaf write, financial version
  and proof publication, outbox and ACK/SSE in one transaction. No synchronous
  user-path, performance, final Gate or production-release completion is claimed.

## Financial input organization binding checkpoint, 2026-09-13

- `ProjectFinancialInputs` now carries its organization. The input loader takes
  an explicit organization and binds every query to it. The current deployment's
  financial RLS supports `local` only, so other organizations are rejected before
  any input read, including empty scopes; no policy or role permissions changed.
  `compute_financial_patch` rejects a before/after leaf from a different input
  organization, including no-op notes.
- Initial real-DB setup of a foreign payment correctly failed existing RLS.
  The implementation deliberately rejects unsupported organizations rather than
  treating partially visible financial data as complete. The final regression
  seeds foreign source/leaf/cost records sharing project ID `project-1`, proves
  local totals remain 120 incurred/85 paid and verifies explicit rejection of
  foreign input requests. It passed in `.codex/financial-org-rejection.xml`.
- 62 pure checks passed. Six existing PostgreSQL contract/patch checks passed in
  the initial module run; the corrected organization case passed separately
  (5.88s). Ruff and whitespace checks passed. No multi-organization support,
  synchronous transaction completion, final Gate or production rollout is claimed.

## Exact financial contribution patch checkpoint, 2026-09-13

- Added `financial_edit.derive_edit_impact` and `compute_financial_patch` for
  server-resolved canonical before/after leaves. They replace only that leaf's
  contribution in captured project/code/contract aggregates and call the shared
  authoritative calculation. This retains contract maxima, budgets and manual
  overrides without copying their formulas into a second cost algorithm.
- Identity changes, unsupported fields, noncanonical membership/contract data,
  missing old groups and inconsistent single-row residuals fail explicitly.
  Snapshot/OCC protection remains essential: an aggregate alone cannot validate
  every member of a multi-row group. A nonfinancial edit returns without a
  calculation or requiring financial input reads. Inputs are not mutated.
- 62 contract/authority checks passed; coverage includes contract crossings,
  consecutive edits, note no-op, project/code relocation and dynamic exclusion,
  each compared against freshly constructed input calculations. The no-financial
  empty-input branch was subsequently checked in four focused patch cases.
- Real PostgreSQL comparison passed in `.codex/financial-edit-patch-postgres.xml`
  (6.16s): a captured A contribution 4,000 -> 3,500 produces the same financial
  result as a fresh DB read, B remains 6,000 and source amount remains 10,000.
  The fixture retains additional project costs; only the selected leaf changes.
  Ruff and whitespace checks passed.
- These pure entries are preparation for the atomic route, not an activated
  synchronous mutation path. Typed write/leaf write/financial versions/proof/
  outbox and bounded ACK/SSE still require one protected transaction. No latency
  acceptance, final Gate, deployment or completion claim is made.

## Scalar leaf derivation checkpoint, 2026-09-13

- P3 trace confirmed scalar mutations still update `split_rows`, leaving the
  projected leaf to a later source-tree rebuild. Added the pure
  `project_manual_leaf_update` entry for deriving one existing leaf inside the
  eventual authoritative edit transaction. It rejects changed source/row/tree
  identity, changed raw project/code, non-leaves, non-manual rows and stale
  output revisions. Permissions and OCC remain the caller's responsibility.
- Extracted `_merge_manual_leaf` directly from the existing tree merger; both
  scalar and full-tree paths now use the same amount and recognition-provenance
  rules. No sibling redistribution or automatic recognition rerun is needed
  for the scalar derivation. Existing deletion/topology handling remains in the
  full-tree path.
- All 75 tests in `tests/test_leaf_flow_projection_jobs.py` passed (5.32s),
  including direct/full equivalence for amount, cost code and project edits,
  unchanged sibling results and rejected identity/structure changes. Artifact:
  `.codex/scalar-leaf-projection.xml`; Ruff and whitespace checks passed.
- Four real PostgreSQL rebuild cases passed (11.99s), covering retained partial
  parents across Speed/Payment/Ramp and a moved child surviving its old parent's
  deletion. Artifact: `.codex/scalar-shared-merge-postgres.xml`.
- This entry is not yet wired to mutation commit. Financial patch publication,
  proof/revision binding, outbox and bounded ACK/SSE must commit together before
  the route can replace its queued rebuild. P3 remains incomplete; no user-visible
  synchronous-completion claim, final Gate or production action is made.

## Project financial input SQL checkpoint, 2026-09-13

- `load_project_financial_inputs` now materializes the requested project leaf
  scope before canonical source/override joins. Off-process payment aggregation
  joins the selected projects' active parent costs before grouping, retaining
  refunds and excluding deleted payments. The shared financial algorithm is
  unchanged; no additional recognized/raw field write path was introduced.
- 58 pure contract/financial authority checks passed. Five existing real
  PostgreSQL contract checks and the full source scale case passed in
  `.codex/project-financial-read-scope.xml`. The new shared-record case initially
  omitted confirmed project state from its fixture and correctly received no
  valid peer flow; the fixture was corrected and passed separately in
  `.codex/shared-project-financial-inputs.xml` (6.14s). It proves separately
  loaded projects equal combined calculations, payments/refunds/deletions are
  isolated, and the source amount and peer leaf amount are not rewritten.
- Full 25,208/200/12/438 fixture: 4,750ms delta chain, 1,043ms source commit,
  1,335ms financial job, 386 observed SQL calls including probes, exactly 12
  changed financial projects and 426 unchanged peers. This remains a single
  local sample, not desktop/network/P95 qualification. Ruff/whitespace passed.
- P3 transaction integration, affected-fact patching and authoritative ACK/SSE
  remain outstanding. No final Gate, schema migration, production action or
  release was performed.

## Shared pure financial calculation checkpoint, 2026-09-13

- P3 prerequisite: split the existing authoritative financial loader into
  `load_project_financial_inputs` and `compute_project_financial_facts`, with
  `ProjectFinancialInputs` carrying captured budget versions, canonical flow
  aggregates, off-process facts, dictionary, contracts and manual overrides.
  Existing publication/report consumers invoke the extracted calculation through
  their original loader. The amount/contract/budget/manual-lock algorithm is
  moved intact, not duplicated or approximated; the compute entry has no cursor,
  network, worker or subprocess calls.
- 58 focused contract and financial-authority checks passed. The captured-input
  regression verifies commitment 100 and linked actual 90 -> 110 -> 80 yield
  incurred 100 -> 110 -> 100, deterministic replay and unchanged input data.
- Five real PostgreSQL contract tests passed (`.codex/financial-input-separation.xml`).
  Extended the persisted contract/budget/typed-edit case to compute after leaving
  the read transaction, compare with the original loader result and verify that
  captured real inputs remain unchanged. This extended case passed separately
  (`.codex/captured-financial-inputs.xml`). Ruff and whitespace checks passed.
- This exposes the shared domain calculation required by synchronous edits; it
  does not yet move the mutation route's authority into its transaction. Impact
  derivation, affected-fact loading/patching, atomic financial publication and
  ACK/SSE application remain P3 work. No latency claim, final Gate, production
  mutation or release is made for this extraction.

## Scoped project input reader checkpoint, 2026-09-13

- Project publication now selects source identities belonging to its requested
  projects before reading their full old/manual ownership memberships. V2 exact
  publications, project materialization and selected proof capture use this path;
  legacy expanding writes and explicit global work retain their full graph.
  Tombstones and parents remain included. All ledger candidates still participate
  in the existing absent-number/Ramp closure and concurrency validation.
- Real PostgreSQL parity checks compare each scoped project vector against both
  the full membership reader and original dependency resolver; unrelated record
  memberships are absent, including for an empty project selection. Waiting-lock
  ownership and global-version changes still reject the attempt. Observer wrappers
  were updated to forward the new keyword argument without replacing real SQL.
- `tests/test_project_publication_inputs_postgres.py` and
  `tests/test_source_delta_scale_postgres.py`: 15 passed in 102.99s, recorded in
  `.codex/project-input-selection-scale.xml`; Ruff and whitespace checks passed.
  The 25,208/200/12/438 case preserves 426 peer financial versions and proofs.
  Delta fixture chain 4,838ms, source commit 1,096ms, financial job 1,598ms,
  388 observed SQL statements including probes; audit payload remains 124,080 bytes.
- This single local fixture sample is below 5s but does not qualify desktop
  display, network, P95 or production performance. P3 synchronous edit authority,
  P4/P5 complete transport and client storage, P6/P7 business behavior and P9
  production-equivalent acceptance remain required. No production or schema
  changes, final Gate or release were performed in this checkpoint.

## Dependency membership query checkpoint, 2026-09-13

- `_expand_scope` filters organization/project and exact source-record identities
  inside four membership branches before their union. The final distinct retains
  the existing membership semantics; manual ownership, parents/tombstones, sorted
  locks, candidate closure and post-lock revision checks remain unchanged.
- Real PostgreSQL regression covers record versus project selection, old/manual
  ownership, no unintended recursive membership expansion, and empty scope.
  The dependency module plus full source scale case passed: 22 tests, 109.28s;
  Ruff and diff whitespace checks passed. An initial new-test expectation wrongly
  expanded project-only selection to another owner and was corrected to the
  existing contract; no product behavior was changed to satisfy it.
- `.codex/scope-pushdown-scale.xml`: 25,208 inputs, 200 changed bodies, all 438
  cost projects present, exactly 12 financial updates and 426 unchanged peers.
  Eleven membership queries took 229ms combined (previous sample 487ms).
  Source commit 1,069ms; financial job 1,964ms; fixture chain 5,187ms;
  391 observed SQL statements including probes, audit payload 124,080 bytes.
- This is one local fixture sample, not P95 or desktop/network qualification.
  The 5s source-to-authoritative-display target remains unpassed. No production
  change, migration, full Gate or release was performed. P3–P7 and final
  production-equivalent qualification remain outstanding.

## Financial reference integrity checkpoint, 2026-09-13

- Migration 070 explicitly distinguishes historical `project_values.v1` roots
  from new `project_refs.v1` roots. The new root binds each sorted project ID,
  independent financial revision, immutable financial body hash and historical
  presentation hash. Old roots retain their original bytes and verification.
- Publication reads the small complete reference map, verifies its count/root,
  and loads financial/presentation bodies only for computed projects. Loaded
  bodies are independently hashed before use. Unchanged projects retain their
  version and presentation references without decoding or re-encoding bodies.
- Nine publisher/legacy conversion variants passed; 17 focused publisher/API
  checks passed, including 438-project batching and old-root transition. Two
  additional real-SQL read-corruption cases rejected financial/presentation
  body mismatches without writing a new financial output. Migration discovery
  tests (50) and Ruff passed.
- The full source scale test verified exactly 12 publisher body projects and
  unchanged peer heads/proofs. Local fixture chain: 5,800 ms; financial job:
  2,230 ms (previously about 2,654 ms). It still does not meet the 5-second end
  state and does not measure UI, network or P95. The 100-note edit test and
  all three note API/undo paths also passed with the new reference roots.
- No production migration, cleanup, deployment or final Gate has run. P3-P7
  implementation and remaining full-scale/user-entry qualification remain open.

## Lease polling write reduction checkpoint, 2026-09-13

- Cancellation still reads fresh status and ownership on every existing 50 ms
  tick. Dedicated heartbeat UPDATEs now run only when one third of the lease
  has elapsed; progress checkpoints also renew the lease. Deadlines are keyed
  by job plus lease token and measured from the start of renewal work, so slow
  responses do not extend the assumed protection interval.
- Real PostgreSQL tests prove 100 polls retain the job's xmin, new cancellation
  is visible before renewal, a replacement lease is rejected immediately, and
  renewal updates its expiry. The global COPY cancellation test now waits for
  the actual monitor to interrupt an open output transaction and verifies full
  rollback, rather than raising cancellation itself.
- Seven focused PostgreSQL cancellation/ownership/publication cases and 27
  unit checks passed. Outdated unit cursor responses were adapted to the real
  financial baseline read; invalid guards still cannot reserve or mutate.
- The full 25,208/200/12/438 scale case passed again. Dedicated polling renewal
  UPDATE count was zero during the short delta jobs (stage checkpoints retained
  renewals), versus 88 in the earlier scoped run. Observed fixture chain was
  5,973 ms, with financial publication still 2,654 ms. This single local fixture
  is above the 5-second requirement and is not production/P95/UI acceptance.
- Ruff passed. Final Gate, deployment and the rest of V2 remain open.

## Full source-to-financial scale checkpoint, 2026-09-13

- The existing 25,208-row source test now seeds 438 actual cost projects, runs
  initial authoritative projections, commits exactly 200 changed records and
  waits for all five dependent jobs. Exactly 12 financial heads/proofs change;
  426 peer heads retain their physical versions. There are 450 immutable
  financial versions after the update, and total cost rises by exactly 200.
  Source bodies for the other 25,008 records remain physically unchanged.
- Full-chain measurement exposed 452 SQL statements and two expensive canonical
  leaf joins. Record-scoped canonical inputs now materialize only the selected
  leaves before joining sources and overrides; the financial rules are shared
  unchanged. The measured fixture chain fell from 8,816 ms to 6,318 ms. This is
  still above 5 seconds and is not UI/P95/production performance acceptance.
- Delta import audit previously retained the complete identity/hash inventory
  in both mutation writes. It now stores a server-computed manifest summary and
  the actual changed bodies. Replay hashes the supplied manifest itself; a
  caller cannot hide changed identities behind the same claimed inventory hash.
  Real HTTP tests verify normal replay, altered-manifest rejection, response
  recovery and compatibility with an old full-inventory audit.
- The final compact-audit full-scale check passed: audit logical JSON is
  124,080 bytes, source commit 1,167 ms, whole fixture update chain 6,407 ms.
  Financial publication remains the largest job at 2,652 ms. SQL count/timing
  and job wall-clock intervals are recorded through existing JUnit properties.
  The fixture chain includes intermediate source readback assertions, and its
  SQL count includes those probes; it is not a clean UI latency measurement.
  These observations do not waive the 5-second end-to-end requirement. Initial
  full seed/import computation is reported separately rather than excluded from
  the test's total duration.
- Twelve focused real PostgreSQL edit/source/Ramp paths also passed, including
  A-only writes, moves, additions/deletions, provenance-only changes and retained
  peer financial seals. Two canonical-lineage checks and Ruff passed. Legacy
  physical financial reads in these tests now use the actual compatible view.

## Note-only financial version separation checkpoint, 2026-09-13

- Migration 069 adds immutable, organization-isolated presentation objects and
  small publication references. Financial version bodies omit only the known
  project/subject note fields; the read adapter combines the exact historical
  note object with the referenced financial version. Null references preserve
  old publication reads. Unchanged presentation objects share their hash and
  are not physically rewritten.
- The publisher compares financial facts independently of note text and note
  override revisions. Notes preserve financial versions/heads; a declared
  note-only operation that changes financial facts fails rather than silently
  publishing an inconsistent financial identity. Financial changes continue to
  create their own project versions.
- The real note API/worker/client/undo paths passed for flow, subject and project
  notes. A real 100-edit project-note run preserved financial version rows and
  retained all 100 historical texts. The final shared-object variant passed
  18 focused PostgreSQL checks in 90.16 seconds, including unchanged object/head
  xmin, financial-change behavior, batch rollback and legacy conversion. One
  additional expanded schema check verified immutable presentation permissions,
  organization isolation and missing-reference rejection. JUnit is recorded in
  `.codex/financial-notes-qualification.xml`; Ruff passed.
- Preparation and migration discovery checks passed (55 tests). Final Gate,
  production deployment and P3 synchronous ACK/financial transaction work remain
  open; this does not claim immediate authoritative editing is implemented.

## Financial publisher qualification checkpoint, 2026-09-13

- The 438-project / 2,219-terminal-job test now observes the new mapping writer:
  batches are 100/100/100/100/38. Shared coverage remains one set; an injected
  second-batch failure rolls back the complete publication. Proof JSON is
  encoded once for independent validation and reused by database adapters.
- Legacy conversion now verifies the original historical content hash before
  adding independent version metadata. Four real database cases cover old
  values with/without a version field and valid/corrupt hashes. Historical
  values remain unchanged; corrupt inputs write no versions or mappings.
- Rollback/concurrency tests now inspect the compatible history view instead
  of vacuously comparing empty legacy tables. Corrupt/missing coverage and old
  proof readers use actual new seals; bootstrap still exercises old unsealed
  storage without relaxing immutable table privileges.
- Status SQL postpones legacy empty-project-scope inspection until terminal
  coverage filtering. The new read adapter initially exceeded the retained
  5,000-block budget; this change passes that same budget. No wall-clock
  performance qualification is claimed.
- A legacy writer can publish without a fresh seal. Admission now checks the
  mapping's explicit missing reference rather than trusting the version's old
  fallback proof. The existing restart/global-repair compatibility test passes;
  new v2 record scopes retain their separate exact-write contract.
- The three focused publication/API/input PostgreSQL modules passed: 58 tests
  in 180.94 seconds, with JUnit recorded under `.codex/`. Ruff and diff checks
  passed. Tests were run serially because schema-isolated fixtures still share
  database advisory-lock identities. Production migration, full Gate, P3-P7
  implementation and end-to-end performance remain open. Note-only values still
  require separation from financial version bodies before the 100-note-edit
  version-count requirement is satisfied.

## Financial publisher switch checkpoint, 2026-09-13

- Both financial publisher paths now use independent versions. Removed the old
  copy-forward body INSERT and organization-wide current-row version UPDATE.
  New publications insert compact project/version maps; unchanged heads receive
  no writes. Version, seal, mapping and head INSERTs use bounded batches of 100.
- Migration 068 separates immutable input seals from financial versions. A new
  proof can bind unchanged financial values without creating another financial
  version. History maps retain the seal valid at that publication. Latest old
  output conversion is transactional; original historical snapshots remain.
- Real publisher checks prove repeated no-op calculation retains two versions;
  changing one project's financial input adds only its version, preserves the
  peer head xmin and historical values, and leaves old physical snapshot/current
  tables empty. Version, mapping and output fault injection all roll back the
  financial publication. Four targeted variants passed.
- Eleven actual API/project-facts/publisher cases passed on the switched writer.
  Older tests inspecting legacy physical tables still need adaptation and the
  new 438-project write path needs its own qualification. Bulk publication,
  compatibility conversion and production-equivalent migration rehearsal remain
  open; no final Gate or production mutation occurred.

## Financial version read adapter checkpoint, 2026-09-13

- Migration 067 adds an explicit output storage schema and invoker-security
  current/history views. New publication mappings resolve immutable project
  versions; unconverted outputs continue to read their original snapshots.
  An empty new publication cannot accidentally fall back to old current rows.
- Business read models, financial/analysis/widget projections, input proofs,
  source-scope admission, ledger comparison inputs, publication readiness and
  prepare-time financial inputs now read the compatible layer. Legacy physical
  table references remain inside the old writer only, pending its replacement.
- Fourteen input/scope checks passed. The expanded storage test separately
  verifies current A=120/B=200, mapped history A=100 and untouched legacy
  history A=90 in the same database. It preserves identity and permission checks.
- Thirty-six deferred publication/API cases passed; the 438-project batch
  publication/rollback case also passed after changing preparation reads. Ruff
  and diff checks passed.
- No writer dual-write or historical copying is introduced. The old publisher
  still writes old snapshots; eliminating that copying is the next required
  integration. No production migration or final Gate has run.

## Independent financial version schema checkpoint, 2026-09-13

- Added migration 066 with immutable per-project financial versions, current
  heads and small organization-publication project/version mappings. Foreign
  keys bind both organization and project identity; application-role privileges
  prohibit version/history updates, deletes and truncation. No historical
  backfill or publication-path switch is performed by this migration.
- A real PostgreSQL schema test proves A can advance while B reuses its version,
  old mappings keep old values, foreign organization writes are rejected and a
  head cannot point to another project's version. Fixture grants now preserve
  the immutable table permissions instead of overriding them with blanket UPDATE.
- The publisher and consumers still use the old snapshot tables. Replacing
  copy-forward and organization-wide stamps remains required; these new tables
  are not being populated in parallel and no storage saving is claimed yet.
- Migration 066 ran only in a disposable test schema. No production mutation,
  final Gate, generated-doc pass or release has occurred.

## Canonical project runtime storage checkpoint, 2026-09-13

- Migration 065 permits compressed-only project runtime rows and requires at
  least one stored body. Existing JSONB rows are unchanged. Migration collection
  and PostgreSQL fixture ceilings now include 065; only disposable local test
  schemas have executed it.
- New runtime publication stores payload_gzip plus manifest, with payload NULL.
  It no longer decompresses the publisher's encoded facts just to duplicate
  them into JSONB. Metadata reads remain small; compressed transfers reuse the
  stored body. Object/legacy view reads decode and verify the canonical facts
  only when required, and legacy JSONB remains readable.
- Eleven publication/API checks passed. Dedicated legacy/new storage tests also
  passed through the actual HTTP fact and derived-view readers. The expanded
  compatibility fixture supplies both required authorized projects; its initial
  missing peer failure did not indicate a storage reader defect.
- Twenty-eight runtime/project-analysis checks passed; the two corrected
  storage compatibility cases passed separately. Ruff and diff checks passed.
- Existing tests that inspected or corrupted JSONB now inspect or corrupt the
  persisted gzip body, preserving monetary and integrity assertions. Bootstrap
  repair coverage keeps its legacy empty-gzip case with a JSONB fallback.
- Historical deduplication, physical space reclamation, migration/recovery
  rehearsal and independent project versions remain pending. No production
  migration, full Gate, generated-doc pass or release was performed.

## Shared financial terminal proofs checkpoint, 2026-09-13

- New financial input seals use schema_version 2 and reference the existing
  business_project_terminal_coverage set by terminal_coverage_hash. Identical
  sets are inserted once per publication and conflict readback detects corrupt
  contents without rewriting an existing shared row. Existing schema 1 seals
  remain readable without altering their stored content or hash.
- Batch status reads fetch and validate each distinct set once; returned status
  separates resolved coverage from the immutable input proof. Materialization
  consumes verified coverage. Input-version validation, worker admission and
  rollup publication accept both proof versions. Pending and uncovered failed
  jobs still block readiness.
- Thirty-seven focused PostgreSQL/API/project-facts checks passed. Added missing
  reference, corrupt set and legacy-read cases; tamper injection now changes the
  reference while retaining independent proof/hash rejection. Existing atomic
  failure and post-write fence assertions remain.
- Expanded the actual financial publisher test to 438 projects and 2,219
  terminal jobs: one shared set, all project proof hashes valid, five bounded
  write batches, logical terminal-list storage reduction above 95%, and second
  batch fault rolls the publication back. That expanded case passed separately.
- This does not migrate historical proofs or reclaim physical disk. Independent
  project financial versions, runtime canonical storage and remaining P2 work
  are pending. No production changes or final Gate were performed.

## Supplier restoration scope checkpoint, 2026-09-13

- Unchanged Lark source refreshes that restore supplier identities now collect
  the actual invalidated resolution records across sources. When published
  baselines support v2, repair jobs carry those identities, no source batch,
  and pending financial scope. Resolved output differences select the financial
  projects; the repair no longer advances the global dependency revision.
- Added an internal-only vendor_input_repair marker. The public start-job
  route rejects it. Reuse of existing FLOW requires either the existing global
  fence or verified coverage by the exact record fence; selected source/leaf
  identity and batch completeness are checked before any resolution writes.
- Real PostgreSQL checks passed for legacy and v2 cross-source restoration,
  preserving original sources and FLOW outputs; v2 writes only the affected
  financial project and leaves the global revision unchanged. Ten rejection
  cases cover missing/stale/extra FLOW, unmet operation prerequisites and an
  insufficient fence, including three new exact-record cases.
- Focused checks totaled twelve cases, followed by the two restoration cases
  with added financial-project/global-revision assertions. Ruff passed. P1
  cutover and full-scale qualification remain open; no final Gate or production
  mutation has run.

## Ramp financial scope checkpoint, 2026-09-13

- Ramp confirmed imports now use v2 record scopes when current financial
  baselines support resolved output comparison. Changed action identities,
  old ownership and incoming recognition determine read/comparison fences;
  the resolved leaf difference determines financial write projects.
- Existing reconciliation preview binding, manual rebase, legacy identity
  actions, raw audit handling and idempotency remain in the original import
  transaction. Unsupported old baselines retain the existing compatibility
  path; Ramp body upload/whole-source receipt reads still require optimization.
- Real PostgreSQL import and compute checks passed for A amount change and A
  retirement: only A receives financial jobs, B keeps values/proof/hash, no
  global dependency revision changes, and final leaf amounts/deletions match.
- Unchanged Ramp timestamp and idempotent replay checks passed (two further
  real PostgreSQL paths). Four existing confirmation/replay/legacy adapter
  checks passed. Ruff and diff checks passed. Initial new test assertions were
  corrected to distinguish source jobs from financial jobs and use the actual
  split_amount schema field; no product acceptance assertion was suppressed.
- No production changes, generated-doc pass or final Gate. P1 remains open
  for cutover, full 438-project qualification and remaining source paths.

## Full source inventory checkpoint, 2026-09-13

- Added real PostgreSQL coverage with 25,208 source records and 200 changed
  bodies. All 25,008 unchanged source rows retain their physical xmin; the
  persisted audit carries only 200 bodies. Delta processing reads bodies only
  for the 200 changed identities (before comparison and persisted fingerprints).
- The first run passed in 432.08 seconds but exposed long-running source/root
  joins. Replacing root joins with independent compact identity/fingerprint
  reads reduced the same fixture to 50.18 seconds. Root framing and digest
  semantics remain unchanged, and stale fingerprints still require body repair.
- A separate timed run (59.73 seconds including fixture setup/teardown) measured
  initial import 28,120 ms, inventory check 22,282 ms and delta commit 1,649 ms.
  This isolated another bottleneck: inventory checks repeated a join for every
  512 identities. Inventory now reads the two compact source inventories once,
  preserving source xmin, content hash and full/partial deletion validation.
- After both changes, five focused PostgreSQL paths passed in 58.68 seconds.
  The scale case measured initial import 26,677 ms, inventory 316 ms, and
  delta commit 2,318 ms. Timings are emitted through existing pytest JUnit
  properties; no parallel benchmark framework was introduced.
- These are local diagnostic measurements, not P9 qualification. The fixture
  has no financial baseline or drained compute jobs and does not prove twelve
  financial write projects, 438 enabled projects, or authoritative UI completion.
  Low machine free memory also prevents treating it as a performance baseline.
- Four Speed/Payment full/delta paths passed with root equality, no unchanged
  body reads, stale fingerprint repair and rollback. Final full Gate, generated
  documentation, production migration and release remain pending.

## Implementation checkpoint, 2026-09-13

- Added opt-in v2 write scopes, preserving read fences and all v1 in-flight
  semantics. Deferred and eager publication use the explicit financial set;
  directory drift and batch identity cannot authorize a v2 global write.
  Public start-job requests reject the server-owned classification fields.
  **Task producers are not switched to v2 yet**: source before/after leaf
  differences and downstream scope propagation must be implemented first.
- Removed both organization-wide vendor generation-stamping UPDATEs. Existing
  identity/source/flow coverage validation remains. Two real source refresh
  tests now compare untouched vendor contents, timestamps and `xmin`.
- Removed seven-day absolute session expiry from Business API and Admin
  heartbeat, retaining revoked/unknown checks. Mandatory session close reuses
  the close coordinator without a second cancelable confirmation.
- Project double-click now waits for a cold catalog and commits project,
  cost-code view and secondary selection. New view actions cancel old navigation
  intent; new account configuration clears the previous directory.
- Metrics dimension selection reads the authorized cloud project directory.
  `analysis_enabled` filtering remains blocked on implementing P6.
- Source timestamps load on runtime configuration. Fixed server metadata row
  identity and client nested `values` consumption. Forced refresh invalidates
  freshness without deleting verified history; offline reads retain timestamps.
- Download checked rows retain nested values through SelectionResolver; a RED
  Home Depot -> Unknown Supplier test became GREEN after the bridge fix.
- Invalid successful JSON and MemoryError no longer trigger a second full text
  decode. Full streaming transport and memory architecture are not implemented.

Focused evidence so far (individual runs overlap; do not sum as unique tests):

| Check | Result |
| --- | --- |
| Sessions, Admin security, download selection | 41 passed |
| Scope/publication files with real local PostgreSQL | 32 passed |
| Supplier projection contracts | 16 passed |
| Speed/Payment source refresh through actual jobs and financial readback | 2 passed; untouched vendor xmin preserved |
| Source status, project navigation, close lifecycle | 24 passed before final cache/navigation follow-up |
| Forced offline timestamp refresh with normalized server envelope | 1 passed |
| Final focused timestamp/navigation/catalog follow-up | 11 passed |
| Cold/warm real main-window project navigation and metrics picker | 4 passed |
| MemoryError/invalid JSON decoder tests | 2 passed in focused selection |

All changed Python files passed Ruff and compilation at this checkpoint. No
full product Gate or timing acceptance has been run, and this is not a release
candidate. At that checkpoint the scope-version producer cutover was disabled;
the leaf-edit follow-up below supersedes that boundary for ordinary leaf edits.

Local PostgreSQL uses the already-existing `costflow-bugfix-release-pg-20260911`
container, loopback port 55439, `costflow_shadow`, distinct runtime/admin roles
and fixture-owned temporary schemas. No production database is used for tests.
An initial credential-discovery probe found no password binding; the existing
local trust-authentication binding then succeeded, without credential changes.
An unrelated machine allocation failure prevented one PowerShell launch; no
services/processes were killed. This machine has not been used for timing acceptance.

Remaining: P0 full-size instrumentation; P1 producers/import diff and precise
before/after output sets; P2-P7; forced JWT rejection/recovery scenarios; complete
UI/independent-client acceptance; P9. Generated symbol docs and full Gate are
deliberately pending final code shape, as required by the approved plan.

## Acceptance thresholds

### Persisted source-difference baseline follow-up

- Added migration 061 and `flow_financial_changes.py`. A compact per-leaf input
  fingerprint is published in the same FLOW transaction, storing only identity,
  owner and hash, not source/proof payload copies. Existing raw and historical
  authority is unchanged. The table has the existing service-role/local-org RLS
  boundary. Migration discovery and the default real-PG fixture now include 061.
- FLOW reads the prior persisted baseline before deriving new leaves. It does
  not reconstruct old values by joining old leaves to an already-new source.
  Writes use bounded 512-row SQL batches; unchanged fingerprints are not touched.
  Missing legacy baselines are counted and reported via `baseline_complete=False`.
  They cannot qualify a source operation for the later v2 write-scope cutover.
- This is an **input** difference with `candidate_project_ids`, not final
  financial write authority. Supplier/contract final-output comparison and
  source-job producer propagation remain pending. In particular, raw payee
  changes that resolve to the same supplier must not become cost recomputations.
  The private job result is `_financial_leaf_input_difference`; no source task
  scope is narrowed from it yet.
- Speed/Payment actual imports verify old fingerprints survive source overwrite,
  changed rows update, removed rows disappear, and untouched-row xmin stays the
  same. An injected exception after baseline publication rolls the writes back;
  missing-baseline detection is also exercised. These plus numeric/receipt hash
  invariance: 3 passed. Existing FLOW commit/cancel/error cases: 3 passed.
  Migration-focused checks plus the hash test: 28 passed (overlapping selection).
  Ruff and diff checks passed. No production migration or timing acceptance ran.

### Ordinary leaf producer and financial proof follow-up

- Ordinary leaf-value updates now produce v2 financial write sets from the
  actual published/manual leaf ownership and authorized destination project.
  Source sibling/read closures remain protected but cannot become financial
  write projects. The FLOW worker preserves these explicit sets for downstream
  jobs. Structure edits and source imports still need their output-diff cutover.
- Leaf vendor and dynamic-membership changes now invalidate comparison inputs;
  leaf remarks declare no financial change. Complete note repaint and zero
  financial-version publication remain dependent on P2/P3.
- A real deferred-publication test exposed a second stale-state cause: B's
  old financial seal depended on `project:A` through a shared record. New
  financial seals use the versioned `costflow.project-financial-inputs.v2`
  input rule (own financial project + global rules); full read dependencies
  remain validated before commit. Legacy proof validation is unchanged.
  **Cutover must reseal current heads in the P2 migration rehearsal before
  enabling these producers against old heads; historical proofs are not to be
  rewritten. This checkpoint is not a deployable migration/cutover package.**
- Real import -> edit -> queued workers -> authoritative reader tests passed:
  A.r0 cost-code edit writes A; shared A/B amount edit writes A and preserves
  B's amount; A-to-B reassignment writes A/B and preserves C. Unchanged projects'
  financial values, proof/hash and ready state remain unchanged. Source values
  remain byte/content equal in the database. The old full-snapshot copy-forward
  physical storage remains P2 work; tests do not claim it has disappeared.
- Focused dependency/publication/PostgreSQL files: 56 passed. New leaf paths:
  3 passed; input-rule own/global invalidation and legacy compatibility passed
  in a separate 3-test selection (overlap, not additive). Existing stale-source
  materialization/interleaving paths: 3 passed. Ruff and diff checks passed.
- No timing qualification, final Gate, schema migration, production write or
  release performed. Still pending: source before/after output diff, source
  upload protocol, P2 storage model and reseal/cutover, and P3-P9 terminals.

### Source counters and admission follow-up

- Existing projection collector now binds each measured run to an operation ID,
  counts executed cursor statements (including batches/COPY), and reports
  transaction-local PostgreSQL table tuple visits and physical writes. These are
  not stock table counts. No SQL parameters or business bodies are recorded.
- Source import audit separates input, added, restored, removed, content-changed
  and provenance-only rows. The provenance category strips only known sheet/row
  keys for comparison; it does not yet suppress financial jobs. Result counters
  are excluded from request identity so idempotent replay remains unchanged.
- Worker admission, global queue priority and runtime publication waits now
  distinguish v2 empty write sets from legacy global scopes. Shared source
  records still conflict. The publication recheck no longer substitutes a v2
  read-lock project closure for its financial write set.
- Real PostgreSQL category/tuple-counter check: 1 passed. Speed/Payment import,
  persisted counters and idempotent replay: 2 passed. Real admission plus focused
  claim contracts: 10 passed. Collector focused module: 32 passed. Its historical
  fixture had hardcoded release 2.2.2; corrected the fixture to the configured
  release identity, retaining the strict production validator. Ruff/diff checks
  passed. These are functional checks, not performance qualification.
- Producer cutover, persisted old/new authoritative leaf differences and the
  full P0 trace remain pending. No production changes or final Gate performed.

At existing server resources, 40–50k leaves, 438 projects (108 and all enabled),
RTT <=100 ms and throughput >=20 Mbps: local edit P95 <=50 ms; server edit
P95 <=200 ms; confirmed display <=one RTT +300 ms; SSE apply P95 <=100 ms;
200 changed rows / <=20 projects authoritative display <=5 s; complete FLOW
<=15 s; memory reopen <=300 ms; local filter/sort P95 <=200 ms; ordinary
request+ACK <=128 KiB; extra server/client memory <=256/384 MiB.
Always retain total click-to-authority duration and real-network measurements.

## Delivery restrictions

### Source transfer fingerprints

- Migration 063 adds versioned per-record source content hashes, separate from
  financial output and receipt identities. Successful non-Ramp source changes
  publish these hashes in the same transaction. Unchanged hash rows are not
  stamped merely to match a batch revision.
- Source comparison now reads compact identity/hash records first and fetches
  bodies only for missing or mismatching hashes. A stored hash is trusted only
  when its recorded PostgreSQL xmin matches the current source row; writes via
  other paths therefore invalidate the shortcut instead of silently hiding
  changes. The hash includes source business and provenance fields using the
  existing canonical normalization, excluding receipt-only fields.
- Real Speed and Payment import paths passed (2 tests), including assertions
  that unchanged comparisons perform zero source-body queries and a directly
  changed source forces exactly its own body read. Probe mutations rolled back.
  Ruff/diff checks passed. Migration tested only in local fixture schemas.
- Added authenticated POST /source/inventory with strict source.delta.v1
  identity/hash contracts. A repeatable-read repository transaction checks the
  base revision and trusted hashes, returns needed record bodies and snapshot
  deletion candidates, and binds organization/source/mode/revision/sorted
  inventory into its hash. Partial imports never infer deletion. Missing or
  invalidated fingerprints always require an upload; an arbitrary client hash
  is never proof that the corresponding content exists.
- Two real source import checks passed with inventory matching, false hashes,
  new identities, snapshot/partial differences and stale revisions. A real HTTP
  plus PostgreSQL check passed for upload requirements, stale revision 409,
  duplicate identity 422 and viewer permission 403. No business writes occur
  in inventory comparison. Unsupported repository adapters return explicit 501.
- Added POST /source/delta and SourceDeltaCommitRequest. The existing source
  transaction revalidates inventory under its source lock, requires exactly
  the missing/changed bodies, verifies each normalized hash and the explicit
  deletion set, then invokes the existing change/persistence/publication path.
  Snapshot identity count is retained independently of uploaded body count.
  Idempotent replay precedes revalidation so an uncertain successful request
  returns its original result rather than failing against the new revision.
- Three focused real PostgreSQL/HTTP tests passed: Speed/Payment delta import
  lifecycle and final financial readback, unchanged/partial/full changes,
  deletion, invalid inventory/body/deletion rejection with no source or audit
  writes, HTTP missing-body rejection and successful idempotent replay. Ruff
  and diff checks passed. This does not certify end-to-end performance.
- Added desktop source.delta.v1 encoding in costflow/services/source_delta.py
  without importing server packages into the desktop. Eight parity cases
  compare hashes against actual SourceImportRequest normalization: inherited
  USD, whitespace, Unicode, provenance, explicit raw JSON, malformed/non-object
  raw JSON, row parsing and stable identities. Duplicate identities and foreign
  currency are rejected. Focused parity tests and Ruff passed.
- Speed/Payment begin_import now selects SourceDeltaWorker for new imports.
  It parses with the existing source_ingestion transformer, requests inventory,
  retains only required bodies for confirmation, and uses the existing Qt
  lifecycle/cache-invalidating terminal. Existing pending raw imports retain
  their original resume path; pending identities store their selected protocol.
- Added authenticated /source/delta/result, restricted to the submitting user
  and source. It takes the same idempotency lock before reading, avoiding a
  false not-found while an uncertain prior transaction is in flight. Desktop
  resume checks this result before parsing/uploading again. No source body is
  exposed by the lookup.
- A real Payment workbook through the desktop worker, existing HTTP transport,
  FastAPI and PostgreSQL passed preview-without-commit, confirmation, exact
  terminal recovery, unchanged-body suppression and cancel-without-commit.
  Wrong-source and other-user lookups return 404. All 21 adapter tests passed;
  Ruff passed. Real Qt entry acceptance and in-flight recovery concurrency still
  need dedicated verification; complete-scale byte/latency targets are unproven.
- Qt follow-up: real source parser, QThread lifecycle, actual preview dialog
  confirmation click, HTTP and PostgreSQL passed in one scenario. It verifies
  off-GUI parsing, no commit or cache invalidation before acceptance, and one
  invalidation after confirmed persistence. Eight focused Qt/lifecycle checks
  passed, including the retained raw-preview recovery and unchanged-source
  timestamp path. This does not yet prove every MainWindow view's authoritative
  repaint or the in-flight recovery race.
- Delta preview now has its own bilingual summary: unchanged, required upload
  and missing-record counts. It no longer claims an entire file has already
  been uploaded or shows uncomputed new/amount-change counts as zero. Existing
  Ramp preview remains unchanged. Ruff/diff checks passed.
- Source manifest publication now hashes compact record identity/content pairs
  under source.content.root.v1 rather than fetching and serializing all source
  bodies. The framed hash binds organization, source, ordered pairs and final
  count. Missing/stale fingerprints are repaired by bounded reads of only the
  relevant records. Migration 064 adds an explicit hash_schema marker without
  rewriting old manifest hashes. Source read cursors and events carry the new
  schema identity; legacy manifest canonicalization remains unchanged.
- Four real PostgreSQL import variants (legacy/delta, Speed/Payment) and ten
  source read checks passed. Assertions verify zero body reads for a current
  root and exactly one body read after one source row is changed; the root
  changes and probe writes roll back. Ruff/diff checks passed. These are
  functional checks, not the required 25,208-row performance measurement.
- Ramp delta integration, complete-scale qualification and remaining source
  scope/cutover requirements are still open before P1 acceptance.

### Resolved source delta checkpoint

- Migration 062 retains the previously published supplier/contract/amount hash
  separately from the current FLOW input hash. Deleted inputs keep that small
  prior-output identity until vendor resolution compares the actual outputs.
- Existing-record imports with sealed v2 financial inputs now queue an explicit
  pending financial scope. Vendor resolution determines the actual changed
  financial projects transactionally before supplier/project jobs are admitted.
  Source location changes and normalized unchanged payees yield no financial
  projects. Raw source values remain intact; leaf supplier overrides now also
  drive the actual supplier rollup, rather than falling back to record identity.
- Pending source scopes remain visibly pending while their financial set is
  unresolved. Comparison dependencies are separate from financial writes.
- New source identities now use the same SplitEngine/retained-recognition
  functions to derive incoming read/comparison candidates before the source
  overwrite. These candidates never become financial write permissions; the
  resolved output difference still selects actual financial projects. New flow
  numbers and Ramp candidates also enter comparison invalidation. Authority
  inputs and engine are loaded once per import, changed rows processed in
  bounded chunks. Old/manual ownership remains in the read fence.
- Compatibility boundary: missing baselines and old heads still use the legacy
  path. Full producer cutover/resealing, delta upload and 200-row/438-project
  qualification remain required. This checkpoint does not complete P1.
- Eleven focused PostgreSQL paths passed with new-record and deletion coverage.
  Unaffected projects stay ready even when the source's actual project fails;
  that failure remains visible and its repair proof covers the affected project.
  A further source A-to-B move check passed, preserving C's proof and physical
  supplier rows. These functional fixture results are not performance evidence.
- Focused deferred-publication PostgreSQL and supplier contracts: 40 passed.
  Seven real PostgreSQL leaf/source paths also passed, including the new
  pending-state assertion before source computation and unchanged peer proofs.
  Initial failures exposed the new-identity admission boundary and incomplete
  fake-cursor support; both were corrected without suppressing failure checks.
- Supplier-rollup stamp-only organization UPDATEs have now been removed. Each
  unchanged row retains its derivation versions, bound to a persisted output
  with the matching vendor revision and project coverage. Empty financial
  scopes publish the small head without changing any supplier row.
- Ten focused checks passed, including seven real PostgreSQL paths asserting
  unchanged peer rows, timestamps and xmin. A further real PostgreSQL check
  rejected both future row versions and wrong-project publication bindings;
  injected changes rolled back. After removing obsolete min/max scans, four
  focused checks passed again. Ruff passed; final performance remains unmeasured.
- Migration 062 has only run in fixture-owned local PostgreSQL schemas. No
  production write, final Gate, generated-doc pass or performance claim.

Run focused checks per package, generated docs once after final code shape,
retained full Gate once on final candidate. Production must not be the first
migration/process/rollback test. Keep old protocol readers and rollback objects.
Historical derived-data cleanup requires an exact reviewed reference manifest;
logical deduplication is distinct from actual filesystem space reclamation.

## 历史收口：P8 指标筛选首片（2026-09-23）

本轮唯一授权是主计划 §11「指标筛选」，总墙钟最多 4 小时，起点 **02:35:40 UTC**，硬截止 **06:35:40 UTC（北京时间14:35:40）**；定位、测试、等待、文档和提交推送全部计入。沿用原分支及 `4c586629e84e6e523b79c25b7478cb90c688bf0c` / tree `16124beaaec5a9f644d9e40a04fbe8436935437b`，起点 tracked 干净，无旧测试写入者。B/A、性能实验、P6、P8 其他四项、P9、生产及整个 V2 持续目标没有恢复。

真实 MainWindow 筛选按钮原来虽使用云端目录，却调用旧本地指标装配，触发云端模式禁止本地分析的错误。现在复用既有权威组合视图、scope、版本和异步保护，类型／负责人／项目筛选、取消、恢复全部均消费真实三表；明确区分 None（全部）、空集合和取消。空集合不发全部项目请求，也不恢复全部项目缓存；冷目录、对话框期间的范围变化、目录收缩、账户／视角／项目切换及晚到结果均有相应检查。没有接入 P6 或新增计算框架。

真实 PostgreSQL/API 检查同时复现并修复合同表范围问题：旧查询只要合同头归属项目在范围内，就带入其他项目拆分行；现在按拆分行有效项目（空项目才回退合同头）约束读取，不修改、补齐、重分摊金额。跨项目合同的筛选结果独立核算为60＋180＝240，建面20／生活面积10，动态金额120只计一次，单方6／12；并检查实际Qt表模型、其余筛选、零金额项目、空结果和恢复全部。全部110张测试schema表在筛选及撤销检查前后hash一致，无业务写入、新财务任务或全FLOW读取。

沿用现有组织读取边界：JWT项目列表是编辑范围，不改造成新的项目读取ACL。同组织项目目录收缩覆盖移除旧值与合计；组织外项目的直接请求仍被拒绝；真实API会话撤销后全部三表清空。目录收缩的受控Qt检查与真实API会话拒绝分别记录，不把测试身份视为真实登录资格。

验证：202项指标／导航／显示／权限／P7 focused，31项共享云端组合视图／目录／缓存检查，3项真实集成（指标API到Qt、P7核算与租约续读、两个独立GUI的HTTP/SSE）通过，去重共236项。指标API检查随后增强到全部110表hash并复跑通过，重复用例不追加数量。编译、Ruff和最终一次文档生成完成；DEVELOPMENT结构未变，SYMBOLS仅更新位置。原始失败及夹具接入失败均保留于 `.codex/p8-metrics-20260923-023540/`；最终冻结文件hash和JUnit索引见 `validated-candidate.json`，提交、远端及实际墙钟见 `phase-result.json`。

环境仅为本机隔离PostgreSQL、Windows Qt offscreen和测试会话；指标为ASGI API传输，另行复用P7双GUI loopback HTTP/SSE回归。不重跑40k、不采集新性能资格。本轮不运行完整Gate：最终Gate后移到计划内产品代码及P9验收引出的必要修复稳定后的发布前冻结候选，且必须早于合并／部署／正式发布；保留原Gate选择与断言。本片通过不等于整个P7／P8、性能、参考环境、真实认证、混合版本／回退或P9交付通过。完成保存后暂停，不自动接下一片。

## 当前收口：P8 剩余四项连续批次（2026-09-23）

本轮唯一授权为汇总双击导航、来源更新时间、供应商下载、会话／退出。独立总墙钟最多8小时，起点 **2026-09-23 03:19:07 UTC**，硬截止 **11:19:07 UTC（北京时间19:19:07）**；定位、测试等待、文档、提交推送和资源收尾全部计入。基线 `ef298597c57b3785574399c38002285bd497044e` / tree `8473e2eb4f03c381da0e489a2347aa1df8ba0db5`，沿用原分支与工作区，无旧测试写入者。保留用户目录及旧证据；不恢复 B/A、性能实验、P6、P9、生产或整个V2持续目标。本批不运行完整Gate。

- **导航：本机完整终点通过。** 原实现过早保存成功级联、一级菜单未同步，冷目录续行缺少当前视角绑定。现在实际权威科目数据安装后才保存级联并同步两级菜单，目录移除旧项目清空过期状态。真实MainWindow汇总表双击，经PostgreSQL/API安装项目数据；冷／热目录、原先另一项目、侧栏折叠／展开、快速选择、读取失败和目录收缩都有检查。导航前后全部110张测试schema表hash一致，没有业务写入。
- **来源更新时间：本机完整通知／缓存终点通过。** 补齐runtime内部类型白名单、服务端分页来源键身份和完整读取证据；元数据页及版本来自同一个只读数据库快照。真实无财务变化的 inventory/delta 提交，通过正常HTTP/SSE推进两个独立Qt进程的时间值、标签及完整时间提示；并核对磁盘缓存、新进程重启、重新登录、换账户、离线已验证值、旧worker晚到和撤销清空。正式操作不手动推进版本／事件；本项目和独立peer项目原始行、拆分、FLOW叶行、财务head、依赖和任务hash不变。SSE标签已新但缓存仍旧、撤销后旧标签残留的原失败证据均保留。
- **供应商下载：本机实际浏览器／文件终点通过。** 从MainWindow勾选入口，经未替换的Playwright worker和本机HTTP源真实传输并核对文件内容。修复同名异内容被算成功及只凭文件数量跳过验证；只归档本任务核对过的文件，不复制目录中无关文件。识别供应商优先、非法字符／同净化名称、碰撞、部分失败、取消、用户重试保持原目录和原供应商、并发创建及过期选择拒绝均有检查。使用本轮独立浏览器profile，不接触用户凭据；真实第三方登录和生产下载未覆盖。
- **会话／退出：部分层通过，真实环境缺口保留。** 复用既有共享刷新、七天绝对期限移除、临时故障分类和统一退出，没有另建认证平台。增加实际loopback HTTP/background heartbeat的429／503／连接断开→恢复→明确撤销，核对单次关闭通知；复用过期SDK/旧登录回调和真实Qt关闭／worker排空检查。没有可确认的非生产真实认证提供方／自有账户，故真实JWT过期刷新及实机睡眠恢复未验收，截图根因仍未被证明。未改系统时间、未让机器休眠。

最终去重 **725 项检查通过**（零未解决失败／错误／跳过）：后端365项、共享云端31项、逐模块隔离Qt 315项、真实PostgreSQL集成6项、真实下载／文件检查8项；来源标签及peer增强检查替代同一用例的早期结果，不重复计数。受影响验证与最终身份以 `.codex/p8-remaining-20260923-031907/` 中 `validated-candidate.json`、JUnit索引和 `phase-result.json` 为准。一次合并Qt模块运行发生原生访问冲突且未产出完整JUnit，标记为无效运行并保留 `qt-final.log`；最终Qt检查按原规则逐模块独立进程执行，不减少断言、不加超时、不改Gate选集。真实P7回执／撤销／租约、核算／编辑／删除双GUI HTTP/SSE及P8指标三表回归保留。稳定代码后只生成一次文档；最终检查计数、提交推送与资源核对在收尾记录中明确。

本批结果仅为本机隔离PostgreSQL15.8/migration086、Windows Qt offscreen、测试身份和loopback HTTP/SSE，以及自有Chromium文件下载源。不是参考环境、真实认证、TLS网络、性能或P9交付验收；不重跑40k/P95。完整Gate继续留待计划内代码和P9必要修复稳定后的发布前冻结候选，必须早于合并／部署／发布。性能仍未通过、P6延期，混合版本／回退及正式交付继续未完成。完成本批提交推送后暂停，不自动续期或进入下一章。
