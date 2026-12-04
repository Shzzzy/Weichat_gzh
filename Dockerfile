FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src

WORKDIR /app

COPY requirements.lock.txt ./

ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple

RUN --mount=type=cache,target=/root/.cache/pip \
    pip install \
        --index-url "${PIP_INDEX_URL}" \
        --timeout 600 \
        --retries 20 \
        -r requirements.lock.txt

COPY src ./src

EXPOSE 8000

CMD ["uvicorn", "wechat_ops.main:app", "--host", "0.0.0.0", "--port", "8000"]
