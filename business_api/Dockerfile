FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

ARG COSTFLOW_SOURCE_COMMIT=""
ARG COSTFLOW_SOURCE_TREE=""
ARG COSTFLOW_SOURCE_ARCHIVE_SHA256=""
ENV COSTFLOW_IMAGE_SOURCE_COMMIT=${COSTFLOW_SOURCE_COMMIT} \
    COSTFLOW_IMAGE_SOURCE_TREE=${COSTFLOW_SOURCE_TREE} \
    COSTFLOW_IMAGE_SOURCE_ARCHIVE_SHA256=${COSTFLOW_SOURCE_ARCHIVE_SHA256}
LABEL com.costflow.source.commit=${COSTFLOW_SOURCE_COMMIT} \
      com.costflow.source.tree=${COSTFLOW_SOURCE_TREE} \
      com.costflow.source.archive-sha256=${COSTFLOW_SOURCE_ARCHIVE_SHA256}

WORKDIR /app
COPY business_api/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY business_api /app/business_api
COPY costflow /app/costflow
COPY scripts/phase9_projection_performance_collect.py /app/scripts/phase9_projection_performance_collect.py
COPY scripts/phase9_terminal_credentials.py /app/scripts/phase9_terminal_credentials.py

EXPOSE 8080
CMD ["uvicorn", "business_api.app:app", "--host", "0.0.0.0", "--port", "8080"]
