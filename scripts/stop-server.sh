#!/data/data/com.termux/files/usr/bin/bash
# Stop llama-server
if [ -f "$HOME/ai/llama-server.pid" ]; then
  kill "$(cat "$HOME/ai/llama-server.pid")" 2>/dev/null
  rm -f "$HOME/ai/llama-server.pid"
fi
pkill -f llama-server 2>/dev/null
echo "stopped"
