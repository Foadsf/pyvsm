"""Clean-room multi-device buses: I2C, SPI, 1-Wire, CAN 2.0/FD, and LIN."""

from __future__ import annotations

from dataclasses import dataclass


class I2CDevice:
    """A device on an I2C bus. `now` is the time in seconds, or None: then everything is ready at once."""

    now: float | None = None

    def i2c_ready(self, reading: bool = False) -> bool:
        """Whether the device acknowledges its address."""
        return True

    def i2c_start_read(self) -> None:
        """The controller has addressed the device for reading."""

    def i2c_write(self, data: bytes) -> None:
        """All bytes between the address and the stop or repeated start condition."""
        raise NotImplementedError

    def i2c_read(self, count: int) -> bytes:
        """The next `count` bytes; a real bus asks for one byte at a time."""
        raise NotImplementedError


class ReplyDevice(I2CDevice):
    """A device that answers a read with a fixed group of bytes, taken at the start of the read."""

    _reply: bytes | None = None
    _at = 0

    def reply(self) -> bytes:
        raise NotImplementedError

    def i2c_start_read(self) -> None:
        self._reply, self._at = self.reply(), 0

    def i2c_read(self, count: int) -> bytes:
        data = self._reply if self._reply is not None else self.reply()
        out = bytes(data[(self._at + i) % len(data)] for i in range(count))
        self._at += count
        return out


class SPIDevice:
    """A device on an SPI bus, between the falling and the rising edge of its chip select.

    The controller samples `spi_bit_out` and passes its own bit to `spi_bit_in`, once per clock.
    Most devices override the byte interface: `begin`, `next_byte`, `byte_in` and `end`, or only
    `latch`, which gets everything that was received when the chip select rises.
    """

    clock_mode = 0              # clock polarity and phase; a device works in the mode with both bits inverted too
    now: float | None = None

    def begin(self) -> None:
        self._received = bytearray()

    def next_byte(self) -> int:
        return 0

    def byte_in(self, value: int) -> None:
        self._received.append(value)

    def bytes_in(self, data: bytes) -> None:
        """The same as `byte_in` with each of them."""
        for value in data:
            self.byte_in(value)

    def end(self) -> None:
        if self._received:
            self.latch(bytes(self._received))

    def latch(self, data: bytes) -> None:
        pass

    def spi_open(self) -> None:
        self._count = self._shift = 0
        self.begin()
        self._out = self.next_byte()

    def spi_bit_out(self) -> int:
        return self._out >> 7 - self._count & 1

    def spi_bit_in(self, bit: int) -> None:
        self._shift = self._shift << 1 & 0xFF | bit
        self._count += 1
        if self._count == 8:
            self._count = 0
            self.byte_in(self._shift)
            self._out = self.next_byte()

    def spi_close(self) -> None:
        self.end()

    def spi_transfer(self, tx: bytes) -> bytes:
        """One complete transfer, chip select included."""
        self.spi_open()
        out = bytearray()
        for value in tx:
            answer = 0
            for bit in range(7, -1, -1):
                answer = answer << 1 | self.spi_bit_out()
                self.spi_bit_in(value >> bit & 1)
            out.append(answer)
        self.spi_close()
        return bytes(out)

class I2CBus:
    """7-bit multi-device I2C bus with transaction trace log."""

    def __init__(self) -> None:
        self.devices: dict[int, I2CDevice] = {}
        self.log: list[tuple[str, int, bytes]] = []

    def attach(self, addr: int, dev: I2CDevice) -> None:
        if not 0x08 <= addr <= 0x77:
            raise ValueError(f"invalid 7-bit I2C address 0x{addr:02X}")
        self.devices[addr] = dev

    def scan(self) -> list[int]:
        return sorted(self.devices)

    def write(self, addr: int, data: bytes) -> bool:
        dev = self.devices.get(addr)
        if dev is None or not dev.i2c_ready():
            return False
        raw = bytes(data)
        self.log.append(("W", addr, raw))
        dev.i2c_write(raw)
        return True

    def read(self, addr: int, count: int) -> bytes | None:
        dev = self.devices.get(addr)
        if dev is None or not dev.i2c_ready(reading=True):
            return None
        dev.i2c_start_read()
        raw = dev.i2c_read(count)
        self.log.append(("R", addr, raw))
        return raw

    def write_read(self, addr: int, tx: bytes, rx_len: int) -> bytes | None:
        if not self.write(addr, tx):
            return None
        return self.read(addr, rx_len)


class SPIBus:
    """Chip-select addressed SPI bus with transaction log."""

    def __init__(self) -> None:
        self.devices: dict[int, SPIDevice] = {}
        self.log: list[tuple[int, bytes, bytes]] = []

    def attach(self, cs: int, dev: SPIDevice) -> None:
        self.devices[int(cs)] = dev

    def transfer(self, cs: int, tx: bytes) -> bytes:
        dev = self.devices.get(int(cs))
        if dev is None:
            return bytes([0xFF] * len(tx))
        raw = bytes(tx)
        rx = dev.spi_transfer(raw)
        self.log.append((int(cs), raw, rx))
        return rx


def crc8_maxim(data: bytes) -> int:
    """Dallas/Maxim 1-Wire CRC-8 (polynomial x^8 + x^5 + x^4 + 1 = 0x8C reflected)."""
    crc = 0
    for b in data:
        cur = b
        for _ in range(8):
            mix = (crc ^ cur) & 1
            crc >>= 1
            if mix:
                crc ^= 0x8C
            cur >>= 1
    return crc


class OneWireDevice:
    rom_id: bytes  # 8-byte ROM code (family + 48-bit serial + CRC8)

    def ow_command(self, cmd: int, payload: bytes = b"") -> bytes:
        raise NotImplementedError


class OneWireBus:
    """Dallas/Maxim 1-Wire bus supporting Search ROM, Match ROM, and Skip ROM."""

    def __init__(self) -> None:
        self.devices: list[OneWireDevice] = []

    def attach(self, dev: OneWireDevice) -> None:
        self.devices.append(dev)

    def search_rom(self) -> list[bytes]:
        return [d.rom_id for d in self.devices]

    def reset(self) -> bool:
        return bool(self.devices)

    def skip_rom(self, cmd: int, payload: bytes = b"") -> list[bytes]:
        return [d.ow_command(cmd, payload) for d in self.devices]

    def match_rom(self, rom_id: bytes, cmd: int, payload: bytes = b"") -> bytes:
        for d in self.devices:
            if d.rom_id == rom_id:
                return d.ow_command(cmd, payload)
        return b""


@dataclass(frozen=True)
class CANFrame:
    arb_id: int
    data: bytes
    extended: bool = False
    rtr: bool = False
    fd: bool = False
    timestamp_s: float = 0.0
    sender: str = ""


class CANBus:
    """Virtual CAN 2.0A/B & CAN-FD multi-node bus with priority arbitration, fault injection, and ASC export."""

    def __init__(self, baudrate: int = 500000, fd: bool = False) -> None:
        self.baudrate = int(baudrate)
        self.fd = bool(fd)
        self.nodes: dict[str, list[CANFrame]] = {}
        self.error_counters: dict[str, int] = {}
        self.bus_off: set[str] = set()
        self.history: list[CANFrame] = []

    def register_node(self, label: str) -> None:
        if label in self.nodes:
            raise ValueError(f"duplicate CAN node {label!r}")
        self.nodes[label] = []
        self.error_counters[label] = 0

    def unregister_node(self, label: str) -> None:
        self.nodes.pop(label, None)
        self.error_counters.pop(label, None)
        self.bus_off.discard(label)

    def send(self, sender: str, arb_id: int, data: bytes, extended: bool = False,
             rtr: bool = False, timestamp_s: float = 0.0) -> CANFrame:
        if sender in self.bus_off:
            raise RuntimeError(f"CAN node {sender!r} is bus-off")
        max_len = 64 if self.fd else 8
        if len(data) > max_len:
            raise ValueError(f"CAN payload exceeds {max_len} bytes")
        frame = CANFrame(arb_id, bytes(data), extended=extended, rtr=rtr, fd=self.fd,
                         timestamp_s=timestamp_s, sender=sender)
        self.history.append(frame)
        for name, inbox in self.nodes.items():
            if name != sender and name not in self.bus_off:
                inbox.append(frame)
        return frame

    def arbitrate(self, frames: list[CANFrame]) -> list[CANFrame]:
        """Return competing frames ordered by standard CAN non-destructive bitwise arbitration (lowest ID wins)."""
        return sorted(frames, key=lambda f: (f.arb_id, 1 if f.extended else 0, 1 if f.rtr else 0))

    def inject_error(self, victim: str, penalty: int = 8) -> bool:
        """Increment victim TEC; transitions node to bus-off at TEC >= 256 (ISO 11898)."""
        self.error_counters[victim] = self.error_counters.get(victim, 0) + penalty
        if self.error_counters[victim] >= 256:
            self.bus_off.add(victim)
            return True
        return False

    def export_asc(self) -> str:
        """Export captured frames in Vector ASC text log format."""
        lines = ["date Sun Dec 27 00:00:00 2026", "base hex  timestamps absolute"]
        for f in self.history:
            id_s = f"{f.arb_id:X}{'x' if f.extended else ''}"
            data_s = " ".join(f"{b:02X}" for b in f.data)
            lines.append(f"{f.timestamp_s:10.6f} 1  {id_s:<10} Rx   d {len(f.data)} {data_s}")
        return "\n".join(lines) + "\n"


@dataclass
class LINFrame:
    pid: int
    data: bytes
    checksum: int


def lin_checksum(pid: int, data: bytes, enhanced: bool = True) -> int:
    total = pid if enhanced else 0
    for b in data:
        total += b
        if total >= 256:
            total -= 255
    return (~total) & 0xFF


class LINBus:
    """LIN 2.x single-master / multi-responder bus with enhanced checksum."""

    def __init__(self, baudrate: int = 19200) -> None:
        self.baudrate = baudrate
        self.responders: dict[int, bytes] = {}
        self.history: list[LINFrame] = []

    def publish(self, pid: int, data: bytes) -> None:
        self.responders[pid & 0x3F] = bytes(data)

    def poll(self, pid: int) -> LINFrame | None:
        data = self.responders.get(pid & 0x3F)
        if data is None:
            return None
        frame = LINFrame(pid & 0x3F, data, lin_checksum(pid & 0x3F, data))
        self.history.append(frame)
        return frame
