#!/bin/bash
# Schedule sf_watchdog.py every day at 10:00 with launchd. Safe to rerun.
#   bash install_watchdog.sh            # install (or update) and run one dry check
#   bash install_watchdog.sh --remove   # unschedule
set -euo pipefail
cd "$(dirname "$0")"
HERE="$(pwd)"
LABEL="com.alansaito.gtm-watchdog"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
SF_DIR="$(dirname "$(command -v sf || echo /usr/local/bin/sf)")"
mkdir -p "$HERE/logs" "$HOME/Library/LaunchAgents"

if [[ "${1:-}" == "--remove" ]]; then
  launchctl unload "$PLIST" 2>/dev/null || true
  rm -f "$PLIST"; echo "removed $LABEL"; exit 0
fi

echo "== 1/3 dry check now (no email)"
/usr/bin/python3 sf_watchdog.py --dry-run || true

echo "== 2/3 schedule: every day at 10:00"
[[ -f "$PLIST" ]] && cp "$PLIST" "$PLIST.bak-$(date +%Y%m%d-%H%M%S)" && launchctl unload "$PLIST" 2>/dev/null || true
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/python3</string><string>$HERE/sf_watchdog.py</string>
  </array>
  <key>WorkingDirectory</key><string>$HERE</string>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>$SF_DIR:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin</string>
  </dict>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>10</integer><key>Minute</key><integer>0</integer></dict>
  <key>StandardOutPath</key><string>$HERE/logs/watchdog.log</string>
  <key>StandardErrorPath</key><string>$HERE/logs/watchdog.log</string>
</dict></plist>
PL
launchctl load "$PLIST"
echo "  scheduled ($PLIST). If the Mac is asleep at 10:00, it runs when it wakes."

echo "== 3/3 test email"
read -r -p "  Send a test alert email now, to check it reaches you? [y/N] " a
if [[ "$a" =~ ^[Yy]$ ]]; then /usr/bin/python3 sf_watchdog.py --test; else echo "  skipped. Later: python3 sf_watchdog.py --test"; fi
echo "done. Log: $HERE/logs/watchdog.log"
