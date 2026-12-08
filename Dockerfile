FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src

WORKDIR /app

RUN groupadd --system --gid 10001 appuser \
    && useradd --system --uid 10001 --gid appuser --home-dir /app --shell /usr/sbin/nologin appuser

COPY requirements.lock.txt ./

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

RUN --mount=type=cache,target=/root/.cache/pip \
    pip install \
        --index-url "${PIP_INDEX_URL}" \
        --timeout 600 \
        --retries 20 \
        -r requirements.lock.txt

COPY --chown=appuser:appuser src ./src
COPY --chown=appuser:appuser alembic.ini ./
COPY --chown=appuser:appuser alembic ./alembic

RUN chown appuser:appuser /app \
    && find /app/src /app/alembic -type d -exec chmod 755 {} + \
    && find /app/src /app/alembic -type f -exec chmod 644 {} + \
    && chmod 644 /app/alembic.ini

USER appuser

EXPOSE 8000

CMD ["uvicorn", "wechat_ops.main:app", "--host", "0.0.0.0", "--port", "8000"]
