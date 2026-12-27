"""Comprehensive tests for PyVSM Silicon MCU cores (ARM Cortex-M, MSP430, 8086),
full behavioral peripheral catalog, 120+ open SPICE models in real ngspice, and VSM Plugin SDK."""

from __future__ import annotations

import struct
import pytest

from pyvsm.catalog import (AD5241, AD9833, ADS1015, ADS1115, BME280, BMP180, BMP280, CANBus, CANFrame,
                           CAP1188, CATALOG_REGISTRY, DHT22, DMX512Universe, DS1307, DS18B20, DS3231,
                           EEPROM24C256, HD44780, HX711, I2CBus, INA219, INA260, LINBus, LM75, MAX31855,
                           MAX7219, MCP23017, MCP2515, MCP3008, MCP3208, MCP41010, MCP4725, MCP4728,
                           MCP4922, MCP9808, OneWireBus, PAC1921, PCA9685, PCF8563, PCF8574, RFIDReader,
                           SDCardMMC, SHT31, SPIBus, SPIFlashW25Q, SRF04, SSD1306, TM1637, VirtualGPS,
                           crc8_maxim)
from pyvsm.engine import best_engine
from pyvsm.sdk import DigitalModelPlugin, PluginRegistry
from pyvsm.silicon import (ADC1_BASE, GPIOA_BASE, RCC_BASE, SILICON_REGISTRY, USART1_BASE,
                           CortexMCore, CortexMFault, I8086Core, MSP430Core, QemuArmRunner)
from pyvsm.spice_models import SPICE_LIBRARY, categories, get_model, search_models


def test_arm_cortex_m_thumb_execution_rcc_busfault_and_qemu_probe():
    core = CortexMCore(variant="STM32F407VG", strict_clock_gate=True)
    # Accessing unclocked GPIOA must raise BusFault
    with pytest.raises(CortexMFault):
        core.read32(GPIOA_BASE + 0x14)

    # Assemble a real Thumb-16 program:
    #   LDR R0, [PC, #16]  -> RCC_BASE + 0x30 (RCC_AHB1ENR)
    #   MOVS R1, #1        -> enable GPIOA clock
    #   STR R1, [R0, #0]
    #   LDR R2, [PC, #16]  -> GPIOA_BASE
    #   MOVS R3, #0x55
    #   STR R3, [R2, #0x14] -> GPIOA->ODR = 0x55
    #   WFI
    #   (align to 4, then literal pool: RCC_BASE+0x30, GPIOA_BASE)
    insns = [
        0x4803,  # @0x40: LDR R0, [PC, #12] -> (0x44 & ~3) + 12 = 0x50
        0x2101,  # @0x42: MOVS R1, #1
        0x6001,  # @0x44: STR R1, [R0, #0]
        0x4A03,  # @0x46: LDR R2, [PC, #12] -> (0x4A & ~3) + 12 = 0x48 + 12 = 0x54
        0x2355,  # @0x48: MOVS R3, #0x55
        0x6153,  # @0x4A: STR R3, [R2, #0x14] (imm5=5 -> 20=0x14)
        0xBF30,  # @0x4C: WFI
        0xBF00,  # @0x4E: NOP (pad)
    ]
    code = struct.pack("<8H2I", *insns, RCC_BASE + 0x30, GPIOA_BASE)
    core.load_vector_and_code(code, entry_offset=0x40)
    core.run_cycles(20)
    assert core.halted is True
    assert core.rcc_ahb1enr == 1
    assert core.gpio["GPIOA"].odr == 0x55

    # Enable USART1 & ADC1 via RCC_APB2ENR and test TX + 12-bit ADC read
    core.write32(RCC_BASE + 0x44, (1 << 4) | (1 << 8))
    core.write32(USART1_BASE + 0x04, ord("O"))
    core.write32(USART1_BASE + 0x04, ord("K"))
    assert bytes(core.uart_tx) == b"OK"
    core.adc_volts = 1.65
    assert abs(core.read32(ADC1_BASE + 0x4C) - 2048) <= 2

    # QEMU probe returns cleanly whether installed or not
    qemu = QemuArmRunner()
    if qemu.is_available():
        assert "QEMU" in qemu.version()
    assert set(SILICON_REGISTRY) >= {"STM32F103C8", "STM32F407VG", "MSP430G2553", "I8086"}


def test_msp430_and_i8086_silicon_cores():
    # MSP430: MOV.B #0x41, &0x0021 (P1OUT); MOV.B #0x4D, &0x0067 (UCA0TXBUF 'M'); ADD #5, R4
    msp = MSP430Core()
    # Format I: MOV.B #imm, &abs -> sreg=0(PC), ad=1, bw=1, as=3, dreg=2(SR->abs) => 0x40F2
    # ADD #imm, R4 -> 0x5034
    code = struct.pack("<HHHHHHH", 0x40F2, 0x0041, 0x0021, 0x40F2, 0x004D, 0x0067, 0x5034) + struct.pack("<H", 5)
    msp.load_code(code)
    msp.run_cycles(11)          # 5 + 5 + 2 cycles (family guide, table 3-15)
    assert msp.mem[0x0021] == 0x41
    assert bytes(msp.uart_tx) == b"M"
    assert msp.regs[4] == 5
    msp.adc10_volts = 1.65
    assert abs(msp.read16(0x01B4) - 512) <= 2

    # Intel 8086 + 8255 PPI: MOV AL, 0x5A; OUT 0x60, AL; MOV AL, 0; IN AL, 0x60; HLT
    cpu86 = I8086Core()
    cpu86.load_com(bytes([0xB0, 0x5A, 0xE6, 0x60, 0xB0, 0x00, 0xE4, 0x60, 0xF4]))
    cpu86.run_cycles(10)
    assert cpu86.halted is True
    assert cpu86.ppi.port_a == 0x5A
    assert (cpu86.regs["AX"] & 0xFF) == 0x5A


def test_complete_peripheral_catalog_i2c_spi_1wire_can_lin_displays_storage():
    assert len(CATALOG_REGISTRY) >= 50

    # --- I2C Bus ---
    i2c = I2CBus()
    ads = ADS1115(); ads.ain[0] = 2.048
    ads10 = ADS1015(); ads10.ain[0] = 1.024
    dac = MCP4725(vdd=5.0)
    dac4 = MCP4728(vref=4.096)
    pot = AD5241(r_ab=10000.0)
    ina = INA219(); ina.shunt_v = 0.01; ina.bus_v = 12.0
    ina260 = INA260()
    pac = PAC1921()
    bme = BME280(temp_c=23.5, pressure_hpa=1013.25, humidity_pct=55.0)
    bmp2 = BMP280()
    bmp1 = BMP180()
    lm75 = LM75(temp_c=30.0)
    mcp98 = MCP9808(temp_c=25.5)
    sht = SHT31(temp_c=25.0, humidity_pct=50.0)
    cap = CAP1188(); cap.touched_mask = 0x05
    rtc = DS1307()
    rtc32 = DS3231(temp_c=26.5)
    pcf = PCF8563()
    io16 = MCP23017()
    io8 = PCF8574()
    pwm = PCA9685()
    oled = SSD1306()
    eep = EEPROM24C256()

    for addr, dev in (
        (0x48, ads), (0x49, ads10), (0x60, dac), (0x61, dac4), (0x2C, pot), (0x40, ina),
        (0x41, ina260), (0x4C, pac), (0x76, bme), (0x75, bmp2), (0x77, bmp1), (0x4A, lm75),
        (0x18, mcp98), (0x44, sht), (0x29, cap), (0x68, rtc), (0x69, rtc32), (0x51, pcf),
        (0x20, io16), (0x27, io8), (0x42, pwm), (0x3C, oled), (0x50, eep),
    ):
        i2c.attach(addr, dev)
    assert len(i2c.scan()) == 23

    i2c.write(0x48, bytes([0x01, 0xC2, 0x83]))
    assert abs(int.from_bytes(i2c.write_read(0x48, bytes([0x00]), 2), "big", signed=True) - 16384) <= 2
    i2c.write(0x60, bytes([0x08, 0x00]))
    assert dac.vout == pytest.approx(2.5)
    i2c.write(0x61, bytes([0x40, 0x08, 0x00]))
    assert dac4.vout(0) == pytest.approx(2.048)
    i2c.write(0x2C, bytes([0x00, 64]))
    assert 2500.0 < pot.r_wb < 2600.0
    assert i2c.write_read(0x41, bytes([0xFE]), 2) == b"TI"
    assert i2c.write_read(0x4C, bytes([0xFD]), 1) == bytes([0x5B])
    assert i2c.write_read(0x76, bytes([0xD0]), 1) == bytes([0x60])
    assert len(i2c.write_read(0x76, bytes([0x88]), 6)) == 6  # BME280 calibration ROM
    assert i2c.write_read(0x75, bytes([0xD0]), 1) == bytes([0x58])
    assert i2c.write_read(0x77, bytes([0xD0]), 1) == bytes([0x55])
    assert i2c.write_read(0x18, bytes([0x06]), 2) == bytes([0x00, 0x54])
    assert len(i2c.read(0x44, 6)) == 6
    assert i2c.write_read(0x29, bytes([0x03]), 1) == bytes([0x05])
    assert i2c.write_read(0x69, bytes([0x11]), 2) == bytes([26, 0x80])  # 26.5 C
    io16.i2c_write(bytes([0x04, 0xFF]))  # GPINTENA enable
    io16.set_external_a(0x04)
    assert io16.inta is True
    assert i2c.write_read(0x20, bytes([0x12]), 1) == bytes([0x04])
    assert io16.inta is False  # cleared on GPIOA read
    i2c.write(0x42, bytes([0x00, 0x20]))  # auto-increment
    i2c.write(0x42, bytes([0x06, 0x00, 0x00, 0x00, 0x08]))  # ch0 50% duty (2048/4096)
    assert pwm.channel_duty(0) == pytest.approx(0.5)
    i2c.write(0x3C, bytes([0x00, 0xAF, 0xB0, 0x00, 0x10]))
    i2c.write(0x3C, bytes([0x40, 0x01]))
    assert oled.display_on is True and oled.pixel(0, 0) == 1
    i2c.write(0x50, bytes([0x00, 0x10]) + b"HELLO")
    assert i2c.write_read(0x50, bytes([0x00, 0x10]), 5) == b"HELLO"

    # --- SPI Bus ---
    spi = SPIBus()
    m3008 = MCP3008(vref=5.0); m3008.ch[0] = 2.5
    m3208 = MCP3208(vref=5.0); m3208.ch[0] = 2.5
    m4922 = MCP4922(vref=4.096)
    dds = AD9833(mclk_hz=25e6)
    dpot = MCP41010(r_ab=10000.0)
    tc = MAX31855(thermocouple_c=100.0, internal_c=25.0)
    led72 = MAX7219()
    flash = SPIFlashW25Q()
    sd = SDCardMMC()
    can = CANBus(baudrate=500000)
    can.register_node("MONITOR")
    mcp25 = MCP2515(can, label="NODE_A")

    for cs, dev in enumerate((m3008, m3208, m4922, dds, dpot, tc, led72, flash, sd, mcp25)):
        spi.attach(cs, dev)

    rx0 = spi.transfer(0, bytes([0x01, 0x80, 0x00]))
    assert abs(((rx0[1] & 3) << 8 | rx0[2]) - 512) <= 2
    rx1 = spi.transfer(1, bytes([0x06, 0x00, 0x00]))
    assert abs(((rx1[1] & 0xF) << 8 | rx1[2]) - 2048) <= 2
    spi.transfer(2, bytes([0x38, 0x00]))  # ch0 gain=1 active code=2048
    assert m4922.vout(0) == pytest.approx(2.048)
    # AD9833: B28 mode, tune ~1 kHz (word = round(1000 * 2^28 / 25e6) = 10737)
    spi.transfer(3, struct.pack(">HHH", 0x2000, 0x4000 | (10737 & 0x3FFF), 0x4000 | (10737 >> 14)))
    assert 999.0 < dds.output_frequency_hz < 1001.0
    spi.transfer(4, bytes([0x11, 128]))
    assert 5000.0 < dpot.r_wb < 5100.0
    tc_raw = struct.unpack(">I", spi.transfer(5, bytes(4)))[0]
    assert ((tc_raw >> 18) & 0x3FFF) * 0.25 == pytest.approx(100.0)
    spi.transfer(6, bytes([0x01, 0x7E]))
    assert led72.digits[0] == 0x7E
    assert spi.transfer(7, bytes([0x9F, 0, 0, 0]))[1:4] == bytes([0xEF, 0x40, 0x16])
    spi.transfer(7, bytes([0x06]))
    spi.transfer(7, bytes([0x02, 0x00, 0x00, 0x00]) + b"NORFLASH")
    assert spi.transfer(7, bytes([0x03, 0x00, 0x00, 0x00]) + bytes(8))[4:] == b"NORFLASH"
    assert sd.command(0)[0] == 0x01 and sd.command(1)[0] == 0x00
    assert sd.command(24, 3, b"PYVSM_SD_BLOCK")[0] == 0x00
    assert sd.command(17, 3)[1].startswith(b"PYVSM_SD_BLOCK")
    # MCP2515 TXB0 -> CANBus
    spi.transfer(9, bytes([0x02, 0x31, 0x24, 0x60, 0x00, 0x00, 0x02, 0xCA, 0xFE]))  # SID=0x123, DLC=2
    spi.transfer(9, bytes([0x81]))
    assert len(can.nodes["MONITOR"]) == 1
    assert can.nodes["MONITOR"][0].arb_id == 0x123 and can.nodes["MONITOR"][0].data == b"\xCA\xFE"

    # --- 1-Wire, CAN arbitration/ASC, LIN, Standalone ---
    ow = OneWireBus()
    ds18 = DS18B20(temp_c=25.5)
    ow.attach(ds18)
    assert len(ow.search_rom()) == 1
    ow.skip_rom(0x44)
    pad = ow.match_rom(ds18.rom_id, 0xBE)
    assert len(pad) == 9 and crc8_maxim(pad[:8]) == pad[8]
    assert struct.unpack_from("<h", pad, 0)[0] / 16.0 == pytest.approx(25.5)

    ordered = can.arbitrate([CANFrame(0x200, b"\x01"), CANFrame(0x080, b"\x02")])
    assert ordered[0].arb_id == 0x080
    assert "123" in can.export_asc()
    assert can.inject_error("NODE_A", penalty=256) is True and "NODE_A" in can.bus_off

    lin = LINBus()
    lin.publish(0x12, b"\x11\x22")
    lf = lin.poll(0x12)
    assert lf is not None and lf.data == b"\x11\x22"

    hx = HX711(); hx.diff_a_v = 0.01
    assert hx.read_raw() > 0
    dht = DHT22(temp_c=24.5, humidity_pct=55.0).read_frame()
    assert len(dht) == 5 and (sum(dht[:4]) & 0xFF) == dht[4]
    assert SRF04(distance_cm=171.5).trigger_echo_pulse_s() == pytest.approx(0.01)
    tm = TM1637(); tm.write_digits(0, b"\x3F\x06"); assert tm.segments[1] == 0x06
    lcd = HD44780(16, 2); lcd.write_text("PyVSM Ready"); lcd.write_command(0xC0); lcd.write_text("Line 2")
    assert lcd.lines()[0].startswith("PyVSM Ready") and lcd.lines()[1].startswith("Line 2")
    gps = VirtualGPS()
    assert gps.gpgga().startswith("$GPGGA,") and gps.gprmc().startswith("$GPRMC,")
    rfid = RFIDReader(); rfid.present_card(b"\xDE\xAD\xBE\xEF"); assert b"DEADBEEF" in rfid.read_frame()
    dmx = DMX512Universe(); dmx.set_channel(1, 200); assert dmx.get_channel(1) == 200


def test_open_spice_library_120_models_in_real_ngspice():
    assert len(SPICE_LIBRARY) >= 120
    assert len(categories()) >= 12
    assert len(search_models("IRF")) >= 5

    eng = best_engine()
    assert eng is not None

    # Verify representative models across every major category in REAL ngspice!
    # 1. Zener 1N4733A (5.1V)
    m_z = get_model("1N4733A")
    r_z = eng.run_dc_op(f"* zener\n{m_z.spice}\nV1 in 0 12\nR1 in out 1k\nD1 0 out 1N4733A\n.end\n")
    assert 4.8 < r_z.v("out") < 5.5

    # 2. Power NMOS IRLZ44N conducting at Vgs=5V
    m_mos = get_model("IRLZ44N")
    r_mos = eng.run_dc_op(f"* mos\n{m_mos.spice}\nVdd dd 0 12\nR1 dd d 100\nVg g 0 5\nM1 d g 0 0 IRLZ44N\n.end\n")
    assert r_mos.v("d") < 0.5

    # 3. Linear Regulator AMS1117_3V3
    m_reg = get_model("AMS1117_3V3")
    r_reg = eng.run_dc_op(f"* ldo\n{m_reg.spice}\nV1 in 0 5\nX1 in 0 out AMS1117_3V3\nR1 out 0 100\n.end\n")
    assert 3.2 < r_reg.v("out") < 3.4

    # 4. 74HC00 NAND gate (5V & 5V -> ~0V)
    m_nand = get_model("74HC00")
    r_nand = eng.run_dc_op(f"* nand\n{m_nand.spice}\nVa a 0 5\nVb b 0 5\nX1 a b y 74HC00\n.end\n")
    assert r_nand.v("y") < 0.2

    # 5. Vacuum tube 12AX7 triode amplifier bias point
    m_tube = get_model("12AX7")
    r_tube = eng.run_dc_op(f"* triode\n{m_tube.spice}\nVb b 0 250\nRp b p 100k\nVg g 0 -1\nRk k 0 1.5k\nX1 p g k 12AX7\n.end\n")
    assert 50.0 < r_tube.v("p") < 245.0


def test_open_vsm_plugin_sdk_dynamic_loading(tmp_path):
    plugin_file = tmp_path / "custom_inverter.py"
    plugin_file.write_text(
        "from pyvsm.sdk import DigitalModelPlugin, PluginMetadata\n"
        "class MyInv(DigitalModelPlugin):\n"
        "    metadata = PluginMetadata('MY_INV', 'Digital', 'digital', ('A', 'Y'), aliases=('INV_CUSTOM',))\n"
        "    def step(self, time_s, pin_inputs):\n"
        "        return {'Y': 0 if pin_inputs.get('A', 0) else 1}\n"
        "def register_plugins(reg):\n"
        "    reg.register(MyInv)\n",
        encoding="utf-8",
    )
    reg = PluginRegistry()
    loaded = reg.load_directory(tmp_path)
    assert "MY_INV" in loaded and "INV_CUSTOM" in reg.list_parts()
    inst = reg.create("INV_CUSTOM")
    assert isinstance(inst, DigitalModelPlugin)
    assert inst.step(0.0, {"A": 1}) == {"Y": 0}
    assert inst.step(0.0, {"A": 0}) == {"Y": 1}
