"""Models of memories, an SD card, a GPS receiver, an RFID reader, a DMX512 receiver and a CAN controller."""

from __future__ import annotations

from pathlib import Path
import struct

from .buses import CANBus, CANFrame, I2CDevice, SPIDevice


class EEPROM24C256(I2CDevice):
    """24C256 I2C EEPROM: 32 KB in pages of 64 bytes, 5 ms per write."""

    DEFAULT_ADDR = 0x50
    WRITE_S = 5e-3

    def __init__(self, size: int = 32768, page: int = 64, address_bytes: int = 2) -> None:
        self.page, self.address_bytes = page, address_bytes
        self.block = 0                  # 24C04..24C16: the low bits of the device address
        self.mem = bytearray([0xFF] * size)
        self.size = size
        self.ptr = 0
        self.busy_until = -1.0
        self.protected = False

    def i2c_ready(self, reading: bool = False) -> bool:
        return self.now is None or self.now >= self.busy_until

    def i2c_write(self, data: bytes) -> None:
        width = self.address_bytes
        if len(data) < width:
            return
        self.ptr = (self.block << 8 | data[0] if width == 1 else data[0] << 8 | data[1]) % self.size
        if len(data) == width or self.protected:
            return
        base = self.ptr & ~(self.page - 1)
        off = self.ptr & (self.page - 1)
        for b in data[width:]:                              # a write beyond the page wraps within it
            self.mem[(base + off) % self.size] = b
            off = (off + 1) & (self.page - 1)
        self.ptr = (base + off) % self.size
        self.busy_until = (self.now or 0.0) + self.WRITE_S

    def i2c_read(self, count: int) -> bytes:
        out = bytearray()
        for _ in range(count):
            out.append(self.mem[self.ptr])
            self.ptr = (self.ptr + 1) % self.size
        return bytes(out)


class SPIFlashW25Q(SPIDevice):
    """Winbond W25Q32 4 MB SPI flash: read, fast read, page program, sector / block / chip erase, status, power-down."""

    _ERASE = {0x20: (4096, 45e-3), 0x52: (32768, 0.12), 0xD8: (65536, 0.15), 0xC7: (0, 10.0), 0x60: (0, 10.0)}
    PROGRAM_S = 0.4e-3

    def __init__(self, size: int = 4 << 20) -> None:
        self.mem = bytearray(b"\xFF" * size)
        self.size = size
        self.wren = False
        self.asleep = False
        self.status = [0, 0]
        self.busy_until = -1.0

    @property
    def busy(self) -> bool:
        return self.now is not None and self.now < self.busy_until

    def begin(self) -> None:
        super().begin()
        self._answer = lambda n: 0
        self._sent = 0

    def next_byte(self) -> int:
        value = self._answer(self._sent)
        self._sent += 1
        return value & 0xFF

    def byte_in(self, value: int) -> None:
        super().byte_in(value)
        data, n = self._received, len(self._received)
        command = data[0]
        if n > 8 or self.busy and command not in (0x05, 0x35) or self.asleep and command != 0xAB:
            return
        address = int.from_bytes(data[1:4], "big") % self.size
        if n == 1:
            self._sent = 0
            if command == 0x9F:
                self._answer = lambda k: b"\xEF\x40\x16"[k % 3]
            elif command in (0x05, 0x35):
                self._answer = lambda k: self.status[command == 0x35] | (self.busy | self.wren << 1 if command == 0x05 else 0)
        elif n == 4 and command == 0x03 or n == 5 and command == 0x0B:
            self._sent = 0
            self._answer = lambda k: self.mem[(address + k) % self.size]
        elif n == 4 and command in (0x90, 0xAB):
            self._sent = 0
            self._answer = (lambda k: b"\xEF\x15"[k + (address & 1) & 1]) if command == 0x90 else lambda k: 0x15

    def latch(self, data: bytes) -> None:
        """Program, erase and the switches begin when the chip select rises."""
        command = data[0]
        if self.asleep:
            self.asleep = command != 0xAB
            return
        if self.busy:
            return
        address = int.from_bytes(data[1:4], "big") % self.size if len(data) >= 4 else 0
        if command in (0x06, 0x04):
            self.wren = command == 0x06
            return
        if command == 0xB9:
            self.asleep = True
        if not self.wren:
            return
        if command == 0x02 and len(data) > 4:
            page = address & ~0xFF
            for i, b in enumerate(data[4:]):                # programming only clears bits
                self.mem[page | address + i & 0xFF] &= b
            wait = self.PROGRAM_S
        elif command in self._ERASE:
            size, wait = self._ERASE[command]
            if size and len(data) != 4:
                return
            start = address & ~(size - 1) if size else 0
            self.mem[start:start + (size or self.size)] = b"\xFF" * (size or self.size)
        elif command == 0x01 and len(data) >= 2:
            self.status[0], wait = data[1] & 0xFC, 10e-3
            if len(data) >= 3:
                self.status[1] = data[2]
        else:
            return
        self.wren = False
        self.busy_until = (self.now or 0.0) + wait


def _crc16(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = (crc << 1 ^ 0x1021 if crc & 0x8000 else crc << 1) & 0xFFFF
    return crc


def _crc7(data: bytes) -> int:
    crc = 0
    for b in data:
        for bit in range(7, -1, -1):
            crc = crc << 1 & 0x7F ^ (0x09 if (crc >> 6 ^ b >> bit) & 1 else 0)
    return crc


def blank_fat16(sectors: int, label: bytes = b"PYVSM SD") -> dict[int, bytes]:
    """The sectors of an empty FAT16 volume without a partition table that are not all zeros."""
    per_cluster = 4
    while sectors // per_cluster > 65000:
        per_cluster *= 2
    fat = (sectors // per_cluster + 2) * 2 // 512 + 1
    boot = bytearray(512)
    struct.pack_into("<3s8sHBHBHHBHHHII", boot, 0, b"\xEB\x3C\x90", b"MSDOS5.0", 512, per_cluster, 1, 2, 512,
                     sectors if sectors < 65536 else 0, 0xF8, fat, 63, 255, 0, sectors if sectors >= 65536 else 0)
    struct.pack_into("<BBBI11s8s", boot, 36, 0x80, 0, 0x29, 0x50595653, label.ljust(11)[:11], b"FAT16   ")
    boot[510:] = b"\x55\xAA"
    first = b"\xF8\xFF\xFF\xFF".ljust(512, b"\x00")
    name = (label.ljust(11)[:11] + b"\x08").ljust(512, b"\x00")
    return {0: bytes(boot), 1: first, 1 + fat: first, 1 + 2 * fat: name}


class SDCardMMC(SPIDevice):
    """SD card (SDHC, addressed in blocks of 512 bytes) in SPI mode.

    Without an image it holds an empty FAT16 volume. An image file is only read: what the
    firmware writes stays in memory.
    """

    def __init__(self, blocks: int = 65536, image: str | Path | None = None) -> None:
        self.image = Path(image).read_bytes() if image else b""
        self.count = max(1024, -(-len(self.image) // 512024) * 1024) if image else blocks
        self.changed: dict[int, bytes] = {} if image else blank_fat16(blocks)
        self.initialized = False
        self._application = False
        self._command = bytearray()
        self._out_queue = bytearray()
        self._reading: int | None = None                    # next block of a multiple read
        self._writing: int | None = None
        self._block: bytearray | None = None
        self._many = False

    def block(self, number: int) -> bytes:
        data = self.changed.get(number)
        return data if data is not None else self.image[512 * number:512 * number + 512].ljust(512, b"\x00")

    def _csd(self) -> bytes:
        size = self.count // 1024 - 1
        csd = bytearray(b"\x40\x0E\x00\x32\x5B\x59\x00\x00\x00\x00\x7F\x80\x0A\x40\x00")
        csd[7], csd[8], csd[9] = size >> 16 & 0x3F, size >> 8 & 0xFF, size & 0xFF
        return bytes(csd) + bytes([_crc7(csd) << 1 | 1])

    def command(self, cmd: int, arg: int = 0, write_block: bytes | None = None) -> tuple[int, bytes]:
        """(R1 response, further bytes). A read returns its block."""
        application, self._application = self._application, False
        idle = 0 if self.initialized else 1
        if cmd == 0:
            self.initialized = False
            return (0x01, b"")
        if cmd == 8:
            return (idle, bytes([0x00, 0x00, arg >> 8 & 0x0F, arg & 0xFF]))
        if cmd == 55:
            self._application = True
            return (idle, b"")
        if cmd == 1 or cmd == 41:
            self.initialized = True
            return (0x00, b"")
        if cmd == 58:
            return (idle, bytes([0xC0 if self.initialized else 0x00, 0xFF, 0x80, 0x00]))
        if cmd == 59:
            return (idle, b"")
        if not self.initialized:
            return (0x05, b"")                              # idle, illegal command
        if cmd in (9, 10):
            cid = b"\x01PVPYVSM\x10\x00\x00\x00\x01\x01\x9A"
            return (0x00, self._csd() if cmd == 9 else cid + bytes([_crc7(cid) << 1 | 1]))
        if cmd == 13:
            return (0x00, b"\x00" * (64 if application else 1))
        if cmd in (12, 16, 23, 32, 33, 38, 42):
            return (0x00, b"")
        if cmd in (17, 18, 24, 25):
            if not 0 <= arg < self.count:
                return (0x40, b"")                          # parameter error
            if cmd in (17, 18):
                return (0x00, self.block(arg))
            if write_block is not None:
                self.changed[arg] = bytes(write_block[:512]).ljust(512, b"\x00")
            return (0x00, b"")
        return (0x04, b"")                                  # illegal command

    # The byte stream of the SPI mode ----------------------------------------------
    def begin(self) -> None:
        self._command.clear()

    def end(self) -> None:
        pass

    def next_byte(self) -> int:
        if not self._out_queue and self._reading is not None:
            if self._reading < self.count:
                self._send_data(self.block(self._reading))
                self._reading += 1
            else:
                self._out_queue += b"\x08"                  # out of range
                self._reading = None
        return self._out_queue.pop(0) if self._out_queue else 0xFF

    def _send_data(self, data: bytes) -> None:
        self._out_queue += b"\xFF\xFE" + data + _crc16(data).to_bytes(2, "big")

    def byte_in(self, value: int) -> None:
        if self._block is not None:
            self._block.append(value)
            if len(self._block) == 514:                     # with its check sum
                self.changed[self._writing] = bytes(self._block[:512])
                self._block = None
                self._out_queue += b"\xE5\x00\x00"          # accepted, then busy
                self._writing = self._writing + 1 if self._many and self._writing + 1 < self.count else None
            return
        if self._writing is not None and not self._command:
            if value == (0xFC if self._many else 0xFE):
                self._block = bytearray()
                return
            if value == 0xFD:                               # end of a multiple write
                self._writing = None
                self._out_queue += b"\xFF\x00"
                return
        if not self._command and value & 0xC0 != 0x40:
            return
        self._command.append(value)
        if len(self._command) < 6:
            return
        cmd, arg = self._command[0] & 0x3F, int.from_bytes(self._command[1:5], "big")
        self._command.clear()
        self._out_queue.clear()
        self._reading = self._writing = None
        r1, data = self.command(cmd, arg)
        self._out_queue += bytes([0xFF, r1])
        if r1 & 0x7E:
            return
        if cmd == 17:
            self._send_data(data)
        elif cmd == 18:
            self._reading = arg
        elif cmd in (24, 25):
            self._writing, self._many = arg, cmd == 25
        elif cmd in (9, 10) or cmd == 13 and len(data) == 64:
            self._send_data(data)
        else:
            self._out_queue += data


def _nmea_sentence(body: str) -> str:
    chk = 0
    for ch in body:
        chk ^= ord(ch)
    return f"${body}*{chk:02X}\r\n"


class VirtualGPS:
    """NMEA-0183 GPS receiver that generates $GPGGA and $GPRMC sentences."""

    def __init__(self, lat_deg: float = 52.2215, lon_deg: float = 6.8937,
                 altitude_m: float = 42.0, satellites: int = 8) -> None:
        self.lat_deg = lat_deg
        self.lon_deg = lon_deg
        self.altitude_m = altitude_m
        self.satellites = satellites
        self.speed_knots = 0.0
        self.course_deg = 0.0

    @staticmethod
    def _dm(deg: float, width: int) -> str:
        units = round(abs(deg) * 600000)                    # 0.0001 minutes, so that 59.99999 never becomes 60
        return f"{units // 600000:0{width}d}{units % 600000 / 10000:07.4f}"

    def gpgga(self, utc_hhmmss: str = "120000.00") -> str:
        ns = "N" if self.lat_deg >= 0 else "S"
        ew = "E" if self.lon_deg >= 0 else "W"
        fix = 1 if self.satellites else 0
        body = (f"GPGGA,{utc_hhmmss},{self._dm(self.lat_deg, 2)},{ns},"
                f"{self._dm(self.lon_deg, 3)},{ew},{fix},{self.satellites:02d},0.9,{self.altitude_m:.1f},M,0.0,M,,")
        return _nmea_sentence(body)

    def gprmc(self, utc_hhmmss: str = "120000.00", date_ddmmyy: str = "271226") -> str:
        ns = "N" if self.lat_deg >= 0 else "S"
        ew = "E" if self.lon_deg >= 0 else "W"
        valid = "A" if self.satellites else "V"
        body = (f"GPRMC,{utc_hhmmss},{valid},{self._dm(self.lat_deg, 2)},{ns},"
                f"{self._dm(self.lon_deg, 3)},{ew},{self.speed_knots:.1f},{self.course_deg:.1f},{date_ddmmyy},,,A")
        return _nmea_sentence(body)


class RFIDReader:
    """125 kHz RFID reader module that sends the number of a tag as text between 0x02 and 0x03, with an XOR check."""

    def __init__(self) -> None:
        self.present_uid: bytes | None = None

    def present_card(self, uid: bytes) -> None:
        self.present_uid = bytes(uid)

    def remove_card(self) -> None:
        self.present_uid = None

    def read_frame(self) -> bytes:
        if not self.present_uid:
            return b""
        hex_uid = self.present_uid.hex().upper().encode("ascii")
        bcc = 0
        for b in self.present_uid:
            bcc ^= b
        return b"\x02" + hex_uid + f"{bcc:02X}".encode("ascii") + b"\x03"


class DMX512Universe:
    """ANSI E1.11 DMX512 universe: a start code and 512 channels."""

    def __init__(self) -> None:
        self.slots = bytearray(513)
        self._at = 513

    def set_channel(self, ch: int, level: int) -> None:
        if not 1 <= ch <= 512:
            raise ValueError("DMX512 channel must be 1..512")
        self.slots[ch] = level & 0xFF

    def get_channel(self, ch: int) -> int:
        return self.slots[ch]

    def begin_packet(self) -> None:
        """A break on the line: the next byte is the start code."""
        self._at = 0

    def receive(self, value: int) -> None:
        if self._at == 0 and value:
            self._at = 513                                  # another start code: not for dimmers
        if self._at < 513:
            self.slots[self._at] = value
            self._at += 1


class MCP2515(SPIDevice):
    """Microchip MCP2515 CAN 2.0B controller. Whole frames travel over a `CANBus`, without a waveform.

    Modelled: all SPI instructions, three transmit and two receive buffers, masks and filters,
    interrupt flags, the modes. Not modelled: error counters, sleep, one-shot mode, the RXnBF and TXnRTS pins.
    """

    CANSTAT, CANCTRL, CANINTE, CANINTF, EFLG = 0x0E, 0x0F, 0x2B, 0x2C, 0x2D
    _TX = (0x30, 0x40, 0x50)
    _RX = (0x60, 0x70)

    def __init__(self, bus: CANBus, label: str = "MCP2515") -> None:
        self.bus = bus
        self.label = label
        self.on_transmit = None                             # called with a buffer number instead of sending at once
        self.regs = bytearray(128)
        self.reset()
        bus.register_node(label)

    def reset(self) -> None:
        self.regs[:] = bytes(128)
        self.regs[self.CANSTAT], self.regs[self.CANCTRL] = 0x80, 0x87       # configuration mode

    @property
    def mode(self) -> int:
        """0 normal, 2 loopback, 3 listen-only, 4 configuration."""
        return self.regs[self.CANSTAT] >> 5

    @property
    def interrupt(self) -> bool:
        return bool(self.regs[self.CANINTE] & self.regs[self.CANINTF])

    def bit_rate(self, osc_hz: float) -> float:
        cnf3, cnf2, cnf1 = self.regs[0x28:0x2B]
        propagation, ps1 = (cnf2 & 7) + 1, (cnf2 >> 3 & 7) + 1
        ps2 = (cnf3 & 7) + 1 if cnf2 & 0x80 else max(ps1, 2)
        return osc_hz / (2 * ((cnf1 & 63) + 1) * (1 + propagation + ps1 + ps2))

    def _write(self, address: int, value: int) -> None:
        address &= 0x7F
        if address & 0x0F == 0x0E:                          # CANSTAT and CANCTRL appear in every row
            return
        if address & 0x0F == 0x0F:
            self.regs[self.CANCTRL] = value
            self.regs[self.CANSTAT] = value & 0xE0 | self.regs[self.CANSTAT] & 0x0E
            return
        protected = address < 0x0C or 0x10 <= address < 0x1C or 0x20 <= address < 0x2B
        if protected and self.mode != 4:
            return                                          # masks, filters and bit timing: configuration mode only
        before, self.regs[address] = self.regs[address], value
        if address in self._TX and value & 8 and not before & 8:
            self._request(self._TX.index(address))

    def _read(self, address: int) -> int:
        low = address & 0x0F
        return self.regs[self.CANSTAT if low == 0x0E else self.CANCTRL if low == 0x0F else address & 0x7F]

    def _request(self, n: int) -> None:
        self.regs[self._TX[n]] |= 8
        if self.on_transmit is not None:
            self.on_transmit(n)
        else:
            self.transmit(n)

    def frame(self, n: int) -> CANFrame:
        r = self.regs[self._TX[n] + 1:self._TX[n] + 14]
        extended = bool(r[1] & 8)
        identifier = r[0] << 3 | r[1] >> 5
        if extended:
            identifier = identifier << 18 | (r[1] & 3) << 16 | r[2] << 8 | r[3]
        return CANFrame(identifier, bytes(r[5:5 + min(8, r[4] & 15)]), extended=extended, rtr=bool(r[4] & 0x40), sender=self.label)

    def transmit(self, n: int, time_s: float = 0.0) -> CANFrame:
        """Put the frame of a transmit buffer on the bus and free the buffer."""
        frame = self.frame(n)
        if self.mode == 2:
            self.accept(frame)
        else:
            self.bus.send(self.label, frame.arb_id, frame.data, frame.extended, frame.rtr, time_s)
        self.regs[self._TX[n]] &= ~8
        self.regs[self.CANINTF] |= 4 << n
        return frame

    def _matches(self, frame: CANFrame, mask: int, number: int) -> bool:
        def packed(address: int) -> tuple[int, int, int]:
            r = self.regs[address:address + 4]
            return r[0] << 3 | r[1] >> 5, (r[1] & 3) << 16 | r[2] << 8 | r[3], r[1] >> 3 & 1
        m_standard, m_extended, _ = packed(0x20 + 4 * mask)
        standard, extended, only_extended = packed((0x00, 0x04, 0x08, 0x10, 0x14, 0x18)[number])
        if only_extended != frame.extended:
            return False
        have = frame.arb_id >> 18 if frame.extended else frame.arb_id
        if (have ^ standard) & m_standard:
            return False
        # For a standard frame the low mask bits are compared with the first two data bytes.
        low = frame.arb_id & 0x3FFFF if frame.extended else int.from_bytes(frame.data[:2].ljust(2, b"\x00"), "big")
        return not (low ^ extended) & (m_extended if frame.extended else m_extended & 0xFFFF)

    def accept(self, frame: CANFrame) -> bool:
        """A frame from the bus: store it in a receive buffer if a filter lets it pass."""
        if self.mode == 4:
            return False
        for n, base in enumerate(self._RX):
            control = self.regs[base]
            filters = (0, 1) if n == 0 else (2, 3, 4, 5)
            hit = next((k for k in filters if self._matches(frame, n, k)), None)
            if control & 0x60 == 0x60:
                hit = 0 if hit is None else hit
            if hit is None:
                continue
            if self.regs[self.CANINTF] >> n & 1:            # still full
                if n == 0 and control & 4 and not self.regs[self.CANINTF] & 2:
                    n, base = 1, self._RX[1]                # BUKT: roll over into the second buffer
                else:
                    self.regs[self.EFLG] |= 0x40 << n
                    continue
            identifier = frame.arb_id
            standard, low = (identifier >> 18, identifier & 0x3FFFF) if frame.extended else (identifier, 0)
            head = bytes((standard >> 3, (standard & 7) << 5 | (8 | low >> 16 if frame.extended else 16 * frame.rtr),
                          low >> 8 & 0xFF, low & 0xFF, len(frame.data) | (0x40 if frame.extended and frame.rtr else 0)))
            self.regs[base] = self.regs[base] & ~0x0F | (8 if frame.rtr else 0) | (hit & 7 if n else control & 4 | hit & 1)
            self.regs[base + 1:base + 14] = (head + frame.data).ljust(13, b"\x00")
            self.regs[self.CANINTF] |= 1 << n
            return True
        return False

    # Instructions -------------------------------------------------------------
    def begin(self) -> None:
        super().begin()
        self._address: int | None = None

    def next_byte(self) -> int:
        if not self._received:
            return 0
        command = self._received[0]
        if command == 0x03 and self._address is not None or command & 0xF9 == 0x90:
            value = self._read(self._address)
            self._address = self._address + 1 & 0x7F
            return value
        flags, tx = self.regs[self.CANINTF], [self.regs[base] for base in self._TX]
        if command == 0xA0:
            return flags & 3 | sum((tx[n] >> 3 & 1) << 2 + 2 * n | (flags >> 2 + n & 1) << 3 + 2 * n for n in range(3))
        if command == 0xB0:
            base = self._RX[0 if flags & 1 else 1]
            kind = (self.regs[base + 2] >> 3 & 1) << 1 | self.regs[base] >> 3 & 1
            return (flags & 3) << 6 | kind << 3 | self.regs[base] & 7
        return 0

    def byte_in(self, value: int) -> None:
        super().byte_in(value)
        n, command = len(self._received), self._received[0]
        if n == 1:
            if command == 0xC0:
                self.reset()
            elif command & 0xF9 == 0x90:                    # read a receive buffer
                self._address = self._RX[command >> 2 & 1] + (6 if command & 2 else 1)
            elif command & 0xF8 == 0x40 and command & 7 < 6:    # load a transmit buffer
                self._address = self._TX[command >> 1 & 3] + (6 if command & 1 else 1)
            elif command & 0xF8 == 0x80:
                for k in range(3):
                    if command >> k & 1:
                        self._request(k)
        elif n == 2 and command in (0x02, 0x03, 0x05):
            self._address = value & 0x7F
        elif command == 0x02 or command & 0xF8 == 0x40:
            self._write(self._address, value)
            self._address = self._address + 1 & 0x7F
        elif command == 0x05 and n == 4:                    # bit modify
            mask = self._received[2]
            self._write(self._address, self._read(self._address) & ~mask | value & mask)

    def end(self) -> None:
        if self._received and self._received[0] & 0xF9 == 0x90:
            self.regs[self.CANINTF] &= ~(1 << (self._received[0] >> 2 & 1))     # reading a buffer frees it
