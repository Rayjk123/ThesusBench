FROM python:3.12-slim
# The harness passes PIP_INDEX_URL and PIP_TRUSTED_HOST (the package proxy) as build args.
# pip reads both from the environment; declared ARGs are visible to RUN steps.
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG PIP_TRUSTED_HOST=pypi.org
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
ENV PORT=8000
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn app:app --host 0.0.0.0 --port ${PORT} --no-server-header --no-access-log --timeout-graceful-shutdown 5"]
