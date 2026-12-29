#!/data/data/com.termux/files/usr/bin/bash
# Quick text chat completion through the llama-server OpenAI-compatible API.
REQ="$HOME/ai/logs/chat-req.json"
cat > "$REQ" <<'EOF'
{
  "messages": [
    {"role": "system", "content": "You are a concise, friendly AI companion. Reply in one or two short sentences."},
    {"role": "user", "content": "What is 2+2? Also tell me how fast you are."}
  ],
  "max_tokens": 80,
  "temperature": 0.7
}
EOF
time curl -s -m 120 http://127.0.0.1:8081/v1/chat/completions \
  -H 'Content-Type: application/json' \
  --data-binary @"$REQ" > "$HOME/ai/logs/chat-resp.json"
echo ===RESPONSE===
cat "$HOME/ai/logs/chat-resp.json"
echo
echo ===TIMINGS===
grep -o '"timings":{[^}]*}' "$HOME/ai/logs/chat-resp.json" | head -c 600
echo
echo ===MEM===
free -m | head -2
