# Build context: theseus/clock (see theseus/env/images.py)
FROM python:3.12-slim
RUN pip install --no-cache-dir "starlette==1.10.0" "uvicorn==0.55.0"
WORKDIR /srv
COPY service.py /srv/clock_service.py
EXPOSE 7000 7001
USER nobody
CMD ["python", "/srv/clock_service.py"]
