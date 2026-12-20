FROM python:3.12-slim

WORKDIR /src
COPY pyproject.toml README.md /src/
COPY agent /src/agent
COPY shared /src/shared
COPY heartbeat_node /src/heartbeat_node
COPY central_server /src/central_server
RUN pip install --no-cache-dir ".[central]" && useradd --uid 10002 --create-home --shell /usr/sbin/nologin labmonitor && mkdir /data && chown labmonitor:labmonitor /data
USER labmonitor
WORKDIR /data
EXPOSE 8100
CMD ["lab-monitor-central", "--data-dir", "/data", "serve", "--host", "0.0.0.0", "--port", "8100"]
