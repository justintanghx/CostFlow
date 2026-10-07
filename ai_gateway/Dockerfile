# CostFlow AI 网关 —— 纯 API 中继, 无 ML 库, 镜像 ~150MB, 运行内存 ~0.3G
FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

COPY requirements.txt requirements.lock .
RUN python -m pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements.lock

# 包目录(app.py/providers.py/... 拷进 /app/ai_gateway/)
COPY . /app/ai_gateway/

EXPOSE 8080
# 2 个 worker 足够 ≤10 人并发; 所有 key/DSN 由 compose 的 env 注入(绝不打进镜像)
CMD ["uvicorn", "ai_gateway.app:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "2"]
