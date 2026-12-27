"""Clean-room Non-Volatile Memories, SD/MMC Storage, Virtual GPS, RFID, DMX512, and MCP2515 CAN."""

from __future__ import annotations

from .buses import CANBus, I2CDevice, SPIDevice


class EEPROM24C256(I2CDevice):
    DEFAULT_ADDR = 0x50

    def __init__(self, size: int = 32768) -> None:
        self.mem = bytearray([0xFF] * size)
        self.size = size
        self.ptr = 0

    def i2c_write(self, data: bytes) -> None:
        if len(data) < 2:
            return
        self.ptr = ((data[0] << 8) | data[1]) % self.size
        base = self.ptr & ~0x3F
        off = self.ptr & 0x3F
        for b in data[2:]:
            self.mem[(base + off) % self.size] = b
            off = (off + 1) & 0x3F
        self.ptr = (base + off) % self.size

    def i2c_read(self, count: int) -> bytes:
        out = bytearray()
        for _ in range(count):
            out.append(self.mem[self.ptr])
            self.ptr = (self.ptr + 1) % self.size
        return bytes(out)


class SPIFlashW25Q(SPIDevice):
    """Winbond W25Q32-class SPI NOR Flash (JEDEC ID 0xEF4016, WREN, Read, Page Program, 4 KB Sector Erase)."""

    def __init__(self, size: int = 65536) -> None:
        self.mem = bytearray([0xFF] * size)
        self.size = size
        self.wren = False

    def spi_transfer(self, tx: bytes) -> bytes:
        if not tx:
            return b""
        cmd = tx[0]
        if cmd == 0x9F:  # JEDEC ID
            return (bytes([0x00, 0xEF, 0x40, 0x16]) + bytes(len(tx)))[:len(tx)]
        if cmd == 0x06:  # Write Enable
            self.wren = True
            return bytes(len(tx))
        if cmd == 0x04:  # Write Disable
            self.wren = False
            return bytes(len(tx))
        if cmd == 0x05:  # Read Status Reg 1
            return bytes([0x00, 0x02 if self.wren else 0x00])[:len(tx)]
        if cmd == 0x03 and len(tx) >= 4:  # Read Data
            addr = ((tx[1] << 16) | (tx[2] << 8) | tx[3]) % self.size
            n = len(tx) - 4
            out = bytearray(4)
            for i in range(n):
                out.append(self.mem[(addr + i) % self.size])
            return bytes(out)
        if cmd == 0x02 and len(tx) >= 4 and self.wren:  # Page Program (AND with existing bits)
            addr = ((tx[1] << 16) | (tx[2] << 8) | tx[3]) % self.size
            for i, b in enumerate(tx[4:]):
                self.mem[(addr + i) % self.size] &= b
            self.wren = False
            return bytes(len(tx))
        if cmd == 0x20 and len(tx) >= 4 and self.wren:  # 4 KB Sector Erase
            addr = (((tx[1] << 16) | (tx[2] << 8) | tx[3]) & ~0xFFF) % self.size
            self.mem[addr:addr + 4096] = b"\xFF" * min(4096, self.size - addr)
            self.wren = False
            return bytes(len(tx))
        return bytes(len(tx))


class SDCardMMC(SPIDevice):
    """SPI-mode SD / MMC block storage card (CMD0/CMD1/CMD8/CMD9 CSD/CMD17 Read Block/CMD24 Write Block)."""

    def __init__(self, blocks: int = 64) -> None:
        self.blocks = [bytearray(512) for _ in range(blocks)]
        self.initialized = False

    def command(self, cmd: int, arg: int = 0, write_block: bytes | None = None) -> tuple[int, bytes]:
        if cmd == 0:
            self.initialized = False
            return (0x01, b"")  # idle
        if cmd in (1, 41):
            self.initialized = True
            return (0x00, b"")  # ready
        if cmd == 8:
            return (0x01, bytes([0x00, 0x00, 0x01, arg & 0xFF]))
        if cmd == 9:  # Read CSD (16 bytes)
            return (0x00, bytes([0x40, 0x0E, 0x00, 0x32, 0x5B, 0x59, 0x00, 0x00,
                                 0x00, 0x00, 0x7F, 0x80, 0x0A, 0x40, 0x00, 0x01]))
        if cmd == 17 and 0 <= arg < len(self.blocks):  # Read Single Block
            return (0x00, bytes(self.blocks[arg]))
        if cmd == 24 and 0 <= arg < len(self.blocks) and write_block is not None:  # Write Single Block
            self.blocks[arg][:] = write_block[:512].ljust(512, b"\x00")
            return (0x00, b"")
        return (0x04, b"")  # illegal command

    def spi_transfer(self, tx: bytes) -> bytes:
        if len(tx) >= 6 and (tx[0] & 0xC0) == 0x40:
            cmd = tx[0] & 0x3F
            arg = (tx[1] << 24) | (tx[2] << 16) | (tx[3] << 8) | tx[4]
            r1, payload = self.command(cmd, arg, tx[6:] if len(tx) > 6 else None)
            return bytes([r1]) + payload
        return bytes([0xFF] * len(tx))


def _nmea_sentence(body: str) -> str:
    chk = 0
    for ch in body:
        chk ^= ord(ch)
    return f"${body}*{chk:02X}\r\n"


class VirtualGPS:
    """NMEA-0183 Virtual GPS receiver generating valid $GPGGA and $GPRMC sentences."""

    def __init__(self, lat_deg: float = 52.2215, lon_deg: float = 6.8937,
                 altitude_m: float = 42.0, satellites: int = 8) -> None:
        self.lat_deg = lat_deg
        self.lon_deg = lon_deg
        self.altitude_m = altitude_m
        self.satellites = satellites

    @staticmethod
    def _dm(deg: float, width: int) -> str:
        d = int(abs(deg))
        m = (abs(deg) - d) * 60.0
        return f"{d:0{width}d}{m:07.4f}"

    def gpgga(self, utc_hhmmss: str = "120000.00") -> str:
        ns = "N" if self.lat_deg >= 0 else "S"
        ew = "E" if self.lon_deg >= 0 else "W"
        body = (f"GPGGA,{utc_hhmmss},{self._dm(self.lat_deg, 2)},{ns},"
                f"{self._dm(self.lon_deg, 3)},{ew},1,{self.satellites:02d},0.9,{self.altitude_m:.1f},M,0.0,M,,")
        return _nmea_sentence(body)

    def gprmc(self, utc_hhmmss: str = "120000.00", date_ddmmyy: str = "271226") -> str:
        ns = "N" if self.lat_deg >= 0 else "S"
        ew = "E" if self.lon_deg >= 0 else "W"
        body = (f"GPRMC,{utc_hhmmss},A,{self._dm(self.lat_deg, 2)},{ns},"
                f"{self._dm(self.lon_deg, 3)},{ew},0.0,0.0,{date_ddmmyy},,,A")
        return _nmea_sentence(body)


class RFIDReader:
    """125 kHz EM4100 / MIFARE UID RFID reader emitting framed tag reads."""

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
    """ANSI E1.11 DMX512 lighting control universe (start code + 512 channels)."""

    def __init__(self) -> None:
        self.slots = bytearray(513)

    def set_channel(self, ch: int, level: int) -> None:
        if not 1 <= ch <= 512:
            raise ValueError("DMX512 channel must be 1..512")
        self.slots[ch] = level & 0xFF

    def get_channel(self, ch: int) -> int:
        return self.slots[ch]


class MCP2515(SPIDevice):
    """Microchip MCP2515 SPI CAN 2.0B controller bridging SPI firmware to CANBus."""

    def __init__(self, bus: CANBus, label: str = "MCP2515") -> None:
        self.bus = bus
        self.label = label
        self.regs = bytearray(128)
        bus.register_node(label)

    def spi_transfer(self, tx: bytes) -> bytes:
        if not tx:
            return b""
        cmd = tx[0]
        if cmd == 0xC0:  # RESET
            self.regs[:] = b"\x00" * 128
            return bytes(len(tx))
        if cmd == 0x02 and len(tx) >= 3:  # WRITE reg
            addr = tx[1] & 0x7F
            for i, b in enumerate(tx[2:]):
                self.regs[(addr + i) & 0x7F] = b
            return bytes(len(tx))
        if cmd == 0x03 and len(tx) >= 3:  # READ reg
            addr = tx[1] & 0x7F
            return bytes([0, 0] + [self.regs[(addr + i) & 0x7F] for i in range(len(tx) - 2)])
        if cmd == 0x81:  # RTS TXB0 -> transmit frame onto CANBus
            sid = (self.regs[0x31] << 3) | (self.regs[0x32] >> 5)
            dlc = self.regs[0x35] & 0x0F
            data = bytes(self.regs[0x36:0x36 + min(8, dlc)])
            self.bus.send(self.label, sid, data)
            return bytes(len(tx))
        return bytes(len(tx))
