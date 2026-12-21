# Test harness only: runs Xantech Universal Dragon under Wine so its compiled project tables
# can be captured as reference output. Dragon is 32-bit x86. Rosetta for Linux cannot run
# 32-bit x86 code and Wine under QEMU crashes, so this is an arm64-native image with Hangover:
# Wine for ARM64 whose WoW64 layer runs i386 code through an emulator. box64, because under
# FEX (libwow64fex.dll) the .NET 2.0 installer deadlocks in the MSI custom-action server.
FROM debian:trixie

ENV WINEPREFIX=/wine \
    WINEDEBUG=-all \
    DISPLAY=:99 \
    HODLL=wowbox64.dll

ADD --checksum=sha256:b5493f5903ab3c05f78bf4c03b06ac0005eb26f732437748c1592fefa45e861a \
    https://github.com/AndreRH/hangover/releases/download/hangover-11.16/hangover_11.16_debian13_trixie_arm64.tar \
    /tmp/hangover.tar

RUN apt-get update \
 && mkdir /tmp/hangover && tar -xf /tmp/hangover.tar -C /tmp/hangover \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      /tmp/hangover/*.deb \
      xvfb x11-apps xdotool imagemagick socat python3 ca-certificates \
 && rm -rf /tmp/hangover /tmp/hangover.tar /var/lib/apt/lists/*

COPY setup-prefix.sh install-dragon.sh run-dragon.sh capture-tables.sh /usr/local/bin/
RUN chmod +x /usr/local/bin/*.sh
WORKDIR /work
