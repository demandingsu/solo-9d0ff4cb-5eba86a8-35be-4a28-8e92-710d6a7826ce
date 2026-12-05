FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data \
    HOST=0.0.0.0 \
    PORT=8000

WORKDIR /app

# 先装依赖，利用层缓存
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# 应用代码与前端资源
COPY app /app/app
COPY templates /app/templates
COPY static /app/static

RUN mkdir -p /data/uploads /data/exports /data/patches

EXPOSE 8000

# 单 worker + 多线程：SQLite 配合 WAL 与显式事务，满足两窗口并发描线/导出
CMD ["gunicorn", "--worker-class", "gthread", "--workers", "1", "--threads", "8", "--bind", "0.0.0.0:8000", "--timeout", "60", "app.server:app"]
