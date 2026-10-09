# CostFlow AI 网关 —— 纯 API 中继, 无 ML 库, 镜像 ~150MB, 运行内存 ~0.3G
FROM python:3.12-slim@sha256:05cda9777409a9c3ffddd94a4c476b79f0769a0b4857f0c7ed9226b6800b0d6f

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

COPY requirements.txt build-constraints.txt requirements.lock build-lock.json ./
RUN python -c "import hashlib,json,pathlib,sys; m=json.loads(pathlib.Path('build-lock.json').read_text()); sys.exit(0 if all(hashlib.sha256(pathlib.Path(n).read_bytes()).hexdigest()==h for n,h in m['sha256'].items()) else 'Dependency input/lock drift')" \
    && python -m pip --isolated install --retries 0 --timeout 15 --disable-pip-version-check --no-cache-dir --require-hashes --only-binary=:all: --index-url https://pypi.org/simple -r requirements.lock

# Source identity must not invalidate the unchanged dependency layer.
ARG COSTFLOW_SOURCE_COMMIT=""
ARG COSTFLOW_SOURCE_TREE=""
ARG COSTFLOW_SOURCE_ARCHIVE_SHA256=""
ENV COSTFLOW_IMAGE_SOURCE_COMMIT=${COSTFLOW_SOURCE_COMMIT} \
    COSTFLOW_IMAGE_SOURCE_TREE=${COSTFLOW_SOURCE_TREE} \
    COSTFLOW_IMAGE_SOURCE_ARCHIVE_SHA256=${COSTFLOW_SOURCE_ARCHIVE_SHA256}
LABEL com.costflow.source.commit=${COSTFLOW_SOURCE_COMMIT} \
      com.costflow.source.tree=${COSTFLOW_SOURCE_TREE} \
      com.costflow.source.archive-sha256=${COSTFLOW_SOURCE_ARCHIVE_SHA256}

# 包目录(app.py/providers.py/... 拷进 /app/ai_gateway/)
COPY . /app/ai_gateway/

EXPOSE 8080
# 2 个 worker 足够 ≤10 人并发; 所有 key/DSN 由 compose 的 env 注入(绝不打进镜像)
CMD ["uvicorn", "ai_gateway.app:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "2"]
