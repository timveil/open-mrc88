# Phone remote

`mrc88 remote` serves a page for controlling every zone from a phone: power, source, volume, tone
and mute, plus all off. It talks to the MRC88's rear **COM PORT** with the
[control protocol](mrc88-control-protocol.md), so it runs on a small computer wired to that
port, and phones reach it over the home network. Changes made at a keypad show up on the
page within a few seconds.

Tried on one real unit (firmware 2.27): volume worked in five zones, power in four and mute in one.
Source changes and all off worked too. The unit sent activity reports after changes made
from the page **[unit]**; one after a keypad change is **[fw]** but unobserved. A resync every minute
(`!ZP60+`) catches anything they miss.

## What you need

- An always-on computer near the MRC88: a Raspberry Pi 4 or 5 (2 GB is plenty) with its
  power supply, a case and a 32 GB microSD card, or any Mac or Linux machine. Python 3.11 or
  later; nothing else to install.
- A USB-to-RS232 adapter with an FTDI chip. It shows up as `/dev/ttyUSB0` on Linux.
- A straight-through DB9 male-to-female cable from the adapter to the rear COM PORT, not a
  null-modem cable.
- Optional: a USB A-to-B cable from the same computer to the front USB port, so it can also
  run `backup` and `upload`.

## Set up the MRC88

The COM PORT ignores everything until the project turns the protocol on. In `project.toml`:

```toml
[ports]
primary = "control"
```

then `apply` and `upload` as usual. Check it from the computer before going further:

```sh
python3 -m mrc88 remote --port /dev/ttyUSB0 -v
```

It turns on activity reports, reads all 8 zones and prints the page's address. "The unit
didn't answer" means the protocol is still off, or the cable or port is wrong.

## Name the zones and sources

The unit doesn't report names, so give them in a `remote.toml` and pass it with `--names`:

```toml
[zones]      # only these zones are shown
1 = "Kitchen"
2 = "Family room"
5 = "Deck"

[sources]    # only these appear in the source list
1 = "Sonos"
2 = "TV"
4 = "Radio"
```

Leave out a table to show all 8 as "Zone N" or "Source N".

To show the sources with the icons the keypads use, add `--project` with the unit's `.ddp`
(`backup` downloads it) or `project.toml`. Icons come from the zones' home pages, where the
source buttons are **[code]**. A source whose icon is blank or can't be read shows its name. Without a
`[sources]` table, sources with a blank icon are left out, unless they are all blank.

## Run it on a Raspberry Pi

1. Write Raspberry Pi OS Lite to the card with Raspberry Pi Imager. In its settings, set the
   host name (say `mrc88`), a user, your Wi-Fi, and turn on SSH.
2. Log in with `ssh mrc88.local`, then `git clone` this repository into your home folder.
3. Find the adapter's stable name, which doesn't change when other USB devices are
   plugged in: `ls /dev/serial/by-id/`.
4. Run it once by hand (step above), then save this as `/etc/systemd/system/mrc88-remote.service`,
   with your user name and paths:

   ```ini
   [Unit]
   Description=MRC88 phone remote
   After=network-online.target
   Wants=network-online.target

   [Service]
   User=pi
   WorkingDirectory=/home/pi/open-mrc88
   ExecStart=/usr/bin/python3 -m mrc88 remote --port /dev/serial/by-id/usb-FTDI_XXXX-if00-port0 --names /home/pi/remote.toml
   Restart=always
   RestartSec=5

   [Install]
   WantedBy=multi-user.target
   ```

5. `sudo systemctl enable --now mrc88-remote`, then `journalctl -u mrc88-remote` shows the
   address to open. If the serial line is lost the command exits and systemd starts it again.

The user needs to be in the `dialout` group to open the port; the first user on Raspberry
Pi OS is.

## On the phone

Open the printed address, `http://mrc88.local:8088/#…`, once. The part after `#` is the
token; the page keeps it. Then use Add to Home Screen (Safari's Share menu, or Chrome's menu)
for an app-like icon.

The token is kept in `~/.config/mrc88/remote-token`. Delete that file and restart to make a
new one, which signs out every phone.

## Security

- The page and API answer only requests carrying the token, but they're plain HTTP: keep them
  on the home network. Don't forward a port to it; for control away from home, use a VPN
  such as Tailscale or WireGuard.
- Only one program can use the COM PORT at a time, so don't run this and another controller
  (Home Assistant's integration, say) on the same port.

## Limits

- After power on, a source change or unmute made from the page, the unit fades the volume in **[unit]**. The
  page shows the volume it is fading to, for up to 5 seconds, so a keypad turned down in that time
  shows late.
- Zones 1-8 only: a second, linked unit's zones 9-16 aren't handled.
- Treble, bass and balance are under **Tone** on each zone. Which end of the balance range is left
  isn't confirmed on a unit, so L and R may be swapped **[inferred]**.
- Linked zones show as separate tiles; changing one's power or source updates the other.
