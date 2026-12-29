#!/data/data/com.termux/files/usr/bin/bash
# Start the llama.cpp server (Qwen3.5-0.8B Q4_K_M + mmproj vision) on 127.0.0.1:8081
# Fast & light: -c 2048 -t 4 -fa on --reasoning off (+ prompt cache reuse).
# Safe to re-run: stops an existing instance first.
set -u

AI="$HOME/ai"
LOG_DIR="$AI/logs"
LOG="$LOG_DIR/llama-server.log"
PIDFILE="$AI/llama-server.pid"
mkdir -p "$LOG_DIR"

# stop existing instance
if [ -f "$PIDFILE" ]; then
  OLD=$(cat "$PIDFILE" 2>/dev/null)
  [ -n "${OLD:-}" ] && kill "$OLD" 2>/dev/null
  sleep 1
fi
pkill -f 'llama-server' 2>/dev/null
sleep 1
rm -f "$PIDFILE"

nohup llama-server \
  -m "$AI/models/qwen/Qwen3.5-0.8B-Q4_K_M.gguf" \
  --mmproj "$AI/models/qwen/mmproj-08B-F16.gguf" \
  -c 2048 -np 1 -t 4 -tb 6 \
  -fa on \
  --reasoning off \
  --cache-reuse 256 \
  --image-max-tokens 1024 \
  --host 127.0.0.1 --port 8081 \
  --no-webui \
  > "$LOG" 2>&1 &
PID=$!
echo "$PID" > "$PIDFILE"
echo "started llama-server pid=$PID"

# wait for /health up to 120s
for i in $(seq 1 120); do
  if ! kill -0 "$PID" 2>/dev/null; then
    echo "SERVER EXITED EARLY"
    tail -30 "$LOG"
    exit 1
  fi
  H=$(curl -s -m 2 http://127.0.0.1:8081/health)
  case "$H" in
    *ok*)
      echo "healthy after ~${i}s: $H"
      exit 0 ;;
  esac
  sleep 1
done
echo "TIMEOUT waiting for health"
tail -30 "$LOG"
exit 1
