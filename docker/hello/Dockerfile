# Trivial test app for the environment layer. Stdlib only, so it builds with no network.
# BROKEN=1 builds an image whose /healthz never returns 200 (for rollback tests).
FROM python:3.12-slim
ARG BROKEN=0
ARG VERSION=v1
ENV BROKEN=${BROKEN} APP_VERSION=${VERSION}
COPY app.py /srv/app.py
CMD ["python", "-u", "/srv/app.py"]
