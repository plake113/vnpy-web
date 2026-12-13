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

RUN pip install --upgrade pip && pip install .

# 非 root 运行；data/ 供 sqlite 模式使用
RUN useradd --system --create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/data \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

# 启动前按 schema.sql 建表（幂等），结构定义只有这一份。
# 建库入口在 app.cli 里（同属本包），镜像不需要拷贝 scripts/。
CMD ["sh", "-c", "python -m app.cli.db && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
