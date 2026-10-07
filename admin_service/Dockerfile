FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt requirements.lock .
# Build-time approved public index only; never put credentials in build args.
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN python -m pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements.lock
COPY app.py .

EXPOSE 8080
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
