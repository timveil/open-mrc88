# MRC88 connectors and keypads

Simplified diagrams of the MRC88's connectors, drawn for this project from the panel
descriptions in the MRC88 Quick Start that ships with Dragon (`Help/MRC88 Quick Start.pdf`,
items 1-34). They show what each connector is and roughly where it sits, not its exact
position. To change them, edit `tools/panels.py` and run `python3 tools/panels.py docs/images`.

## Front, behind the access door

![MRC88 front panel connectors](images/mrc88-front.svg)

- **RS-232 COM** (DB9) and **USB COM**: programming ports, the ones this tool and Dragon use.
- **STATUS A** and **STATUS B**: light while each programming port transfers.
- **LEVEL RESET**: pressed twice within a second, it restores the factory audio settings
  (Z-Adjust maximum volumes, trim, tone and balance) for every zone. It doesn't touch the
  project.
- **PROTECT**: on keeps the program in memory safe; off is programming mode, per the manual.
- **IR LEARNING**: the eye Dragon uses to learn IR codes.
- **SOURCE 8 IN**: a front input for source 8.
- **Front / Rear** switch: on Front, SOURCE 8 IN replaces source 8's rear jacks.

## Rear

![MRC88 rear panel connectors](images/mrc88-rear.svg)

- **Sources 1-8**:
  - **IN**: stereo audio and composite video inputs.
  - **OUT**: a passive loop-through of the same input.
  - **SENSE**: takes a Xantech sensor module.
- **Zones 1-8**:
  - **PREAMP OUT**: line-level zone audio for an external amplifier. Every zone has one.
  - **STATUS**: +12 V while the zone is on, for a relay or an amplifier's trigger input.
  - **ZONE IR**: repeats IR received in that zone.
  - **KEYPAD**: the RJ-45 for the zone's keypad (power, RS-485 data and IR).
  - **SPEAKER**: only zones 1-6 have an amplifier, 35 W per channel into 4-8 Ω. Zones 7
    and 8 need an external amplifier on their preamp outputs.
  - **REMOTE AMP** (CO1, CO2), zones 7 and 8: switch Xantech's PA435X and PA4100X
    amplifiers.
  - **VIDEO OUT**: the selected source's video.
- **IR EMITTERS 1-8**: steered to the source each zone selects.
- **COMMON EMITTER**: gets IR from every zone.
- **CONTROL OUT**: +12 V while any zone is on.
- **ZONE AUDIO IN 1-8**: per-zone inputs that replace source 1 for that zone.
- **COM PORT** (DB9): RS-232 control from a PC or automation system; it also sends strings to
  other devices.
- **EXPANSION PORT** (DB15): links two MRC88s into 8 sources and 16 zones.

## Keypad, front

Drawn the same way from the Quick Start's keypad descriptions (Figure 28, items 1-14).

![MRC88 keypad front](images/keypad-front.svg)

- **POWER**: turns the zone on and off.
- **STATUS LED**: off when the zone is off, steady green when on, slow green blink when
  muted, fast red blink for IR in or out, fast amber blink when the system is busy.
- **LCD**: the source icons (the ones `project.toml` edits), the volume bar and zone status.
  The buttons above and below it select sources 1-4 and 5-8.
- **VOL +/−** and **STATUS**: fixed functions; STATUS also opens zone linking and the tone
  and balance settings.
- **MUTE**, **CH +/−** and the transport buttons: send whatever the project programs on them.
- **IR SENSOR**: takes remote-control IR for the zone.

## Keypad, rear

From Figure 29, items 15-24.

![MRC88 keypad rear](images/keypad-rear.svg)

- **CONTROLLER**: the RJ-45 cable from the MRC88's zone KEYPAD jack. A keypad cabled into
  EXPANSION instead of CONTROLLER isn't properly connected.
- **EXPANSION**: to a second keypad in the same zone (up to four per zone).
- **KEYPAD ADDRESS** (two jumpers): each keypad in a zone needs its own address.
- **ZONE TERMINATION** (jumper): leave it on with one keypad in the zone; with several,
  only the last keypad in the chain keeps it.
- **SENSOR ENABLE** (jumper): remove it when an external IR receiver is used instead of the
  keypad's own.
- **EXTERNAL IR** (+12V, GND, STATUS, IR IN): for a WaterPad or a separate IR receiver.
- **IR IN-ZONE** (IR OUT, GND): a local emitter for equipment in the room.
- **IR SENSITIVITY** and **LCD BACKLIGHT**: trimmers; turn counter-clockwise to reduce.

## Keypad firmware

- **Versions.** `whoami` lists each keypad's firmware version. A keypad sends it as two BCD
  bytes, which the MRC88 converts and stores for who-am-I (page 0, `$C498`) **[fw]**. One
  real unit has keypads at v2.25 and v2.28.
- **The chip.** On a v2.28 keypad board, the part under the factory label "M88KP_V2.28" is a
  Samsung S3P80F9 (marked S3P80F9XZZ-SOB9, date code 0612; read from the board and Samsung's
  datasheet). It is a complete 8-bit microcontroller with its 32 KB program memory built in,
  the one-time-programmable version of the mask-ROM S3C80F9, in a 32-pin SOP. The firmware
  is in that chip and cannot be erased or rewritten. Moving a keypad to another version
  means fitting a newly programmed chip or swapping the keypad. The board also carries a
  Winbond W2465AJ-12 SRAM, an 8 MHz crystal, an RS-485 transceiver and a 2 x 10 header that
  is likely for factory use. Whether Xantech set the chip's read protection, which decides
  whether its program can be copied, is not known.
- **No update path.** Dragon ships no firmware for these keypads and has no function to load
  any **[code]**, and Xantech's firmware page lists none. The MRC88's own firmware reads a
  keypad's version but was not found sending firmware to keypads **[fw]**. With the firmware
  in one-time-programmable memory, keypads are fixed at the version they were built with,
  and the two versions are most likely two production runs **[inferred]**.
- **Mixed versions.** The MRC88 v2.27 firmware compares a device's stored version with 2.27
  (`$C4F1`) and flags older devices per zone. Standard keypads' versions are stored in an
  order that never passes that test, so only raw-version devices (type 6, SPLCD-style) can be
  flagged **[fw]**. The controller therefore treats v2.25 and v2.28 keypads alike, as far as
  traced; what changed inside the keypads between versions is not documented **[inferred]**.
  The v2.25 keypads on the real unit work normally, so they are left as they are.
