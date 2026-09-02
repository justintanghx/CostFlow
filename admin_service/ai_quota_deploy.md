# AI 额度与模型配置：生产变更边界

AI 网关的 `user_quota`、`runtime_config` 和 `provider_secrets` 属于生产数据/安全配置。
当前仓库尚无满足统一存储门禁和精确 rollback 要求的 AI 网关部署脚本，所以本页只定义
准备与验收合同，不授权任何服务器修改或容器重启。

## 可以提前准备

- 在任务分支完成额度、模型与密钥管理改动及 focused tests；
- 在隔离环境构建镜像，记录离线包 SHA-256、不可变引用和完整镜像 ID；
- 准备 schema/数据迁移、备份、回滚和最小权限审查；
- 准备不含密钥值的 env/Compose 候选 diff；
- 保证候选 `ai-gateway` 使用 `json-file`、`max-size=10m`、`max-file=3`；
- 定义 `/ai/health`、普通用户额度、超管额度、密钥打码和供应商切换终端。

密钥不得进入 Git、镜像、命令行、聊天、日志或部署证据。客户端只能收到打码值，数据库
角色不能读取 `public` 财务表。

## 必须阻断的情况

以下任一项缺失时不得生产 apply：

- 调用方批准的 production-storage gate 文件 SHA-256；
- COS/OneDrive 新鲜备份和独立恢复验签；
- watchdog、磁盘、Docker 日志和 current+rollback 镜像门禁；
- AI 网关期望 current 镜像的五服务绑定；
- 数据库和配置的精确哈希备份及可执行 rollback；
- 受控脚本对 `--no-deps --no-build --pull never`、运行镜像和 Compose 身份的回读。

不要通过手工 SQL、编辑服务器 `.env`、直接 Compose 命令或临时重启绕过。专用受控入口
完成前，额度默认值或单用户额度的生产调整也保持暂停；可在软件界面验证现有功能，但不
把界面操作视为部署或迁移证据。
