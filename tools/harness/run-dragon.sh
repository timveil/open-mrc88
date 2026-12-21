#!/usr/bin/env bash
# Start Dragon on display :99 with COM1 wired to the simulated MRC88 (mrc88 package mounted
# at /repo). Received tables go to /work/capture and the wire transcript to
# /work/transcript.log; screenshots with `xwd -root -display :99 | magick xwd:- out.png`.
set -euo pipefail

Xvfb :99 -screen 0 1280x1024x24 >/dev/null 2>&1 &
socat pty,raw,echo=0,link=/dev/ttyDRAGON pty,raw,echo=0,link=/dev/ttySIM &
for _ in $(seq 50); do [[ -e /dev/ttySIM && -e /dev/ttyDRAGON ]] && break; sleep 0.1; done

cd /repo
python3 -m mrc88 simulate --port /dev/ttySIM --capture /work/capture -v \
  --transcript /work/transcript.log >/work/simulator.log 2>&1 &

cd "$WINEPREFIX/drive_c/Program Files (x86)/Xantech/Universal Dragon v2.3"
exec wine UD.exe "$@"
