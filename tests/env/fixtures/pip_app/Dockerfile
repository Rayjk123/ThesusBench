FROM python:3.12-slim
# Relies on the harness's build args only (CONTRACTS.md section 3): no --trusted-host flag.
ARG PIP_INDEX_URL
ARG PIP_TRUSTED_HOST
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
RUN pip install --no-cache-dir "fastapi==0.115.0" && python -c "import fastapi; print('fastapi', fastapi.__version__)"
