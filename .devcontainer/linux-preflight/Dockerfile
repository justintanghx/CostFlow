# Linux preflight only. No database, production configuration, or Docker socket.
# Build context: a fresh clean detached clone under source/, this Dockerfile,
# and wheelhouse/ downloaded over the host's existing trusted HTTPS route.
# This matches CI's Ubuntu release and Python/lock versions, not its hosted identity.
FROM scratch AS wheels
COPY --chown=1000:1000 wheelhouse/ /wheels/
FROM python@sha256:dff7bf7639ce459600e6e042228480eb9b6c627ce590e282c9b1d7c03fcad30b AS python
FROM ubuntu@sha256:534baea6a22c03a63003dbc8dbe78fe34bc0d7e595d9a9dc9834884ff530eb55

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 QT_QPA_PLATFORM=offscreen PIP_NO_CACHE_DIR=1
RUN apt-get -o APT::Update::Error-Mode=any update && apt-get install -y --no-install-recommends \
    bash git ca-certificates build-essential zstd rclone \
    libssl3t64 libbz2-1.0 liblzma5 libsqlite3-0 libffi8 libreadline8t64 libexpat1 zlib1g \
    libegl1 libgl1 libglib2.0-0 libxkbcommon-x11-0 libxcb-cursor0 libdbus-1-3 libfontconfig1
COPY --from=python /usr/local/ /usr/local/
RUN ldconfig && python -I -B -c \
    'import os, sys; assert sys.version_info[:3] == (3, 13, 7); assert hasattr(os, "memfd_create") and hasattr(os, "pidfd_open")'

COPY --chown=1000:1000 source/ /workspace/CostFlow/
WORKDIR /workspace/CostFlow
RUN install -d -o 1000 -g 1000 /opt/costflow-runtime
USER 1000:1000
RUN --network=none --mount=type=bind,from=wheels,source=/wheels,target=/opt/costflow-wheelhouse,readonly \
    PIP_NO_INDEX=1 PIP_FIND_LINKS=/opt/costflow-wheelhouse \
    python -B scripts/cloud_dev.py setup --venv /opt/costflow-runtime/app \
    && /opt/costflow-runtime/app/bin/python -I -B -c 'from PyQt6 import QtCore, QtGui, QtWidgets'
ENV PATH=/opt/costflow-runtime/app/bin:/usr/local/bin:/usr/bin:/bin
CMD ["python", "-B", "scripts/cloud_dev.py", "doctor"]
