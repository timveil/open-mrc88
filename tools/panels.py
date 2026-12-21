"""Draws the simplified MRC88 and keypad diagrams in docs/images: python3 tools/panels.py docs/images

Positions follow the feature lists in the MRC88 Quick Start (controller items 1-34, keypad
items 1-24); the shapes, layout details and labels are our own.
"""
from __future__ import annotations

import sys
from pathlib import Path

FONT = 'font-family="Helvetica, Arial, sans-serif"'
WHITE, RED, YELLOW = "#ffffff", "#d64541", "#f2c94c"


class Svg:
    def __init__(self, width: int, height: int, title: str) -> None:
        self.width, self.height = width, height
        self.parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
            f'width="{width}" height="{height}" role="img" aria-label="{title}">',
            f"<title>{title}</title>",
            f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        ]

    def add(self, element: str) -> None:
        self.parts.append(element)

    def text(self, x: float, y: float, value: str, size: int = 10, *, anchor: str = "middle",
             weight: str = "normal", fill: str = "#222") -> None:
        self.add(f'<text x="{x}" y="{y}" {FONT} font-size="{size}" text-anchor="{anchor}" '
                 f'font-weight="{weight}" fill="{fill}">{value}</text>')

    def rect(self, x: float, y: float, w: float, h: float, *, fill: str = "none", stroke: str = "#444",
             rx: float = 0, width: float = 1, dash: str = "") -> None:
        extra = f' stroke-dasharray="{dash}"' if dash else ""
        self.add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" '
                 f'stroke="{stroke}" stroke-width="{width}"{extra}/>')

    def rca(self, x: float, y: float, fill: str) -> None:
        self.add(f'<circle cx="{x}" cy="{y}" r="9" fill="#c9c9c9" stroke="#444"/>')
        self.add(f'<circle cx="{x}" cy="{y}" r="5.5" fill="{fill}" stroke="#444"/>')
        self.add(f'<circle cx="{x}" cy="{y}" r="1.8" fill="#444"/>')

    def mini(self, x: float, y: float) -> None:
        self.add(f'<circle cx="{x}" cy="{y}" r="6" fill="#d9d9d9" stroke="#444"/>')
        self.add(f'<circle cx="{x}" cy="{y}" r="2.5" fill="#222"/>')

    def led(self, x: float, y: float, fill: str = "#6fcf97") -> None:
        self.add(f'<circle cx="{x}" cy="{y}" r="4" fill="{fill}" stroke="#444"/>')

    def rj45(self, x: float, y: float) -> None:
        self.rect(x - 13, y - 11, 26, 22, fill="#f4f4f4", rx=2)
        self.rect(x - 8, y - 5, 16, 12, fill="#333")
        self.rect(x - 4, y + 7, 8, 3, fill="#333", stroke="#333")

    def dsub(self, x: float, y: float, pins: int) -> None:
        w = 24 + pins * 3
        self.add(f'<path d="M{x - w / 2},{y - 10} h{w} l-4,20 h{-(w - 8)} z" fill="#d9d9d9" stroke="#444"/>')
        top = (pins + 1) // 2
        for i in range(top):
            self.add(f'<circle cx="{x - (top - 1) * 2.6 + i * 5.2}" cy="{y - 3}" r="1.3" fill="#444"/>')
        for i in range(pins - top):
            self.add(f'<circle cx="{x - (pins - top - 1) * 2.6 + i * 5.2}" cy="{y + 4}" r="1.3" fill="#444"/>')

    def speaker_plug(self, x: float, y: float) -> None:
        self.rect(x - 34, y - 12, 68, 24, fill="#2f6f4f", rx=2)
        for i, label in enumerate(("L+", "L&#8722;", "R+", "R&#8722;")):
            cx = x - 25.5 + i * 17
            self.add(f'<circle cx="{cx}" cy="{y}" r="5" fill="#bdbdbd" stroke="#1f1f1f"/>')
            self.add(f'<line x1="{cx - 3}" y1="{y}" x2="{cx + 3}" y2="{y}" stroke="#1f1f1f"/>')
            self.text(cx, y + 22, label, 8)

    def save(self, path: Path) -> None:
        path.write_text("\n".join([*self.parts, "</svg>"]) + "\n", encoding="utf-8")


def front(path: Path) -> None:
    """The connectors behind the front access door, left to right."""
    svg = Svg(560, 175, "MRC88 front panel connectors (simplified, not to scale)")
    svg.rect(10, 10, 540, 125, rx=4)
    svg.text(20, 28, "FRONT PANEL, BEHIND THE ACCESS DOOR", 10, anchor="start", weight="bold")
    svg.dsub(60, 70, 9)
    svg.text(60, 52, "RS-232 COM", 9)
    svg.led(45, 100)
    svg.text(55, 103, "STATUS A", 8, anchor="start")
    svg.add('<circle cx="140" cy="68" r="5" fill="#bbb" stroke="#444"/>')
    svg.text(140, 52, "LEVEL RESET", 8)
    svg.rect(125, 92, 30, 10, fill="#fff", rx=2)
    svg.rect(126, 93, 12, 8, fill="#444", stroke="#444")
    svg.text(140, 118, "PROTECT on/off", 8)
    svg.rect(209, 62, 12, 12, fill="#7a1f1f", rx=2)
    svg.text(215, 52, "IR LEARNING", 8)
    svg.text(320, 46, "SOURCE 8 IN", 8, weight="bold")
    svg.rca(305, 68, WHITE)
    svg.rca(335, 68, RED)
    svg.rca(320, 100, YELLOW)
    svg.text(290, 71, "L", 8, anchor="end")
    svg.text(350, 71, "R", 8, anchor="start")
    svg.text(335, 103, "VIDEO", 8, anchor="start")
    svg.rect(255, 92, 20, 9, fill="#fff", rx=2)
    svg.text(265, 118, "Front / Rear", 8)
    svg.rect(439, 58, 22, 20, fill="#f4f4f4", rx=2)
    svg.rect(444, 63, 12, 10, fill="#555", stroke="#555")
    svg.text(450, 52, "USB COM", 8)
    svg.led(437, 100)
    svg.text(447, 103, "STATUS B", 8, anchor="start")
    svg.text(280, 160, "Simplified, not to scale. Drawn for this project from the MRC88 Quick Start "
             "panel descriptions.", 9, fill="#666")
    svg.save(path)


def rear(path: Path) -> None:
    svg = Svg(1200, 605, "MRC88 rear panel connectors (simplified, not to scale)")

    # Sources: inputs, loop-through outputs, sense.
    svg.text(30, 32, "SOURCE INPUTS (IN) AND LOOP-THROUGH (OUT)", 10, anchor="start", weight="bold")
    for source in range(8):
        x = 30 + source * 92
        svg.rect(x, 40, 84, 205, rx=3)
        svg.text(x + 42, 56, f"SOURCE {source + 1}", 9, weight="bold")
        svg.text(x + 24, 70, "IN", 8)
        svg.text(x + 60, 70, "OUT", 8)
        for row, fill in enumerate((WHITE, RED, YELLOW)):
            svg.rca(x + 24, 88 + row * 30, fill)
            svg.rca(x + 60, 88 + row * 30, fill)
        svg.mini(x + 42, 200)
        svg.text(x + 42, 222, "SENSE", 8)
    for row, label in enumerate(("Audio L", "Audio R", "Video")):
        svg.text(774, 91 + row * 30, label, 9, anchor="start")

    # Control cluster.
    svg.rect(830, 40, 170, 205, rx=3)
    svg.text(915, 56, "IR EMITTERS", 9, weight="bold")
    for i in range(8):
        x, y = 867 + (i % 4) * 32, 72 + (i // 4) * 28
        svg.mini(x, y)
        svg.text(x, y + 16, str(i + 1), 7)
    svg.mini(867, 134)
    svg.text(879, 137, "COMMON EMITTER", 8, anchor="start")
    svg.mini(867, 156)
    svg.text(879, 159, "CONTROL OUT", 8, anchor="start")
    svg.text(915, 183, "ZONE AUDIO IN", 9, weight="bold")
    for i in range(8):
        x, y = 867 + (i % 4) * 32, 196 + (i // 4) * 24
        svg.mini(x, y)
        svg.text(x + 10, y + 3, str(i + 1), 7, anchor="start")

    svg.dsub(1060, 72, 9)
    svg.text(1060, 55, "COM PORT (RS-232)", 8)
    svg.dsub(1060, 125, 15)
    svg.text(1060, 107, "EXPANSION PORT", 8)
    svg.add('<circle cx="1035" cy="192" r="11" fill="#d9d9d9" stroke="#444"/>'
            '<line x1="1029" y1="192" x2="1041" y2="192" stroke="#444" stroke-width="2"/>')
    svg.text(1035, 216, "FUSE", 8)
    svg.rect(1085, 172, 46, 36, fill="#333", rx=4)
    svg.rect(1094, 180, 28, 20, fill="#111", stroke="#777")
    svg.text(1108, 222, "AC INPUT", 8)
    svg.led(1160, 72, "#eb5757")
    svg.text(1160, 60, "POWER", 7)

    # Zone outputs.
    svg.add('<g transform="translate(0,30)">')
    svg.text(30, 240, "ZONES", 10, anchor="start", weight="bold")
    for zone in range(8):
        x = 30 + zone * 112
        svg.rect(x, 248, 104, 292, rx=3)
        svg.text(x + 52, 265, f"ZONE {zone + 1}", 10, weight="bold")
        svg.text(x + 52, 281, "PREAMP OUT", 8)
        svg.rca(x + 36, 298, WHITE)
        svg.rca(x + 68, 298, RED)
        svg.text(x + 36, 320, "L", 8)
        svg.text(x + 68, 320, "R", 8)
        svg.mini(x + 30, 340)
        svg.text(x + 44, 343, "STATUS", 8, anchor="start")
        svg.mini(x + 30, 366)
        svg.text(x + 44, 369, "ZONE IR", 8, anchor="start")
        svg.rj45(x + 52, 402)
        svg.text(x + 52, 427, "KEYPAD", 8)
        if zone < 6:
            svg.speaker_plug(x + 52, 460)
            svg.text(x + 52, 442, "SPEAKER", 8)
        else:
            svg.mini(x + 52, 460)
            svg.text(x + 52, 442, f"REMOTE AMP CO{zone - 5}", 8)
            svg.text(x + 52, 482, "(no amplifier)", 8, fill="#666")
        svg.rca(x + 52, 510, YELLOW)
        svg.text(x + 52, 532, "VIDEO OUT", 8)

    svg.add('<circle cx="1160" cy="510" r="8" fill="#bbb" stroke="#444"/>'
            '<line x1="1155" y1="510" x2="1165" y2="510" stroke="#444" stroke-width="2"/>')
    svg.text(1160, 532, "GROUND", 8)
    for i, (fill, label) in enumerate(((WHITE, "Audio left"), (RED, "Audio right"), (YELLOW, "Composite video"))):
        svg.rca(945, 270 + i * 28, fill)
        svg.text(960, 274 + i * 28, label, 9, anchor="start")
    svg.mini(945, 354)
    svg.text(960, 358, "3.5 mm jack", 9, anchor="start")
    svg.add("</g>")
    svg.text(600, 595, "Simplified diagram, not to scale. Drawn for this project from the panel "
             "descriptions in the MRC88 Quick Start.", 9, fill="#666")
    svg.save(path)


def key(svg: Svg, x: float, y: float, label: str, *, w: float = 52, h: float = 20) -> None:
    svg.rect(x - w / 2, y - h / 2, w, h, fill="#8fd3cf", rx=h / 2)
    svg.text(x, y + 3, label, 7, weight="bold")


def keypad_front(path: Path) -> None:
    """Quick Start Figure 28, items 1-14."""
    svg = Svg(440, 455, "MRC88 keypad front (simplified, not to scale)")
    svg.rect(40, 20, 360, 390, fill="#eeeeee", rx=10)
    for i in range(4):
        x = 140 + i * 54
        key(svg, x, 55, "", w=44, h=14)
        key(svg, x, 175, "", w=44, h=14)
    svg.rect(108, 68, 224, 94, fill="#c8d6b9", rx=3)
    for i in range(4):
        svg.text(140 + i * 54, 92, f"SRC {i + 1}", 9, weight="bold")
        svg.text(140 + i * 54, 152, f"SRC {i + 5}", 9, weight="bold")
    svg.rect(124, 112, 192, 10, fill="#ffffff", stroke="#444")
    svg.rect(124, 112, 80, 10, fill="#333", stroke="#333")
    svg.text(220, 134, "VOLUME", 7)
    svg.text(220, 40, "SOURCE 1-4", 8, fill="#666")
    svg.text(220, 196, "SOURCE 5-8", 8, fill="#666")
    svg.add('<circle cx="75" cy="115" r="14" fill="#8fd3cf" stroke="#444"/>')
    svg.text(75, 118, "POWER", 6, weight="bold")
    svg.led(75, 150)
    svg.text(75, 168, "STATUS LED", 7)
    svg.add('<circle cx="365" cy="115" r="7" fill="#555" stroke="#222"/>')
    svg.text(365, 136, "IR SENSOR", 7)
    key(svg, 100, 230, "CH +")
    key(svg, 100, 268, "CH &#8722;")
    key(svg, 340, 230, "VOL +")
    key(svg, 340, 268, "VOL &#8722;")
    key(svg, 120, 318, "STATUS")
    key(svg, 320, 318, "MUTE")
    key(svg, 220, 222, "PAUSE", w=70)
    key(svg, 220, 314, "STOP", w=70)
    key(svg, 172, 268, "REW", w=34, h=40)
    key(svg, 268, 268, "FF", w=34, h=40)
    key(svg, 220, 268, "SELECT/PLAY", w=62, h=30)
    svg.text(220, 380, "LCD shows the source icons, volume and zone status.", 8, fill="#666")
    svg.text(220, 432, "Simplified, not to scale. Drawn for this project", 8, fill="#666")
    svg.text(220, 444, "from the MRC88 Quick Start keypad descriptions.", 8, fill="#666")
    svg.save(path)


def keypad_rear(path: Path) -> None:
    """Quick Start Figure 29, items 15-24."""
    svg = Svg(560, 330, "MRC88 keypad rear (simplified, not to scale)")
    svg.rect(20, 20, 520, 250, fill="#eeeeee", rx=8)
    svg.text(40, 42, "MRC88 KEYPAD, REAR", 10, anchor="start", weight="bold")
    svg.rect(60, 130, 420, 100, fill="#2f6f4f", rx=4)

    svg.rect(74, 142, 26, 76, fill="#222", rx=2)
    for i, label in enumerate(("+12V", "GND", "STATUS", "IR IN")):
        svg.add(f'<circle cx="87" cy="{153 + i * 18}" r="4" fill="#bbb" stroke="#111"/>')
        svg.text(106, 156 + i * 18, label, 7, anchor="start", fill="#fff")
    svg.text(88, 250, "EXTERNAL IR", 8)
    svg.text(88, 261, "(WaterPad, IR receiver)", 7, fill="#666")

    for x, label in ((215, "EXPANSION"), (305, "CONTROLLER")):
        svg.rect(x - 26, 150, 52, 50, fill="#bdbdbd", rx=3)
        svg.rj45(x, 175)
        svg.text(x, 250, label, 8, weight="bold")
    svg.text(215, 261, "to the next keypad", 7, fill="#666")
    svg.text(305, 261, "to the MRC88 zone", 7, fill="#666")

    svg.rect(380, 158, 18, 34, fill="#222", rx=2)
    for i, label in enumerate(("IR OUT", "GND")):
        svg.add(f'<circle cx="389" cy="{167 + i * 16}" r="4" fill="#bbb" stroke="#111"/>')
        svg.text(404, 170 + i * 16, label, 7, anchor="start", fill="#fff")
    svg.text(400, 250, "IR IN-ZONE", 8)
    svg.text(400, 261, "(local emitter)", 7, fill="#666")

    def jumper(x: float, y: float) -> None:
        svg.rect(x - 4, y - 7, 8, 14, fill="#e0b400", stroke="#444", rx=1)

    jumper(240, 118)
    jumper(256, 118)
    svg.text(232, 100, "ZONE TERMINATION", 7, anchor="end")
    svg.text(264, 100, "SENSOR ENABLE", 7, anchor="start")
    svg.add('<line x1="232" y1="104" x2="240" y2="110" stroke="#444"/>'
            '<line x1="264" y1="104" x2="256" y2="110" stroke="#444"/>')
    jumper(330, 118)
    jumper(344, 118)
    svg.text(380, 106, "KEYPAD ADDRESS", 7, anchor="start")
    svg.add('<line x1="378" y1="104" x2="350" y2="112" stroke="#444"/>')
    for i, label in enumerate(("IR SENSITIVITY", "LCD BACKLIGHT")):
        y = 70 + i * 26
        svg.add(f'<circle cx="80" cy="{y}" r="7" fill="#fff" stroke="#444"/>'
                f'<line x1="76" y1="{y}" x2="84" y2="{y}" stroke="#444"/>')
        svg.text(94, y + 3, label, 7, anchor="start")
    svg.add('<circle cx="470" cy="70" r="7" fill="#ccc" stroke="#444"/>')
    svg.text(470, 92, "SNAP-IN PIN", 7)
    svg.text(280, 310, "Simplified, not to scale. Drawn for this project from the MRC88 Quick Start "
             "keypad descriptions.", 8, fill="#666")
    svg.save(path)


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    front(out / "mrc88-front.svg")
    rear(out / "mrc88-rear.svg")
    keypad_front(out / "keypad-front.svg")
    keypad_rear(out / "keypad-rear.svg")
