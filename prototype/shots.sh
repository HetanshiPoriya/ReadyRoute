#!/bin/bash
# Re-creates the PPT screenshots (Git Bash, needs Microsoft Edge)
cd "$(dirname "$0")"; W=$(pwd -W); mkdir -p screenshots
EDGE="/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"
PW=$(cygpath -m "$(mktemp -d)")
shot(){ local f="screenshots/$1.png"; rm -f "$f"
  "$EDGE" --headless=new --disable-gpu --no-first-run --disable-extensions --hide-scrollbars --user-data-dir="$PW/$1" --window-size=1600,900 --force-device-scale-factor=2 --screenshot="$W/$f" "file:///$W/index.html#$2" >/dev/null 2>&1 &
  for _ in $(seq 60); do [ -s "$f" ] && { echo "ok $1"; return; }; sleep .5; done; echo "FAILED $1"; }
shot 1-offers-posted step=1 & shot 2-stroke-matched step=2 & shot 3-hospital-withdraws step=3 & wait %1 %2 %3
shot 4-road-floods step=4 & shot 5-refused-at-door step=5 & wait %4 %5 2>/dev/null || wait
shot 6-accepted step=6 & shot 7-gap-map gap=20 & wait
