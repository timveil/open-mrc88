# Editable project format

`python3 -m mrc88 export` writes a Dragon project's editable settings as `project.toml`, with
the source icons as PNG files beside it. You edit those, then `apply` writes them back into
the `.ddp`, or `upload` applies them and sends the result to the unit:

```sh
python3 -m mrc88 export MyProject.ddp --out my-project
# edit my-project/project.toml and my-project/icons/*.png
python3 -m mrc88 apply my-project/project.toml --out MyProject-new.ddp
python3 -m mrc88 upload my-project/project.toml --port /dev/cu.usbserial-XXXX
```

The `.ddp` the TOML names as `base` stays the source of truth. `apply` sets only the values
the TOML lists and keeps everything else as Dragon wrote it, so the result still opens in
Dragon. The backup copy `upload` stores in the unit keeps working too: `backup` reads it back
and Dragon can open it. Neither command ever overwrites a file.

## What it covers

```toml
base = "../MyProject.ddp"   # relative to this file

links = [
    { zones = [4, 6], type = "static" },
]

[ports]
primary = "control"
secondary = "off"

[zones.4]
name = "Zone 4"
preamp = "variable"
ir_loopback = false

[icons.26]
image = "icons/26.png"  # source button key 3

[commands]
"toggle-mute" = { kind = "amp", name = "Toggle Mute", amp = 16, route = "current zone", outputs = [1] }
"sony-dvd/power" = { kind = "ir", name = "POWER", device = "SONY DVD", codes = 1, route = "current source" }
"dvd-power-x2" = { like = "sony-dvd/power", repeat = 2 }

[buttons]
# page 2: zone 1 home page
37 = { press = ["pwr-on", "select-source-4", "dvd-power-x2"], hold = [] }  # SOURCE 4
# page 7: zone 1, SOURCE 1 page
58 = { press = ["toggle-pwr"], hold = ["pwr-off-all-zones"] }  # POWER
```

- **`links`**: the complete list of zone links. Linked zones share power and source, and each
  keeps its own volume and mute. `type` is `"dynamic"` or `"static"`, the same as Dragon's
  zone linking. Remove an entry to unlink the zones. Leave out `links` entirely to keep the
  base project's links.
- **`[ports]`**: what each RS-232 port does with what it receives. `"control"` answers the
  text protocol automation systems use ([mrc88-control-protocol.md](mrc88-control-protocol.md));
  `"off"` ignores it. `primary` is the rear COM PORT **[unit]**. Ports set to
  `"dual tuner"`, `"music server"` or `"ipod dock"`, ports that drive an RS-232 router, and
  unknown types (`"type N"`) are shown but can't be changed here: they need settings this
  format doesn't edit.
- **`[zones.N]`**:
  - `name`: shown only in Dragon.
  - `preamp`: the zone's pre-amp out volume, `"variable"`, `"fixed"` or `"subzone"`.
  - `ir_loopback`: true or false.
- **`[icons.ID]`**: a source icon, by the ID of its icon view in the project. The comment says
  which source button keys show it. `image` is a 31 x 9 PNG, 8-bit RGB or RGBA; a pixel is lit
  where it is black. One icon is often shared by every zone's source button.

Any key not listed above, or a zone or icon the base project doesn't have, is an error, and
nothing is written.

- **`[commands]`**: every distinct command the buttons use, once, named from its Dragon
  name (and device, for anything not Xantech's). Names that would clash get `-2`, `-3`: two
  commands look alike when they differ only in something the TOML doesn't show, such as
  Dragon's event input mapping. The names come from the base `.ddp`, so they stay the same
  until the base changes.
  - Editable: `name`, `params` (same count), `route` (`none`, `zone`, `source`,
    `current zone`, `current source`, `serial port`, `ir`, `rf`), `outputs`, `port` (the
    RS-232 system port of a serial route), `repeat` (0-30) and `delay_ms` (delays only).
  - Shown but fixed: `kind`, `amp` (the amp command code), `device`, `codes` (the number of
    IR codes), `page` (a Go to Page target) and `conditions` (routing conditions). Changing
    one is an error.
  - Editing a command changes it on every button that uses it. For one button only, add a
    new command with `like = "NAME"` and the fields to change: it copies the base project's
    command, so everything not shown comes along unchanged.
- **`[buttons]`**: one line per keypad button, by its ID, listed under the first page that
  shows it. `press` and `hold` are command names in the order they run. A hold needs a
  press. Leave a button out, or leave out `press` or `hold`, to keep it as it is.
  - The comment names the physical button **[inferred]** from where Dragon draws it and the
    commands Dragon gives it by default: key 13 POWER, 3-10 SOURCE 1-8, 1-2 VOL +/-, 11-12
    CH +/-, 14 STATUS, 15 MUTE, 16 PAUSE, 17 STOP, 18 FF, 19 REW, 20 SELECT/PLAY.
  - A new press or hold is written the way the base file's Dragon version writes one:
    `Key="1"` and `"2"` (2.3.32), `"0"` (2.3.15) or none (older) **[inferred]** from the
    sample files. The builder ignores the attribute; it takes the first macro as the press
    and the second as the hold **[code]**.

Coming later (#9): adding or removing pages and buttons.

## In the browser

`python3 -m mrc88 ui my-project/project.toml` opens the project in your browser to view and
edit:

- **Keypad:** pick a zone and one of its pages, and see the keypad with each key marked as
  programmed, empty or not on that page. A source page also shows its zone home page's source
  keys, the way the keypad does. Select a key to edit its press and hold lists: add commands
  by name, reorder them, or remove them.
- **Commands:** every command, with how many buttons use it. Edit a command's name, route,
  outputs, params and repeat (and delay or serial port, where it has one). **Copy** makes a
  `like` copy to use on some buttons only; a copy no button uses can be deleted.
- **Zones and links:** zone names, preamp and IR loopback, and the zone links.
- **Icons:** every source picture, in source order, with the source buttons that show it.
  Draw on the 31 x 9 grid by clicking or dragging; Clear, Invert, and Undo changes to this
  icon help. Saving writes the icon's PNG (black where lit, white elsewhere) and lists it in
  `project.toml`. An icon whose pixels did not change keeps its PNG as it was.

The page shows the TOML's edits on top of the base project, and lists what they change.
**Save** sends the page's settings back. They pass the same checks as `apply`, and an error
shows on the page with nothing written. Then `project.toml` is rewritten in the layout
`export` uses, so comments you added by hand are not kept. Save refuses when the file changed
on disk since the page read it, so an edit made in a text editor meanwhile is never lost;
**Revert** reads the file again. Everything is checked before anything is written, and each
file is replaced whole, keeping its permissions. Icons are written only inside the
project's folder.

**Upload** sends the saved `project.toml` to the unit, the same way the `upload` command does.
It needs a unit to send to, given when the page starts: `ui ... --port /dev/cu.usbserial-XXXX`,
or `ui ... --dry-run` to send to a simulated MRC88. Without either, the button stays off. It is
also off while there are unsaved edits, since it sends the file as saved, and it refuses when
the file changed on disk since the page read it. After you confirm, the project is compiled
first; if it cannot be built, nothing is sent and the page says why. Then the page shows the
upload's log as it runs, and whether the unit's checksums match the compiled project. One
upload runs at a time.

The server listens only on 127.0.0.1. It refuses requests addressed to any other host name,
and it serves project data only with the random token in the address it prints, so other web
pages open in the same browser cannot read your project. Stop it with Ctrl-C.

## How it is checked

- **Dragon's enum values.** The names map to the numbers in Dragon's own enums
  (Marshal.dll) **[code]**:
  - preamp: variable 0, fixed 1, subzone 2 (`evPreampVol_*`);
  - links: dynamic 1, static 2 (`evLinkDynamic`, `evLinkStatic`); 0 unlinks.
  - ports: the `DriverType` of `Options/Rs232Options/PrimaryRs232Port` or
    `SecondaryRs232Port`: off 0, control 1, dual tuner 2, music server 6, iPod dock 7.
    `GetFirmwareDriverId` gives the firmware's driver byte (Options `+0x6F` and `+0x76`)
    **[code]**, and the firmware parses commands only under driver 1 **[fw]**.
- **Writing the file back.** `ddp.write_ddp` lays the XML out the way Dragon's MSXML does:
  - each element that uses the `dt` namespace declares it;
  - empty elements end in `/>`;
  - lines end in CRLF;
  - base64 is wrapped at 72 characters.

  Rewriting an unchanged project gives back the same bytes. That was checked on the two
  Xantech samples and five projects Dragon saved in the harness, in formats 2 and 4.
  A `.ddp` with the same content in another layout (one `dt` declaration on the root, ` />`, bare
  LF line ends), as one read back from a real unit had **[unit]**, is accepted and comes out in
  Dragon's layout **[code]**. One holding something a rewrite would lose, such as an XML comment or
  a document type, is refused **[code]**.
- **Dragon reads what `apply` writes.** One test edited the Xantech sample with all of the
  above at once: a static and a dynamic link, a fixed preamp, IR loopback, a zone name and
  a new icon. Dragon (in the harness) opened the result and compiled all 18 tables. They
  match `mrc88/build.py` byte for byte, and the Options and icon tables changed exactly where
  the edits say.
- **Dragon reads edited buttons.** A second test edited a project Dragon 2.3.32 saved:
  commands copied with `like` (rerouted to one zone, repeated, a new source number), edited
  shared commands (a delay, a zone output), reordered, emptied and newly filled presses, and
  new holds. A third added holds to the 2.3.15 sample. Dragon compiled both, and all 18 tables
  match `mrc88/build.py`. Only the command, macro, GTL, page, RC68 and Tier2 tables changed
  from the unedited projects.
- **Dragon reads an edited port.** A real unit's project with `primary = "control"`: Dragon
  compiled it, all 18 tables match `mrc88/build.py`, and the only difference from the unedited
  project is Options byte `0x6F`, 0 to 1. The same one-byte change, uploaded to a real unit,
  turned its rear COM PORT on **[unit]**.
