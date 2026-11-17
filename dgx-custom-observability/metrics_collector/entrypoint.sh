#!/usr/bin/env bash
set -e

# Export container environment variables safely with proper shell quoting
export -p > /etc/environment

mkdir -p /var/log/metrics
touch /var/log/metrics/collector.log

echo "========================================================"
echo " Starting DGX Metrics Collector Service"
echo " Schedule: Every minute (* * * * *)"
echo " Outputs:  Stdout / /output/custom_metrics.prom"
echo "========================================================"

echo "Running immediate initial metric collection pass..."
/usr/local/bin/run_collector.sh || echo "Notice: Initial pass completed with warnings."

echo "Starting cron daemon with stdout stream attached..."
# Stream collector log to container stdout in background
tail -F /var/log/metrics/collector.log &
TAIL_PID=$!

# Trap signals for graceful shutdown
trap 'kill -TERM "$TAIL_PID" 2>/dev/null; exit 0' SIGTERM SIGINT

# Start cron in foreground
exec cron -f -L 15
