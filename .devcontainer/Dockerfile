# Development only. Release images still use business_api/Dockerfile and its
# provenance gate. Pin this base by reviewed digest before release qualification.
ARG COSTFLOW_PYTHON_BASE=python:3.13.7-slim-bookworm
FROM ${COSTFLOW_PYTHON_BASE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 QT_QPA_PLATFORM=offscreen
RUN apt-get update && apt-get install -y --no-install-recommends \
    git bash ca-certificates build-essential libegl1 libgl1 libglib2.0-0 libfontconfig1 libxkbcommon-x11-0 libxcb-cursor0 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements/cloud-dev.lock /tmp/cloud-dev.lock
COPY requirements/cloud-build.lock /tmp/cloud-build.lock
RUN python -m venv /opt/costflow-venv \
    && /opt/costflow-venv/bin/python -m pip install --require-hashes --only-binary=:all: -r /tmp/cloud-build.lock \
    && /opt/costflow-venv/bin/python -m pip install --require-hashes --no-build-isolation --only-binary=:all: --no-binary=crcmod -r /tmp/cloud-dev.lock \
    && /opt/costflow-venv/bin/python -m pip check \
    && /opt/costflow-venv/bin/python -c "from PySide6 import QtCore, QtGui, QtWidgets" \
    && /opt/costflow-venv/bin/python -c "from PyQt6 import QtCore, QtGui, QtWidgets" \
    && useradd --create-home --uid 1000 developer
ENV PATH=/opt/costflow-venv/bin:$PATH
USER developer
WORKDIR /workspace/CostFlow
CMD ["sleep", "infinity"]
