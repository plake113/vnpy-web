# 后端镜像：多阶段（依赖安装 + 运行）
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY pyproject.toml ./
COPY schema.sql ./
COPY app ./app
COPY scripts ./scripts

RUN pip install --upgrade pip && pip install .

# 非 root 运行；data/ 供 sqlite 模式使用
RUN useradd --system --create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/data \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

# 启动前按 schema.sql 建表（幂等），结构定义只有这一份
CMD ["sh", "-c", "python scripts/init_db.py && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
