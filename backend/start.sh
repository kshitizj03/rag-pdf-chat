#!/bin/bash
# The live host gets one container for both processes. When either ends, the other is stopped
# and the script fails, so that the host starts both again.

stop() { kill -TERM "${pids[@]}" 2>/dev/null; }
pids=()
trap stop TERM INT

uvicorn app.main:create_app --factory --host 0.0.0.0 --port "${PORT:-8000}" --no-proxy-headers \
  --timeout-graceful-shutdown 10 &  # it would wait for a slow upload without limit
pids+=($!)
python -m app &
pids+=($!)

wait -n
stop
# a signal ends a `wait` early, so wait until nothing is left: the worker puts its document back
while [ -n "$(jobs -pr)" ]; do wait; done
exit 1
