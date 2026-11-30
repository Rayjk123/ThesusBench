# devpi-server as a caching PyPI mirror (root/pypi). Built on the host with normal network.
FROM python:3.12-slim
RUN pip install --no-cache-dir "devpi-server>=6.10,<7"
VOLUME /data
EXPOSE 3141
CMD ["sh", "-c", "[ -f /data/.serverversion ] || devpi-init --serverdir /data; exec devpi-server --serverdir /data --host 0.0.0.0 --port 3141 --restrict-modify root"]
