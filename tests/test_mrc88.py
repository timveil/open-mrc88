"""Unit tests: protocol against the simulator, file formats, and the table builder."""
from __future__ import annotations

import binascii
import contextlib
import http.client
import io
import json
import os
import pty
import re
import select
import struct
import sys
import tempfile
import threading
import time
import tty
import unittest
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dataclasses import dataclass

from mrc88 import build, checksum, cli, control, ddp, fdl, flashreader, icons, projectfile, records, recovery, remote, tables, ui
from mrc88.crc import xantech_crc16
from mrc88.errors import FirmwareFileError, ProtocolError, UnitTypeError
from mrc88.fdl import Segment, check_firmware_image, load_fdl
from mrc88.host import ICON_TABLE_ORDER, MACRO_TABLE_ORDER, OPTIONS_TABLE_ID, PROJECT_TABLE_IDS, Mrc88Host
from mrc88.sim_server import serve
from mrc88.ports import SerialPort
from mrc88.upload import CompiledProject, compile_project
from mrc88.simulator import (
    SAMPLE_PROJECT, SimulatedControlPort, SimulatedMrc88, SimulatedPort, sample_who_am_i, synthetic_images,
)

from hc11 import RAM, EmulatedUnit, Hc11

# Xantech's files are not in the repo; docs/development.md says how to get them.
VENDOR_FIRMWARE = Path(__file__).resolve().parents[1] / "work" / "firmware"


def write_fdl(path: Path, segments: tuple[Segment, ...]) -> Path:
    table, data = b"", b""
    for segment in segments:
        table += struct.pack("<IIII", segment.page, segment.address, len(segment.data), len(data))
        data += segment.data
    path.write_bytes(struct.pack("<HHI", 1, len(segments), len(data)) + table + data)
    return path


def write_firmware_dir(folder: Path) -> Path:
    """The synthetic images under the names and folders Dragon installs."""
    for role, image in synthetic_images().items():
        path = folder / fdl.DRAGON_PATHS[role]
        path.parent.mkdir(parents=True, exist_ok=True)
        write_fdl(path, image.segments)
    return folder


def host_for(device: SimulatedMrc88) -> Mrc88Host:
    return Mrc88Host(SimulatedPort(device))


def temp_dir(test: unittest.TestCase) -> Path:
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    return Path(tmp.name)


class CrcTest(unittest.TestCase):
    def test_check_value(self) -> None:
        self.assertEqual(xantech_crc16(b"123456789"), 0xBEEF)

    def test_is_non_augmented_xmodem(self) -> None:
        for _ in range(50):
            data = os.urandom(1 + os.urandom(1)[0])
            self.assertEqual(xantech_crc16(data + b"\0\0"), binascii.crc_hqx(data, 0))


class FileTest(unittest.TestCase):
    def test_reads_segments(self) -> None:
        path = temp_dir(self) / "two.fdl"
        path.write_bytes(bytes.fromhex(
            "0100" "0200" "05000000"                      # version 1, 2 segments, 5 data bytes
            "03000000" "00800000" "02000000" "00000000"  # page 3, $8000, 2 bytes at 0
            "07000000" "d6ff0000" "03000000" "02000000"  # page 7, $FFD6, 3 bytes at 2
            "aabb" "ccddee"
        ))
        self.assertEqual(
            load_fdl(path).segments,
            (Segment(3, 0x8000, b"\xaa\xbb"), Segment(7, 0xFFD6, b"\xcc\xdd\xee")),
        )

    @unittest.skipUnless(VENDOR_FIRMWARE.is_dir(), "Xantech's firmware files are not in work/firmware")
    def test_vendor_images_pass_checks(self) -> None:
        for role in fdl.DRAGON_PATHS:
            with self.subTest(role):
                image = load_fdl(fdl.find_image(VENDOR_FIRMWARE, role))
                fdl.check_known_image(role, image)
                if role == "firmware":
                    check_firmware_image(image)
                    self.assertEqual(len(image.segments), 18)

    def test_mrc88m_image_is_refused(self) -> None:
        # mrc88m_v203.fdl's layout: one segment at 0x10000 instead of 8 banked pages.
        path = write_fdl(temp_dir(self) / "mrc88m.fdl", (Segment(0, 0x10000, bytes(1000)),))
        with self.assertRaisesRegex(FirmwareFileError, "MRC88m"):
            check_firmware_image(load_fdl(path))

    def test_unknown_image_is_refused(self) -> None:
        folder = write_firmware_dir(temp_dir(self))
        for role in fdl.DRAGON_PATHS:
            with self.subTest(role), self.assertRaisesRegex(FirmwareFileError, f"not a known MRC88 {role}"):
                fdl.check_known_image(role, load_fdl(fdl.find_image(folder, role)))

    def test_find_image(self) -> None:
        folder = temp_dir(self)
        with self.assertRaisesRegex(FirmwareFileError, "mrc88updater.bin"):
            fdl.find_image(folder, "updater")
        flat = folder / "mrc88updater.bin"
        flat.write_bytes(b"")
        self.assertEqual(fdl.find_image(folder, "updater"), flat)
        write_firmware_dir(folder)
        self.assertEqual(fdl.find_image(folder, "updater"), folder / "MRC" / "Bootstrap" / "mrc88updater.bin")

    def test_truncated_file_is_refused(self) -> None:
        bad = temp_dir(self) / "truncated.fdl"
        write_fdl(bad, synthetic_images()["firmware"].segments)
        bad.write_bytes(bad.read_bytes()[:-1])
        with self.assertRaisesRegex(FirmwareFileError, "bad header"):
            load_fdl(bad)


class FlashSimulationTest(unittest.TestCase):
    def test_warm_upgrade(self) -> None:
        imgs = synthetic_images()
        device = SimulatedMrc88("firmware")
        host_for(device).warm_upgrade(imgs["updater"], imgs["firmware"])
        self.assertEqual(device.flashed, imgs["firmware"].segments)
        self.assertEqual(bytes(device.external_ram), imgs["updater"].segments[0].data)
        self.assertEqual(device.mode, "firmware")

    def test_warm_upgrade_accepts_mraudio8x8(self) -> None:
        imgs = synthetic_images()
        device = SimulatedMrc88("firmware", unit_type=0x0070)
        host_for(device).warm_upgrade(imgs["updater"], imgs["firmware"])
        self.assertEqual(device.flashed, imgs["firmware"].segments)

    def test_warm_upgrade_refuses_other_unit_types(self) -> None:
        imgs = synthetic_images()
        for unit_type in (0x0000, 0x0009, 0x0061, 0x6000, 0xFFFF):
            with self.subTest(f"{unit_type:#06x}"):
                device = SimulatedMrc88("firmware", unit_type=unit_type)
                with self.assertRaisesRegex(UnitTypeError, f"{unit_type:#06x}"):
                    host_for(device).warm_upgrade(imgs["updater"], imgs["firmware"])
                self.assertFalse(device.updater_loaded)
                self.assertEqual(device.flashed, ())

    def test_cold_upgrade(self) -> None:
        imgs = synthetic_images()
        device = SimulatedMrc88("rom")
        host_for(device).cold_upgrade(imgs["booter"], imgs["loader"], imgs["firmware"])
        self.assertEqual(device.flashed, imgs["firmware"].segments)
        self.assertEqual(bytes(device.internal_ram), imgs["booter"].segments[0].data)
        self.assertEqual(bytes(device.external_ram), imgs["loader"].segments[0].data)

    def test_rejected_chunks_are_retried(self) -> None:
        imgs = synthetic_images()
        device = SimulatedMrc88("firmware", nak_transmissions={1, 2, 40})
        with self.assertLogs("mrc88", "WARNING") as logs:
            host_for(device).warm_upgrade(imgs["updater"], imgs["firmware"])
        self.assertEqual(len(logs.records), 3)
        self.assertEqual(device.flashed, imgs["firmware"].segments)

    def test_three_rejections_abort(self) -> None:
        imgs = synthetic_images()
        device = SimulatedMrc88("firmware", nak_transmissions={1, 2, 3})
        with self.assertLogs("mrc88", "WARNING"), self.assertRaises(ProtocolError):
            host_for(device).warm_upgrade(imgs["updater"], imgs["firmware"])


def corrupted(segments: tuple[Segment, ...], index: int, at: int) -> tuple[Segment, ...]:
    """The segments with one bit flipped."""
    segment = segments[index]
    data = bytearray(segment.data)
    data[at] ^= 0x01
    return (*segments[:index], Segment(segment.page, segment.address, bytes(data)), *segments[index + 1 :])


class VerifySimulationTest(unittest.TestCase):
    """The host side of verify, against the simulator."""

    def setUp(self) -> None:
        self.firmware = synthetic_images()["firmware"]
        self.device = SimulatedMrc88()
        self.device.load_program_flash(self.firmware.segments)

    def test_match(self) -> None:
        self.assertEqual(host_for(self.device).verify_firmware(self.firmware), [])
        self.assertEqual(self.device.mode, "firmware")
        self.assertEqual(self.device.flashed, ())

    def test_every_differing_segment_is_reported(self) -> None:
        self.device.program_flash[2][0x10] ^= 0xFF
        self.device.program_flash[2][0x20] ^= 0xFF
        self.device.program_flash[4][0x7FD6] ^= 0xFF
        with self.assertLogs("mrc88", "WARNING"):
            differences = host_for(self.device).verify_firmware(self.firmware)
        self.assertEqual([(d.page, d.address, d.count) for d in differences], [(2, 0x8010, 2), (4, 0xFFD6, 1)])
        self.assertEqual(differences[0].expected ^ differences[0].found, 0xFF)

    def test_other_unit_types_are_refused(self) -> None:
        device = SimulatedMrc88(unit_type=0x0061)
        with self.assertRaises(UnitTypeError):
            host_for(device).verify_firmware(self.firmware)
        self.assertFalse(device.updater_loaded)

    def test_other_firmware_versions_are_refused(self) -> None:
        who_am_i = bytearray(self.device.who_am_i)
        who_am_i[2] = 23
        self.device.who_am_i = bytes(who_am_i)
        with self.assertRaisesRegex(UnitTypeError, "2.23"):
            host_for(self.device).verify_firmware(self.firmware)
        self.assertFalse(self.device.updater_loaded)

    def test_line_noise_is_not_a_difference(self) -> None:
        host = host_for(self.device)
        reads = iter([b"ab?d", b"abcd"])
        with mock.patch.object(host, "_read_flash", side_effect=lambda *_: next(reads)), self.assertLogs("mrc88"):
            self.assertEqual(host._read_flash_checked(0, 0x8000, b"abcd"), b"abcd")

    def test_reads_that_never_agree_abort(self) -> None:
        host = host_for(self.device)
        reads = iter([b"1bcd", b"2bcd", b"3bcd"])
        with (
            mock.patch.object(host, "_read_flash", side_effect=lambda *_: next(reads)),
            self.assertLogs("mrc88"), self.assertRaisesRegex(ProtocolError, "read differently"),
        ):
            host._read_flash_checked(0, 0x8000, b"abcd")


class FlashReaderProgramTest(unittest.TestCase):
    """The HC11 code itself, in the emulator, started as the firmware leaves it."""

    SHADOW = 0x6471

    def setUp(self) -> None:
        self.firmware = synthetic_images()["firmware"]
        self.cpu = Hc11(self.firmware.segments)
        self.cpu.memory[0x7000 : 0x7000 + len(flashreader.PROGRAM)] = flashreader.PROGRAM
        self.cpu.memory[self.SHADOW] = self.cpu.memory[0] = 0xAA  # bank 2, and other latch bits set
        self.cpu.pc = 0x7000
        self.unit = EmulatedUnit(self.cpu)
        self.host = Mrc88Host(self.unit)

    def run_to_restart(self, limit: int) -> None:
        for _ in range(limit):
            if self.cpu.pc == 0x8000:
                self.assertEqual(self.cpu.memory[0], 0xAB)  # bank 3, other bits kept
                return
            self.unit.step()
        self.fail(f"no restart after {limit} steps")

    def test_reads_every_segment(self) -> None:
        self.host.open_session()
        for segment in self.firmware.segments:
            self.assertEqual(
                self.host._read_flash(segment.page, segment.address, len(segment.data)), segment.data
            )
        self.host.send_verify(0xFF)
        self.run_to_restart(100)

    def test_writes_only_the_latch_and_its_own_ram(self) -> None:
        before = bytes(self.cpu.memory)
        self.host.open_session()
        self.host._read_flash(7, 0x8000, 300)
        self.host.send_verify(0xFF)
        self.run_to_restart(100)
        self.assertEqual({address for address, _ in self.cpu.low_writes}, {0})
        self.assertEqual({value & 0xF8 for _, value in self.cpu.low_writes}, {0xA8})
        program_end = 0x7000 + len(flashreader.PROGRAM)
        changed = {a for a in RAM if self.cpu.memory[a] != before[a]}
        self.assertTrue(all(0x63F0 <= a <= 0x63FF or 0x7000 <= a < program_end for a in changed), changed)

    def test_cannot_read_below_program_flash(self) -> None:
        self.host.open_session()
        self.assertEqual(self.host._read_flash(3, 0x0000, 16), self.host._read_flash(3, 0x8000, 16))

    def test_stops_at_the_end_of_the_window(self) -> None:
        self.host.open_session()
        self.unit.STEPS_PER_READ = 200_000
        with self.assertRaisesRegex(ProtocolError, "timed out"):
            self.host._read_flash(3, 0xFFFE, 4)
        self.assertEqual(self.host._read_flash(3, 0x8000, 4), self.firmware.segments[0].data[:4])

    def test_restarts_by_itself_when_the_host_goes_quiet(self) -> None:
        # 64 timeouts of 65,536 polls; patch the poll count to keep the test short.
        at = flashreader.PROGRAM.index(bytes.fromhex("18ce0000"))
        for connected in (True, False):
            with self.subTest(connected=connected):
                self.setUp()
                self.cpu.memory[0x7000 + at + 2] = 0x01  # LDY #$0100
                if connected:
                    self.host.open_session()
                    self.host.send_verify(flashreader.READ_COMMAND)  # and no more
                self.run_to_restart(100_000)


@unittest.skipUnless(VENDOR_FIRMWARE.is_dir(), "Xantech's firmware files are not in work/firmware")
class VerifyOnRealFirmwareTest(unittest.TestCase):
    """verify against Xantech's own v2.27 code running in the emulator."""

    def setUp(self) -> None:
        self.firmware = load_fdl(fdl.find_image(VENDOR_FIRMWARE, "firmware"))

    def unit(self, segments: tuple[Segment, ...]) -> EmulatedUnit:
        return EmulatedUnit.with_firmware(segments, sample_who_am_i(0x0060))

    def test_match_restarts_and_keeps_the_project(self) -> None:
        unit = self.unit(self.firmware.segments)
        sector = bytes(range(256))  # the one '*' rewrites: $0100-$01FF, tables start at $0180
        unit.cpu.memory[0x0100:0x0200] = sector
        host = Mrc88Host(unit)
        self.assertEqual(host.verify_firmware(self.firmware), [])
        unit.run(2000)
        self.assertEqual(unit.restarts, 1)
        self.assertEqual(bytes(unit.cpu.memory[0x0100:0x0200]), sector)
        self.assertEqual(host.who_am_i().firmware_version, "2.27")

    def test_one_flipped_bit_is_found(self) -> None:
        # In the unused tail of page 6's code, so the emulated firmware still runs.
        segments = self.firmware.segments
        index = next(i for i, s in enumerate(segments) if (s.page, s.address) == (6, 0x8000))
        at = len(segments[index].data) - 1
        with self.assertLogs("mrc88", "WARNING"):
            differences = Mrc88Host(self.unit(corrupted(segments, index, at))).verify_firmware(self.firmware)
        self.assertEqual([(d.page, d.address, d.count) for d in differences], [(6, 0x8000 + at, 1)])


class QueryTest(unittest.TestCase):
    def test_who_am_i(self) -> None:
        info = host_for(SimulatedMrc88()).who_am_i()
        self.assertEqual(info.raw[:4], bytes([0x00, 0x60, 0x1B, 0x02]))
        self.assertEqual((info.unit_type, info.model, info.firmware_version), (0x0060, "MRC88", "2.27"))
        self.assertEqual(info.keypads, {(1, 1): (25, 2)})
        self.assertEqual(info.keypad_versions, {(1, 1): "2.25"})
        self.assertEqual(info.hc05_version, 0x12)

    def test_checksums(self) -> None:
        device = SimulatedMrc88()
        self.assertEqual(host_for(device).checksums(), device.checksums)

    def test_backup_round_trip(self) -> None:
        device = SimulatedMrc88()
        host = host_for(device)
        sizes = host.recovery_sizes()
        self.assertEqual(sizes.kind, 1)
        raw = host.read_recovery(sizes)
        self.assertEqual(raw, device.backup)
        self.assertEqual(recovery.unpack_recovery(raw), {"Simulated.ddp": SAMPLE_PROJECT})

    def test_control(self) -> None:
        device = SimulatedMrc88()
        host = host_for(device)
        self.assertEqual(host.control(b"!1VO20+"), b"OK")
        # The reply overwrites the message in place: what's left of it follows the CR.
        self.assertEqual(bytes(device.control_buffer[:8]), b"OK\rO20+\0")
        self.assertEqual(host.control(b"?1VO+"), b"?1VO20+")
        self.assertEqual(host.control(b"!1VI+"), b"OK")
        self.assertEqual(host.control(b"?1ZS+"), b"#1ZS PR0 SS1 VO21 MU0 TR7 BS7 BA32 LS0 PS0+")
        self.assertEqual(host.control(b"!1VO39+"), b"ERROR")
        self.assertEqual(host.control(b"!9PR1+"), b"ERROR")
        for bad in (b"1PR1+", b"!1PR1", b"!1 PR1+", b"!" + b"1" * 100 + b"+"):
            with self.subTest(bad), self.assertRaises(ValueError):
                host.control(bad)

    def test_two_block_backup_with_bad_crcs(self) -> None:
        big = recovery.pack_recovery("Big.ddp", os.urandom(recovery.RECOVERY_BLOCK_SIZE + 5000))
        device = SimulatedMrc88(backup=big, nak_transmissions={3, 400})
        host = host_for(device)
        sizes = host.recovery_sizes()
        self.assertEqual(sizes.kind, 2)
        with self.assertLogs("mrc88", "WARNING") as logs:
            self.assertEqual(host.read_recovery(sizes), big)
        self.assertEqual(sum("CRC" in r.getMessage() for r in logs.records), 2)

    def test_three_bad_crcs_abort(self) -> None:
        device = SimulatedMrc88(nak_transmissions={1, 2, 3})
        with self.assertLogs("mrc88", "WARNING"), self.assertRaises(ProtocolError):
            host_for(device).recovery_sizes()

    def test_empty_unit_has_no_backup(self) -> None:
        host = host_for(SimulatedMrc88(backup=b""))
        sizes = host.recovery_sizes()
        self.assertEqual(sizes.kind, 0)
        with self.assertRaises(ProtocolError):
            host.read_recovery(sizes)


class UploadTest(unittest.TestCase):
    def tables(self) -> dict[str, bytes]:
        return {table_id: os.urandom(10 + i * 37) for i, table_id in enumerate(sorted(PROJECT_TABLE_IDS))}

    def test_checksums_retried_while_the_unit_applies(self) -> None:
        host = host_for(SimulatedMrc88())
        busy = ProtocolError("timed out after 5s waiting for 1 byte(s); got nothing")
        with mock.patch.object(host, "checksums", side_effect=[busy, busy, b"\x01" * 8]) as checksums:
            self.assertEqual(host.checksums_after_upload(), b"\x01" * 8)
        self.assertEqual(checksums.call_count, 3)
        with mock.patch.object(host, "checksums", side_effect=busy), self.assertRaises(ProtocolError):
            host.checksums_after_upload()

    def test_round_trip(self) -> None:
        device = SimulatedMrc88()
        host = host_for(device)
        backup = recovery.pack_recovery("Big.ddp", os.urandom(recovery.RECOVERY_BLOCK_SIZE + 100))
        tables_sent = self.tables()
        host.upload_project(backup, tables_sent)
        self.assertEqual(device.backup, backup)
        self.assertEqual(device.tables, tables_sent)
        order = [(chr(sequence), chr(table_id)) for sequence, table_id, _ in device.received]
        self.assertEqual(
            order,
            [("&", chr(0x81)), ("&", chr(0x82))]
            + [('"', t) for t in MACRO_TABLE_ORDER]
            + [(")", OPTIONS_TABLE_ID)]
            + [("!", t) for t in ICON_TABLE_ORDER],
        )
        macro = {k: v for k, v in tables_sent.items() if k in checksum.MACRO_TABLE_IDS}
        self.assertEqual(host.checksums(), checksum.expected_checksums(macro, backup))

    def test_refusals_send_nothing(self) -> None:
        device = SimulatedMrc88()
        host = host_for(device)
        incomplete = self.tables()
        del incomplete[":"]
        too_big = bytes(recovery.MAX_RECOVERY_BLOCKS * recovery.RECOVERY_BLOCK_SIZE + 1)
        for backup, tables_sent in ((b"", self.tables()), (too_big, self.tables()), (b"zip", incomplete)):
            with self.subTest(len(backup)), self.assertRaises(ValueError):
                host.upload_project(backup, tables_sent)
        self.assertFalse(device.received)

    def test_refuses_other_units(self) -> None:
        device = SimulatedMrc88(unit_type=0x0080)
        with self.assertRaises(UnitTypeError):
            host_for(device).upload_project(b"zip", self.tables())
        self.assertFalse(device.received)


class ChecksumTest(unittest.TestCase):
    def test_region_order_and_complement(self) -> None:
        tables = {t: bytes([i]) * (i + 1) for i, t in enumerate("ABCDEFGHIJKLM")}
        crc = 0
        for t in "MABC":
            crc = xantech_crc16(tables[t], crc)
        crc ^= 0xFFFF
        for t in "JKLFGDEI":
            crc = xantech_crc16(tables[t], crc)
        self.assertEqual(checksum.project_crc(tables), crc)
        self.assertNotEqual(checksum.project_crc({**tables, "A": tables["B"], "B": tables["A"]}), crc)

    def test_empty_unit(self) -> None:
        self.assertEqual(checksum.expected_checksums({}, b""), bytes.fromhex("ffff 0000 0000 0000"))

    def test_backup_blocks(self) -> None:
        big = os.urandom(recovery.RECOVERY_BLOCK_SIZE + 10)
        self.assertEqual(
            checksum.backup_crcs(big),
            (xantech_crc16(big[: recovery.RECOVERY_BLOCK_SIZE]), xantech_crc16(big[-10:])),
        )

    def test_unknown_table_id(self) -> None:
        with self.assertRaises(ValueError):
            checksum.project_crc({"Z": b""})


@dataclass(frozen=True)
class _Leaf(tables.Record):
    value: int

    def encode(self, out: tables.Writer) -> None:
        out.u16(self.value)


@dataclass(frozen=True)
class _Node(tables.Record):
    leaves: tuple[_Leaf, ...]

    def encode(self, out: tables.Writer) -> None:
        out.u8(len(self.leaves))
        for leaf in self.leaves:
            out.ref(leaf)


class TableFrameworkTest(unittest.TestCase):
    def test_header_offsets_and_dedupe(self) -> None:
        leaves = tables.Table(0x08)  # 'C'
        a = leaves.add(_Leaf(0x1234))
        b = leaves.add(_Leaf(0x0001))
        self.assertIs(leaves.add(_Leaf(0x1234)), a)
        nodes = tables.Table(0x09)  # 'B'
        nodes.add(_Node((b, a, b)))
        built = tables.build_tables([nodes, leaves])
        self.assertEqual(built["C"], bytes.fromhex("01 00 0002 00 1234 0001"))
        self.assertEqual(built["B"], bytes.fromhex("02 00 0001 03 0007 0005 0007"))

    def test_headerless_tables(self) -> None:
        tier2 = tables.Table(0x10)
        tier2.add(_Leaf(7))
        self.assertEqual(tables.build_tables([tier2]), {"I": b"\x00\x07"})

    def test_reference_to_later_table_fails(self) -> None:
        leaves, nodes = tables.Table(0x0F), tables.Table(0x09)
        nodes.add(_Node((leaves.add(_Leaf(1)),)))
        with self.assertRaises(tables.TableError):
            tables.build_tables([nodes, leaves])


class KeypadRecordsTest(unittest.TestCase):
    def test_matches_dragon_output(self) -> None:
        """Zone and Keypad tables Dragon 2.3.36 wrote for its Xantech_MRC88.ddp sample: 8 zones,
        each with its own keypad record listing one 14-button page."""
        gtl_table, page_table = tables.Table(0x08), tables.Table(0x09)
        keypad_table, zone_table = tables.Table(0x0E), tables.Table(0x0F)
        gtl = gtl_table.add(records.GtlRecord(()))
        for zone in range(8):
            page = page_table.add(records.PageRecord(tuple((zone * 14 + key, gtl) for key in range(14))))
            zone_table.add(records.ZoneRecord(keypad_table.add(records.KeypadRecord((page,)))))
        built = tables.build_tables([zone_table, keypad_table, page_table, gtl_table])
        self.assertEqual(built["M"], bytes.fromhex("01 00 08 0004 0011 001e 002b 0038 0045 0052 005f"))
        self.assertEqual(built["A"], bytes.fromhex(
            "01000020"
            "0400010203 0004000400040004" "0400010203 002f002f002f002f"
            "0400010203 005a005a005a005a" "0400010203 0085008500850085"
            "0400010203 00b000b000b000b0" "0400010203 00db00db00db00db"
            "0400010203 0106010601060106" "0400010203 0131013101310131"
        ))
        self.assertEqual(built["B"][:4], bytes.fromhex("02000008"))

    def test_zone_keypad_page_chain(self) -> None:
        gtl_table, page_table = tables.Table(0x08), tables.Table(0x09)
        keypad_table, zone_table = tables.Table(0x0E), tables.Table(0x0F)
        gtl = gtl_table.add(records.GtlRecord(()))
        page = page_table.add(records.PageRecord(((7, gtl),)))
        keypad = keypad_table.add(records.KeypadRecord((page,)))
        zone_table.add(records.ZoneRecord(keypad))
        zone_table.add(records.ZoneRecord(None))
        built = tables.build_tables([zone_table, keypad_table, page_table, gtl_table])
        self.assertEqual(built["C"], bytes.fromhex("0100 0001 00 0000"))
        self.assertEqual(built["B"], bytes.fromhex("0200 0001 01 07 0005"))
        self.assertEqual(built["A"], bytes.fromhex("0100 0004 04 00010203 0004 0004 0004 0004"))
        self.assertEqual(built["M"], bytes.fromhex("01 00 02 0004 0000"))


class _MasterPort:
    """Host side of a pty pair: the bytes Dragon would send through Wine's COM port."""

    def __init__(self, fd: int) -> None:
        self.fd = fd

    def open(self, baud: int) -> None:
        pass

    def close(self) -> None:
        pass

    def write(self, data: bytes) -> None:
        os.write(self.fd, data)

    def read(self, n: int, timeout: float) -> bytes:
        buf = b""
        deadline = time.monotonic() + timeout
        while len(buf) < n:
            ready, _, _ = select.select([self.fd], [], [], max(0.0, deadline - time.monotonic()))
            if not ready:
                raise ProtocolError(f"timeout; got {buf.hex(' ')}")
            buf += os.read(self.fd, n - len(buf))
        return buf

    def drain(self) -> None:
        pass

    def set_dtr(self, on: bool) -> None:
        pass

    def set_rts(self, on: bool) -> None:
        pass

    def sleep(self, seconds: float) -> None:
        pass


class SimServerTest(unittest.TestCase):
    def test_project_transfer_over_pty(self) -> None:
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        capture = temp_dir(self)
        stop = threading.Event()
        device = SimulatedMrc88(end_session_on_sync=True)
        server = threading.Thread(target=serve, args=(os.ttyname(slave), capture, device, stop))
        server.start()
        self.addCleanup(server.join)
        self.addCleanup(stop.set)

        host = Mrc88Host(_MasterPort(master))
        tables_sent = {ord("M"): b"\x01\x00\x00\x00", ord("A"): os.urandom(300)}
        for _ in range(2):  # two sessions: the unit must be ready again after the first
            host.handshake()
            with host.sequence(ord('"')):
                for table_id, data in tables_sent.items():
                    host.send_verify(table_id)
                    host.send_data(data)
            host.send_verify(0xFF)  # EndSync without closing the pty
        self.assertEqual(self.who_am_i(host), device.who_am_i)
        stop.set()
        server.join()
        names = sorted(p.name for p in capture.iterdir())
        self.assertEqual(
            names, ["001-seq22-id4d.bin", "002-seq22-id41.bin", "003-seq22-id4d.bin", "004-seq22-id41.bin"]
        )
        self.assertEqual((capture / "002-seq22-id41.bin").read_bytes(), tables_sent[ord("A")])

    @staticmethod
    def who_am_i(host: Mrc88Host) -> bytes:
        host.handshake()
        host.send_verify(ord("("))
        host.receive_sequence(0xA1)
        data = host.receive_data()
        host.receive_sequence(0xFF)
        host.send_verify(0xFF)
        return data


class RecoveryFileTest(unittest.TestCase):
    def test_path_components_are_stripped(self) -> None:
        raw = recovery.pack_recovery("../../evil/x.ddp", b"<x/>")
        self.assertEqual(recovery.unpack_recovery(raw), {"x.ddp": b"<x/>"})

    def test_not_a_zip(self) -> None:
        with self.assertRaises(recovery.RecoveryFormatError):
            recovery.unpack_recovery(b"definitely not a zip")

    def test_never_overwrites(self) -> None:
        out = temp_dir(self)
        recovery.write_backup(out, b"raw", {"a.ddp": b"1"})
        with self.assertRaises(FileExistsError):
            recovery.write_backup(out, b"raw", {"a.ddp": b"2"})
        self.assertEqual((out / "a.ddp").read_bytes(), b"1")


BACKUP_SOURCE = b"""<?xml version="1.0"?>\r
<DragonDropIR Version="4" DragonVersion="2.3.36.0"><Project Type="9"><Preview xmlns:dt="urn:schemas-microsoft-com:datatypes" dt:dt="bin.base64" Length="3">QUJD</Preview><Library><GTLView><Item ID="1" Static="1"><Graphic RefID="7"/></Item><Item ID="2" Static="0"><Graphic RefID="7"/><Graphic RefID="8"/><KeywordList/></Item></GTLView><PageContext><Item ID="3"><GTLView RefID="2"/></Item></PageContext><Graphic><Item ID="7" Behavior="0"><Font Text="a"/></Item><Item ID="8" Behavior="1"/></Graphic></Library><Zone Key="1"/></Project></DragonDropIR>\r
"""


class BackupProjectTest(unittest.TestCase):
    """Format 2 as CDEPrjFile::Save writes it for the unit (recovery.backup_project)."""

    def test_format_2(self) -> None:
        expected = b"""<?xml version="1.0"?>\r
<DragonDropIR Version="2" DragonVersion="2.3.36.0"><Project Type="9"><Library><GTLView><Item ID="1" Static="1"></Item><Item ID="2" Static="0"><Graphic ID="7" Behavior="0"><Font Text="a"/></Graphic><Graphic ID="8" Behavior="1"/><KeywordList/></Item></GTLView><PageContext><Item ID="3"><GTLView RefID="2"/></Item></PageContext></Library><Zone Key="1"/></Project></DragonDropIR>\r
"""
        self.assertEqual(recovery.backup_project(BACKUP_SOURCE), expected)

    def test_already_format_2(self) -> None:
        """A backup read from a unit goes back unchanged; one that still has references can't."""
        backup = recovery.backup_project(BACKUP_SOURCE)
        self.assertEqual(recovery.backup_project(backup), backup)
        with self.assertRaises(ddp.DdpError):
            recovery.backup_project(BACKUP_SOURCE.replace(b'Version="4"', b'Version="2"', 1))

    def test_zipped_under_the_file_name(self) -> None:
        raw = recovery.project_backup("/some/where/House.ddp", BACKUP_SOURCE)
        self.assertEqual(recovery.unpack_recovery(raw), {"House.ddp": recovery.backup_project(BACKUP_SOURCE)})

    def test_refuses_what_it_cannot_convert(self) -> None:
        cases = {
            "format 3": BACKUP_SOURCE.replace(b'Version="4"', b'Version="3"', 1),
            "missing graphic": BACKUP_SOURCE.replace(b'RefID="8"', b'RefID="9"'),
            "reference outside views": BACKUP_SOURCE.replace(b'<Zone Key="1"/>', b'<Zone><Graphic RefID="7"/></Zone>'),
            "no library": BACKUP_SOURCE.replace(b"<Graphic><Item", b"<Other><Item").replace(b"</Graphic></Library>", b"</Other></Library>"),
        }
        for name, ddp_bytes in cases.items():
            with self.subTest(name), self.assertRaises(ddp.DdpError):
                recovery.backup_project(ddp_bytes)


def _command(name: str, amp: int | None, params: tuple[int, ...] = (), routing: str = "",
             data: bytes = b"") -> str:
    routing = routing or '<RoutingInfo Type="3" EventInputMapping="0"><OutputList><Output Value="1"/></OutputList></RoutingInfo>'
    kind, extra = ("6", f' AmpCmd="{amp}"') if amp is not None else ("13", "")
    ir = f'<IR><Data Length="{len(data)}">{binascii.b2a_base64(data, newline=False).decode()}</Data></IR>' if data else ""
    parameters = "".join(f"<Parameter>{value}</Parameter>" for value in params)
    # Dragon writes a Go to Page's target page as <PageContext> after its parameters.
    page = f'<PageContext RefID="{params[0]}"/>' if amp == 38 else ""
    return f'<Command Type="{kind}" Name="{name}"{extra}>{ir}{routing}{parameters}{page}</Command>'


PWR_ON = _command("Pwr On", 0, (1,))
SOURCE_1 = _command("Select Source 1", 14, (1,))
GO_TO_PAGE_4 = _command("Go to Page", 38, (4, 4),
    '<RoutingInfo Type="0" EventInputMapping="1"><OutputList><Output Value="0"/></OutputList></RoutingInfo>')
BUILD_PROJECT = f"""<DragonDropIR Version="4"><Project Type="9"><Library>
<GTLView>
<Item ID="30" Key="3"><GTL><Item><Macro>{PWR_ON}{SOURCE_1}{_command("Go to Page", 38, (5, 5),
    '<RoutingInfo Type="0" EventInputMapping="1"><OutputList><Output Value="0"/></OutputList></RoutingInfo>')}
</Macro><PageContext RefID="4"/></Item></GTL></Item>
<Item ID="40" Key="13"><GTL><Item><Macro>{_command("Toggle Pwr", 1)}</Macro><Macro>{_command("AB", None,
    routing='<RoutingInfo Type="5" RS232SystemPort="1" EventInputMapping="1"><OutputList><Output Value="0"/></OutputList></RoutingInfo>',
    data=b"AB")}</Macro></Item></GTL></Item>
<Item ID="50" Key="11"><GTL><Item><Macro>{PWR_ON}</Macro></Item></GTL></Item>
</GTLView>
<PageContext>
<Item ID="2" Key="2" IncludeUniversal="1"><GTLView RefID="30"/></Item>
<Item ID="4" Key="4" IncludeUniversal="1"><GTLView RefID="40"/></Item>
<Item ID="5" Key="5" IncludeUniversal="0"><GTLView RefID="50"/></Item>
</PageContext></Library>
<Zone Key="1"><Keypad Address="1"><UniversalPage><PageContext RefID="2"/></UniversalPage></Keypad>
<RC68List><RC68 CommandCode="0"><Macro>{PWR_ON}{SOURCE_1}</Macro></RC68></RC68List></Zone>
</Project></DragonDropIR>""".encode()


class BuildTest(unittest.TestCase):
    """Expected bytes worked out by hand from CDEPrjBuilderMrc88's order: the source button's
    Go to Page target (page 5) is built before its own page (4); universal buttons come
    first on page 4; equal headers, commands and macros are shared. Options needs all eight
    zones, so it has its own test."""

    def test_tables(self) -> None:
        with mock.patch.object(build, "_options", return_value=bytes(records.OPTIONS_BYTES)), \
                mock.patch.object(build.ProjectBuilder, "_icons"):
            built = build.build_project(ddp.parse_ddp(BUILD_PROJECT))
        expected = {
            "E": "01000003 03020000 03000000 03400100",
            "H": "03000005 0300060001 0300060e00 0300062605 02000601 04000d024142",
            "D": "01000005 0100040004 030004000400040009 0008000e 0100040013 01000c0017"
                 " 020004000400040009",
            "C": "0100000200 0001000b0004 0003 0003000d002d 00090016001b",
            "B": "02000001 020405000b0005",
            "A": "01000004 0400010203 0004000400040004",
            "M": "010001 0004",
            "G": "010001 01000020",
            "F": "010001 0003",
            "K": "0100 00",
            "J": "010002 0000 0000",
            "L": "0100",
            # Source button key 3 (entry 0) reaches page 4, where button 40 (key 13) has a
            # second macro: byte 1, bit 5.
            "I": "002000" + "00" * 189,
        }
        for wire, hex_bytes in expected.items():
            with self.subTest(table=wire):
                self.assertEqual(built[wire].hex(), bytes.fromhex(hex_bytes).hex())

    def test_unported_features_fail(self) -> None:
        for old, new in (
            (b"<Parameter>5</Parameter><Parameter>5</Parameter>", b"<Parameter>5</Parameter><Parameter>6</Parameter>"),
            (b'<Command Type="6" Name="Toggle Pwr"', b'<Command Type="3" Name="Delay"'),
            (b"</Project>", b'<Options Expanded="1"/></Project>'),
            (b"</Project>", b"<SenseSetup><Triggers><SenseSetup Key=\"1\"><Macro/></SenseSetup></Triggers></SenseSetup></Project>"),
            (b"</Project>", b"<Rs232List><Rs232/></Rs232List></Project>"),
            (b'<Item ID="30" Key="3">', b'<Item ID="30" Key="2">'),
            (b'<Zone Key="1">', b'<Zone Key="9">'),
            (b'</Macro><PageContext RefID="4"/>', f'{GO_TO_PAGE_4}</Macro><PageContext RefID="4"/>'.encode()),
        ):
            with self.subTest(new=new), self.assertRaises(build.BuildError):
                build.build_project(ddp.parse_ddp(BUILD_PROJECT.replace(old, new)))


def _routing(kind: int, outputs: tuple[int, ...] = (), port: int = 0) -> ddp.Routing:
    return ddp.Routing(type=kind, outputs=outputs, rs232_port=port, input_mapping=1)


def _ir(kind: int, *irs: bytes, routing: ddp.Routing | None = None, repeat: int = 0) -> ddp.Command:
    return ddp.Command(name=f"type {kind}", brand="", component="", type=kind, amp_command=None,
                       ir_bytes=sum(map(len, irs)), routing=routing or _routing(4), irs=irs, repeat=repeat)


class CommandDataTest(unittest.TestCase):
    """CDEPrjBuilderMrc::BuildMacro / BuildCommand for commands with IR codes, repeats and
    delays, and the CmdHeader output bytes real and test projects confirmed."""

    LEARNED = b"\x4e\x07\x07"

    def macro(self, *commands: ddp.Command) -> dict[str, bytes]:
        builder = build.ProjectBuilder(ddp.parse_ddp(BUILD_PROJECT))
        builder._macro(commands, ddp.Zone(key=2, name="", keypad=None, rc68_macros=0))
        return tables.build_tables(builder.tables[i] for i in (0x00, 0x01))

    def test_ir_commands(self) -> None:
        amp_to_zone_7 = ddp.Command(name="Power", brand="", component="", type=6, amp_command=0,
                                    ir_bytes=0, routing=_routing(1, (7,)), parameters=(1,))
        built = self.macro(
            _ir(1, self.LEARNED),
            _ir(14, b"\x07\x01\x62"),
            # Same bytes as the learned code: Dragon shares the record across command types.
            _ir(13, self.LEARNED, routing=_routing(5, port=1)),
            amp_to_zone_7,
        )
        # Headers: IR routing (type 4) has no output bytes; RS-232 without an output sends
        # port, 0; zone output 7 from zone 2 is 06, output - 1, 0.
        self.assertEqual(built["E"].hex(), "01000003" "03000000" "03400100" "03060600")
        self.assertEqual(built["H"].hex(), "03000003" "0500" "01004e0707" "0500" "0e00070162" "0300" "060001")

    def test_toggles_repeats_delays(self) -> None:
        """Bytes a harness capture of a test project confirmed (#3)."""
        delay = ddp.Command(name="Delay", brand="", component="", type=3, amp_command=None, ir_bytes=0,
                            routing=_routing(0), delay_ms=2500)
        # Repeat only applies to commands with IR codes; routing type 2 is 04, 00, output - 1.
        amp_type_2 = ddp.Command(name="Power", brand="", component="", type=6, amp_command=0, ir_bytes=0,
                                 routing=_routing(2, (5,)), parameters=(1,), repeat=4)
        built = self.macro(_ir(1, self.LEARNED, b"\x4e\x07\x08", repeat=3), delay, amp_type_2)
        self.assertEqual(built["E"].hex(), "01000002" "03000000" "03040004")
        # A repeat record before each code (shared by dedupe), toggle flag 1, then 2 s and 5 tenths.
        self.assertEqual(built["H"].hex(), "03000006" "0300050003" "0500" "01014e0707" "0500" "01014e0708"
                         "0300030002" "0300250005" "0300060001")

    def test_routing_conditions(self) -> None:
        """Headers a harness capture of a test project confirmed (#3): 0x80 in the type field,
        then the count and one byte per condition. An empty list is no conditions."""
        def header(*conditions: tuple[int, int, int, int]) -> str:
            routing = ddp.Routing(type=3, outputs=(2,), rs232_port=0, input_mapping=1,
                                  conditions=tuple(ddp.Condition(*c) for c in conditions))
            command = ddp.Command(name="Power", brand="", component="", type=6, amp_command=0, ir_bytes=0,
                                  routing=routing)
            return build._routing_bytes(command, ddp.Zone(key=2, name="", keypad=None, rc68_macros=0)).hex()

        self.assertEqual(header((1, 1, 3, 1)), "8200000153")
        self.assertEqual(header((2, 0, 5, 2), (0, 1, 15, 1)), "82000002a54f")
        self.assertEqual(header((0, 0, 0, 1)), "8200000100")
        self.assertEqual(header(), "020000")
        for condition in ((3, 0, 0, 1), (0, 2, 0, 1), (0, 0, 16, 1), (0, 0, 0, 0)):
            with self.subTest(condition=condition), self.assertRaises(build.BuildError):
                header(condition)

    def test_parse_conditions(self) -> None:
        element = ET.fromstring('<RoutingInfo Type="3"><OutputList/><ConditionList>'
                                '<Condition Type="2" Trigger="0" Value="5" LogicalOperator="2"/>'
                                '</ConditionList></RoutingInfo>')
        routing = ddp._routing(element)
        assert routing is not None
        self.assertEqual((routing.conditions, routing.other_children), ((ddp.Condition(2, 0, 5, 2),), False))
        empty = ddp._routing(ET.fromstring('<RoutingInfo Type="3"><ConditionList/><Other/></RoutingInfo>'))
        assert empty is not None
        self.assertEqual((empty.conditions, empty.other_children), ((), True))

    def test_go_to_page(self) -> None:
        """A harness capture of the first sample with per-slot parameters that differ (#3): the
        byte sent is the first parameter, pages are followed by <PageContext>, and records are
        only shared by commands with the same parameters and page."""
        def go_to(parameters: tuple[int, ...], page: int | None) -> ddp.Command:
            return ddp.Command(name="Go to Page", brand="", component="", type=6, amp_command=38, ir_bytes=0,
                               routing=_routing(0), parameters=parameters, page=page)

        built = self.macro(go_to((5, 5), 5), go_to((5, 5), 5), go_to((5, 6), 5), go_to((5, 5), 6))
        self.assertEqual(built["H"].hex(), "03000003" + "0300062605" * 3)
        self.assertEqual(build._go_to_pages((go_to((9, 9), 7), go_to((8,), 6))), [7, 6])
        with self.assertRaises(build.BuildError):
            build._go_to_pages((go_to((5,), None),))

    def test_amp_parameters(self) -> None:
        """GetDeviceParameters; each pair is in a harness capture of a test project (#3)."""
        for amp, parameters, expected in (
            (2, (40,), 40),  # Set Volume: as is
            (2, (10, 20, 30), 10),  # one value per keypad slot: the first is sent
            (5, (7,), 7), (5, (0,), 0), (5, (-6,), 0x26),  # Set Balance: sign and magnitude
            (8, (4,), 9), (8, (-3,), 5), (8, (-14,), 0), (11, (14,), 14),  # Set Treble/Bass
            (14, (3,), 2), (0x21, (6,), 5), (0x22, (3,), 2),  # one-based
            (17, (1,), 1),
        ):
            command = ddp.Command(name="amp", brand="", component="", type=6, amp_command=amp, ir_bytes=0,
                                  parameters=parameters)
            with self.subTest(amp=amp, parameters=parameters):
                self.assertEqual(build._amp_parameters(command), (expected,))
        for amp, value in ((2, 256), (14, 0), (5, -300)):
            command = ddp.Command(name="amp", brand="", component="", type=6, amp_command=amp, ir_bytes=0,
                                  parameters=(value,))
            with self.subTest(amp=amp, value=value), self.assertRaises(build.BuildError):
                build._amp_parameters(command)

    def test_delay_parts(self) -> None:
        for ms, parts in ((3000, ["030003"]), (800, ["250008"]), (1050, ["030001", "250000"]), (0, [])):
            command = ddp.Command(name="Delay", brand="", component="", type=3, amp_command=None, ir_bytes=0,
                                  delay_ms=ms)
            with self.subTest(ms=ms):
                self.assertEqual([part.hex() for part in build._delay_bytes(command)], parts)

    def test_refusals(self) -> None:
        for command in (
            _ir(1, self.LEARNED, b"\x4e\x07\x08", b"\x4e\x07\x09"),  # three codes
            _ir(1),  # IR command type without a code
            _ir(0x13, self.LEARNED),  # sent as IR by Dragon, not seen in a project yet
            _ir(1, self.LEARNED, routing=_routing(1, (3, 4))),
            ddp.Command(name="Delay", brand="", component="", type=3, amp_command=None, ir_bytes=0,
                        routing=_routing(0), delay_ms=256_000),
        ):
            with self.subTest(command=command), self.assertRaises(build.BuildError):
                self.macro(command)

    def test_parse(self) -> None:
        xml = (b'<DragonDropIR Version="4"><Project Type="9"><Library><GTLView><Item ID="1" Key="3">'
               b'<GTL><Item><Macro><Command Type="1" Name="Power" Repeat="3"><IR><Data>AQI=</Data></IR>'
               b'<IR><Data>Aw==</Data></IR></Command><Command Type="3" DelayLength="2500"/>'
               b'<Command Type="6" AmpCmd="38"><Parameter>9</Parameter><PageContext RefID="4"/></Command></Macro></Item></GTL></Item></GTLView></Library>'
               b'</Project></DragonDropIR>')
        command, delay, go_to = ddp.parse_ddp(xml).buttons[1].commands
        self.assertEqual((command.irs, command.repeat, command.ir_bytes), ((b"\x01\x02", b"\x03"), 3, 3))
        self.assertEqual(delay.delay_ms, 2500)
        self.assertEqual((go_to.parameters, go_to.page, command.page), ((9,), 4, None))


WHITE, BLACK = (255, 255, 255), (0, 0, 0)


def _png(rows: list[list[tuple[int, int, int]]]) -> bytes:
    """An 8-bit RGBA PNG; row y uses filter y % 5, so the decoder meets every filter."""
    bpp, raw, previous = 4, bytearray(), bytearray(len(rows[0]) * 4)
    for y, row in enumerate(rows):
        line = bytearray(b"".join(bytes((*pixel, 0 if pixel == BLACK else 255)) for pixel in row))
        kind = y % 5
        out = bytearray()
        for x, value in enumerate(line):
            left = line[x - bpp] if x >= bpp else 0
            up_left = previous[x - bpp] if x >= bpp else 0
            predictor = (0, left, previous[x], (left + previous[x]) // 2,
                         icons._paeth(left, previous[x], up_left))[kind]
            out.append((value - predictor) & 0xFF)
        raw += bytes([kind]) + out
        previous = line

    def chunk(kind: bytes, body: bytes) -> bytes:
        return len(body).to_bytes(4, "big") + kind + body + zlib.crc32(kind + body).to_bytes(4, "big")

    header = len(rows[0]).to_bytes(4, "big") + len(rows).to_bytes(4, "big") + bytes((8, 6, 0, 0, 0))
    return icons.PNG_SIGNATURE + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b"")


def _icon(*lit: tuple[int, int]) -> bytes:
    return _png([[BLACK if (x, y) in lit else WHITE for x in range(31)] for y in range(9)])


class IconTest(unittest.TestCase):
    """CDEPrjTableIconSetMrc88::CRecord::BuildTopData / BuildBottomData."""

    def test_png_filters(self) -> None:
        rows = [[(x * 8 % 256, y * 28, (x + y) % 7) for x in range(31)] for y in range(9)]
        self.assertEqual(icons.png_pixels(_png(rows)), rows)

    def test_icon_set(self) -> None:
        images = [_icon((slot, 0), (30, 7), (2, 8)) for slot in range(8)]
        top, bottom = icons.icon_set_data(images)
        expected_top, expected_bottom = bytearray(256), bytearray(256)
        for slot in range(8):
            expected_top[slot * 31 + slot] |= 0x01
            expected_top[slot * 31 + 30] |= 0x80
            expected_bottom[slot * 31 + 2] = 1
        for half in (expected_top, expected_bottom):
            half[0xFE:] = xantech_crc16(bytes(half[:0xFE])).to_bytes(2, "little")
        self.assertEqual((top.hex(), bottom.hex()), (expected_top.hex(), expected_bottom.hex()))

    def test_png_writer(self) -> None:
        lit = [[(x * y) % 3 == 0 for x in range(31)] for y in range(9)]
        image = icons.icon_png(lit)
        self.assertEqual(icons.lit_pixels(image), lit)
        self.assertEqual(icons.lit_pixels(_icon((4, 2))), [[(x, y) == (4, 2) for x in range(31)] for y in range(9)])
        top, _ = icons.icon_set_data([image] * 8)
        self.assertEqual(top[0], sum(1 << y for y in range(8) if lit[y][0]))
        with self.assertRaises(icons.IconError):
            icons.icon_png([[True] * 31, [True] * 30])

    def test_refusals(self) -> None:
        for images in ([_icon()] * 7, [_png([[WHITE] * 30] * 9)] * 8, [b"BM not a png"] * 8):
            with self.subTest(len(images)), self.assertRaises(icons.IconError):
                icons.icon_set_data(images)


def _icon_buttons(first_id: int, icon_id: int) -> str:
    return "".join(
        f'<Item ID="{first_id + i}" Key="{3 + i}"><GTL><Item/></GTL><IconList><GTLView RefID="{icon_id + i}"/></IconList></Item>'
        for i in range(8)
    )


ICON_GRAPHICS = {70 + i: _icon((i, i)) for i in range(8)} | {80 + i: _icon((0, 0)) for i in range(8)}
ICON_PROJECT = f"""<DragonDropIR Version="4"><Project Type="9"><Library><GTLView>
{_icon_buttons(30, 50).replace('<GTL><Item/></GTL>', '<GTL><Item><PageContext RefID="11"/></Item></GTL>', 1)}
{_icon_buttons(40, 60)}
{"".join(f'<Item ID="{50 + i}" Key="0"><Graphic RefID="{70 + i}"/></Item><Item ID="{60 + i}" Key="0"><Graphic RefID="{80 + i}"/></Item>' for i in range(8))}
</GTLView><PageContext>
<Item ID="2" Key="2">{"".join(f'<GTLView RefID="{30 + i}"/>' for i in range(8))}</Item>
{"".join(f'<Item ID="{11 + i}" Key="{11 + i}"/>' for i in range(8))}
<Item ID="20" Key="20">{"".join(f'<GTLView RefID="{40 + i}"/>' for i in range(8))}</Item>
</PageContext><Graphic>
{"".join(f'<Item ID="{gid}"><ImageData><Data Length="{len(png)}">{binascii.b2a_base64(png, newline=False).decode()}</Data></ImageData></Item>' for gid, png in ICON_GRAPHICS.items())}
</Graphic></Library>
<Zone Key="1"><Keypad Address="1"><UniversalPage><PageContext RefID="2"/></UniversalPage></Keypad></Zone>
</Project></DragonDropIR>"""
# Sources 2-8 link to pages 12-18; source 1 links to page 11 and jumps to page 20 (own icons).
ICON_PROJECT = ICON_PROJECT.replace(
    '<Item ID="30" Key="3"><GTL><Item><PageContext RefID="11"/></Item></GTL>',
    f'<Item ID="30" Key="3"><GTL><Item><Macro>{_command("Go to Page", 38, (20, 20))}</Macro><PageContext RefID="11"/></Item></GTL>',
)
for _i in range(1, 8):
    ICON_PROJECT = ICON_PROJECT.replace(
        f'<Item ID="{30 + _i}" Key="{3 + _i}"><GTL><Item/></GTL>',
        f'<Item ID="{30 + _i}" Key="{3 + _i}"><GTL><Item><PageContext RefID="{11 + _i}"/></Item></GTL>',
    )


class IconTablesTest(unittest.TestCase):
    """BuildGlobalIconSetRecord, BuildIconZoneUsageTable, BuildIconZoneSourcePageMap*."""

    def build(self, project: str) -> dict[str, bytes]:
        with mock.patch.object(build, "_options", return_value=bytes(records.OPTIONS_BYTES)):
            return build.build_project(ddp.parse_ddp(project.encode()))

    def test_tables(self) -> None:
        built = self.build(ICON_PROJECT)
        global_set = icons.icon_set_data([ICON_GRAPHICS[70 + i] for i in range(8)])
        page_set = icons.icon_set_data([ICON_GRAPHICS[80 + i] for i in range(8)])
        self.assertEqual(built[":"], bytes.fromhex("010000020200") + b"".join(global_set + page_set))
        self.assertEqual(built[";"].hex(), "01000001" "02" "0006" "0206")
        # Source key 3 reaches page 11 (no icons: position 0) and page 20 (position 1).
        self.assertEqual(built["<"].hex(), "01000008" "02000b0114" + "".join(f"0100{p:02x}" for p in range(12, 19)))
        offsets = [4] + [9 + 3 * i for i in range(7)]
        self.assertEqual(built["="].hex(), "01000008" + "".join(f"{offset:04x}" for offset in offsets))

    def test_format_2_backup(self) -> None:
        """The unit's backup copy has its graphics inline (format 2); it builds the same."""
        backup = recovery.backup_project(ICON_PROJECT.encode()).decode()
        self.assertNotIn("RefID=\"70\"", backup)
        built, original = self.build(backup), self.build(ICON_PROJECT)
        for wire in ":;<=":
            with self.subTest(table=wire):
                self.assertEqual(built[wire], original[wire])

    def test_refusals(self) -> None:
        for old, new in (
            ('<IconList><GTLView RefID="50"/></IconList>', ""),  # a set of 7
            ('<IconList><GTLView RefID="50"/></IconList>', '<IconList><GTLView RefID="50"/><GTLView RefID="51"/></IconList>'),
            # Source key 4 reaches pages 12 and 13, both without icons: both at position 0.
            ('<PageContext RefID="12"/>', f'<Macro>{_command("Go to Page", 38, (13, 13))}</Macro><PageContext RefID="12"/>'),
        ):
            with self.subTest(new=new[:40]), self.assertRaises(build.BuildError):
                self.build(ICON_PROJECT.replace(old, new, 1))


def _rs232(port: int, baud: int, driver: int, extra: str = "", inner: str = "") -> str:
    return (f'<RS232Settings Port="{port}" BaudRate="{baud}" DataBits="3" Parity="2" StopBits="1"'
            f' DriverType="{driver}" DeviceID="0"{extra}>{inner}</RS232Settings>')


def _router(default: str, ports: str) -> str:
    return f"<RS232Router {default}>{ports}</RS232Router>"


OPTIONS_ZONES = "".join(
    f'<Zone Key="{key}" PreampVolume="{2 if key == 2 else 0}" IrLoopBackEnabled="{int(key == 3)}">'
    f'<Keypad Address="1" GroupCode="{20 + key}"/>'
    '<SubZoneKeypadList><SubZoneKeypad Key="0" Value="0"/></SubZoneKeypadList></Zone>'
    for key in range(1, 9)
)
OPTIONS_PROJECT = f"""<DragonDropIR Version="4"><Project Type="9">{OPTIONS_ZONES}
<Options Expanded="0" IRRouting="1" Backlight="7">
<MonitorLockoutSettings PriorityLockoutEnabled="1" WholeHouseEnabled="0"><SourceMonitorLockout/><ZoneAdministrator/></MonitorLockoutSettings>
<ZoneLinking/><DualTuner Output1Source="1" Output2Source="9"/>
<ZoneAudioInput PrimaryAudioEnabled="1" SecondaryAudioEnabled="0"/>
<PagingOptions AudioSource="7" ControlSource="6" SwitchType="0" Enabled="0" Length="0"/>
<Rs232Options>
<PrimaryRs232Port>{_rs232(0, 6, 2, ' RouterDefaultPortEnabled="0"',
    _router('RouterDefaultPortEnabled="0" RouterDefaultPort="0"', _rs232(2, 4, 1)))}</PrimaryRs232Port>
<SecondaryRs232Port>{_rs232(0, 7, 6, ' RouterDefaultPortEnabled="0"',
    _router('RouterDefaultPortEnabled="1" RouterDefaultPort="3"', _rs232(8, 5, 0)))}</SecondaryRs232Port>
</Rs232Options>
<MusicServer><Output Port="0" SourceConnectd="0" Source="1" ZoneAudioConnected="0" ZoneAudioInput="1"/></MusicServer>
<iPortList><iPort key="1" Enabled="0" SourceConnected="0" Source="1"/></iPortList>
</Options>
<SenseSetup><Triggers><SenseSetup Key="1" DebounceSetting="1"/><SenseSetup Key="8" DebounceSetting="5"/></Triggers></SenseSetup>
</Project></DragonDropIR>""".encode()


class OptionsTest(unittest.TestCase):
    """Byte offsets from the CDEPrjFirmwareOptionsMrc88Base accessors; the sample projects
    check the rest against Dragon."""

    def test_options(self) -> None:
        expected = bytearray(records.OPTIONS_BYTES)
        expected[0x00] = 0b10010  # IR routing, zone audio input; whole house off
        expected[0x02] = expected[0x03] = 0xFF  # priority lockout
        expected[0x04:0x0C] = bytes(range(21, 29))  # RC68 group codes
        expected[0x55] = 7  # backlight
        expected[0x56:0x5E] = bytes((0x05, *[0x30] * 6, 0x7F))  # debounce
        expected[0x6A] = 0b100  # IR loopback, zone 3
        expected[0x6B:0x70] = bytes((6, 3, 1, 2, 2))  # primary: baud, data, stop, parity, driver
        expected[0x72:0x77] = bytes((7, 3, 1, 2, 3))  # secondary, DriverType 6 -> 3
        expected[0x78] = 0xFF  # primary router: no default port
        # Primary router port 2: baud, parity, data bits, stop bits, driver blocks of 8.
        for block, value in zip((0x79, 0x81, 0x89, 0x91, 0x99), (4, 2, 3, 1, 1), strict=True):
            expected[block + 1] = value
        expected[0xA2] = 3  # secondary router default port
        for block, value in zip((0xA3, 0xAB, 0xB3, 0xBB, 0xC3), (5, 2, 3, 1, 0), strict=True):
            expected[block + 7] = value
        expected[0xCB:0xCD] = bytes((0, 0xFF))  # dual tuner (primary driver 2): source 1, none
        expected[0xCE] = 2  # zone 2 preamp
        built = build._options(ddp.parse_ddp(OPTIONS_PROJECT))
        self.assertEqual(built.hex(), bytes(expected).hex())

    def links(self, items: str) -> bytes:
        project = OPTIONS_PROJECT.replace(b"<ZoneLinking/>", f"<ZoneLinking>{items}</ZoneLinking>".encode(), 1)
        return build._options(ddp.parse_ddp(project))

    def test_zone_links(self) -> None:
        """The bytes Dragon wrote for a static 6-4, dynamic 1-2 and static 3-8 link."""
        built = self.links('<Item Zone1="6" Zone2="4" LinkType="2"/><Item Zone1="1" Zone2="2" LinkType="1"/>'
                           '<Item Zone1="3" Zone2="8" LinkType="2"/>')
        unlinked = build._options(ddp.parse_ddp(OPTIONS_PROJECT))
        changed = {i: built[i] for i in range(len(built)) if built[i] != unlinked[i]}
        self.assertEqual(changed, {0x0C: 0x02, 0x0E: 0x01, 0x30: 0x80, 0x32: 0x20, 0x36: 0x08, 0x3A: 0x04})

    def test_zone_link_replaced_or_removed(self) -> None:
        """One type per pair, in either order: a later item wins, and type 0 unlinks."""
        static = self.links('<Item Zone1="4" Zone2="6" LinkType="2"/>')
        self.assertEqual(self.links('<Item Zone1="4" Zone2="6" LinkType="1"/><Item Zone1="6" Zone2="4" LinkType="2"/>'), static)
        self.assertEqual(self.links('<Item Zone1="4" Zone2="6" LinkType="2"/><Item Zone1="6" Zone2="4" LinkType="0"/>'),
                         build._options(ddp.parse_ddp(OPTIONS_PROJECT)))
        for items in ('<Item Zone1="4" Zone2="4" LinkType="2"/>', '<Item Zone1="4" Zone2="9" LinkType="2"/>',
                      '<Item Zone1="4" Zone2="6" LinkType="3"/>'):
            with self.subTest(items=items), self.assertRaises(build.BuildError):
                self.links(items)

    def test_unported_options_fail(self) -> None:
        for old, new in (
            (b"<SourceMonitorLockout/>", b'<SourceMonitorLockout><Lockout Source="1" Zone="1"/></SourceMonitorLockout>'),
            (b'SwitchType="0" Enabled="0"', b'SwitchType="0" Enabled="1"'),
            (b'SourceConnectd="0"', b'SourceConnectd="1"'),
            (b'<iPort key="1" Enabled="0"', b'<iPort key="1" Enabled="1"'),
            (b'DriverType="6"', b'DriverType="7"'),
            (b'DriverType="6" DeviceID="0"', b'DriverType="6" DeviceID="1"'),
            (b'DriverType="2" DeviceID="0" RouterDefaultPortEnabled="0"', b'DriverType="2" DeviceID="0" RouterDefaultPortEnabled="1"'),
            (b'<SubZoneKeypad Key="0" Value="0"/>', b'<SubZoneKeypad Key="0" Value="1"/>'),
            (b'<DualTuner Output1Source="1" Output2Source="9"/>', b""),
            (b'<Zone Key="8"', b'<Zone Key="9"'),
            (b'<Keypad Address="1" GroupCode="21"/>', b""),
            (b'Backlight="7"', b'Backlight="300"'),
        ):
            with self.subTest(new=new), self.assertRaises(build.BuildError):
                build._options(ddp.parse_ddp(OPTIONS_PROJECT.replace(old, new, 1)))
        with self.assertRaises(build.BuildError):
            build._options(ddp.parse_ddp(BUILD_PROJECT))


class DdpTest(unittest.TestCase):
    def test_sample_project(self) -> None:
        project = ddp.parse_ddp(SAMPLE_PROJECT)
        self.assertEqual(len(project.zones), 1)
        zone = project.zones[0]
        self.assertEqual((zone.name, zone.keypad.address, zone.keypad.universal_page), ("Kitchen", 3, 2))
        self.assertEqual(project.pages[2].button_ids, (30,))
        self.assertEqual(project.buttons[30].commands[0].amp_command, 0)
        self.assertIn("Kitchen", ddp.summarize(project))

    def test_rejects_other_xml(self) -> None:
        with self.assertRaises(ddp.DdpError):
            ddp.parse_ddp(b"<html/>")
        with self.assertRaises(ddp.DdpError):
            ddp.parse_ddp(b"not xml")


class CliTest(unittest.TestCase):
    def run_cli(self, *argv: str) -> int:
        with contextlib.redirect_stdout(io.StringIO()):
            return cli.main(list(argv))

    def test_dry_runs(self) -> None:
        for command in ("probe", "whoami", "checksums", "warm", "cold", "verify"):
            with self.subTest(command):
                self.assertEqual(self.run_cli(command, "--dry-run"), 0)

    def test_flash_dry_runs_read_the_firmware_dir(self) -> None:
        folder = write_firmware_dir(temp_dir(self))
        for command in ("warm", "cold"):
            with self.subTest(command):
                self.assertEqual(self.run_cli(command, "--dry-run", "--firmware-dir", str(folder)), 0)
        (folder / fdl.DRAGON_PATHS["loader"]).unlink()
        self.assertEqual(self.run_cli("cold", "--dry-run", "--firmware-dir", str(folder)), 1)

    def test_explicit_files_override_the_firmware_dir(self) -> None:
        folder, other = write_firmware_dir(temp_dir(self)), temp_dir(self)
        in_dir, explicit = {}, {}
        for role, image in synthetic_images().items():
            first, *rest = image.segments
            changed = Segment(first.page, first.address, bytes([first.data[0] ^ 0xFF]) + first.data[1:])
            in_dir[role] = image.segments
            explicit[role] = (changed, *rest)
            write_fdl(other / role, explicit[role])
        used = {"warm": ("firmware", "updater"), "cold": ("firmware", "booter", "loader")}
        for command, roles in used.items():
            for overridden in [(role,) for role in roles] + [roles]:
                options = [part for role in overridden for part in (f"--{role}", str(other / role))]
                handler = mock.Mock(wraps=cli.COMMANDS[command])
                with self.subTest(command, overridden=overridden), mock.patch.dict(cli.COMMANDS, {command: handler}):
                    status = self.run_cli(command, "--dry-run", "--firmware-dir", str(folder), *options)
                    self.assertEqual(status, 0)
                    images = handler.call_args.args[2]
                    self.assertEqual(
                        {role: image.segments for role, image in images.items()},
                        {role: (explicit if role in overridden else in_dir)[role] for role in roles},
                    )

    def test_real_flash_refuses_missing_or_unknown_files(self) -> None:
        folder = write_firmware_dir(temp_dir(self))
        for command in (["warm"], ["cold", "--i-know-this-is-an-mrc88"], ["verify"]):
            for options, reason in (([], "--firmware-dir"), (["--firmware-dir", str(folder)], "not a known MRC88")):
                out = io.StringIO()
                with (
                    self.subTest(command=command, options=options),
                    contextlib.redirect_stdout(out),
                    mock.patch.object(cli, "SerialPort") as serial_port,
                ):
                    self.assertEqual(cli.main([*command, "--port", "/dev/does-not-exist", "--yes", *options]), 1)
                    self.assertIn(reason, out.getvalue())
                    serial_port.assert_not_called()

    def test_upload(self) -> None:
        project = temp_dir(self) / "Icons.ddp"
        project.write_text(ICON_PROJECT)
        with mock.patch.object(build, "_options", return_value=bytes(records.OPTIONS_BYTES)):
            self.assertEqual(self.run_cli("upload", str(project), "--dry-run"), 0)
            # A real port asks first; declining sends nothing (the device path never opens).
            with mock.patch("builtins.input", return_value="no"):
                self.assertEqual(self.run_cli("upload", str(project), "--port", "/dev/does-not-exist"), 1)
        project.write_text(ICON_PROJECT.replace('<Zone Key="1">', '<Zone Key="9">'))
        self.assertEqual(self.run_cli("upload", str(project), "--dry-run"), 1)  # BuildError, reported

    def test_control(self) -> None:
        self.assertEqual(self.run_cli("control", "--dry-run", "!1PR1+", "?1PR+"), 0)
        self.assertEqual(self.run_cli("control", "--dry-run", "!1PR1+", "!9PR1+"), 1)  # ERROR reply
        self.assertEqual(self.run_cli("control", "--dry-run", "!1PR1+", "PR1"), 1)  # refused before sending

    def test_remote_refuses_bad_names_before_serving(self) -> None:
        names = temp_dir(self) / "remote.toml"
        names.write_text('[zones]\n9 = "Attic"\n')
        self.assertEqual(self.run_cli("remote", "--dry-run", "--names", str(names)), 1)

    def test_real_cold_needs_unit_type_confirmation(self) -> None:
        # Refused before the port is opened, so the device path never has to exist.
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = cli.main(["cold", "--port", "/dev/does-not-exist", "--yes"])
        self.assertEqual(status, 1)
        self.assertIn("--i-know-this-is-an-mrc88", out.getvalue())

    def test_backup_dry_run_writes_files(self) -> None:
        out = temp_dir(self) / "backup"
        self.assertEqual(self.run_cli("backup", "--dry-run", "--out", str(out)), 0)
        self.assertEqual((out / "Simulated.ddp").read_bytes(), SAMPLE_PROJECT)
        self.assertTrue((out / "recovery.bin").is_file())
        self.assertEqual(self.run_cli("show", str(out / "Simulated.ddp")), 0)
        backup = str(out / "recovery.bin")
        self.assertEqual(self.run_cli("checksums", "--dry-run", "--backup", backup), 0)
        (out / "corrupt.bin").write_bytes(b"x" + (out / "recovery.bin").read_bytes()[1:])
        self.assertEqual(self.run_cli("checksums", "--dry-run", "--backup", str(out / "corrupt.bin")), 1)



def _dragon_data(data: bytes) -> str:
    text = binascii.b2a_base64(data, newline=False).decode()
    lines = "\n".join(text[i : i + 72] for i in range(0, len(text), 72))
    return (f'<Data xmlns:dt="urn:schemas-microsoft-com:datatypes" dt:dt="bin.base64" '
            f'Length="{len(data)}">{lines}</Data>')


EDIT_ICON = _icon((0, 0))
_ROUTE = ('<RoutingInfo Type="{}" RS232SystemPort="0" EventInputMapping="0" OverrideMonitorLockout="0" '
          'OverridePriorityLockout="0" iPortEnabled="0" iPortID="1">{}</RoutingInfo>')


def _dragon_amp(name: str, amp: int, *params: int, route: int = 3, outputs: str = '<Output Value="1"/>') -> str:
    parameters = "".join(
        f'<Parameter xmlns:dt="urn:schemas-microsoft-com:datatypes" dt:dt="i4">{v}</Parameter>' for v in params
    )
    return (f'<Command Type="6" AutoFillId="" Name="{name}" Brand="Xantech" Component="MRC88" Default="1" '
            f'AmpCmd="{amp}">{_ROUTE.format(route, f"<OutputList>{outputs}</OutputList>" if outputs else "<OutputList/>")}{parameters}</Command>')


TOGGLE_PWR, ALL_OFF = _dragon_amp("Toggle Pwr", 1), _dragon_amp("Pwr off All Zones", 25, route=0, outputs="")
TOGGLE_MUTE, SOURCE_5 = _dragon_amp("Toggle Mute", 16), _dragon_amp("Select Source 5", 14, 5)
TV_POWER = (f'<Command Type="1" AutoFillId="" Name="POWER" Brand="Sony" Component="TV" Default="0">'
            f'<IR>{_dragon_data(b"ir-code")}</IR>{_ROUTE.format(4, "<OutputList/>")}</Command>')
# A format-2 project laid out the way Dragon saves it (ddp.write_ddp gives it back unchanged).
EDIT_PROJECT = (
    '<?xml version="1.0"?>\n<DragonDropIR Version="2" DragonVersion="2.3.32.0"><Project Type="9"><Library>'
    '<GTLView><Item ID="30" Key="3" Name="Source 1"><GTL><Item ID="0" Key="0"><PageContext RefID="3"/></Item></GTL>'
    '<IconList><GTLView RefID="50"/></IconList></Item>'
    f'<Item ID="50" Key="0" Static="1"><Graphic ID="7"><ImageData>{_dragon_data(EDIT_ICON)}</ImageData></Graphic></Item>'
    f'<Item ID="40" Key="13" Name="Button_40"><GTL><Item ID="0" Key="0"><Macro Key="1">{TOGGLE_PWR}</Macro>'
    f'<Macro Key="2">{ALL_OFF}</Macro></Item></GTL></Item>'
    f'<Item ID="41" Key="15" Name="Button_41"><GTL><Item ID="0" Key="0"><Macro Key="1">{TOGGLE_MUTE}{TV_POWER}'
    f'</Macro></Item></GTL></Item><Item ID="42" Key="7" Name="Button_42"><GTL><Item ID="0" Key="0">'
    f'<Macro Key="1">{SOURCE_5}</Macro></Item></GTL></Item>'
    '</GTLView><PageContext><Item ID="2" Key="2" Name=""><GTLView RefID="30"/><GTLView RefID="42"/></Item>'
    '<Item ID="3" Key="3" IncludeUniversal="1" Name=""><GTLView RefID="40"/><GTLView RefID="41"/></Item>'
    '</PageContext></Library>'
    '<Zone Key="1" Name="Zone 1" PagingAction="0" PreampVolume="0" IrLoopBackEnabled="0"><Keypad Address="3"><UniversalPage>'
    '<PageContext RefID="2"/></UniversalPage></Keypad></Zone>'
    + "".join(f'<Zone Key="{z}" Name="Zone {z}" PagingAction="0" PreampVolume="0" IrLoopBackEnabled="0"/>' for z in (2, 3))
    + '<Options><ZoneLinking/></Options></Project></DragonDropIR>\n'
).replace("\n", "\r\n").encode()


class ProjectFileTest(unittest.TestCase):
    """The TOML project: export_project, then apply_project onto the base .ddp."""

    def export(self, ddp_bytes: bytes = EDIT_PROJECT) -> Path:
        folder = temp_dir(self)
        (folder / "base.ddp").write_bytes(ddp_bytes)
        text, files = projectfile.export_project(ddp_bytes, "base.ddp")
        (folder / "icons").mkdir()
        for name, data in files.items():
            (folder / name).write_bytes(data)
        (folder / "project.toml").write_text(text)
        return folder

    def edit(self, folder: Path, old: str, new: str) -> None:
        toml = folder / "project.toml"
        text = toml.read_text()
        self.assertEqual(text.count(old), 1, old)
        toml.write_text(text.replace(old, new))

    def test_writer_keeps_dragon_layout(self) -> None:
        self.assertEqual(ddp.write_ddp(ET.fromstring(EDIT_PROJECT)), EDIT_PROJECT)

    def test_unchanged_round_trip(self) -> None:
        folder = self.export()
        self.assertEqual(sorted(p.name for p in (folder / "icons").iterdir()), ["50.png"])
        applied = projectfile.apply_project(folder / "project.toml")
        self.assertEqual((applied.ddp, applied.changes), (EDIT_PROJECT, []))

    def test_edits(self) -> None:
        folder = self.export()
        self.edit(folder, "links = [\n]", 'links = [\n    { zones = [3, 1], type = "static" },\n'
                                          '    { zones = [1, 2], type = "dynamic" },\n]')
        self.edit(folder, 'name = "Zone 2"\npreamp = "variable"\nir_loopback = false',
                  'name = "Den & \\"Bar\\""\npreamp = "fixed"\nir_loopback = true')
        new_icon = _icon(*((x, 4) for x in range(31)))
        (folder / "icons" / "50.png").write_bytes(new_icon)
        applied = projectfile.apply_project(folder / "project.toml")
        self.assertEqual(len(applied.changes), 5)
        project = ddp.parse_ddp(applied.ddp)
        self.assertEqual(project.options.zone_links, ((1, 3, 2), (1, 2, 1)))
        zone = project.zones[1]
        self.assertEqual((zone.name, zone.preamp_volume, zone.ir_loopback), ('Den & "Bar"', 1, True))
        self.assertEqual(project.buttons[50].inline_image, new_icon)
        self.assertIn(b"&amp; &quot;Bar&quot;", applied.ddp)
        data = ET.fromstring(applied.ddp).find(".//Data").text
        self.assertTrue(all(len(line) <= projectfile.BASE64_LINE for line in data.split("\n")))
        # The edited file is laid out like Dragon's: exporting it again and applying is a no-op.
        again = self.export(applied.ddp)
        self.assertEqual(projectfile.apply_project(again / "project.toml").ddp, applied.ddp)
        # Removing every link empties <ZoneLinking> again.
        self.edit(again, '    { zones = [1, 3], type = "static" },\n    { zones = [1, 2], type = "dynamic" },\n', "")
        self.assertIn(b"<ZoneLinking/>", projectfile.apply_project(again / "project.toml").ddp)

    def test_refusals(self) -> None:
        cases = (
            ("[zones.1]", "colour = 1\n[zones.1]"),
            ("[zones.1]", "[zones.9]\nname = \"x\"\n[zones.1]"),
            ('preamp = "variable"\nir_loopback = false\n\n[zones.2]', 'preamp = "loud"\nir_loopback = false\n\n[zones.2]'),
            ("ir_loopback = false\n\n[zones.2]", 'ir_loopback = "yes"\n\n[zones.2]'),
            ("[zones.1]\nname = \"Zone 1\"", "[zones.1]\nname = \"a\\tb\""),
            ("links = [\n]", 'links = [{ zones = [1, 1], type = "static" }]'),
            ("links = [\n]", 'links = [{ zones = [1, 4], type = "static" }]'),
            ("links = [\n]", 'links = [{ zones = [1, 2], type = "both" }]'),
            ("links = [\n]", 'links = [{ zones = [1, 2], type = "static" }, { zones = [2, 1], type = "dynamic" }]'),
            ("[icons.50]", "[icons.30]\nimage = \"icons/50.png\"\n[icons.50]"),
        )
        for old, new in cases:
            with self.subTest(new=new):
                folder = self.export()
                self.edit(folder, old, new)
                with self.assertRaises(projectfile.ProjectFileError):
                    projectfile.apply_project(folder / "project.toml")
        folder = self.export()
        (folder / "icons" / "50.png").write_bytes(_png([[WHITE] * 30] * 9))
        with self.assertRaises(projectfile.ProjectFileError):
            projectfile.apply_project(folder / "project.toml")

    @staticmethod
    def ports_project(primary: int = 0, secondary: int = 2, router: int = 0) -> bytes:
        def port(driver: int, routed: int) -> str:
            return (f'<RS232Settings Port="0" BaudRate="5" DataBits="3" Parity="2" StopBits="0" '
                    f'DriverType="{driver}" DeviceID="0" RouterDefaultPortEnabled="{routed}"/>')
        options = (f"<Options><ZoneLinking/><Rs232Options><PrimaryRs232Port>{port(primary, router)}</PrimaryRs232Port>"
                   f"<SecondaryRs232Port>{port(secondary, 0)}</SecondaryRs232Port></Rs232Options></Options>")
        return EDIT_PROJECT.replace(b"<Options><ZoneLinking/></Options>", options.encode())

    def test_ports(self) -> None:
        base = self.ports_project()
        self.assertEqual(ddp.write_ddp(ET.fromstring(base)), base)
        folder = self.export(base)
        self.edit(folder, '[ports]\nprimary = "off"\nsecondary = "dual tuner"\n',
                  '[ports]\nprimary = "control"\nsecondary = "dual tuner"\n')
        applied = projectfile.apply_project(folder / "project.toml")
        self.assertEqual(applied.changes, ["port primary: control"])
        primary, secondary = ddp.parse_ddp(applied.ddp).options.rs232_ports
        self.assertEqual((primary.settings.driver_type, secondary.settings.driver_type), (1, 2))
        self.assertEqual(projectfile.load_project(folder / "project.toml")[0].ports,
                         {"primary": "control", "secondary": "dual tuner"})
        # A project without RS-232 ports gets no [ports] section.
        self.assertNotIn("[ports]", projectfile.export_project(EDIT_PROJECT, "base.ddp")[0])

    def test_port_refusals(self) -> None:
        cases = (
            ('secondary = "dual tuner"', 'secondary = "off"'),  # only off and control can be set
            ('primary = "off"', 'primary = "dual tuner"'),
            ('primary = "off"', 'primary = "on"'),
            ('primary = "off"', 'primary = "off"\ntertiary = "off"'),
        )
        for old, new in cases:
            with self.subTest(new=new):
                folder = self.export(self.ports_project())
                self.edit(folder, old, new)
                with self.assertRaises(projectfile.ProjectFileError):
                    projectfile.apply_project(folder / "project.toml")
        folder = self.export(self.ports_project(router=1))  # the port drives an RS-232 router
        self.edit(folder, 'primary = "off"', 'primary = "control"')
        with self.assertRaises(projectfile.ProjectFileError):
            projectfile.apply_project(folder / "project.toml")

    def test_other_layouts_are_rewritten(self) -> None:
        """Layout is not content: a project written with one root namespace declaration, ` />` and
        bare LFs, as one read back from a real unit was, comes out in Dragon's layout."""
        declaration = b' xmlns:dt="urn:schemas-microsoft-com:datatypes"'
        other = EDIT_PROJECT.replace(declaration, b"").replace(b"/>", b" />").replace(b"\r\n", b"\n")
        other = other.replace(b'DragonVersion="2.3.32.0"', b'DragonVersion="2.3.32.0"' + declaration)
        self.assertFalse(projectfile.is_dragon_layout(other))
        self.assertTrue(projectfile.is_dragon_layout(EDIT_PROJECT))
        self.assertEqual(projectfile.export_project(other, "base.ddp"), projectfile.export_project(EDIT_PROJECT, "base.ddp"))
        applied = projectfile.apply_project(self.export(other) / "project.toml")
        self.assertEqual((applied.ddp, applied.changes), (EDIT_PROJECT, [projectfile.LAYOUT_CHANGE]))

    def test_refuses_content_a_rewrite_would_lose(self) -> None:
        for extra in (b"<!-- note -->", b"<?note x?>"):
            with self.subTest(extra), self.assertRaisesRegex(projectfile.ProjectFileError, "would lose"):
                projectfile.export_project(EDIT_PROJECT.replace(b"<Library>", extra + b"<Library>"), "x.ddp")
        doctype = EDIT_PROJECT.replace(b"<DragonDropIR", b"<!DOCTYPE DragonDropIR><DragonDropIR", 1)
        with self.assertRaisesRegex(projectfile.ProjectFileError, "would lose"):
            projectfile.export_project(doctype, "x.ddp")

    def test_export_actions(self) -> None:
        text = (self.export() / "project.toml").read_text()
        self.assertIn('"toggle-mute" = { kind = "amp", name = "Toggle Mute", amp = 16, route = "current zone", '
                      'outputs = [1] }', text)
        self.assertIn('"sony-tv/power" = { kind = "ir", name = "POWER", device = "Sony TV", codes = 1, '
                      'route = "current source" }', text)
        self.assertIn('40 = { press = ["toggle-pwr"], hold = ["pwr-off-all-zones"] }  # POWER', text)
        self.assertIn('30 = { press = [], hold = [] }  # SOURCE 1', text)

    def test_edit_actions(self) -> None:
        folder = self.export()
        self.edit(folder, '"toggle-mute" = { kind = "amp", name = "Toggle Mute", amp = 16, route = "current zone", '
                          'outputs = [1] }', '"toggle-mute" = { route = "zone", outputs = [4] }\n'
                          '"select-source-6" = { like = "select-source-5", name = "Select Source 6", params = [6] }\n'
                          '"tv-power-x3" = { like = "sony-tv/power", repeat = 3 }')
        self.edit(folder, '30 = { press = [], hold = [] }', '30 = { press = ["select-source-6"], hold = ["tv-power-x3"] }')
        self.edit(folder, 'hold = ["pwr-off-all-zones"] }', 'hold = [] }')
        self.edit(folder, '41 = { press = ["toggle-mute", "sony-tv/power"]', '41 = { press = ["sony-tv/power", "toggle-mute"]')
        applied = projectfile.apply_project(folder / "project.toml")
        project = ddp.parse_ddp(applied.ddp)
        source, power, mute = (project.buttons[i].macros for i in (30, 40, 41))
        self.assertEqual([[(c.name, c.parameters) for c in m] for m in source],
                         [[("Select Source 6", (6,))], [("POWER", ())]])
        self.assertEqual(source[1][0].repeat, 3)
        self.assertEqual(len(power), 1)
        self.assertEqual([c.name for c in mute[0]], ["POWER", "Toggle Mute"])
        self.assertEqual((mute[0][1].routing.type, mute[0][1].routing.outputs), (1, (4,)))
        root = ET.fromstring(applied.ddp)
        new_macros = root.findall(".//GTLView/Item[@ID='30']/GTL/Item/Macro")
        self.assertEqual([m.get("Key") for m in new_macros], ["1", "2"])  # this file's convention
        self.assertTrue(root.find(".//GTLView/Item[@ID='30']//Command").get("Repeat") is None)
        self.assertEqual(next(iter(root.findall(".//Command[@Repeat]")[0].attrib)), "Repeat")  # Dragon writes it first
        again = self.export(applied.ddp)
        self.assertEqual(projectfile.apply_project(again / "project.toml").ddp, applied.ddp)

    def test_action_refusals(self) -> None:
        cases = (
            ("40 = { press = [\"toggle-pwr\"]", "40 = { press = []"),  # hold without press
            ('42 = { press = ["select-source-5"]', '42 = { press = ["nope"]'),
            ("[commands]", '[commands]\n"toggle-pwr" = { like = "toggle-mute" }'),
            ("[commands]", '[commands]\n"x" = { like = "nope" }'),
            ("[commands]", '[commands]\n"x" = { name = "new" }'),
            ("[commands]", '[commands]\n"x" = { like = "toggle-mute", amp = 3 }'),
            ("[commands]", '[commands]\n"x" = { like = "select-source-5", params = [1, 2] }'),
            ("[commands]", '[commands]\n"x" = { like = "sony-tv/power", repeat = 31 }'),
            ("[commands]", '[commands]\n"x" = { like = "toggle-mute", route = "elsewhere" }'),
            ("[commands]", '[commands]\n"x" = { like = "toggle-mute", delay_ms = 5 }'),
            ("[buttons]", "[buttons]\n99 = { press = [] }"),
            ("[buttons]", '[buttons]\n50 = { press = ["toggle-mute"] }'),  # an icon, not a button
        )
        for old, new in cases:
            with self.subTest(new=new):
                folder = self.export()
                self.edit(folder, old, new)
                with self.assertRaises(projectfile.ProjectFileError):
                    projectfile.apply_project(folder / "project.toml")

    def test_view(self) -> None:
        view = projectfile.project_view(EDIT_PROJECT)
        home = view.pages[0]
        self.assertEqual((home.id, home.title, home.zone, home.home), ("2", "zone 1 home page", 1, None))
        self.assertEqual([view.buttons[b].key for b in home.buttons], [3, 7])
        source = view.pages[1]
        self.assertEqual((source.id, source.title, source.zone, source.home), ("3", "zone 1, SOURCE 1 page", 1, "2"))
        self.assertEqual(source.buttons, ["40", "41"])
        self.assertEqual(view.buttons["40"], projectfile.Button(13, ["toggle-pwr"], ["pwr-off-all-zones"]))
        self.assertEqual(view.icons["50"].keys, [3])

    def test_load_shows_edits(self) -> None:
        folder = self.export()
        self.edit(folder, '"toggle-mute" = { kind = "amp", name = "Toggle Mute", amp = 16, route = "current zone", '
                          'outputs = [1] }', '"toggle-mute" = { route = "zone", outputs = [4] }\n'
                          '"mute-3" = { like = "toggle-mute", outputs = [3] }')
        self.edit(folder, '30 = { press = [], hold = [] }', '30 = { press = ["mute-3"] }')
        view, applied = projectfile.load_project(folder / "project.toml")
        self.assertEqual(view.buttons["30"].press, ["mute-3"])
        self.assertEqual(view.commands["toggle-mute"]["outputs"], [4])
        self.assertEqual(view.commands["mute-3"], {"kind": "amp", "name": "Toggle Mute", "amp": 16,
                                                   "route": "current zone", "outputs": [3], "like": "toggle-mute"})
        self.assertEqual(applied.changes, ["command toggle-mute: route zone, outputs [4]",
                                           "command mute-3: outputs [3]",
                                           "button 30: press", "button 41: press (edited command)"])

    def test_cli(self) -> None:
        folder = temp_dir(self)
        (folder / "base.ddp").write_bytes(EDIT_PROJECT)
        out = folder / "edit"
        run = CliTest.run_cli
        self.assertEqual(run(self, "export", str(folder / "base.ddp"), "--out", str(out)), 0)
        self.assertIn('base = "../base.ddp"', (out / "project.toml").read_text())
        self.assertEqual(run(self, "export", str(folder / "base.ddp"), "--out", str(out)), 1)  # never overwrites
        self.assertEqual(run(self, "apply", str(out / "project.toml"), "--out", str(folder / "new.ddp")), 0)
        self.assertEqual((folder / "new.ddp").read_bytes(), EDIT_PROJECT)
        self.assertEqual(run(self, "apply", str(out / "project.toml"), "--out", str(folder / "new.ddp")), 1)
        # upload applies the TOML before compiling; this project is too small to build.
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            self.assertEqual(cli.main(["upload", str(out / "project.toml"), "--dry-run"]), 1)
        self.assertIn("Applied to", log.getvalue())


class UiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = temp_dir(self)
        (self.folder / "base.ddp").write_bytes(EDIT_PROJECT)
        text, files = projectfile.export_project(EDIT_PROJECT, "base.ddp")
        (self.folder / "icons").mkdir()
        for name, data in files.items():
            (self.folder / name).write_bytes(data)
        (self.folder / "project.toml").write_text(text)
        self.server = ui.UiServer(self.folder / "project.toml")
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path: str, token: str | None = None, host: str | None = None) -> tuple[int, bytes]:
        return self.request("GET", path, token, host=host)

    def request(self, method: str, path: str, token: str | None = None, *, host: str | None = None,
                body: bytes | None = None, content_type: str = "application/json") -> tuple[int, bytes]:
        connection = http.client.HTTPConnection(ui.LOCALHOST, self.server.port, timeout=5)
        self.addCleanup(connection.close)
        headers = {ui.TOKEN_HEADER: token} if token else {}
        if host:
            headers["Host"] = host
        if body is not None:
            headers["Content-Type"] = content_type
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        return response.status, response.read()

    def project(self) -> dict:
        return json.loads(self.get("/api/project", self.server.token)[1])

    def save(self, data: dict, **changes: object) -> tuple[int, dict]:
        edits = {key: data[key] for key in ui.EDITED_KEYS} | {"version": data["version"]} | changes
        status, body = self.request("POST", "/api/project", self.server.token, body=json.dumps(edits).encode())
        return status, json.loads(body)

    def test_save(self) -> None:
        (self.folder / "project.toml").chmod(0o640)
        mode = 0o640
        data = self.project()
        data["buttons"]["30"]["press"] = ["toggle-mute", "sony-tv/power"]
        data["buttons"]["40"]["hold"] = []
        data["commands"]["toggle-mute"]["outputs"] = [4]
        data["commands"]["tv-power-x3"] = data["commands"]["sony-tv/power"] | {"like": "sony-tv/power", "repeat": 3}
        data["buttons"]["41"]["press"] = ["tv-power-x3"]
        data["zones"]["2"]["preamp"] = "fixed"
        data["links"] = [{"zones": [1, 3], "type": "static"}]
        status, saved = self.save(data)
        self.assertEqual(status, 200, saved)
        self.assertNotEqual(saved["version"], data["version"])
        self.assertEqual(saved["buttons"]["30"]["press"], ["toggle-mute", "sony-tv/power"])
        self.assertEqual(saved["commands"]["tv-power-x3"]["repeat"], 3)
        self.assertIn("zone 2: preamp fixed", saved["changes"])
        # What the page saved is a TOML that `apply` takes, in export's layout.
        text = (self.folder / "project.toml").read_text()
        self.assertTrue(text.startswith(projectfile.HEADER))
        self.assertIn('41 = { press = ["tv-power-x3"], hold = [] }  # MUTE', text)
        applied = projectfile.apply_project(self.folder / "project.toml")
        project = ddp.parse_ddp(applied.ddp)
        self.assertEqual([c.name for c in project.buttons[30].macros[0]], ["Toggle Mute", "POWER"])
        self.assertEqual(project.buttons[41].macros[0][0].repeat, 3)
        self.assertEqual([p.name for p in (self.folder).iterdir() if p.name.endswith(".tmp")], [])
        self.assertEqual((self.folder / "project.toml").stat().st_mode & 0o777, mode)

    def test_icons(self) -> None:
        data = self.project()
        rows = data["icons"]["50"]["pixels"]
        self.assertEqual(rows, ["".join("#" if (x, y) == (0, 0) else "." for x in range(31)) for y in range(9)])
        png = self.folder / "icons" / "50.png"
        before = png.read_bytes()
        png_mode = png.stat().st_mode & 0o777
        # Sending the same pixels changes nothing, not even the PNG's bytes.
        status, saved = self.save(data, icons={"50": {"pixels": rows}})
        self.assertEqual((status, saved["changes"], png.read_bytes()), (200, [], before))
        drawn = ["#" * 31, *rows[1:]]
        status, saved = self.save(saved, icons={"50": {"pixels": drawn}})
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["icons"]["50"]["pixels"], drawn)
        self.assertIn("icon 50: new image", saved["changes"])
        self.assertEqual(icons.lit_pixels(png.read_bytes())[0], [True] * 31)
        self.assertEqual(png.stat().st_mode & 0o777, png_mode)
        self.assertIn('[icons.50]\nimage = "icons/50.png"', (self.folder / "project.toml").read_text())
        project = ddp.parse_ddp(projectfile.apply_project(self.folder / "project.toml").ddp)
        self.assertEqual(icons.lit_pixels(project.buttons[50].inline_image)[0], [True] * 31)

    def upload(self, version: str) -> tuple[int, dict]:
        status, body = self.request("POST", ui.UPLOAD_PATH, self.server.token,
                                    body=json.dumps({"version": version}).encode())
        return status, json.loads(body)

    def upload_status(self) -> dict:
        return json.loads(self.get(ui.UPLOAD_PATH, self.server.token)[1])

    def give_uploader(self, open_port: object = None) -> list[SimulatedMrc88]:
        """Lets Upload send to simulated units; returns the units each upload opened."""
        units: list[SimulatedMrc88] = []

        def open_simulated() -> SimulatedPort:
            units.append(SimulatedMrc88())
            return SimulatedPort(units[-1])

        self.server.uploader = ui.Uploader("a simulated MRC88", open_port or open_simulated)
        return units

    def buildable(self) -> CompiledProject:
        """A project the builder accepts (this test's own project.toml links a button to no page)."""
        project = temp_dir(self) / "Icons.ddp"
        project.write_text(ICON_PROJECT)
        with mock.patch.object(build, "_options", return_value=bytes(records.OPTIONS_BYTES)):
            return compile_project(project)

    def test_upload_needs_a_unit(self) -> None:
        self.assertIsNone(self.project()["upload"])
        self.assertEqual(self.upload(self.project()["version"])[0], 404)
        self.assertEqual(self.upload_status()["target"], None)

    def test_upload_sends_the_saved_project(self) -> None:
        units = self.give_uploader()
        data = self.project()
        self.assertEqual(data["upload"], "a simulated MRC88")
        self.assertEqual(self.request("POST", ui.UPLOAD_PATH, None, body=b"{}")[0], 403)
        self.assertEqual(self.upload("old")[0], 409)  # edits the page hasn't saved never go out
        self.assertEqual((self.upload_status()["state"], units), ("idle", []))
        with self.assertLogs("mrc88", "INFO"), mock.patch.object(ui, "compile_project", return_value=self.buildable()):
            status, body = self.upload(data["version"])
            self.assertEqual((status, body["state"]), (202, "running"))
            self.server.uploader.wait(30)
        result = self.upload_status()
        self.assertEqual((result["state"], result["error"], len(units)), ("verified", None, 1), result)
        self.assertIn("Stage 2/2: project tables", result["log"])
        self.assertIn("Upload verified: the unit's checksums match the compiled project.", result["log"])

    def test_upload_one_at_a_time(self) -> None:
        gate = threading.Event()

        def open_when_let(units: list[SimulatedMrc88] = []) -> SimulatedPort:  # noqa: B006
            gate.wait(10)
            units.append(SimulatedMrc88())
            return SimulatedPort(units[-1])

        self.give_uploader(open_when_let)
        version = self.project()["version"]
        with mock.patch.object(ui, "compile_project", return_value=self.buildable()):
            self.assertEqual(self.upload(version)[0], 202)
            self.assertEqual(self.upload(version), (409, {"error": "an upload is already running"}))
            gate.set()
            self.server.uploader.wait(30)
            self.assertFalse(self.server.uploader.stop())
            self.assertEqual(self.upload(version), (409, {"error": "mrc88 ui is stopping"}))
        self.assertEqual(self.upload_status()["state"], "verified")

    def test_upload_reports_what_stopped_it(self) -> None:
        units = self.give_uploader()
        version = self.project()["version"]
        # This test's project is one the builder refuses, so it is never sent.
        status, body = self.upload(version)
        self.assertEqual((status, body), (422, {"error": "not sent: zone 1: universal button 42 links to no page"}))
        self.assertEqual(units, [])  # the unit was never opened
        compiled = mock.patch.object(ui, "compile_project", return_value=self.buildable())
        compiled.start()
        self.addCleanup(compiled.stop)

        def no_device() -> SimulatedPort:
            raise FileNotFoundError("/dev/cu.gone")

        self.give_uploader(no_device)
        self.assertEqual(self.upload(version)[0], 202)
        self.server.uploader.wait(30)
        result = self.upload_status()
        self.assertEqual((result["state"], result["error"]), ("failed", "/dev/cu.gone"))
        self.give_uploader()
        with mock.patch.object(ui, "send_project", return_value=False):
            self.assertEqual(self.upload(version)[0], 202)
            self.server.uploader.wait(30)
        self.assertEqual(self.upload_status()["state"], "mismatch")
        for error, state in ((UnitTypeError("the unit reports an MRC44"), "failed"), (RuntimeError("bug"), "failed")):
            with mock.patch.object(ui, "send_project", side_effect=error), mock.patch.object(threading, "excepthook"):
                self.assertEqual(self.upload(version)[0], 202)
                self.server.uploader.wait(30)
            self.assertEqual(self.upload_status()["state"], state, error)  # never left "running"

    def test_stopping_waits_for_the_upload(self) -> None:
        gate = threading.Event()
        uploader = ui.Uploader("a simulated MRC88", lambda: SimulatedPort(SimulatedMrc88()))
        with mock.patch.object(ui, "send_project", side_effect=lambda *_: gate.wait(10)):
            uploader.start(self.buildable(), [])
            threading.Timer(0.2, gate.set).start()
            with self.assertLogs("mrc88", "WARNING"):
                cli.wait_for_upload(uploader)
            self.assertEqual(uploader.status()["state"], "verified")
            self.assertIsNone(uploader.start(self.buildable(), []))  # nothing new starts once stopping
            uploader = ui.Uploader("a simulated MRC88", lambda: SimulatedPort(SimulatedMrc88()))
            gate.clear()
            uploader.start(self.buildable(), [])
            with mock.patch.object(uploader, "wait", side_effect=KeyboardInterrupt), self.assertLogs("mrc88", "ERROR") as logs:
                cli.wait_for_upload(uploader)  # a second Ctrl-C stops waiting, and says what that means
            self.assertIn("upload the project again", logs.output[-1])
            gate.set()
            uploader.wait(10)
        cli.wait_for_upload(None)

    def preview(self, data: dict, **changes: object) -> tuple[int, dict]:
        edits = {key: data[key] for key in ui.EDITED_KEYS} | {"version": data["version"]} | changes
        status, body = self.request("POST", ui.PREVIEW_PATH, self.server.token, body=json.dumps(edits).encode())
        return status, json.loads(body)

    def test_preview_shows_the_change_and_writes_nothing(self) -> None:
        toml = self.folder / "project.toml"
        png = self.folder / "icons" / "50.png"
        before, png_before = toml.read_bytes(), png.read_bytes()
        data = self.project()
        status, preview = self.preview(data)
        self.assertEqual((status, preview), (200, {"diff": "", "icons": []}))
        data["buttons"]["30"]["press"] = ["toggle-mute"]
        status, preview = self.preview(data, icons={"50": {"pixels": ["#" * 31] * 9}})
        self.assertEqual(status, 200)
        self.assertIn('+30 = { press = ["toggle-mute"]', preview["diff"])
        self.assertIn("-30 = { press = [], hold = [] }", preview["diff"])
        self.assertEqual(preview["icons"], ["icons/50.png"])
        self.assertEqual((toml.read_bytes(), png.read_bytes()), (before, png_before))
        self.assertEqual(self.preview(data, version="old")[0], 409)
        self.assertEqual(self.preview(data, links="no")[0], 422)
        self.assertEqual(self.request("POST", ui.PREVIEW_PATH, None, body=b"{}")[0], 403)

    def test_icon_refusals(self) -> None:
        data = self.project()
        toml = self.folder / "project.toml"
        before = toml.read_bytes(), (self.folder / "icons" / "50.png").read_bytes()
        for icons_sent in ({"50": {"pixels": ["#" * 31] * 8}}, {"50": {"pixels": ["x" * 31] * 9}},
                           {"99": {"pixels": ["#" * 31] * 9}}, {"50": "#"}, []):
            with self.subTest(icons=icons_sent):
                self.assertEqual(self.save(data, icons=icons_sent)[0], 422)
        toml.write_text(toml.read_text().replace('image = "icons/50.png"', 'image = "../50.png"'))
        (self.folder.parent / "50.png").write_bytes(before[1])
        self.addCleanup((self.folder.parent / "50.png").unlink)
        status, body = self.save(self.project(), icons={"50": {"pixels": ["#" * 31] * 9}})
        self.assertEqual(status, 422)
        self.assertIn("outside the project's folder", body["error"])
        self.assertEqual((self.folder.parent / "50.png").read_bytes(), before[1])

    def test_save_refusals(self) -> None:
        data = self.project()
        before = (self.folder / "project.toml").read_bytes()
        bad = {"buttons": data["buttons"] | {"40": {"press": [], "hold": ["toggle-pwr"]}}}
        status, body = self.save(data, **bad)
        self.assertEqual(status, 422)
        self.assertIn("hold action needs a press", body["error"])
        self.assertEqual(self.save(data, version="old")[0], 409)
        self.assertEqual(self.save(data, zones={"9": {}})[0], 422)
        self.assertEqual(self.save(data, commands={"x": {"name": "new"}})[0], 422)
        self.assertEqual(self.request("POST", "/api/project", self.server.token, body=b"{}", content_type="text/plain")[0], 415)
        self.assertEqual(self.request("POST", "/api/project", self.server.token, body=b"[")[0], 400)
        self.assertEqual(self.request("POST", "/api/project", None, body=b"{}")[0], 403)
        self.assertEqual(self.request("POST", "/api/other", self.server.token, body=b"{}")[0], 404)
        self.assertEqual((self.folder / "project.toml").read_bytes(), before)

    def test_save_after_an_outside_edit_conflicts(self) -> None:
        data = self.project()
        toml = self.folder / "project.toml"
        toml.write_text(toml.read_text().replace('name = "Zone 2"', 'name = "Den"'))
        status, body = self.save(data)
        self.assertEqual(status, 409)
        self.assertIn("changed since the page read it", body["error"])
        self.assertIn('name = "Den"', toml.read_text())

    def test_serves_the_page(self) -> None:
        for path in ui.STATIC:
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[0], 200)
        self.assertEqual(self.get("/mrc88/ui.py")[0], 404)
        self.assertTrue(self.server.url.endswith("#" + self.server.token))

    def test_project(self) -> None:
        status, body = self.get("/api/project", self.server.token)
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["buttons"]["40"], {"key": 13, "press": ["toggle-pwr"], "hold": ["pwr-off-all-zones"]})
        self.assertEqual(data["keys"]["13"], "POWER")
        self.assertTrue(data["icons"]["50"]["image"].startswith("data:image/png;base64,"))
        self.assertEqual(data["changes"], [])

    def test_names_the_project_after_its_base(self) -> None:
        self.assertEqual(self.project()["name"], "base")

    def test_reads_the_file_each_time(self) -> None:
        toml = self.folder / "project.toml"
        toml.write_text(toml.read_text().replace('30 = { press = [], hold = [] }', '30 = { press = ["toggle-mute"] }'))
        data = json.loads(self.get("/api/project", self.server.token)[1])
        self.assertEqual(data["buttons"]["30"]["press"], ["toggle-mute"])
        toml.write_text(toml.read_text().replace('["toggle-mute"]', '["nope"]'))
        status, body = self.get("/api/project", self.server.token)
        self.assertEqual(status, 422)
        self.assertIn("no command named 'nope'", json.loads(body)["error"])

    def test_refusals(self) -> None:
        self.assertEqual(self.get("/api/project")[0], 403)
        self.assertEqual(self.get("/api/project", "wrong")[0], 403)
        self.assertEqual(self.get("/api/project", self.server.token, host=f"example.com:{self.server.port}")[0], 403)
        self.assertEqual(self.get("/", host="example.com")[0], 403)
        self.assertEqual(self.get("/api/other", self.server.token)[0], 404)


class _SilentControlPort(SimulatedControlPort):
    """A COM PORT whose project leaves the control protocol off: writes are discarded."""

    def write(self, data: bytes) -> None:
        pass


class _HangUpControlPort(SimulatedControlPort):
    def __init__(self) -> None:
        super().__init__()
        self.hung_up = threading.Event()

    def read_some(self, timeout: float) -> bytes:
        if self.hung_up.is_set():
            raise ProtocolError("hung up")
        return super().read_some(timeout)


class _SlowControlPort(SimulatedControlPort):
    """Answers OK to a power, source or tone command, but reports the old setting for the next `stale`
    status lines."""

    def __init__(self, stale: int) -> None:
        super().__init__()
        self.stale = stale
        self.sent: list[bytes] = []
        self._late: bytes | None = None

    def write(self, data: bytes) -> None:
        self.sent.append(data)
        if re.fullmatch(rb"!\d+(?:PR|SS|TR|BS|BA)\d+\+", data):
            self._late = data
            with self._ready:
                self._out += b"OK\r"
                self._ready.notify_all()
            return
        if self._late is not None and data.startswith(b"?"):
            if self.stale == 0:
                self.parser.handle(self._late)
                self._late = None
            else:
                self.stale -= 1
        super().write(data)


class _FadingControlPort(SimulatedControlPort):
    """Reports volume 0 after a power on, source change or unmute, as a real unit does at first."""

    def write(self, data: bytes) -> None:
        super().write(data)
        if match := re.fullmatch(rb"!(\d)(?:PR1|SS\d|MU0)\+", data):
            self.press(int(match[1]), VO=0)


class ControlTest(unittest.TestCase):
    def start(self, port: SimulatedControlPort | None = None) -> tuple[control.ControlClient, SimulatedControlPort]:
        port = port or SimulatedControlPort()
        client = control.ControlClient(port)
        self.addCleanup(client.close)
        client.start()
        return client, port

    def wait_for_version(self, client: control.ControlClient, version: int) -> None:
        deadline = time.monotonic() + 2
        while client.version <= version:
            self.assertLess(time.monotonic(), deadline, "no status line arrived")
            time.sleep(0.01)

    def test_parse_status(self) -> None:
        self.assertEqual(control.parse_status("#3ZS PR1 SS4 VO20 MU0 TR7 BS8 BA31 LS0 PS0+"),
                         (3, control.ZoneState(3, True, 4, 20, False, 7, 8, 31)))
        self.assertEqual(control.parse_status("#12ZS PR1 SSXXXXX VO20 MU0 TR7 BS7 BA32 LS0 PS0+"), (12, None))
        self.assertIsNone(control.parse_status('#1ZM S3 LT1 "Song"+'))
        self.assertIsNone(control.parse_status("?1VO20+"))
        with self.assertRaises(control.ControlError):
            control.parse_status("#1ZS PR1 SS4+")

    def test_start_reads_every_zone_and_turns_on_reports(self) -> None:
        client, port = self.start()
        self.assertEqual(sorted(client.zones), list(control.ZONES))
        self.assertEqual(port.parser.system, {"ZA": 1, "ZP": control.RESYNC_SECONDS})

    def test_setters(self) -> None:
        client, _ = self.start()
        client.set_power(2, True)
        client.set_source(2, 5)
        client.set_volume(2, 30)
        client.set_mute(2, True)
        client.set_treble(2, 9)
        client.set_bass(2, 3)
        client.set_balance(2, 40)
        self.assertEqual(client.zones[2], control.ZoneState(2, True, 5, 30, True, 9, 3, 40))
        client.all_off()
        self.assertFalse(any(state.power for state in client.zones.values()))
        for call in (lambda: client.set_volume(2, 39), lambda: client.set_source(2, 9),
                     lambda: client.set_power(9, True), lambda: client.set_treble(2, 15),
                     lambda: client.set_bass(2, -1), lambda: client.set_balance(2, 64)):
            with self.assertRaises(ValueError):
                call()

    def test_power_waits_for_the_zone_and_reads_only_that_one(self) -> None:
        port = _SlowControlPort(stale=2)
        client, _ = self.start(port)
        port.sent.clear()
        client.set_power(2, True)
        self.assertTrue(client.zones[2].power)
        self.assertEqual(port.sent, [b"!2PR1+", b"?2ZS+", b"?2ZS+", b"?2ZS+"])

    def test_tone_waits_for_the_zone(self) -> None:
        port = _SlowControlPort(stale=2)
        client, _ = self.start(port)
        port.stale = 2
        port.sent.clear()
        client.set_bass(2, 11)
        self.assertEqual(client.zones[2].bass, 11)
        self.assertEqual(port.sent, [b"!2BS11+", b"?2ZS+", b"?2ZS+", b"?2ZS+"])

    def test_source_waits_for_the_zone(self) -> None:
        port = _SlowControlPort(stale=2)
        client, _ = self.start(port)
        port.stale = 2
        port.sent.clear()
        client.set_source(2, 5)
        self.assertEqual(client.zones[2].source, 5)
        self.assertEqual(port.sent, [b"!2SS5+", b"?2ZS+", b"?2ZS+", b"?2ZS+"])

    def test_power_that_never_settles_shows_what_the_unit_reports(self) -> None:
        client, _ = self.start(_SlowControlPort(stale=1000))
        with mock.patch.object(control, "SETTLE_TIMEOUT", 0.05), self.assertLogs("mrc88", "WARNING"):
            client.set_power(2, True)
        self.assertFalse(client.zones[2].power)

    def test_fade_in_shows_the_volume_it_goes_to(self) -> None:
        for start, action in (
            ({"PR": 0}, lambda client: client.set_power(2, True)),
            ({"PR": 1}, lambda client: client.set_source(2, 3)),
            ({"PR": 1, "MU": 1}, lambda client: client.set_mute(2, False)),
        ):
            with self.subTest(start):
                port = _FadingControlPort()
                port.press(2, VO=19, **start)
                client, _ = self.start(port)
                action(client)
                self.assertEqual(port.parser.zones[2]["VO"], 0)
                self.assertEqual(client.zones[2].volume, 19)
                client.set_volume(2, 12)
                self.assertEqual(client.zones[2].volume, 12)

    def test_a_volume_that_stays_low_shows_after_the_fade(self) -> None:
        port = _FadingControlPort()
        port.press(2, VO=19)
        client, _ = self.start(port)
        with mock.patch.object(control, "FADE_SECONDS", 0.0):
            client.set_power(2, True)
        self.assertEqual(client.zones[2].volume, 0)

    def test_keypad_change_arrives_unasked(self) -> None:
        client, port = self.start()
        version = client.version
        port.press(6, PR=1, VO=14)
        self.wait_for_version(client, version)
        self.assertEqual((client.zones[6].power, client.zones[6].volume), (True, 14))

    def test_error_reply(self) -> None:
        client, _ = self.start()
        with self.assertRaisesRegex(control.ControlError, "ERROR"):
            client.command("!1XX+")

    def test_no_reply_names_the_likely_cause(self) -> None:
        with mock.patch.object(control, "REPLY_TIMEOUT", 0.1), \
                self.assertRaisesRegex(control.ControlError, "primary = \"control\""):
            self.start(_SilentControlPort())

    def test_lost_line(self) -> None:
        port = _HangUpControlPort()
        client, _ = self.start(port)
        lost = threading.Event()
        client.on_failure = lambda exc: lost.set()
        with self.assertLogs("mrc88", "ERROR"):
            port.hung_up.set()
            self.assertTrue(lost.wait(2))
        with self.assertRaisesRegex(control.ControlError, "serial line is down"):
            client.set_volume(1, 5)

    def test_serial_read_some(self) -> None:
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        port = SerialPort(os.ttyname(slave))
        tty.setraw(slave)
        port.fd = slave  # open() sets DTR and RTS, which a pty refuses
        self.assertEqual(port.read_some(0.05), b"")
        os.write(master, b"OK\r")
        self.assertEqual(port.read_some(1), b"OK\r")


class RemoteTest(unittest.TestCase):
    def setUp(self) -> None:
        self.port = SimulatedControlPort()
        client = control.ControlClient(self.port)
        client.start()
        self.addCleanup(client.close)
        names = remote.Names(zones={1: "Kitchen", 2: "Deck"}, sources={1: "Radio", 3: "TV"})
        self.server = remote.RemoteServer(client, names, "secret", "127.0.0.1")
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method: str, path: str, body: object = None, token: str | None = "secret") -> tuple[int, dict]:
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        self.addCleanup(connection.close)
        headers = {remote.TOKEN_HEADER: token} if token else {}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        connection.request(method, path, body=data, headers=headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    def test_state(self) -> None:
        status, state = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual([(z["zone"], z["name"]) for z in state["zones"]], [(1, "Kitchen"), (2, "Deck")])
        self.assertEqual([s["name"] for s in state["sources"]], ["Radio", "TV"])
        self.assertEqual(state["volumeMax"], control.VOLUME_MAX)
        self.assertEqual((state["toneMax"], state["toneFlat"], state["balanceMax"], state["balanceCentre"]),
                         (14, 7, 63, 32))
        self.assertEqual(self.request("GET", "/api/state", token="wrong")[0], 403)
        self.assertEqual(self.request("GET", "/api/state", token=None)[0], 403)

    def test_set_zone(self) -> None:
        status, state = self.request("POST", "/api/zones/2", {"power": True, "source": 3, "volume": 18, "mute": True})
        self.assertEqual(status, 200)
        deck = state["zones"][1]
        self.assertEqual((deck["power"], deck["source"], deck["volume"], deck["mute"]), (True, 3, 18, True))
        self.assertEqual(self.port.parser.zones[2]["VO"], 18)
        status, state = self.request("POST", "/api/zones/2", {"treble": 10, "bass": 4, "balance": 20})
        deck = state["zones"][1]
        self.assertEqual((status, deck["treble"], deck["bass"], deck["balance"]), (200, 10, 4, 20))
        self.assertEqual({k: self.port.parser.zones[2][k] for k in ("TR", "BS", "BA")}, {"TR": 10, "BS": 4, "BA": 20})
        status, state = self.request("POST", "/api/all-off", {})
        self.assertEqual((status, [z["power"] for z in state["zones"]]), (200, [False, False]))

    def test_refusals(self) -> None:
        for body in ({}, [], {"power": 1}, {"volume": "5"}, {"volume": True}, {"volume": 39},
                     {"source": 2}, {"loudness": 3}, {"treble": 15}, {"bass": "7"}, {"balance": 64},
                     {"balance": False}, {"power": True, "treble": 20}):
            with self.subTest(body):
                self.assertEqual(self.request("POST", "/api/zones/1", body)[0], 422)
        self.assertEqual(self.request("POST", "/api/zones/3", {"power": True})[0], 404)  # not on this remote
        self.assertEqual(self.request("POST", "/api/zones/1", {"power": True}, token="wrong")[0], 403)
        self.assertEqual(self.request("POST", "/api/other", {})[0], 404)
        self.assertEqual(self.port.parser.zones[1]["PR"], 0)

    def test_all_off_waits_for_a_change_being_sent(self) -> None:
        order: list[str] = []
        sending, finish = threading.Event(), threading.Event()

        def set_power(zone: int, on: bool) -> None:
            sending.set()
            finish.wait(5)
            order.append("power")

        client = self.server.client
        with mock.patch.object(client, "set_power", side_effect=set_power), \
                mock.patch.object(client, "all_off", side_effect=lambda: order.append("all off")):
            change = threading.Thread(target=self.server.apply, args=(1, {"power": True}))
            change.start()
            self.assertTrue(sending.wait(5))
            all_off = threading.Thread(target=self.server.all_off)
            all_off.start()
            all_off.join(0.05)
            self.assertEqual(order, [])
            finish.set()
            change.join(5)
            all_off.join(5)
        self.assertEqual(order, ["power", "all off"])

    def test_unit_error(self) -> None:
        error = control.ControlError("!1VO5+ -> ERROR")
        with mock.patch.object(self.server.client, "set_volume", side_effect=error), \
                self.assertLogs("mrc88", "WARNING"):
            status, body = self.request("POST", "/api/zones/1", {"volume": 5})
        self.assertEqual((status, body["error"]), (502, "the MRC88: !1VO5+ -> ERROR"))

    def test_static(self) -> None:
        for path in remote.STATIC:
            connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
            self.addCleanup(connection.close)
            connection.request("GET", path)
            response = connection.getresponse()
            with self.subTest(path):
                self.assertEqual(response.status, 200)
                self.assertIn("default-src 'self'", response.getheader("Content-Security-Policy"))
                response.read()


class RemoteSettingsTest(unittest.TestCase):
    def test_names(self) -> None:
        folder = temp_dir(self)
        path = folder / "remote.toml"
        path.write_text('[zones]\n2 = "Deck"\n1 = " Kitchen "\n')
        names = remote.load_names(path)
        self.assertEqual(names.zones, {1: "Kitchen", 2: "Deck"})
        self.assertEqual(len(names.sources), 8)
        self.assertEqual(len(remote.load_names(None).zones), 8)
        for text in ('[zones]\n9 = "Attic"\n', '[zones]\n1 = ""\n', '[zones]\n', 'zones = 1\n',
                     '[rooms]\n1 = "x"\n', '[zones\n'):
            path.write_text(text)
            with self.subTest(text), self.assertRaises(remote.RemoteConfigError):
                remote.load_names(path)

    def test_source_icons_come_from_the_project(self) -> None:
        path = temp_dir(self) / "unit.ddp"
        path.write_bytes(EDIT_PROJECT)
        icons = remote.load_source_icons(path)
        self.assertEqual(icons, {1: ["#" + "." * 30] + ["." * 31] * 8})
        names = remote.load_names(None, icons)
        self.assertEqual((names.sources, names.icons), ({1: "Source 1"}, icons))
        config = path.with_name("remote.toml")
        config.write_text('[sources]\n1 = "Echo"\n2 = "TV"\n')
        self.assertEqual(remote.load_names(config, icons).sources, {1: "Echo", 2: "TV"})

    def test_blank_and_unreadable_source_icons(self) -> None:
        path = temp_dir(self) / "unit.ddp"
        data = _dragon_data(EDIT_ICON).replace("\n", "\r\n").encode()
        self.assertIn(data, EDIT_PROJECT)
        path.write_bytes(EDIT_PROJECT.replace(data, _dragon_data(_icon()).encode()))
        self.assertEqual(remote.load_source_icons(path), {})
        path.write_bytes(EDIT_PROJECT.replace(data, _dragon_data(b"not a png").encode()))
        with self.assertLogs("mrc88", "WARNING"):
            icons = remote.load_source_icons(path)
        self.assertEqual(icons, {1: None})
        self.assertEqual(remote.load_names(None, icons).sources, {1: "Source 1"})  # still offered, by name
        self.assertEqual(len(remote.load_names(None, {}).sources), 8)

    def test_source_icons_come_from_the_universal_page(self) -> None:
        path = temp_dir(self) / "unit.ddp"
        other = (f'<GTLView><Item ID="60" Key="3" Name="Other"><IconList><GTLView RefID="61"/></IconList></Item>'
                 f'<Item ID="61" Key="0"><Graphic ID="8"><ImageData>{_dragon_data(_icon((5, 5)))}</ImageData>'
                 f'</Graphic></Item><Item ID="30"').encode()
        project = EDIT_PROJECT.replace(b'<GTLView><Item ID="30"', other)
        path.write_bytes(project.replace(b'<GTLView RefID="40"/>', b'<GTLView RefID="60"/><GTLView RefID="40"/>'))
        self.assertEqual(remote.load_source_icons(path), {1: ["#" + "." * 30] + ["." * 31] * 8})

    def test_token_file(self) -> None:
        path = temp_dir(self) / "config" / "remote-token"
        token = remote.load_token(path)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(remote.load_token(path), token)


if __name__ == "__main__":
    unittest.main()
