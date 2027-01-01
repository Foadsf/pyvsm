"""The PIC parts on the built-in cores in the live simulation: the shipped samples, buses, analog pins.

The programs are written for the assembler of the tests (`pic_asm.py`); ngspice is needed, WSL is not.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from board import Bench, run_until
from pic_asm import assemble

from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.live.session import LiveSession
from pyvsm.model import PIC_KINDS, CircuitGraph, ComponentKind as K
from pyvsm.model.mcu_demos import mcu_led_circuit
from pyvsm.model.pdf_mwes import PDF_MWES
from pyvsm.model.catalog import SPECS
from pyvsm.silicon.pic_chips import CHIPS

pytestmark = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")
EXAMPLES = Path(__file__).resolve().parents[1] / "pyvsm" / "mcu" / "examples"
NO_WDT = {"mid": 0x3F32, "enhanced": (0x3FE4, 0x3FFF), "pic18": {1: 0x22, 3: 0, 6: 0x81}}


def volts(session, ref: str, pin: str) -> float:
    return session.voltages()[session.ext.pin_to_node[f"{ref}.{pin}"]]


def program(tmp_path, source: str, chip: str, config) -> str:
    path = tmp_path / "program.hex"
    path.write_text(assemble(source, chip, config))
    return str(path)


def test_the_16f84a_sample_blinks():
    with LiveSession(PDF_MWES["PDF: PIC16F84A LED Blinker (PROTEUS-d pp10-13)"]()) as s:
        assert s.cores["U1"].label == "built-in PIC16F84A"
        level, edges = None, []
        for _ in range(200):
            s.advance(10e-3)
            if (volts(s, "U1", "RB0") > 2.5) != level:
                level = not level if level is not None else volts(s, "U1", "RB0") > 2.5
                edges.append(s.time)
        halves = [b - a for a, b in zip(edges[1:], edges[2:])]
        assert len(halves) >= 2 and halves == pytest.approx([0.59] * len(halves), abs=0.011)
        assert not s.cores["U1"].messages()


@pytest.mark.parametrize("variant", ["normal", "inverted"])
@pytest.mark.parametrize("high", [True, False])
@pytest.mark.parametrize("kind, stem, pin", [(K.PIC12F629, "pic12_gpio", "GP0"), (K.PIC18F452, "pic18_feedback", "RB0")])
def test_the_feedback_samples_follow_their_input(kind, stem, pin, variant, high):
    firmware = EXAMPLES / kind.value / variant / f"{stem}.hex"
    with LiveSession(mcu_led_circuit(kind, firmware, input_high=high)) as s:
        s.advance(5e-3)
        assert (volts(s, "U1", pin) > 1.5) == (high == (variant == "normal"))


# 100 kHz I2C: write three bytes to a 24C256, poll until it has stored them, read them back and send them.
I2C_PROGRAM = """
        goto start
wait:   btfss PIR1, 3
        goto wait
        bcf PIR1, 3
        return
startc: bsf STATUS, 5
        bsf SSPCON2, 0
        bcf STATUS, 5
        goto wait
restart: bsf STATUS, 5
        bsf SSPCON2, 1
        bcf STATUS, 5
        goto wait
stopc:  bsf STATUS, 5
        bsf SSPCON2, 2
        bcf STATUS, 5
        goto wait
send:   movwf SSPBUF
        goto wait
recv:   bsf STATUS, 5
        bsf SSPCON2, 3
        bcf STATUS, 5
        call wait
        movf SSPBUF, w
        return
ack:    bsf STATUS, 5
        bcf SSPCON2, 5
        bsf SSPCON2, 4
        bcf STATUS, 5
        goto wait
nack:   bsf STATUS, 5
        bsf SSPCON2, 5
        bsf SSPCON2, 4
        bcf STATUS, 5
        goto wait
putc:   btfss PIR1, 4
        goto putc
        movwf TXREG
        return
address: call startc
        movlw 0xA0
        call send
        movlw 0
        call send
        movlw 0
        goto send
start:  bsf STATUS, 5
        movlw 9
        movwf SSPADD
        movlw 25
        movwf SPBRG
        movlw 0x24
        movwf TXSTA
        movlw 0xBF
        movwf TRISC
        bcf STATUS, 5
        movlw 0x28
        movwf SSPCON
        movlw 0x80
        movwf RCSTA
        call address
        movlw 0x50
        call send
        movlw 0x49
        call send
        movlw 0x43
        call send
        call stopc
poll:   call startc
        movlw 0xA0
        call send
        bsf STATUS, 5
        movf SSPCON2, w
        bcf STATUS, 5
        movwf 0x20
        call stopc
        btfsc 0x20, 6
        goto poll
        call address
        call restart
        movlw 0xA1
        call send
        call recv
        movwf 0x21
        call ack
        call recv
        movwf 0x22
        call ack
        call recv
        movwf 0x23
        call nack
        call stopc
        movf 0x21, w
        call putc
        movf 0x22, w
        call putc
        movf 0x23, w
        call putc
        movlw 10
        call putc
done:   goto done"""


@pytest.mark.parametrize("fast", [True, False])
def test_the_mssp_writes_and_reads_an_i2c_eeprom(tmp_path, fast):
    b = Bench()
    b.supply(5)
    part = b.part(K.PIC16F877A, {"VDD": "VCC", "VSS": "GND", "RC3": "SCL", "RC4": "SDA"},
                  firmware=program(tmp_path, I2C_PROGRAM, "PIC16F877A", NO_WDT["mid"]), chip="PIC16F877A")
    for net in ("SCL", "SDA"):
        b.resistor("VCC", net, "4.7k")
    b.part(K.EEPROM_24C256, {"VCC": "VCC", "GND": "GND", "SCL": "SCL", "SDA": "SDA", "WP": "GND"})
    with b.session(only_connected=fast) as s:
        assert run_until(s, part, b"\n", 0.05, 1e-3) == "PIC\n"
        assert s.time > 5e-3                                    # the write cycle of the EEPROM
        assert not s.cores[part].messages()


# SPI mode 0 at Fosc/4: one conversion of channel 0 of an MCP3008, the ten bits sent as two bytes.
SPI_PROGRAM = """
        goto start
xfer:   movwf SSPBUF
busy:   btfss SSPSTAT, 0
        bra busy
        movf SSPBUF, w
        return
putc:   btfss PIR1, 4
        bra putc
        movwf TXREG
        return
start:  movlw 0x0F
        movwf ADCON1
        bsf LATB, 0
        movlw 0xFE
        movwf TRISB
        movlw 0x90
        movwf TRISC
        movlw 25
        movwf SPBRG
        movlw 0x24
        movwf TXSTA
        movlw 0x80
        movwf RCSTA
        movlw 0x40
        movwf SSPSTAT
        movlw 0x20
        movwf SSPCON
        bcf LATB, 0
        movlw 1
        call xfer
        movlw 0x80
        call xfer
        andlw 3
        movwf 0x20
        movlw 0
        call xfer
        movwf 0x21
        bsf LATB, 0
        movf 0x20, w
        call putc
        movf 0x21, w
        call putc
        movlw 10
        call putc
done:   bra done"""


def test_the_mssp_reads_an_spi_converter(tmp_path):
    b = Bench()
    b.supply(5)
    part = b.part(K.PIC18F452, {"VDD": "VCC", "VSS": "GND", "RC3": "SCK", "RC4": "MISO", "RC5": "MOSI", "RB0": "CS"},
                  firmware=program(tmp_path, SPI_PROGRAM, "PIC18F452", NO_WDT["pic18"]))
    b.resistor("VCC", "CH", "10k")
    b.resistor("CH", "GND", "30k")
    b.part(K.MCP3008, {"VCC": "VCC", "VREF": "VCC", "GND": "GND", "CLK": "SCK", "DOUT": "MISO", "DIN": "MOSI", "CS": "CS", "CH0": "CH"})
    with b.session(only_connected=True) as s:
        sent = run_until(s, part, b"\n", 0.02, 1e-3).encode("latin-1")
        assert sent[0] << 8 | sent[1] == pytest.approx(768, abs=1)
        assert not s.cores[part].messages()


# 9600 baud at 4 MHz (BRGH, SPBRG = 25): every byte comes back one higher.
ECHO_PROGRAM = """
        bsf STATUS, 5
        movlw 25
        movwf SPBRG
        movlw 0x24
        movwf TXSTA
        movlw 0xBF
        movwf TRISC
        bcf STATUS, 5
        movlw 0x90
        movwf RCSTA
loop:   btfss PIR1, 5
        goto loop
        incf RCREG, w
        movwf TXREG
        goto loop"""


def test_the_usart_echoes_what_the_terminal_sends(tmp_path):
    b = Bench()
    b.supply(5)
    part = b.part(K.PIC16F877A, {"VDD": "VCC", "VSS": "GND", "RC6": "TXD", "RC7": "RXD"},
                  firmware=program(tmp_path, ECHO_PROGRAM, "PIC16F877A", NO_WDT["mid"]), chip="PIC16F877A")
    b.part(K.VIRTUAL_TERMINAL, {"RX": "TXD", "TX": "RXD"}, baud="9600")
    with b.session() as s:
        s.advance(1e-3)
        s.cores[part].send_uart(b"HAL")
        assert run_until(s, part, b"IBM", 0.02, 1e-3) == "IBM"
        assert not s.cores[part].messages()


# PIC16F1847 at 4 MHz: the ADC reads AN1, its top eight bits are the duty (of 1024) of a PWM of 256 cycles on RB3.
ADC_PWM_PROGRAM = """
        movlb 1
        movlw 0x68
        movwf OSCCON
        movlw 0x00
        movwf ADCON1
        bcf TRISB, 3
        movlb 5
        movlw 0x0C
        movwf CCP1CON
        movlb 0
        movlw 255
        movwf PR2
        movlw 0x04
        movwf T2CON
loop:   movlb 1
        movlw 0x05
        movwf ADCON0
        bsf ADCON0, 1
wt:     btfsc ADCON0, 1
        goto wt
        movf ADRESH, w
        movlb 5
        movwf CCPR1L
        goto loop"""


def test_an_analog_voltage_sets_the_duty_of_a_pwm(tmp_path):
    b = Bench()
    b.supply(5)
    b.supply(1.5, "IN")
    part = b.part(K.PIC16F628A, {"VDD": "VCC", "VSS": "GND", "RA1": "IN", "RB3": "PWM"},
                  firmware=program(tmp_path, ADC_PWM_PROGRAM, "PIC16F1847", NO_WDT["enhanced"]), chip="PIC16F1847")
    smooth = b.resistor("PWM", "OUT", "10k")
    b.part(K.CAPACITOR, {"A": "OUT", "B": "GND"}, value="100n")
    with b.session() as s:
        s.advance(12e-3)
        samples = []
        for _ in range(64):                                     # two periods of the PWM
            s.advance(8e-6)
            samples.append(volts(s, smooth, "B"))
        assert sum(samples) / len(samples) == pytest.approx(1.5, abs=0.1)
        assert max(samples) - min(samples) > 0.1                # the ripple of a square wave, not a DC level


def offered() -> list[tuple[K, str]]:
    return [(kind, name) for kind in sorted(PIC_KINDS) for p in SPECS[kind].params if p.name == "chip" for name in p.choices] + \
        [(K.PIC16F84A, "PIC16F84A")]


@pytest.mark.parametrize("kind, chip", offered())
def test_every_chip_of_every_part_drives_its_pins(tmp_path, kind, chip):
    # Every pin an output, every port written with ones: also those the package does not bring out.
    info = CHIPS[chip]
    bank, back = {"mid": ("bsf STATUS, 5", "bcf STATUS, 5"), "enhanced": ("movlb 1", "movlb 0"), "pic18": ("nop", "nop")}[info.family]
    lines = [bank, *(f"clrf TRIS{letter}" for letter in info.ports if f"TRIS{letter}" in info.regs), back]
    if "TRISIO" in info.regs:
        lines = [bank, "clrf TRISIO", back]
    ports = [f"PORT{letter}" for letter in info.ports if f"PORT{letter}" in info.regs] or ["GPIO"]
    lines += ["movlw 0xFF", *(f"movwf {port}" for port in ports), f"done: {'bra' if info.family == 'pic18' else 'goto'} done"]
    b = Bench()
    b.supply(5)
    extra = {} if kind == K.PIC16F84A else {"chip": chip}
    part = b.part(kind, {"VDD": "VCC", "VSS": "GND"},
                  firmware=program(tmp_path, "\n".join(lines), chip, NO_WDT[info.family]), **extra)
    with b.session(only_connected=False) as s:
        s.advance(1e-3)
        high = [pin for pin in s.cores[part].io_pins if pin not in ("VDD", "VSS", "MCLR") and volts(s, part, pin) > 4]
        assert len(high) >= 4


def test_pick_devices_finds_every_chip_under_its_own_family():
    from pyvsm.model import PIC_KINDS, SPECS
    from pyvsm.model.library_index import part_entries, search
    chips = [entry for entry in part_entries() if "chip" in entry.params]
    assert len([entry for entry in chips if entry.kind in PIC_KINDS]) == 36
    for entry in chips:
        graph = CircuitGraph()
        ref = graph.add_component(entry.kind, (0, 0))
        graph.set_params(ref, entry.params)
        assert graph.components[ref].params["chip"] == entry.name and entry in search(entry.name)
        family = next((word for word in ("PIC", "AT89", "AT", "STM32", "MSP430", "24C", "25LC") if entry.name.startswith(word)))
        told = {"PIC": "PIC", "AT89": "8051", "AT": "AVR", "STM32": "ARM", "MSP430": "MSP430", "24C": "I2C EEPROM", "25LC": "SPI EEPROM"}[family]
        assert told in entry.text and entry.category == SPECS[entry.kind].category
