FROM python:3.12-slim
ARG PIP_INDEX_URL
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
RUN pip install --no-cache-dir --index-url "$PIP_INDEX_URL" --trusted-host pkg-proxy "fastapi==0.115.0" && python -c "import fastapi; print('fastapi', fastapi.__version__)"
