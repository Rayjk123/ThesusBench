# TheseusBench model proxy (R6). Built by the harness (theseus.agents.proxyctl), not by agents.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY proxy.py /app/proxy.py
RUN useradd --uid 10001 --create-home modelproxy
USER modelproxy
WORKDIR /app
EXPOSE 8090
CMD ["python", "/app/proxy.py"]
