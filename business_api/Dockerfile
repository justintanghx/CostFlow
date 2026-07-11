FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY business_api/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY business_api /app/business_api
COPY costflow /app/costflow

EXPOSE 8080
CMD ["uvicorn", "business_api.app:app", "--host", "0.0.0.0", "--port", "8080"]
