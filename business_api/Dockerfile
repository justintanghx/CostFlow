FROM python:3.13-slim@sha256:bf44cdfcb76cd3b41e879bc058fc37ec5872002ccfde7fcb765e218cde0cd79c

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY business_api/requirements.txt business_api/requirements.lock business_api/build-lock.json /app/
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

COPY business_api /app/business_api
COPY costflow /app/costflow

EXPOSE 8080
CMD ["uvicorn", "business_api.app:app", "--host", "0.0.0.0", "--port", "8080"]
