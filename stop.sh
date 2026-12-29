#!/data/data/com.termux/files/usr/bin/bash
# Stop the AI Companion stack (server.py + llama-server).
COMP="$HOME/ai/companion"
if [ -f "$COMP/companion.pid" ]; then
  kill "$(cat "$COMP/companion.pid")" 2>/dev/null
  rm -f "$COMP/companion.pid"
fi
pkill -f 'ai/companion/server.py' 2>/dev/null
bash "$HOME/ai/scripts/stop-server.sh" 2>/dev/null
echo "companion stopped"
