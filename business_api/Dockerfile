FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY business_api/requirements.txt business_api/requirements.lock /app/
RUN python -m pip install --no-cache-dir --require-hashes --only-binary=:all: -r /app/requirements.lock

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
