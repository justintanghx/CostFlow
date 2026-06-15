"""CostFlow AI 网关 —— 服务器端组件: 多供应商 AI(翻译/小票视觉/对话)+ 鉴权 + 每日限额 + 缓存。

与桌面 app 解耦, 独立 FastAPI 容器, 部署在 Supabase compose 网络, Kong 反代 /ai/。
"""
