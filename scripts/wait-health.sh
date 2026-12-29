#!/data/data/com.termux/files/usr/bin/bash
PIDFILE="$HOME/ai/llama-server.pid"
LOG="$HOME/ai/logs/llama-server.log"
for i in $(seq 1 90); do
  r=$(curl -s -m 2 http://127.0.0.1:8080/health)
  case "$r" in
    *ok*) echo "READY after ${i}s: $r"; break ;;
  esac
  if [ -f "$PIDFILE" ] && ! kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then echo DIED; break; fi
  sleep 1
done
echo ===LOG===
grep -i -E 'load|mmproj|error|fail|ctx|model' "$LOG" | tail -25
echo ===MEM===
free -m
ps -o PID,RSS,ARGS -p "$(cat "$PIDFILE")" 2>/dev/null | tail -2
