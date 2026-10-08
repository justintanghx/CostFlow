# 固定DB规模元数据：未绑定审批准备

**不可直接运行，未获新增访问批准，未完成原生PG/生产资格。** 本资料复用已有固定只读命令草案，归档到既有恢复承载证据目录，没有新增框架或服务器安装程序。

最小流程：核已有配置执行器及读取能力 → 私下冻结全部placeholder并审阅最终正文/SHA → 用户批准新固定命令、临时关联、一次观察及撤销/删除 → 一次Invoke和同Invocation结果读取，失败不重发 → 撤销新增关联、删除新命令。原report、已消费580和原Deny Run/Create/Modify不动。现有成本运维调用授权不覆盖新增OS/DB元数据访问。

- [固定命令全文](db-scale-metadata.command.unbound.txt)：23501字节，SHA256 `530e69a0ad0b0e8c012a5a89b250e3145eeb0eb7ebe9e5496791d55b3c302eca`。未绑定时在Docker/备份访问前固定失败。绑定后必须重新审阅哈希；这里的SHA不是生产正文批准。
- [边界合同](db-scale-metadata.contract.json)：SHELL/root/工作目录`/`/Timeout30/参数关闭/无COS；最多4次串行只读SQL，statement_timeout3秒，公开JSON<=16KiB；备份正文0B，无业务行、密码、连接串、原stderr或生产修改。应用库常量私下冻结，不从参数/环境读入。
- [增量策略](db-scale-metadata.policy.template.json)：DescribeCommands仅新command；InvokeCommand及DescribeInvocationTasks对新command+原Lighthouse实例的精确QCS。模板无实际UIN/实例/CommandId/主体绑定。CreateCommand为操作级权限，只能由已具备资格的管理员完成，不给子用户Create/Modify/Run或CAM管理权。
- [原29项检查回执](db-scale-metadata.validation.json)：原回执按字节保存，未重跑；其files字段记录原本地包各输入，未归档的输入仍只在本地。此次发布不改变其历史执行含义或资格。
- [事实、权限差额和CI审查](db-scale-metadata.source-review.json)：带已有证据文件hash及时间，不把源码默认或旧采样当生产实值。

已确定的是历史观测：Oct5/Oct7固定报告均见`supabase-db`、相同Image ID `sha256:8613ba8eab946dff6674a2db6aab75b80aa101da39035fe20f62b0c7591ab35d`。完整Container ID、当前Image ID/RepoDigest、应用库常量、既有本地免密DB身份/来源/权限仍unknown。Owner提供的PG15 tag不是镜像digest。仓库备份脚本默认`postgres`，且其hash不同于Oct3转述的安装脚本，不能据此证明生产认证/库名或迁移位置。

**一次最小只读核验需求（尚不执行）：** 已有合格管理员仅对字面固定`supabase-db`读取`docker inspect --format '{{.Id}}|{{.Image}}'`；无full inspect/Config.Env/.env/凭据读取。应用库名和既有身份来源由已有非秘密部署记录/owner私下证明，无法提供则保持unknown，不扫描其他DB来猜。对私下已冻结应用库及`_supabase`各一次本地无密码连接，只读核库/schema/迁移表存在性和权限布尔值；可用`has_database_privilege(...,'CONNECT')`、`has_function_privilege('pg_catalog.pg_ls_waldir()','EXECUTE')`、`has_column_privilege`两列和`has_parameter_privilege('temp_file_limit','SET')`，不输出角色/账户/ACL值。不存在或缺能力就停，不授DB角色、不改认证。上述新增读取不是现有固定report能完成的；report仅可刷新容器名/Image ID/健康和资源，不需要修改report。

官方支持command与instance资源同时限定：[TAT资源级表](https://cloud.tencent.com/document/product/598/70026)、[组合访问管理示例](https://cloud.tencent.com/document/product/1340/56294)。[PG15权限查询函数](https://www.postgresql.org/docs/15/functions-info.html)支持仅输出布尔能力。完整有效IAM是否被其他直接/组/边界策略扩大仍待核，不能用Invoke探权。CAM不锁死次数/请求覆盖字段；仍需固定最终签名守卫及临时窗口撤销。

helper AS128MiB/CPU5秒/FD32及SQL会话限制不是生产PG后端硬CPU/RAM/I/O配额。旧1644MiB不是当前准入；还须新鲜资源/压力及原生SQL/退出证据。元数据不能证明一致性备份或恢复可行，consistent_capture_proved和restore_admitted始终false。

归档仅沿`prep/low-resource-stream-review-20261007`，消息带`[skip ci]`；源commit `e5ff6444998c45bd70c014039c982957f4f1b672`的19个workflow事件限定未匹配此分支，workflow不修改，不PR、不main、不Actions、不部署。生产/TAT/IAM动作0，未新增费用。
