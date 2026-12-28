#!/bin/sh
# Start-up for the Vercel container (Dockerfile.vercel). Runs on every cold start.
set -e
redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no --daemonize yes \
  --dir /tmp --pidfile /tmp/redis.pid --logfile /tmp/redis.log
python -m app.cli serverless-start
export PROMETHEUS_MULTIPROC_DIR=/tmp/aurora-metrics
rm -rf "$PROMETHEUS_MULTIPROC_DIR" && mkdir -p "$PROMETHEUS_MULTIPROC_DIR"
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8080}" --workers 1 \
  --proxy-headers --forwarded-allow-ips "${FORWARDED_ALLOW_IPS}"
