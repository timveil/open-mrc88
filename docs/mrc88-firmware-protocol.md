# MRC88 firmware upload protocol

Reverse-engineered from Universal Dragon 2.3.36 (`projectmrc88.dll`, `projectmrc44.dll`,
`projectmrc.dll`, `project.dll`, `base.dll`, `os.dll`, `xantech.dll`) and the MRC88 boot
loader (`mrc88bootload.bin`). Host-side behaviour is read directly from decompiled code.
Device-side behaviour is inferred from it, except where the boot loader was disassembled.

Confidence markers: **[code]** = read from decompiled host code, **[fw]** = read from
HC11 machine code, **[unit]** = seen on a real unit, **[inferred]** = deduced, not yet observed on the
wire.

## Hardware facts

- CPU: Motorola 68HC11 (E-series, 512 B internal RAM), 8 MHz crystal, external RAM at `$7000`,
  flash as 8 × 32 KB banked pages mapped at `$8000–$FFFF`. **[fw]**
- Programming port: RS-232 DB9, 8N1, no flow control. DTR and RTS are driven
  manually as control lines (DCB: `fDtrControl=ENABLE`, `fRtsControl=DISABLE`, no CTS/DSR/XON). **[code]**
- Default protocol baud: 9600 (`COSCommMrc::GetDefaultBaudRate`). Cold boot stage: 1200. **[code]**

## Files

### `.fdl` container (firmware, loader, updater, booter all use it) **[code]**

All little-endian.

```
u16 version          (1)
u16 segment_count
u32 data_size        (bytes after the segment table)
segment[segment_count]:
    u32 page         (flash bank 0–7)
    u32 address      (CPU address within the bank window)
    u32 length
    u32 offset       (relative to the end of the segment table)
u8  data[data_size]
```

| File | Segments | Load target |
|---|---|---|
| `mrc88bootload.bin` | 1 | page 3, `$0000`, 302 B (HC11 internal RAM) |
| `mrc88loader.bin` | 1 | page 3, `$7000`, 3960 B (external RAM) |
| `mrc88updater.bin` | 1 | page 3, `$7000`, 3967 B (external RAM) |
| `mrc88_v227.fdl` | 18 | pages 0–7: `$8000` code + `$FFD6` vector table each, plus 2 config patches in page 3 |

## Primitives

All multi-byte integers on the wire are **big-endian**.

**SendAndVerify(byte)**: write 1 byte, read 1 byte, it must equal the byte sent (device echoes). **[code]**
A u16 is two SendAndVerify calls, high byte first.

**SendAndVerify(buffer, block=n)**: write *n* bytes, read *n* bytes, compare all. Repeat until done. **[code]**

**Handshake** (`COSCommMrc::SyncWithDevice`): **[code]**

1. Open port at 9600, chunk size = 128. Assert DTR, drop RTS.
2. Read one byte at a time (at most 10 bytes):
   - `0x5A` ('Z') → write `0xA5`
   - `0xFF` → write `0xFF`
   - `0xA5` → synced, stop
3. The MRC88 subclass then asserts RTS.

Device side (loader/updater at `$786C`) **[fw]**: the device sends `0xFF` (re-sending on
timeout) until the host echoes `0xFF`, then sends `'Z'`, waits for `0xA5`, and confirms with
`0xA5`. Before each attempt it checks port E bit 5 and gives up if it is set. With an
inverting RS-232 receiver that means **DTR must be asserted**. After sync it samples port E
bit 3 (probably RTS) into a flag byte. Full wire exchange:

```
device → FF   host → FF   device → 5A   host → A5   device → A5
```

**Sequence(c)** (`CDEPrjMrcSequence`): SendAndVerify(`c`) on entry, SendAndVerify(`0xFF`) on exit.
`'#'` = firmware/flash session, `'*'` = load the RAM updater, `'('` = Who Am I. **[code]**

**EndSync**: SendAndVerify(`0xFF`), then close the port. **[code]**

**SendData(data)**: chunked, CRC-protected (`COSCommMrc::SendData`/`SendChunk`). **[code]**

```
for each chunk of up to 128 bytes:
    type   = 0x11 for the first chunk, 0x17 for later chunks
    attempt up to 3 times:
        SendAndVerify(type)                  # echoed
        SendAndVerify(len)                   # 1 byte, echoed (chunk size < 256)
        write data[len]                      # NOT echoed
        write crc16(data) hi, lo             # NOT echoed
        read 1 status byte: 0x06 = ACK → next chunk
        otherwise type = 0x14 (retry) and resend the same chunk
SendAndVerify(0xFF)                          # end of data
```

**CRC-16**: polynomial 0x1021, init 0, non-augmented form. Not XMODEM:
`xantech_crc(msg + b"\0\0") == xmodem_crc(msg)`. `xantech_crc(b"123456789") == 0xBEEF`. **[code]**

```python
def _t(b: int) -> int:
    crc, v = 0, b << 8
    for _ in range(8):
        x, crc, v = v ^ crc, (crc << 1) & 0xFFFF, (v << 1) & 0xFFFF
        if x & 0x8000:
            crc ^= 0x1021
    return crc

def xantech_crc16(data: bytes, crc: int = 0) -> int:
    for b in data:
        t = _t(crc >> 8)
        crc = (((t >> 8) ^ (crc & 0xFF)) << 8) | (b ^ (t & 0xFF))
    return crc
```

**SendFirmware(fdl)** (`CDEXferMRC::SendFirmware` + `CDEXferMRC44::SendFirmwareSegment`): **[code]**

```
SendAndVerify(u8 segment_count)
for i, seg in enumerate(segments, start=1):
    SendAndVerify(u8  seg.page)
    SendAndVerify(u16 seg.address)
    SendAndVerify(u16 seg.length)
    SendAndVerify(u8  i)                 # 1-based segment index
    SendData(seg.data)
```

## Warm upgrade (unit running normally, project preserved)

`CDEXferMRC44::UploadWarmFirmwareInternal`. **[code]**

```
# Stage 1: load updater into RAM through the running firmware
Handshake                           (9600)
set timeouts (10 s)
Sequence('*'):
    SendFirmware(mrc88updater.bin)  # 1 segment → $7000
    ← exit: SendAndVerify(0xFF)
EndSync                             # 0xFF echoed, close port

sleep 500 ms

# Stage 2: updater (now running from $7000) receives and flashes the image
Handshake                           (9600, reopen)
set timeouts (90 s: flash erase/program per chunk is slow)
Sequence('#'):
    SendFirmware(mrc88_v227.fdl)    # 18 segments
    ← exit: SendAndVerify(0xFF)
EndSync
```

## Cold upgrade (recovery path, wipes the project)

`CDEXferMRC44::UploadColdFirmwareInternal` + MRC88 overrides. **[code]** unless noted.

Operator step (from the UI text in `ud.exe`): **power off, hold LEVEL RESET, power on while
holding it.** This boots the HC11 into special bootstrap mode (ROM boot loader in silicon). **[code]**

```
# Stage 0: HC11 bootstrap ROM (1200 baud)
open 1200 8N1; assert DTR, assert RTS
write 0xFF                          # bootstrap sync, no echo check
assert RTS; sleep 10 ms
write mrc88bootload.bin payload (302 B) raw
sleep 10 ms; flush
read 302 B                          # ROM echoes each byte; host does not check it

close; sleep 500 ms; open 9600

# Stage 1: boot loader in internal RAM loads the loader into $7000
drop RTS, assert DTR, assert RTS
SendAndVerify(0xFF)                 # boot loader waits for 0xFF and echoes it   [fw]
SendAndVerify(loader payload, block=10)   # 3960 B, every byte echoed          [fw]
# boot loader ends on an inter-byte timeout, then JMP $7000                    [fw]

close; sleep 500 ms; open 9600
drop DTR, drop RTS; flush

# Stage 2: loader at $7000 flashes the image (same framing as warm stage 2)
Handshake
set timeouts (10 s)
Sequence('#'):
    SendFirmware(mrc88_v227.fdl)
    ← exit: SendAndVerify(0xFF)
EndSync
```

What the boot loader does (disassembled from `mrc88bootload.bin`): **[fw]**
`LDS #$01FF`; set `BAUD=$30` (9600 @ 8 MHz); `SCCR2=$0C` (TX+RX on); change `HPRIO` mode
bits to leave bootstrap mode for expanded mode (enables the external bus / `$7000` RAM);
wait for `0xFF`; store each received byte at `$7000+`, echoing it; on timeout, `JMP $7000`.

After a cold upgrade the project has to be transferred again.

## Device side, confirmed from the loader/updater disassembly **[fw]**

Disassembled with GNU binutils `objdump -b binary -m m68hc11` (Homebrew `binutils` 2.47).
`mrc88loader.bin` and `mrc88updater.bin` are near-identical compiled C programs
(variables at `$6200–$63C3`, stack `$61FF`).

- **Byte receive timeout ≈ 0.4 s**: `$73B6` polls SCSR.RDRF up to 25 000 times (2 MHz E clock).
  The host must not stall mid-sequence.
- **Command loop (`$7D0E`)**: waits for a byte; `'#'` → unlock flash, echo `'#'`, receive the
  firmware; `0xFF` or a timeout → send `0xFF` and leave the loop (this is the echo of the
  host's EndSync byte).
- **Segment receiver (`$7D5D`)**: echoes count, page, address hi/lo, length hi/lo and the
  index (checked against a running counter), switches to the page's flash bank (`$7479`),
  then calls the chunk receiver. After the last segment it echoes the closing `0xFF`.
- **Chunk receiver (`$7904`)**: switch on chunk type `0x11` / `0x14` / `0x17`; answers `0x06`
  (ACK) or `0x03` (NAK); CRC routine at `$7E88` uses polynomial `$1021`, matching the host.
- **Flash chip**: the `'#'` handler (`$7543`) sends the JEDEC sequence
  `AA→5555, 55→2AAA, 80→5555, AA→5555, 55→2AAA, 20→5555`, which disables software data
  protection on an **Atmel AT29C-series page-write flash**. It then rewrites one 256-byte
  sector and polls for completion (~10 ms). There is **no chip erase**: sectors are rewritten
  256 bytes at a time, so an interrupted upgrade only damages the sectors in flight. The 8 × 32 KB
  banks match a 256 KB part (AT29C020-class).
- Interrupt vectors in the loader jump to `$8000` (the flashed firmware's entry).

## Main firmware (v2.27) side of a warm upgrade **[fw]**

The firmware relocates the HC11 registers to `$6000` (`INIT=$66`). Cross-bank calls go through
4-byte trampoline entries `(u16 page, u16 address)` invoked as `LDY #entry; JSR $8044`.

- **DTR poll** (page 0 `$DF3A`): if port E bit 5 is clear (DTR asserted), run the handshake
  (`$E302`, same `FF`/`Z`/`A5` exchange as the loader, retried for up to `$14` ticks).
  The normal main loop calls it on every pass (page 2 `$AB2E`), so **no front-panel step should
  be needed**. A second path keeps polling for a 20-tick window while flag `$67E5` is set
  (setter page 2 `$ABBB`, reached from a handler at page 1 `$DB25`). That is probably the
  old manual's "press LEVEL RESET twice", useful as a fallback if `probe` gets no answer.
- **Session dispatcher** (page 2 `$E952`): reads a command; `0xFF` or timeout ends the session
  (echoing `0xFF`). Otherwise `cmd - 0x21` indexes a 14-entry jump table (`'!'`–`'.'`); each
  handler echoes the command byte first.

| Cmd | Handler (page 2) | Meaning |
|---|---|---|
| `!` `"` | `$EB0E`, `$ECA3` | receive icon and project tables; set end-of-session flags 5 / 6 |
| `#` | none | **rejected**: flashing is only possible from the updater/loader |
| `$` | `$F398` | runs a timer-capture routine (0:`$D20A`) and sends its buffer at `$69F2` as id `0x61`; probably IR learning **[inferred]** |
| `%` | `$F6A3` | sends the stored project backup |
| `&` | `$F5C8` | receives the project backup (`0x81`, `0x82`) or clears its lengths (`0x83`, `0x84`) |
| `'` | `$EFFA` | takes a `0x91` or `0x93` packet into a RAM buffer and runs it as a command; probably Dragon's test-a-command **[inferred]** |
| `(` | `$F159` | Who Am I (Dragon's `GetWhoAmISequence` = `'('`) |
| `)` | `$F1EE` | receives the options table (`0xB1`); sets end-of-session flag 7 |
| `*` | `$F26B` | receive the updater; on session end: `SEI`, `JSR $81C9`, **`JMP $7000`** |
| `+` | `$F458` | sends the project and backup checksums |
| `,` | `$F4FB`+`$F57F` | runs a control-protocol message (`,` is also sent by MRC44 `SyncWithDevice`) |
| `.` | `$F3F1` | waits on another device (1:`$EBE3`) and sends its answer from `$69F2` as id `0x61`; which device isn't traced |

So in the warm flow, the `0xFF` that closes the `'*'` sequence makes the firmware echo it and
jump into the updater. The host's EndSync `0xFF` is then answered by the updater's handshake,
which also starts with `0xFF`, so the echo check passes.

## Reading the program flash back **[fw]**

**No v2.27 session command can do it.** Every reply goes through one routine (0:`$E694`), which
takes an address and a length. Its eight callers in the session handlers all pass a fixed address
in RAM or in the project-storage window (`$0100`-`$6000`); none takes one from the host, and none
reaches `$8000`-`$FFFF`. The two callers on page 1 (`$D64F`, `$D74F`) are not session commands.
The checksums (`+`) cover the project and its backup, not the firmware.

**A program loaded into RAM can.** `python3 -m mrc88 verify` does this with our own 234-byte
program (`tools/hc11/flash_reader.s`, which documents its protocol). It has run in an emulator
against v2.27's own code (`tests/hc11.py`) and once on a real v2.27 unit: all 210,214 bytes of the
image matched, and the unit restarted by itself, answered again within about a minute, and
reported the same project checksums **[unit]**. It relies on the `'*'` command,
which is how Dragon starts the updater, but nothing in it is specific to the updater:

- It copies each segment to the address the host sends, unchecked (area `$0C`, 2:`$B213`), then
  jumps to `$7000`.
- **`'*'` itself writes to project storage.** Before and after storing data, for RAM addresses too,
  the firmware unlocks and relocks that chip (2:`$BC87`, 2:`$BBB6`) by rewriting its first 256-byte
  sector, `$0100`-`$01FF` in storage bank 0, with the contents it just read. The project tables
  start at `$0180`, so losing power at that moment could damage the project. Dragon's warm upgrade
  does the same.
- The updater picks a flash bank by writing its number to the low three bits of the latch at
  `$0000` (updater `$7480`), then uses `$8000`-`$FFFF`. The reader does the same and only reads.
- The updater finishes by selecting bank 3 and jumping to `$8000` (`$705E`), which restarts the
  firmware. The reader ends the same way.
- The updater unlocks flash writes only when it gets `'#'` (`$754A`) and turns the write protection
  back on at the end (`$74AD`, `AA`/`55`/`A0`). So between upgrades a stray write should not change
  the program flash; that relies on the chip being an AT29C type **[inferred]**.

**Why it is worth having:** after writing a 256-byte sector, the updater compares only the
sector's last byte (`$752C`, `$7805`-`$782C`). A good transfer CRC and a finished upgrade don't
prove that every byte in flash is right. Also, an `.fdl` doesn't cover every address, and the
updater keeps what was in the gaps, so `verify` compares the image's segments, not whole
banks.

## Open questions (resolve with a serial capture or a test on real hardware)

1. DTR → port E bit 5 and RTS → port E bit 3 is inferred from the code plus the usual
   MAX232-style inversion. The schematic, or a probe with the cable, would confirm it.
2. What triggers the page 1 `$DB25` handler that opens the `$67E5` listen window (probably the
   LEVEL RESET double press).
3. Exact meaning of `COSSerial::SetCommTimeouts(total, interval, …)` arguments. The host's
   read timeouts matter mainly during flash programming (90 s window).
4. Device response timing between segments (any status byte beyond the per-chunk ACK).
