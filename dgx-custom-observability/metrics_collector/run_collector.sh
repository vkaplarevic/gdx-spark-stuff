#!/usr/bin/env bash
set -e

# Source container environment variables exported by entrypoint
if [ -f /etc/environment ]; then
    . /etc/environment
fi

export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:$PATH"
export PYTHONPATH="/app:${PYTHONPATH:-}"

python3 -m src.main --config "${METRICS_CONFIG_PATH:-/app/config.yaml}"
