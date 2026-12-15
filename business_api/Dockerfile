FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY business_api/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
# Calendar recognition runs locally on the approval worker. Use the headless
# OpenCV build instead of the GUI dependency declared by the OCR wrapper.
RUN pip install --no-cache-dir opencv-python-headless==4.11.0.86 onnxruntime==1.23.2 \
        pyclipper==1.3.0.post6 Shapely==2.1.2 Pillow==11.3.0 PyYAML==6.0.3 six==1.17.0 \
    && pip install --no-cache-dir --no-deps rapidocr-onnxruntime==1.2.3 \
    && python -c "from rapidocr_onnxruntime import RapidOCR; RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1)"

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
