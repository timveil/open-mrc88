#!/usr/bin/env bash
# Install Universal Dragon into the Wine prefix without running its MSIs, which hang under
# Wine. Expects /dragon to hold the file layout made by tools/re/msilayout.py from the main
# MSI, and /prereq the extracted prerequisites MSI (for the VC90 runtime Dragon was built
# against). Also turns on Dragon's debug table dumps and maps COM1 to /dev/ttyDRAGON.
set -euo pipefail

c="$WINEPREFIX/drive_c"
app="$c/Program Files (x86)/Xantech/Universal Dragon v2.3"

cp -r /dragon/ProgramFilesFolder/. "$c/Program Files (x86)/"
cp -r /dragon/CommonAppDataFolder/. "$c/ProgramData/"
cp /dragon/SystemFolder/* "$c/windows/syswow64/"
cp /dragon/FontsFolder/* "$c/windows/Fonts/"

# VC90 9.0.21022.8 as private side-by-side assemblies: the exact version the DLLs' manifests
# ask for, so neither Wine's builtin runtime nor a winsxs install is involved.
declare -A runtime=([CRT]="msvcr90 msvcp90 msvcm90" [MFC]="mfc90 mfc90u mfcm90 mfcm90u")
for name in "${!runtime[@]}"; do
  dir="$app/Microsoft.VC90.$name"
  mkdir -p "$dir"
  cp /prereq/manifest.21022.08.Microsoft_VC90_"${name}"_x86.RTM.* "$dir/Microsoft.VC90.$name.manifest"
  for dll in ${runtime[$name]}; do
    cp /prereq/"$dll".dll.21022.08.Microsoft_VC90_"${name}"_x86.RTM.* "$dir/$dll.dll"
  done
done

wine regsvr32 /s 'C:\windows\syswow64\XceedZip.dll'
options='HKCU\Software\Xantech Corporation\Universal Dragon\Options'
wine reg add "$options" /v CreateDebugTables /t REG_DWORD /d 1 /f
wine reg add "$options" /v ComPort /t REG_DWORD /d 1 /f
ln -sfn /dev/ttyDRAGON "$WINEPREFIX/dosdevices/com1"
# Projects on D:. Dragon's Open dialog hangs listing Z: (the container's whole filesystem).
ln -sfn /projects "$WINEPREFIX/dosdevices/d:"
# A Wine virtual desktop: with no X window manager, Wine windows never get keyboard focus.
wine reg add 'HKCU\Software\Wine\Explorer' /v Desktop /t REG_SZ /d Default /f
wine reg add 'HKCU\Software\Wine\Explorer\Desktops' /v Default /t REG_SZ /d 1280x1024 /f
wineserver -w
