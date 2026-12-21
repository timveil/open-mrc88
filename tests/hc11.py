"""A 68HC11 emulator for the tests: enough of an MRC88 to run firmware code over a fake serial port.

The CPU implements the instruction set except TEST, WAI, SWI, STOP, DAA and the divides, which
raise. Nothing is cycle-accurate, and the only interrupts are the real-time and serial-receive ones. The memory map follows
docs/mrc88-firmware-protocol.md: latches and the project window below $6000, registers at $6000,
RAM up to $7FFF, one of eight program banks at $8000.
"""
from __future__ import annotations

from collections import deque

from mrc88.errors import ProtocolError
from mrc88.fdl import BANK_SIZE, BANK_WINDOW, Segment

C, V, Z, N, I, H = 1, 2, 4, 8, 16, 32  # noqa: E741 (Motorola's names for the CCR bits)
PORT_E, SCSR, SCDR = 0x600A, 0x602E, 0x602F
NO_DTR = 0x20  # port E bit 5 is clear while the host asserts DTR
TX_READY, RX_READY = 0xC0, 0x20
RAM = range(0x6040, 0x8000)
TMSK2, RTII = 0x6024, 0x40  # the real-time interrupt's enable bit
SCCR2, RIE = 0x602D, 0x20  # the serial-receive interrupt's
RTI_VECTOR, SCI_VECTOR = 0xFFF0, 0xFFD6


class EmulationError(Exception):
    """The program did something the emulator refuses: an unknown opcode or a flash write."""


class Hc11:
    def __init__(self, segments: tuple[Segment, ...] = ()) -> None:
        self.memory = bytearray(BANK_WINDOW)
        self.flash = [bytearray(b"\xff" * BANK_SIZE) for _ in range(8)]
        for segment in segments:
            start = segment.address - BANK_WINDOW
            self.flash[segment.page][start : start + len(segment.data)] = segment.data
        self.a = self.b = self.x = self.y = self.pc = self.ccr = 0
        self.sp = 0x63FF
        self.dtr = False
        self.rx: deque[int] = deque()
        self.tx = bytearray()
        self.low_writes: list[tuple[int, int]] = []  # below $6000: latches and project storage

    # --- memory ---------------------------------------------------------------------------

    @property
    def bank(self) -> int:
        return self.memory[0] & 7

    def read(self, address: int) -> int:
        address &= 0xFFFF
        if address >= BANK_WINDOW:
            return self.flash[self.bank][address - BANK_WINDOW]
        if address == SCSR:
            return TX_READY | (RX_READY if self.rx else 0)
        if address == SCDR:
            return self.rx.popleft() if self.rx else 0
        if address == PORT_E:
            return 0 if self.dtr else NO_DTR
        return self.memory[address]

    def write(self, address: int, value: int) -> None:
        address &= 0xFFFF
        if address >= BANK_WINDOW:
            raise EmulationError(f"write to program flash at {self.bank}:${address:04X} from ${self.pc:04X}")
        if address == SCDR:
            self.tx.append(value)
            return
        if address < 0x6000:
            self.low_writes.append((address, value))
        self.memory[address] = value

    def read16(self, address: int) -> int:
        return self.read(address) << 8 | self.read(address + 1)

    def write16(self, address: int, value: int) -> None:
        self.write(address, value >> 8)
        self.write(address + 1, value & 0xFF)

    # --- registers and flags --------------------------------------------------------------

    @property
    def d(self) -> int:
        return self.a << 8 | self.b

    @d.setter
    def d(self, value: int) -> None:
        self.a, self.b = value >> 8 & 0xFF, value & 0xFF

    def flags(self, mask: int, value: int) -> None:
        self.ccr = self.ccr & ~mask | value & mask

    def logic(self, value: int, sign: int = 0x80) -> int:
        """N and Z from a result, V cleared: loads, stores and logical operations."""
        self.flags(N | Z | V, (N if value & sign else 0) | (0 if value else Z))
        return value

    def add(self, left: int, right: int, carry: int = 0, sign: int = 0x80) -> int:
        total = left + right + carry
        result = total & (sign * 2 - 1)
        self.logic(result, sign)
        overflow = ~(left ^ right) & (left ^ result) & sign
        self.flags(V | C, (V if overflow else 0) | (C if total > result else 0))
        if sign == 0x80:
            self.flags(H, H if (left ^ right ^ result) & 0x10 else 0)
        return result

    def sub(self, left: int, right: int, carry: int = 0, sign: int = 0x80) -> int:
        result = (left - right - carry) & (sign * 2 - 1)
        self.logic(result, sign)
        overflow = (left ^ right) & (left ^ result) & sign
        self.flags(V | C, (V if overflow else 0) | (C if left < right + carry else 0))
        return result

    def push(self, value: int) -> None:
        self.write(self.sp, value)
        self.sp = self.sp - 1 & 0xFFFF

    def pull(self) -> int:
        self.sp = self.sp + 1 & 0xFFFF
        return self.read(self.sp)

    def push16(self, value: int) -> None:
        self.push(value & 0xFF)
        self.push(value >> 8)

    def pull16(self) -> int:
        high = self.pull()
        return high << 8 | self.pull()

    def interrupt(self, vector: int) -> None:
        """Take an interrupt if the program has it enabled."""
        register, enable = (TMSK2, RTII) if vector == RTI_VECTOR else (SCCR2, RIE)
        if self.ccr & I or not self.memory[register] & enable:
            return
        for value in (self.pc, self.y, self.x):
            self.push16(value)
        for value in (self.a, self.b, self.ccr):
            self.push(value)
        self.ccr |= I
        self.pc = self.read16(vector)

    # --- decoding -------------------------------------------------------------------------

    def fetch(self) -> int:
        value = self.read(self.pc)
        self.pc = self.pc + 1 & 0xFFFF
        return value

    def fetch16(self) -> int:
        high = self.fetch()
        return high << 8 | self.fetch()

    def branch(self, taken: bool) -> None:
        offset = self.fetch()
        if taken:
            self.pc = self.pc + (offset ^ 0x80) - 0x80 & 0xFFFF

    def step(self) -> None:
        opcode = self.fetch()
        prefix = 0
        if opcode in (0x18, 0x1A, 0xCD):
            prefix, opcode = opcode, self.fetch()
        index = self.y if prefix in (0x18, 0xCD) else self.x
        if opcode >= 0x80:
            self._arithmetic(prefix, opcode, index)
        elif opcode >= 0x40:
            self._modify(opcode, index)
        elif 0x20 <= opcode < 0x30:
            self.branch(self._condition(opcode & 0xF))
        elif opcode in (0x12, 0x13, 0x14, 0x15, 0x1C, 0x1D, 0x1E, 0x1F):
            self._bits(opcode, self.fetch() + (index if opcode >= 0x1C else 0) & 0xFFFF)
        else:
            self._inherent(prefix, opcode)

    def _condition(self, code: int) -> bool:
        c, v, z, n = (bool(self.ccr & flag) for flag in (C, V, Z, N))
        test = (False, c or z, c, z, v, n, n != v, z or n != v)[code >> 1]
        return test == bool(code & 1)

    def _bits(self, opcode: int, address: int) -> None:
        value, mask = self.read(address), self.fetch()
        if opcode in (0x12, 0x1E):
            self.branch(not ~value & mask)
        elif opcode in (0x13, 0x1F):
            self.branch(not value & mask)
        else:
            self.write(address, self.logic(value | mask if opcode in (0x14, 0x1C) else value & ~mask))

    def _operand(self, opcode: int, index: int, size: int) -> int:
        """The operand's address, by addressing mode (bits 4-5 of the opcode)."""
        mode = opcode >> 4 & 3
        if mode == 0:
            address = self.pc
            self.pc = self.pc + size & 0xFFFF
            return address
        if mode == 3:
            return self.fetch16()
        return self.fetch() + (index if mode == 2 else 0) & 0xFFFF

    def _arithmetic(self, prefix: int, opcode: int, index: int) -> None:
        low, second, immediate = opcode & 0xF, opcode >= 0xC0, not opcode & 0x30
        if opcode == 0x8F:  # XGDX, XGDY
            if prefix:
                self.d, self.y = self.y, self.d
            else:
                self.d, self.x = self.x, self.d
            return
        if opcode == 0x8D:
            offset = (self.fetch() ^ 0x80) - 0x80
            self.push16(self.pc)
            self.pc = self.pc + offset & 0xFFFF
            return
        if immediate and low in (0x7, 0xD, 0xF):
            raise EmulationError(f"opcode {opcode:#04x} before ${self.pc:04X}")
        wide = low in (0x3, 0xC, 0xE) or low in (0xD, 0xF)
        address = self._operand(opcode, index, 2 if wide else 1)
        if low == 0xD and not second:
            self.push16(self.pc)
            self.pc = address
        elif wide:
            self._wide(prefix, low, second, address)
        else:
            self._narrow(low, second, address)

    def _wide(self, prefix: int, low: int, second: bool, address: int) -> None:
        # $18 always means Y. $1A and $CD name the other index register, or D for CPD.
        uses_y = prefix in (0x18, 0x1A)
        if low == 0x3:
            if second:
                self.d = self.add(self.d, self.read16(address), sign=0x8000)
            elif prefix in (0x1A, 0xCD):
                self.sub(self.d, self.read16(address), sign=0x8000)
            else:
                self.d = self.sub(self.d, self.read16(address), sign=0x8000)
        elif low == 0xC and second:
            self.d = self.logic(self.read16(address), 0x8000)
        elif low == 0xC:
            self.sub(self.y if uses_y else self.x, self.read16(address), sign=0x8000)
        elif low == 0xD:
            self.write16(address, self.logic(self.d, 0x8000))
        elif low == 0xE:
            value = self.logic(self.read16(address), 0x8000)
            if not second:
                self.sp = value
            elif uses_y:
                self.y = value
            else:
                self.x = value
        else:
            value = self.sp if not second else self.y if uses_y else self.x
            self.write16(address, self.logic(value, 0x8000))

    def _narrow(self, low: int, second: bool, address: int) -> None:
        register = self.b if second else self.a
        if low == 0x7:
            self.write(address, self.logic(register))
            return
        operand, carry = self.read(address), self.ccr & C
        if low in (0x1, 0x5):  # CMP, BIT: flags only
            self.sub(register, operand) if low == 0x1 else self.logic(register & operand)
            return
        if low in (0x0, 0x2):
            result = self.sub(register, operand, carry if low == 0x2 else 0)
        elif low in (0x9, 0xB):
            result = self.add(register, operand, carry if low == 0x9 else 0)
        else:
            result = self.logic({0x4: register & operand, 0x6: operand, 0x8: register ^ operand,
                                 0xA: register | operand}[low])
        if second:
            self.b = result
        else:
            self.a = result

    def _modify(self, opcode: int, index: int) -> None:
        low, target = opcode & 0xF, opcode >> 4
        if opcode in (0x4E, 0x5E) or low in (0x1, 0x2, 0x5, 0xB):
            raise EmulationError(f"opcode {opcode:#04x} before ${self.pc:04X}")
        address = 0
        if target == 6:
            address = self.fetch() + index & 0xFFFF
        elif target == 7:
            address = self.fetch16()
        if low == 0xE:
            self.pc = address
            return
        value = self.a if target == 4 else self.b if target == 5 else self.read(address)
        result = self._modified(low, value)
        if low == 0xD:
            return
        if target == 4:
            self.a = result
        elif target == 5:
            self.b = result
        else:
            self.write(address, result)

    def _modified(self, low: int, value: int) -> int:
        if low == 0x0:
            return self.sub(0, value)
        if low in (0xA, 0xC):  # DEC, INC leave carry alone
            result = value + (1 if low == 0xC else -1) & 0xFF
            self.logic(result)
            self.flags(V, V if result == (0x80 if low == 0xC else 0x7F) else 0)
            return result
        if low in (0x3, 0xD, 0xF):  # COM, TST, CLR
            result = self.logic({0x3: value ^ 0xFF, 0xD: value, 0xF: 0}[low])
            self.flags(C, C if low == 0x3 else 0)
            return result
        carry = self.ccr & C
        if low in (0x8, 0x9):
            result, out = (value << 1 | (carry if low == 0x9 else 0)) & 0xFF, value >> 7
        else:
            top = {0x4: 0, 0x6: carry << 7, 0x7: value & 0x80}[low]
            result, out = value >> 1 | top, value & 1
        self.logic(result)
        self.flags(C | V, (C if out else 0) | (V if bool(result & 0x80) != bool(out) else 0))
        return result

    def _shift_d(self, left: bool) -> None:
        value = self.d
        self.d = value << 1 & 0xFFFF if left else value >> 1
        out = value >> 15 if left else value & 1
        self.logic(self.d, 0x8000)
        self.flags(C | V, (C if out else 0) | (V if bool(self.d & 0x8000) != bool(out) else 0))

    def _index_step(self, prefix: int, change: int) -> None:
        value = (self.y if prefix else self.x) + change & 0xFFFF
        self.flags(Z, 0 if value else Z)
        if prefix:
            self.y = value
        else:
            self.x = value

    def _set_index(self, prefix: int, value: int) -> None:
        if prefix:
            self.y = value & 0xFFFF
        else:
            self.x = value & 0xFFFF

    def _inherent(self, prefix: int, opcode: int) -> None:
        index = self.y if prefix else self.x
        match opcode:
            case 0x01:
                pass
            case 0x04 | 0x05:
                self._shift_d(left=opcode == 0x05)
            case 0x06:
                self.ccr = self.a
            case 0x07:
                self.a = self.ccr | 0xC0
            case 0x08:
                self._index_step(prefix, 1)
            case 0x09:
                self._index_step(prefix, -1)
            case 0x0A | 0x0B:
                self.flags(V, V if opcode & 1 else 0)
            case 0x0C | 0x0D:
                self.flags(C, C if opcode & 1 else 0)
            case 0x0E | 0x0F:
                self.flags(I, I if opcode & 1 else 0)
            case 0x10:
                self.a = self.sub(self.a, self.b)
            case 0x11:
                self.sub(self.a, self.b)
            case 0x16:
                self.b = self.logic(self.a)
            case 0x17:
                self.a = self.logic(self.b)
            case 0x1B:
                self.a = self.add(self.a, self.b)
            case 0x30:
                self._set_index(prefix, self.sp + 1)
            case 0x31:
                self.sp = self.sp + 1 & 0xFFFF
            case 0x32:
                self.a = self.pull()
            case 0x33:
                self.b = self.pull()
            case 0x34:
                self.sp = self.sp - 1 & 0xFFFF
            case 0x35:
                self.sp = index - 1 & 0xFFFF
            case 0x36:
                self.push(self.a)
            case 0x37:
                self.push(self.b)
            case 0x38:
                self._set_index(prefix, self.pull16())
            case 0x39:
                self.pc = self.pull16()
            case 0x3A:
                self._set_index(prefix, index + self.b)
            case 0x3B:
                self.ccr, self.b, self.a = self.pull(), self.pull(), self.pull()
                self.x, self.y, self.pc = self.pull16(), self.pull16(), self.pull16()
            case 0x3C:
                self.push16(index)
            case 0x3D:
                self.d = self.a * self.b
                self.flags(C, C if self.b & 0x80 else 0)
            case _:
                raise EmulationError(f"opcode {opcode:#04x} before ${self.pc:04X}")


class EmulatedUnit:
    """The host's serial port, wired to an emulated MRC88 whose CPU runs while the host waits.

    Stands in for the parts of the firmware around a session: a session that returns starts the
    next handshake, and a jump to the firmware's entry point counts as a restart.
    """

    FIRMWARE_ENTRY = BANK_WINDOW  # in bank 3 (updater $7063)
    HANDSHAKE = 0xE302  # bank 0; returns once the session is over
    MAIN_LOOP = 0x7FF0  # the return address given to it; no code runs there
    STORAGE_INIT = 0xAF4B  # bank 2: boot-time set-up of the project-storage driver
    TRAMPOLINE_STACK = 0x6405  # $A8F2: points at the bank-switching stack at $6407
    LATCH_COPY = 0x6471
    TMSK2_COPY = 0x6473
    WHO_AM_I = 0x6674
    STEPS_PER_TICK = 200  # far faster than the real 4 ms, to shorten the firmware's waits
    STEPS_PER_BYTE = 300  # at 9600 baud it is about 500; the firmware's receive ring holds 128 bytes
    STEPS_PER_READ = 3_000_000
    STEPS_PER_SLEEP = 20_000

    def __init__(self, cpu: Hc11) -> None:
        self.cpu = cpu
        self.restarts = 0
        self.steps = 0
        self.line: deque[int] = deque()  # sent by the host, not yet received

    @classmethod
    def with_firmware(cls, segments: tuple[Segment, ...], who_am_i: bytes) -> EmulatedUnit:
        unit = cls(Hc11(segments))
        unit.cpu.memory[cls.WHO_AM_I : cls.WHO_AM_I + len(who_am_i)] = who_am_i
        unit.cpu.write16(cls.TRAMPOLINE_STACK, 0x6407)
        unit._call(2, cls.STORAGE_INIT)
        unit._await_session()
        return unit

    def _call(self, bank: int, address: int) -> None:
        cpu = self.cpu
        cpu.memory[self.LATCH_COPY] = cpu.memory[0] = bank
        cpu.push16(self.MAIN_LOOP)
        cpu.pc = address
        while cpu.pc != self.MAIN_LOOP:
            cpu.step()

    def _await_session(self) -> None:
        cpu = self.cpu
        cpu.memory[self.LATCH_COPY] = cpu.memory[0] = 0
        cpu.memory[self.TMSK2_COPY] = cpu.memory[TMSK2] = RTII
        cpu.ccr = 0
        cpu.sp = 0x63FF
        cpu.push16(self.MAIN_LOOP)
        cpu.pc = self.HANDSHAKE

    def step(self) -> None:
        cpu = self.cpu
        if cpu.pc == self.MAIN_LOOP:
            self._await_session()
        elif cpu.pc == self.FIRMWARE_ENTRY and cpu.bank == 3:
            self.restarts += 1
            self._await_session()
        cpu.step()
        self.steps += 1
        if self.steps % self.STEPS_PER_TICK == 0:
            cpu.interrupt(RTI_VECTOR)
        if self.line and not cpu.rx and self.steps % self.STEPS_PER_BYTE == 0:
            cpu.rx.append(self.line.popleft())
        if cpu.rx:
            cpu.interrupt(SCI_VECTOR)

    def run(self, steps: int) -> None:
        for _ in range(steps):
            self.step()

    def open(self, baud: int) -> None:
        self.line.clear()
        self.cpu.rx.clear()
        self.cpu.tx.clear()
        self.cpu.dtr = True

    def close(self) -> None:
        self.cpu.dtr = False

    def write(self, data: bytes) -> None:
        self.line.extend(data)

    def read(self, n: int, timeout: float) -> bytes:
        tx = self.cpu.tx
        for _ in range(self.STEPS_PER_READ):
            if len(tx) >= n:
                break
            self.step()
        else:
            got = bytes(tx)
            tx.clear()
            raise ProtocolError(f"timed out (emulated) waiting for {n} byte(s); got {got.hex(' ')}")
        data = bytes(tx[:n])
        del tx[:n]
        return data

    def drain(self) -> None:
        pass

    def set_dtr(self, on: bool) -> None:
        self.cpu.dtr = on

    def set_rts(self, on: bool) -> None:
        pass

    def sleep(self, seconds: float) -> None:
        self.run(self.STEPS_PER_SLEEP)
