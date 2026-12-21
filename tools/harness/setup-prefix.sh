#!/usr/bin/env bash
# Create the Wine prefix with Microsoft .NET 2.0 SP2 in place of wine-mono: Dragon's
# Server.dll and Transfer.dll are mixed-mode C++/CLI, which Mono cannot load.
# /dotnet must hold NetFx20SP2_x64.exe (the x64 package, because a WoW64 prefix is 64-bit
# Windows; it carries the 32-bit framework too), sha256 430315c9...8fbe.
set -euo pipefail

Xvfb :99 -screen 0 1280x1024x24 >/dev/null 2>&1 &
sleep 1
WINEDLLOVERRIDES="mscoree,mshtml=" wineboot --init
wineserver -w

echo "== .NET 2.0 SP2"
wine winecfg -v winxp64  # the installer refuses newer Windows versions
WINEDLLOVERRIDES="mscoree=n;ngen.exe=n;regsvcs.exe,mscorsvw.exe=b" \
  timeout 1800 wine /dotnet/NetFx20SP2_x64.exe /q /c:"install.exe /q" || echo "   exit $?"
wineserver -w
wine winecfg -v win7
for dll in mscoree mscorwks; do
  wine reg add 'HKCU\Software\Wine\DllOverrides' /v "$dll" /t REG_SZ /d native /f
done
ls "$WINEPREFIX/drive_c/windows/Microsoft.NET/Framework/"
