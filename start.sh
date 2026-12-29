#!/data/data/com.termux/files/usr/bin/bash
# Start the AI Companion stack: llama-server (127.0.0.1:8081) + server.py (127.0.0.1:8080)
# PIDs and logs live in ~/ai/companion/logs (companion.pid) and ~/ai/logs (llama-server.pid).
set -u

COMP="$HOME/ai/companion"
LOGS="$COMP/logs"
mkdir -p "$LOGS" "$COMP/tmp" "$COMP/captures"
cd "$COMP" || exit 1

# keep CPU awake in Termux
command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock 2>/dev/null

# --- 1) llama-server on 8081 (skip if already healthy) -----------------------
LLAMA_OK=0
for i in 1 2 3; do
  H=$(curl -s -m 2 http://127.0.0.1:8081/health 2>/dev/null)
  case "$H" in *ok*) LLAMA_OK=1; break ;; esac
  sleep 0.5
done
if [ "$LLAMA_OK" = "1" ]; then
  echo "llama-server already up on 127.0.0.1:8081"
else
  echo "starting llama-server on 127.0.0.1:8081 ..."
  bash "$HOME/ai/scripts/start-server.sh" >> "$LOGS/llama-start.log" 2>&1
  if [ $? -ne 0 ]; then
    echo "WARNING: llama-server did not become healthy; see $LOGS/llama-start.log and ~/ai/logs/llama-server.log"
  fi
fi

# --- 2) companion server.py on 8080 -----------------------------------------
if [ -f "$COMP/companion.pid" ]; then
  OLD=$(cat "$COMP/companion.pid" 2>/dev/null)
  [ -n "${OLD:-}" ] && kill "$OLD" 2>/dev/null
  sleep 0.4
fi
pkill -f 'ai/companion/server.py' 2>/dev/null
sleep 0.3

nohup python "$COMP/server.py" >> "$LOGS/server.log" 2>&1 &
PID=$!
echo "$PID" > "$COMP/companion.pid"

for i in $(seq 1 40); do
  if ! kill -0 "$PID" 2>/dev/null; then
    echo "companion server exited early; log tail:"
    tail -25 "$LOGS/server.log"
    exit 1
  fi
  if curl -fs -m 2 http://127.0.0.1:8080/api/health >/dev/null 2>&1; then
    echo "companion server up on http://127.0.0.1:8080 (pid $PID)"
    exit 0
  fi
  sleep 0.25
done

echo "companion server did not answer /api/health in time; log tail:"
tail -25 "$LOGS/server.log"
exit 1
