#!/usr/bin/env bash
# capture-tables.sh PROJECT.ddp OUT_DIR
# Open a project (a file under /projects) in Dragon and copy the tables it compiles on load.
# Dragon writes them, because CreateDebugTables is set, as <Name>Mrc88_1.tbl<record count>
# in its program folder (2.3.36) or in its Debug subfolder (2.3.39).
set -euo pipefail

project="$1"
out="$2"
app="$WINEPREFIX/drive_c/Program Files (x86)/Xantech/Universal Dragon v2.3"
last="OptionsMrc88_1.tbl"  # the builder's last table (builder index 0x11)

rm -f "$app"/*.tbl* "$app"/Debug/*.tbl*
Xvfb :99 -screen 0 1280x1024x24 >/dev/null 2>&1 &
cd "$app"
wine UD.exe "D:\\$project" >/dev/null 2>&1 &

tables=""
for _ in $(seq 600); do
  for dir in "$app" "$app/Debug"; do
    if compgen -G "$dir/$last*" >/dev/null; then tables="$dir"; fi
  done
  [[ -n "$tables" ]] && break
  sleep 1
done
if [[ -z "$tables" ]]; then
  echo "Dragon wrote no tables for $project within 10 minutes" >&2
  wineserver -k
  exit 1
fi
sleep 2
mkdir -p "$out"
cp "$tables"/*.tbl* "$out/"
wineserver -k
ls -l "$out"
