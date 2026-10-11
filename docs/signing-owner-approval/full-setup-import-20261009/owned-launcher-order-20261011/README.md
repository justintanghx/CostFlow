# psutil预检、launcher身份顺序与执行回执修正（关闭）

f68a37e8的普通retention workflow已包含psutil固定wheel安装；c3df1886的关闭公开
material carrier删除了它。公开无进程诊断当时不需要OwnedCommand，但未来compiler/extractor
consumer需要，不能用14项mock测试推断真实依赖已存在。已有源码未发现这轮修复。

`carrier.disabled.patch`只针对c3df1886/tree42a265cb恢复5c32b223的原已审步骤，逐字一致：
同一psutil 7.2.2 Windows x64 abi3 wheel及原requirements；--no-index/--no-deps/
--require-hashes/--only-binary等选项不变，导入与版本预检在后续检查之前。
wheel SHA为`eb7e81434c8d223ec4a219b5fc1c47d0417b12be7ea866e24fb5ad6e84b3d988`，
已存在cloud-dev.lock。没有安装本机包或新增依赖源。carrier保持literal false；
实际c3分支、工作流和controller71历史pin未修改。该patch不接线或授权native构造。

现有OwnedCommand先assign，再release，最后通过PID读取birth，快退出可导致PROCESS_IDENTITY
误拒。现在的顺序是：依赖import预检 → 创建仍等待stdin的launcher → Job assign →
取得并验证birth → 写入请求并关闭stdin释放launcher。没有sleep、重试、按名字寻找进程、
重新取得PID或放弃归属检查。Job配置/终止/empty/handle关闭和callback身份约束不变。
assign/identity/release失败仍关Job、reap launcher，并关闭未释放pipe；Linux直接进程组路径不改。
关闭unsigned adapter也在读取input、工具或创建output前调用该依赖预检。

此外旧回执在整段command/reader成功后才置compiler_executed/extractor_executed，
会将超时或data-version拒绝错误写成未执行。现在：
- 工具调用尚未尝试时为false。
- adapter发起调用后，目标是否启动没有独立证据则为null（unknown），不由检查结果反推。
- processes分别保留attempted、completed、target_started及exit_code。
  completed基于OwnedCommand实际返回的launcher退出码，由共享command先记录，再做其他检查。
- 超时、后置工具漂移和data-version拒绝保留这些事实；资格、签名、信任/执行授权仍false。
  launcher结果不是独立的target-start证明，不能把unknown转成已观察到native启动。

新确定性快退出回归在原f68a37e8上RED（WRAPPER_PROCESS_IDENTITY），修复后9项新测试GREEN。
仅使用Popen/Job及owned-command显式替身；原byte/nested数据reader在相关回执测试仍运行。
涵盖missing psutil、pre-release各失败、adapter早期预检，以及超时/漂移/data-version失败回执。
没有重跑14项adapter/9项data/前一wrapper接受测试。Ruff与5文件AST通过；无native binary、
Actions、真实build/signing或权限变更。原失败JUnit与最终JUnit保留。

未来启用native前仍需将carrier/controller明确绑定到本轮受审修复后的immutable源，并另行授权；
本补丁不更新历史71 pin或声称已执行。原件在dot可用，本消费者交付问题独立保留。
真实Windows归属/快退出/cleanup及产品验收仍pending；不能用这份离线证据代替。
