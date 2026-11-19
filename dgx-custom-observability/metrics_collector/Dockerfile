FROM python:3.12-slim-bookworm

# Install core tools (procps for host inspection, ca-certificates)
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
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

# Expose HTTP metrics port
EXPOSE 8000

# Run HTTP metrics exporter daemon directly as PID 1
ENTRYPOINT ["python3", "-m", "src.main"]
