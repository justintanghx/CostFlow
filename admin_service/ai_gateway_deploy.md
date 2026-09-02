# AI 网关生产部署边界

`ai_gateway/` 提供小票识别与 AI 对话。生产服务器不接收源码、不构建镜像，也不允许
依据本文手工修改数据库、密钥、`.env`、Compose、Kong 或重启容器。

## 当前状态：仅可准备，不可生产 apply

仓库目前没有把 AI 网关完整纳入统一 production-storage gate、持久回滚事务和业务终端
验证的专用部署入口。因此本文不是生产操作手册。任何准备完成后仍须停在本边界，直到
新增并验证受控脚本；不得用直接 Compose/SQL 命令替代。

可在隔离环境准备并审查以下材料：

- 通过测试的预构建镜像，以及离线包 SHA-256；
- 不可变引用 `repo@sha256:<digest>` 和完整镜像 ID `sha256:<64-hex>`；
- AI 受限数据库角色/schema 的独立迁移计划、备份和回滚终端；
- 仅保存在服务器 root 管理配置中的供应商密钥；
- Compose/Kong 候选 diff，不能上传或应用；
- current 与唯一 rollback 镜像、目标 Compose 项目和容器身份。

候选 Compose 必须只引用预构建镜像并采用有界日志：

```yaml
services:
  ai-gateway:
    image: "${PHASE9_AI_GATEWAY_IMAGE:?PHASE9_AI_GATEWAY_IMAGE is required}"
    container_name: ai-gateway
    restart: unless-stopped
    env_file: ./ai_gateway/.env
    networks: [default]
    expose: ["8080"]
    logging:
      driver: "json-file"
      options:
        max-size: "10m"
        max-file: "3"
```

## 未来受控入口的最低要求

正式脚本必须在首次远端 mutation 前同时验证：

1. 调用方批准的 production-storage gate 文件 SHA-256；
2. 双云新鲜度、真实验签的恢复证据、告警回执 signer 和 watchdog GREEN；
3. 五个受管服务中 `ai-gateway` 的期望 current 镜像绑定；
4. 生产主机已预加载且只解析到批准的完整镜像 ID；
5. 数据库、`.env`、Compose 与 Kong 的精确备份、哈希和 rollback 身份。

apply 与 rollback 都必须使用 `--no-deps --no-build --pull never` 语义，随后回读运行镜像、
Compose service/project、`10m × 3` 日志配置、`/ai/health`、鉴权、配额和代表性 AI 请求。
任一项 RED 时恢复精确旧代并保留失败证据。

生产部署入口落地前，AI 网关变更只能停留在 GitHub 任务分支、隔离构建资产和候选清单。
