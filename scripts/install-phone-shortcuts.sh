#!/data/data/com.termux/files/usr/bin/bash
# One-time phone setup for the one-tap launcher (run inside Termux):
#   - Termux:Widget shortcuts:  "Echo" (launch) and "Echo Stop"
#   - Termux:Boot script:       start the stack automatically after boot
#   - allows external apps (Termux:Widget) to run commands in Termux
set -u
COMP="$HOME/ai/companion"
SHORTCUTS="$HOME/.shortcuts/tasks"
BOOT="$HOME/.termux/boot"

mkdir -p "$SHORTCUTS" "$BOOT" "$HOME/.termux" "$COMP/logs"

# --- Termux:Widget shortcuts (run as background tasks, no terminal window) ---
cat > "$SHORTCUTS/Echo" <<'EOF'
#!/data/data/com.termux/files/usr/bin/sh
exec bash /data/data/com.termux/files/home/ai/companion/launch.sh
EOF
cat > "$SHORTCUTS/Echo Stop" <<'EOF'
#!/data/data/com.termux/files/usr/bin/sh
bash /data/data/com.termux/files/home/ai/companion/stop.sh
EOF
chmod +x "$SHORTCUTS/Echo" "$SHORTCUTS/Echo Stop"

# --- Termux:Boot script: bring the stack up after boot ---
cat > "$BOOT/00-companion.sh" <<'EOF'
#!/data/data/com.termux/files/usr/bin/sh
termux-wake-lock
sleep 8
bash /data/data/com.termux/files/home/ai/companion/start.sh >> /data/data/com.termux/files/home/ai/companion/logs/boot.log 2>&1
EOF
chmod +x "$BOOT/00-companion.sh"

# --- Termux:Widget needs allow-external-apps=true to run scripts ---
PROPS="$HOME/.termux/termux.properties"
touch "$PROPS"
if ! grep -q '^[[:space:]]*allow-external-apps' "$PROPS"; then
  printf '\nallow-external-apps = true\n' >> "$PROPS"
fi
command -v termux-reload-settings >/dev/null 2>&1 && termux-reload-settings 2>/dev/null

echo "shortcuts installed:"
ls -la "$SHORTCUTS"
echo "boot script installed:"
ls -la "$BOOT"
echo "termux.properties:"
cat "$PROPS"
