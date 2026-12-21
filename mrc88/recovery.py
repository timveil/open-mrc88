"""The project backup Dragon stores in the unit ('&' writes it, '%' reads it back).

CDEXferMRC::UncompressedPrjRecoveryData hands the bytes to COSZip (Xceed Zip), which reads
the archived file name and extracts it, so the backup is a zip archive holding the .ddp.
UTProjectRecovery::GetProjectRecoveryData (utility.dll) writes it: the project saved as
format 2, then COSZip::Compress.
"""
from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path, PurePosixPath

from .ddp import DdpError

RECOVERY_BLOCK_SIZE = 0xBE00
MAX_RECOVERY_BLOCKS = 2  # CDEXferMRC88::TransferProjectRecoveryData fails on 0 or more than 2
MAX_MEMBER_SIZE = 64 << 20

# GetProjectRecoveryData saves with SUPPORTS_GFX_LIBRARY_PRJ_VERSION - 1 (base.dll: 3 - 1),
# the format from before the shared graphics library, and without the preview image.
PROJECT_FILE_VERSION = b"4"  # CURRENT_PRJ_FILE_VERSION: the only format confirmed so far
BACKUP_FILE_VERSION = b"2"

_ROOT = re.compile(rb'<DragonDropIR Version="(\d+)"')
_PREVIEW = re.compile(rb"<Preview\b[^>]*?(?:/>|>[^<]*</Preview>)")
_GRAPHIC_LIBRARY = re.compile(rb"<Graphic(?:/>|>(.*?)</Graphic>)</Library>", re.S)
_LIBRARY_ITEM = re.compile(rb'<Item ID="(\d+)"([^>]*?)(/>|>.*?</Item>)', re.S)
_GRAPHIC_REF = re.compile(rb'<Graphic RefID="(\d+)"/>')


class RecoveryFormatError(Exception):
    """The backup read from the unit is not the zip archive Dragon writes."""


def backup_project(ddp: bytes) -> bytes:
    """The .ddp as GetProjectRecoveryData saves it (CDEPrjFile::Save at format 2).

    Base.dll's serializers differ below format 3 in three places: CBasePrj::serialize leaves
    out <Library><Graphic>, CBaseGTLView::serialize leaves out the graphics of a Static view,
    and CGraphic::serialize writes each graphic in full under <Graphic> instead of a
    <Graphic RefID> reference. The edit is made on the text, so everything else keeps the
    bytes MSXML wrote; that the result equals Dragon's byte for byte is [inferred].
    """
    try:
        root = ET.fromstring(ddp)
    except ET.ParseError as exc:
        raise DdpError(f"not XML: {exc}") from exc
    version = _ROOT.match(ddp, ddp.find(b"<DragonDropIR"))
    if version is not None and version.group(1) == BACKUP_FILE_VERSION:
        # Already saved this way, e.g. read back from a unit with `backup`: send it as is.
        if root.find("Project/Library/Graphic") is not None or root.find(".//Graphic[@RefID]") is not None:
            raise DdpError("a format-2 project with a graphics library or graphic references")
        return ddp
    if version is None or version.group(1) != PROJECT_FILE_VERSION:
        raise DdpError(f"only project file format {PROJECT_FILE_VERSION.decode()} is supported")
    library = root.find("Project/Library")
    graphics = library.find("Graphic") if library is not None else None
    if library is None or graphics is None or list(library)[-1] is not graphics:
        raise DdpError("<Library> does not end with the graphics library")
    if any(item.find(".//Item") is not None for item in graphics):
        raise DdpError("nested <Item> in the graphics library")
    references = [
        (view.get("Static") == "1", int(ref.get("RefID", "")))
        for view in library.iterfind("GTLView/Item")
        for ref in view.iterfind("Graphic")
    ]
    if len(root.findall(".//Graphic[@RefID]")) != len(references):
        raise DdpError("graphic references outside <Library><GTLView>")

    out = ddp[: version.start(1)] + BACKUP_FILE_VERSION + ddp[version.end(1) :]
    out = _PREVIEW.sub(b"", out, count=1)
    library_match = _GRAPHIC_LIBRARY.search(out)
    if library_match is None:
        raise DdpError("graphics library not found in the text")
    inline = {
        int(item.group(1)): b'<Graphic ID="' + item.group(1) + b'"' + item.group(2) + _graphic_end(item.group(3))
        for item in _LIBRARY_ITEM.finditer(library_match.group(1) or b"")
    }
    if len(inline) != len(graphics):
        raise DdpError("graphics library items could not be matched in the text")
    out = out[: library_match.start()] + b"</Library>" + out[library_match.end() :]

    pending = iter(references)

    def replace(match: re.Match[bytes]) -> bytes:
        static, ref = next(pending)
        if int(match.group(1)) != ref:
            raise DdpError(f"graphic reference {match.group(1).decode()} out of order")
        if static:
            return b""
        if ref not in inline:
            raise DdpError(f"graphic {ref} is referenced but not in the library")
        return inline[ref]

    return _GRAPHIC_REF.sub(replace, out)


def _graphic_end(end: bytes) -> bytes:
    return end if end == b"/>" else end[: -len(b"</Item>")] + b"</Graphic>"


def project_backup(name: str, ddp: bytes) -> bytes:
    """What Dragon sends under '&': the format-2 project, zipped under the file's name
    (the name inside Dragon's archive is [inferred])."""
    backup = pack_recovery(PurePosixPath(name).name, backup_project(ddp))
    if len(backup) > MAX_RECOVERY_BLOCKS * RECOVERY_BLOCK_SIZE:
        # TransferProjectRecoveryData returns 0x20000 and Dragon sends nothing else either.
        raise DdpError(
            f"the project backup is {len(backup)} bytes zipped; the unit stores at most "
            f"{MAX_RECOVERY_BLOCKS * RECOVERY_BLOCK_SIZE}"
        )
    return backup


def pack_recovery(name: str, content: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, content)
    return buf.getvalue()


def split_recovery(data: bytes) -> list[bytes]:
    """How Dragon splits the backup into '&' blocks (GetProjectRecoveryDataBlockCount)."""
    return [data[i : i + RECOVERY_BLOCK_SIZE] for i in range(0, len(data), RECOVERY_BLOCK_SIZE)]


def unpack_recovery(data: bytes) -> dict[str, bytes]:
    """Return {file name: contents}. Names are reduced to their last component, since the
    archive came off a serial line and must not be able to write outside the output folder."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise RecoveryFormatError(f"backup is not a zip archive ({exc})") from exc
    files: dict[str, bytes] = {}
    with archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = PurePosixPath(info.filename.replace("\\", "/")).name
            if name in ("", ".", "..") or name in files:
                raise RecoveryFormatError(f"unusable file name in backup: {info.filename!r}")
            if info.file_size > MAX_MEMBER_SIZE:
                raise RecoveryFormatError(f"{name} claims {info.file_size} bytes; refusing")
            files[name] = archive.read(info)
    if not files:
        raise RecoveryFormatError("backup archive is empty")
    return files


def write_backup(out_dir: Path, raw: bytes, files: dict[str, bytes]) -> list[Path]:
    """Write the raw backup and its extracted files; never overwrite anything."""
    out_dir.mkdir(parents=True, exist_ok=True)
    targets = [out_dir / "recovery.bin", *(out_dir / name for name in files)]
    existing = [str(t) for t in targets if t.exists()]
    if existing:
        raise FileExistsError(f"refusing to overwrite {', '.join(existing)}")
    targets[0].write_bytes(raw)
    for target, content in zip(targets[1:], files.values(), strict=True):
        target.write_bytes(content)
    return targets
