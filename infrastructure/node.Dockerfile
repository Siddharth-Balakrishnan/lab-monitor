FROM python:3.12-slim

WORKDIR /src
COPY pyproject.toml README.md /src/
COPY agent /src/agent
COPY shared /src/shared
COPY heartbeat_node /src/heartbeat_node
COPY central_server /src/central_server
ARG LAB_MONITOR_UID=10001
RUN pip install --no-cache-dir ".[node]" && useradd --uid ${LAB_MONITOR_UID} --create-home --shell /usr/sbin/nologin labmonitor && mkdir /data && chown labmonitor:labmonitor /data
USER labmonitor
WORKDIR /data
EXPOSE 8000
CMD ["lab-monitor-node", "--data-dir", "/data", "serve", "--host", "0.0.0.0", "--port", "8000"]
