FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
# 国内服务器用清华 pip 镜像构建(大陆访问 pypi.org 慢/不稳); 海外可去掉 -i 段。
RUN pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
COPY app.py .

EXPOSE 8080
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
