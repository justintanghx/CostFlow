FROM python:3.12-slim@sha256:05cda9777409a9c3ffddd94a4c476b79f0769a0b4857f0c7ed9226b6800b0d6f

WORKDIR /app
COPY requirements.txt requirements.lock build-lock.json ./
# Build-time approved public index only; never put credentials in build args.
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN python -c "import hashlib,json,pathlib,sys; m=json.loads(pathlib.Path('build-lock.json').read_text()); sys.exit(0 if all(hashlib.sha256(pathlib.Path(n).read_bytes()).hexdigest()==h for n,h in m['sha256'].items()) else 'Dependency input/lock drift')" \
    && python -m pip --isolated install --retries 0 --timeout 15 --disable-pip-version-check --no-cache-dir --require-hashes --only-binary=:all: --index-url ${PIP_INDEX_URL} -r requirements.lock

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

COPY app.py .

EXPOSE 8080
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
