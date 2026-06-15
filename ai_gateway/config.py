"""AI 网关配置 —— 全部从环境变量读, 密钥绝不硬编码(由服务器端 provision 时注入)。

铁律: key 只在服务器 env, 永不进客户端、永不进代码、永不进日志。
"""

from __future__ import annotations

import os


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


# ---- Supabase 鉴权(验 token, 零主密钥: 只用 anon key 调 GoTrue /user) ----
GOTRUE_URL = _env("GOTRUE_URL", "http://kong:8000/auth/v1").rstrip("/")
SUPABASE_ANON_KEY = _env("SUPABASE_ANON_KEY")

# ---- 数据库(受限角色 ai_gw, 只能碰 ai_gateway schema 两张表) ----
AI_GW_DSN = _env("AI_GW_DSN")  # postgresql://ai_gw:***@db:5432/postgres?...search_path=ai_gateway

# ---- AI 供应商 key(服务器端注入) ----
ZHIPU_API_KEY = _env("ZHIPU_API_KEY")
DASHSCOPE_API_KEY = _env("DASHSCOPE_API_KEY")
DEEPSEEK_API_KEY = _env("DEEPSEEK_API_KEY")
TENCENT_SECRET_ID = _env("TENCENT_SECRET_ID")
TENCENT_SECRET_KEY = _env("TENCENT_SECRET_KEY")
TENCENT_TMT_REGION = _env("TENCENT_TMT_REGION", "ap-guangzhou")

# ---- 每用户每日限额(0 = 不限)。单位: translate=字符 / vision=张 / chat=次 ----
DAILY_LIMIT = {
    "translate": _int("LIMIT_TRANSLATE", 50000),
    "vision": _int("LIMIT_VISION", 100),
    "chat": _int("LIMIT_CHAT", 200),
}

# ---- 供应商优先级(逗号分隔, 越前越先试; 坏一个自动切下一个) ----
VISION_PROVIDERS = [p for p in _env("VISION_PROVIDERS", "glm,qwen").split(",") if p]
CHAT_PROVIDERS = [p for p in _env("CHAT_PROVIDERS", "deepseek,glm").split(",") if p]
TRANSLATE_PROVIDERS = [p for p in _env("TRANSLATE_PROVIDERS", "tencent,glm").split(",") if p]

# vision 是否"两家对答案"(都同意才高可信, 不同意标人工复核)。默认关(省额度), 开了更准。
VISION_CROSS_CHECK = _env("VISION_CROSS_CHECK", "0") in ("1", "true", "True")

# 时区(每日配额按此跨天, 与团队一致)
TZ_OFFSET_HOURS = _int("TZ_OFFSET_HOURS", 8)  # Asia/Shanghai = +8
