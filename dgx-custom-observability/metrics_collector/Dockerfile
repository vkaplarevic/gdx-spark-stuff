FROM python:3.12-slim-bookworm

# Install cron and core tools
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        cron \
        procps \
        ca-certificates && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python requirements
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source and configuration
COPY src/ /app/src/
COPY config.yaml /app/config.yaml

# Copy cron table and runner scripts
COPY crontab /etc/cron.d/metrics_cron
COPY run_collector.sh /usr/local/bin/run_collector.sh
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

# Configure permissions (Debian cron automatically executes scripts in /etc/cron.d/)
RUN chmod 0644 /etc/cron.d/metrics_cron && \
    chmod +x /usr/local/bin/run_collector.sh /usr/local/bin/entrypoint.sh && \
    mkdir -p /output /var/log/metrics

VOLUME ["/output"]

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
