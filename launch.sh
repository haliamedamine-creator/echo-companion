#!/data/data/com.termux/files/usr/bin/bash
# Echo Companion — one-tap launcher (used by the Termux:Widget shortcut "Echo").
# Starts llama-server + companion server if they aren't running, waits for the
# API, then opens the eyes UI (http://127.0.0.1:8080) in the default browser.
COMP="$HOME/ai/companion"
LOGS="$COMP/logs"
mkdir -p "$LOGS"
command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock 2>/dev/null

# 1) start the stack only if the companion API is not answering
if ! curl -fs -m 2 http://127.0.0.1:8080/api/health >/dev/null 2>&1; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] launch: starting stack" >> "$LOGS/launch.log"
  bash "$COMP/start.sh" >> "$LOGS/launch.log" 2>&1
fi

# 2) wait until the UI is actually reachable (max ~15 s)
for i in $(seq 1 30); do
  curl -fs -m 1 http://127.0.0.1:8080/api/health >/dev/null 2>&1 && break
  sleep 0.5
done

# 3) open the eyes UI full-screen.
#    Preferred: the Echo Kiosk app (kiosk/ in this repo) - a tiny fullscreen
#    WebView shell with no browser chrome (no URL bar, no status bar, no nav
#    bar, no tap needed). Falls back to Jelly via termux-open-url.
#    NOTE: this runs from a background task (Termux:Widget TASKS), so Android's
#    background-activity-start restriction must be lifted with the "Draw over
#    other apps" appop for com.termux / com.termux.api / com.termux.widget:
#      adb shell appops set com.termux SYSTEM_ALERT_WINDOW allow
#      adb shell appops set com.termux.api SYSTEM_ALERT_WINDOW allow
#    Without it the intent is silently aborted ("Abort background activity starts").
echo "[$(date '+%Y-%m-%d %H:%M:%S')] launch: opening UI" >> "$LOGS/launch.log"
if ! am start -n com.echo.kiosk/.MainActivity >/dev/null 2>&1; then
  # Echo Kiosk app not installed (or failed to start): fall back to the browser
  termux-open-url "http://127.0.0.1:8080" >/dev/null 2>&1 || \
    am start -a android.intent.action.VIEW -d "http://127.0.0.1:8080" >/dev/null 2>&1
fi
