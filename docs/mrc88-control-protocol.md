# MRC88 RS-232 control protocol

The text protocol that automation systems (AMX, Crestron, Home Assistant and so on) use on the
MRC88's rear **COM PORT**: switch zones, select sources, set volume and tone, read state back,
and get state changes reported without asking. This is separate from the programming protocol in
[mrc88-firmware-protocol.md](mrc88-firmware-protocol.md), which runs on the front ports.

Traced in the v2.27 firmware's HC11 disassembly and checked against Xantech's MRC88
installation manual (2003, "Section 9: Appendix, RS232 Control"). Part of it has
been tried on a real v2.27 unit: see [Seen on a real unit](#seen-on-a-real-unit). Addresses are `bank:address`, where bank N is the 32 KB flash page mapped at
`$8000`.

Confidence markers: **[fw]** = read from HC11 machine code, **[manual]** = stated in Xantech's
installation manual, **[unit]** = seen on a real unit, **[inferred]** = deduced, not yet observed on
the wire.

## Port and settings

- **Which port.** The rear COM PORT (DB9) **[manual]**. It is wired so a PC connects with a
  straight-through cable, no null modem: pin 2 Tx, 3 Rx, 4 DTR, 5 GND, 6 DSR, 7 RTS **[manual]**.
  In the firmware it is the second of three 16550-style UARTs (UART1, registers `$0028-$002F`;
  table at 7:`$F332`) **[fw]**; that UART1 is the rear COM PORT, and UART0 the EXPANSION port,
  is **[inferred]** from how the ports are mapped in standalone and linked units (6:`$B87D`).
  The project's primary port is the rear COM PORT: setting its driver to 1 made that connector
  answer **[unit]**.
- **It must be enabled in the project.** Each port runs one driver, chosen by a byte in the
  project's Options table (`+0x6F` for the primary port, `+0x76` for the secondary; see
  `OPT_PORT` in `mrc88/build.py`) **[fw]** (6:`$A932`):

  | Driver byte | Dragon `DriverType` | What the port does |
  |---|---|---|
  | 0 | 0 | nothing: received bytes are discarded (6:`$B52D`) **[fw]** |
  | 1 | 1 | **this protocol** (7:`$AA2F`) **[fw]** |
  | 2 | 2 | Xantech dual tuner (7:`$EAE9`) **[inferred]** |
  | 3 | 6 | Xantech music server, the `#M8#@Z01@$STATUS$…~` strings at 6:`$C853` **[inferred]** |
  | 4-7 | 7, DeviceID 1-4 | Sonance iPort / XIS100 docks 1-4 (bank 4, strings at 4:`$CCE1`) **[fw]** |

  That `DriverType` 1 is Dragon's "Process RS232 Input" checkbox, on by default per the manual,
  is **[inferred]**. Projects seen so far, including a real unit's, had driver 0 on both
  ports, so the protocol is off until the project is changed and uploaded: set
  `primary = "control"` under `[ports]` in `project.toml` ([project-format.md](project-format.md)).
- **Serial settings** come from the project too (Options `+0x6B` onwards): baud index 0-9 selects
  UART divisor 1047, 385, 96, 48, 24, 12, 6, 3, 2 or 1 (7:`$A42A`) **[fw]**, which with a
  1.8432 MHz UART clock is 110 to 115,200 baud, index 5 = **9600** **[inferred]**. Parity 0 even,
  1 odd, 2 none; data bits index 0-3 = 5-8; stop bits 0 = 1, else 2 **[fw]** (7:`$A4EF`,
  `$A53C`, `$A599`). Every project seen uses `5 3 2 0`: 9600 8N1. No flow control **[fw]**.
- The front programming ports are a different UART (the HC11's own SCI), so control traffic and
  Dragon traffic never mix **[fw]**.

## Framing

- A **command** starts with `!`, a **query** with `?`, and both end with `+` **[manual]** **[fw]**.
  Bytes before the `!` or `?` are skipped, so a CR or LF after the `+` does no harm **[fw]**
  (7:`$A940`).
- `<! or ?>[zone]<two-letter mnemonic>[number]['X' number]+` **[fw]** (7:`$AD55`):
  - numbers are plain decimal digits: no sign, no spaces (7:`$B552`);
  - the mnemonic is case-insensitive (7:`$B0FA`);
  - zones are 1-8, or 1-16 on two linked units. Zone 0 and a missing zone are errors, except for
    the system mnemonics below, which take no zone (7:`$AF2B`).
- The `+` is required. A message that ends in CR without `+` is framed but answered `ERROR`
  (7:`$AF1E`) **[fw]**.
- The receive buffer is 100 bytes; a partial message is dropped after 6 ticks, 2.6-3.1 s
  (7:`$A9FE`) **[fw]**. Several messages in one write are handled in turn, each with its own
  reply (7:`$AB73`) **[fw]**.
- **Timing.** The firmware's clock tick is 524 ms: the real-time interrupt runs at its fastest
  rate, every 4.096 ms with the 2 MHz E clock (PACTL cleared at 7:`$817B`), and the tick
  counter `$66DF` advances every 128 interrupts (7:`$80FD`) **[fw]**.
- A command's value is kept as one byte, so `!1VO261+` acts as `!1VO5+` (7:`$AE59`) **[fw]**.

## Replies

- Command accepted: `OK` then CR. Not understood (syntax, range, unknown mnemonic): `ERROR` then
  CR **[manual]** **[fw]** (7:`$B4D4`). The reply is sent before the command runs, so `OK` means
  accepted, not done. Replies don't say which command they answer: send one at a time.
- Query: the query echoed with its value, then CR: `?5SS+` → `?5SS3+` **[manual]** **[fw]**
  (7:`$AB8C`).
- Zone status: `?1ZS+` and `?1ZD+` answer with a `#` line holding the whole zone **[fw]**
  (7:`$BE5F`):

  ```
  #1ZS PR1 SS3 VO20 MU0 TR7 BS7 BA32 LS0 PS0+
  ```

  The tag is `ZS` for both. `ZS` also queues the zone's source text lines (`ZM`) afterwards.
- For a zone on a linked second unit that doesn't answer, the value is `XXXXX` (7:`$B4AD`)
  **[fw]**.

## Commands and queries

Mnemonics are from the table at 7:`$F3B4` and argument checks at 7:`$ADE7`-`$B0F7` **[fw]**;
the meanings of the first group are in the manual, the rest are **[inferred]** from the code.

| Command | Query | Argument | Meaning |
|---|---|---|---|
| `!zPRn+` | `?zPR+` | 0 off, 1 on | zone power **[manual]** |
| `!zPT+` | | | power toggle **[manual]** |
| `!AO+` | | | all zones off **[manual]** |
| `!zSSn+` | `?zSS+` | 1-8 | source **[manual]** |
| `!zVOn+` | `?zVO+` | 0-38 | volume; 0 = −78.75 dB, 38 = 0 dB **[manual]**. The query returns the same 0-38 step: every path into the zone's volume (`$7D43`) ends in the setter 5:`$C982`, which caps it at 38 (5:`$DA80`); the internal 0-63 level exists only in the saved copy **[fw]** |
| `!zVI+`, `!zVD+` | | | volume up, down **[manual]** |
| `!zMUn+` | `?zMU+` | 0, 1 | mute off, on **[manual]** |
| `!zMT+` | | | mute toggle **[manual]** |
| `!zTRn+` | `?zTR+` | 0-14, 7 flat | treble **[manual]** |
| `!zTI+`, `!zTD+` | | | treble up, down **[manual]** |
| `!zBSn+` | `?zBS+` | 0-14, 7 flat | bass **[manual]** |
| `!zBI+`, `!zBD+` | | | bass up, down **[manual]** |
| `!zBAn+` | `?zBA+` | 0-63 | balance. 31 and 32 are both centre: 31 is stored as "no offset, left side" and 32 as "no offset", and each reads back as sent (7:`$B079`, `$C256`). The reset default reads back as 32 (5:`$A90A`) **[fw]**. 0 is full left, 63 full right **[inferred]** |
| `!zBL+`, `!zBR+` | | | balance left, right **[manual]** |
| `!nMC+` | | macro 0-127 | run RS-232 macro n from the project **[manual]** (7:`$B641`) |
| `!zMKkXc+` | | keypad k 0-3, key c | press key c on keypad k of zone z **[manual]** (7:`$B6AD`); key numbers are in the manual's keypad table (3-10 sources, 13 power, 15 mute) |
| | `?zZS+`, `?zZD+` | | whole-zone status line, above **[fw]** |
| | `?zZM+` | | the zone's source text lines, `#zZM S<src> LT<n> "text"+` (music server, iPod dock metadata) **[inferred]** |
| `!ZAn+` | `?ZA+` | 0, 1 | **activity reports** off, on (below) **[fw]** (7:`$E792`) |
| `!ZPn+` | `?ZP+` | 0-60 s, 0 off | **periodic status** every n seconds (below) **[fw]** (7:`$E741`) |
| `!zVZn+`, `!zVX+`, `!zVY+` | `?zVZ+` | 0-38 | a second volume: set, up, down **[inferred]** |
| `!zMZn+`, `!zMX+` | `?zMZ+` | 0, 1 | a second mute: set, toggle **[inferred]** |

Also in the table:

| Mnemonic | What it is |
|---|---|
| `!ZIn+`, `?ZI+` | zone audio inputs on or off (Options byte 0, bit 4) **[fw]** |
| `?nVS+` | video sense on source n: 1 when the source's video is present **[fw]** |
| `!VE+` | turn on video-sense reporting for all 8 sources; `?VE+` returns nothing meaningful **[fw]** |
| `?RB+` | the LEVEL RESET button is held (port E bit 4) **[fw]** |
| `?nCS+` | control sense input n **[inferred]** |
| `?RF+` | the front/rear switch for source 8 (port E bit 2) **[inferred]** |
| `?EA+` | the expansion cable is attached (DSR on the expansion UART) **[inferred]** |
| `?WP+` | a flash write-protect test **[inferred]** |
| `?EQ+` | a raw dump from the expansion UART; it can hold the parser for about 10 s, so don't use it **[fw]** |
| `X1`-`X4` | always `ERROR` **[fw]** |

In the status line, `PS1` means a page (announcement) is running and includes this zone **[fw]**;
`LS1` most likely means the zone is linked to others **[inferred]**. Treble and bass reset to 7
**[fw]**.

## Unsolicited status

The manual doesn't mention it, but v2.27 can report changes without being asked **[fw]**
(7:`$E810`, run from bank 5's scheduler):

- **`!ZA1+`**: every zone state change marks the zone (7:`$E281`, called from bank 5's state
  setters), and 0.5-1.05 s after its last change the zone's status line is sent, the same `#zZS …+`
  line `?zZD+` returns. Since the setters are shared, this covers keypads, IR, RS-232 and macros
  alike **[inferred]**.
- **`!ZPn+`**: the status lines of all 8 zones every n × 1.05 s (the firmware counts 2n ticks).
  `!ZP30+` is about every 31 s.
- Lines go to every port running driver 1 (6:`$B8E3`).
- Both are off at power-up (5:`$A8AD`) and are not stored in the project, so a controller has to
  send them again after every restart or reconnect.
- On two linked units, the second labels its own zones 9-16 and sends their lines over the
  expansion link (1:`$D521`), and the first passes `ZA`/`ZP` on to it (1:`$D585`) **[fw]**.
  Whether the first then repeats those lines on its own COM PORT was not traced.

## Seen on a real unit

One MRC88 on firmware 2.27, through the rear COM PORT at 9600 8N1 with a straight-through cable.
All of this is **[unit]**:

- With driver 0 the port answered nothing. After an upload whose only table change was Options
  byte `0x6F`, 0 to 1, it answered.
- `?ZA+`, `?zPR+`, `?zZS+` and `?zZD+` answered in the formats above, and `?zZS+` was followed by
  the zone's `ZM` line. `ZA` read 0 after the upload.
- `!zPRn+`, `!zVOn+`, `!zMUn+`, `!zSSn+`, `!AO+`, `!ZA1+` and `!ZP60+` were answered `OK`, and the status lines
  showed each zone change. Music played in all five zones that were on.
- After power on, a source change or unmute, the volume fades in from 0: status lines read soon after
  gave values such as 0, 2 or 3, and a later one the volume from before. A controller that steps the
  volume from what it last read has to allow for this.
- A status query took about 130 ms, `!zSSn+` 0.3-0.5 s to answer `OK`, and `!AO+` 1.4 s.
- After `!ZA1+`, status lines came unasked following changes made over RS-232. After `!ZP60+`, a set
  for all 8 zones came at once, then further sets.
- A volume and power change made at a keypad showed in the next `?zZD+`. Reports were off at the
  time, so an unasked report of a keypad change is still unobserved.

## AMX discovery

`AMX` followed by CR, with no `!` or `?` in the buffer, gets the AMX device-discovery reply
`AMXB<-SDKClass=Controller><-UUID=XANTECH` followed by the model and version, probably
`MRC88 02.27>` (7:`$B7C8`, `$B7F3`) **[fw]**/**[inferred]**. The unit never sends it unasked.

## Using it from a controller

1. Turn the protocol on for the COM PORT (`[ports] primary = "control"`) and upload the project.
2. Connect at 9600 8N1 (or the project's setting), straight-through cable.
3. Send `!ZA1+`, and optionally `!ZP30+` as a periodic resync.
4. Read the current state with `?zZD+` for zones 1-8.
5. Read the reply stream line by line on CR. Lines starting `#` are zone snapshots and can arrive
   at any time; `OK`/`ERROR` and `?` lines answer the last thing sent.

Readable: power, source, volume, mute, treble, bass and balance per zone. Not readable: zone and
source names, or the project.

`mrc88 remote` does this, and serves a phone page on top ([remote.md](remote.md)).

## Over the front programming port

The programming session can carry the same messages, so a computer on the front USB or DB9 port
can send them too **[fw]** (session command `,`, 2:`$F4FB`). In terms of `mrc88/host.py`:

1. Open a session as for any other command, then `send_verify(ord(","))`.
2. `send_verify(0xE1)`, then `send_data(b"!1PR1+")`: the unit receives it with the same chunk
   routine as a table (0:`$E3E0`) and runs it through the parser.
3. Write `0xFF`; the unit answers `0xFF` once the command has run.
4. `receive_sequence(0xE2)`, then `receive_data()`: the reply (2:`$F57F`).
5. Read the final `0xFF` without echoing it, then `end_sync()`.

The reply is written over the command and isn't terminated, so `!1PR1+` comes back as
`OK\rR1+`: keep everything up to the first CR. Steps 3 and 5 worked on a
real unit with `?1VO+` and `?1ZS+`. What follows the CR there is left over from an earlier reply
and ends in a 0 byte **[unit]**. Every programming session seen on a real unit stopped the audio until it ended,
so this suits a test or an occasional command, not an automation system; use the COM PORT
for that.

Dragon never sends `,` **[code]**: its `CDEPrjEmulationMrc88` only builds message strings
(`PREFIX` `!`, `SUFFIX` `+`) for keypad emulation, so there is no host exchange to copy.

`mrc88 control` sends messages this way and prints each reply up to its CR
(`Mrc88Host.control`; the simulator models the parser for the zone settings above):

```sh
python3 -m mrc88 control --dry-run '!1VO20+' '?1VO+' '?1ZS+'
```

## Open questions

Each needs a unit:

1. **Driver 1 is "Process RS232 Input".** The driver and the port are confirmed on a unit; the
   checkbox's name is not.
2. **The volume query on the other audio chip.** The step-to-level table used here
   (5:`$FB8B`) is for the audio chip found at boot when `$66E7` is 1 (7:`$981B`); the other
   chip's table wasn't found. The query returns the 0-38 step either way.
3. **Balance direction**: which end is left.
4. **What `LS`, `RF`, `WP` and `EA` mean** on a real unit.
5. **Zones 9-16**: whether the first of two linked units repeats them on its COM PORT.
