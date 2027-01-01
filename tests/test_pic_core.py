"""The built-in PIC cores without a circuit: instructions, waiting loops, peripherals, configuration."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import zlib

import pytest
from pic_asm import assemble, image, words
from pic_random import mid_program, pic18_program

from pyvsm.silicon.pic_chips import CHIPS
from pyvsm.silicon.pic_core import PicError, make_core
from pyvsm.silicon.pic_periph import HIGH, LOW, SyncNeeded

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import compare_gpsim  # noqa: E402

REFERENCE = json.loads((Path(__file__).parent / "fixtures" / "pic" / "gpsim_reference.json").read_text(encoding="utf-8"))
NO_WDT = {"mid": 0x3FF2, "enhanced": (0x3FE4, 0x1FFF), "pic18": {1: 0x22, 3: 0x00, 6: 0x81}}


def load(tmp_path, source, chip="PIC16F877A", config="off", clock=4e6):
    if config == "off":
        config = NO_WDT[CHIPS[chip].family]
    path = tmp_path / "program.hex"
    path.write_text(assemble(source, chip, config))
    core = make_core(chip, clock)
    core.load_file(path)
    return core


def reg(core, name):
    return core.mem[core.R[name]]


# ------------------------------------------------------------- instructions
@pytest.mark.parametrize("entry", REFERENCE["programs"], ids=lambda e: f"{e['family']}-{e['seed']}")
def test_random_programs_do_what_gpsim_does(entry):
    chip, hex_text = compare_gpsim.program(entry["family"], entry["seed"])
    assert zlib.crc32(hex_text.encode()) == entry["hex"], "the program generator changed: record the reference anew"
    extra = compare_gpsim.FAMILIES[entry["family"]][4]
    core = compare_gpsim.core_for(chip, hex_text)
    states = []
    for _ in range(entry["steps"]):
        core.step()
        states.append(compare_gpsim.state_of(core, extra))
    memory = {a: core.mem[a] for a in compare_gpsim.ram(chip)}
    assert compare_gpsim.checksum(chip, states, memory) == {"states": entry["states"], "memory": entry["memory"]}


def test_daw_adds_decimal_numbers(tmp_path):
    core = load(tmp_path, "daw\ndone: bra done", "PIC18F452")
    bcd = [int(str(n), 16) for n in range(100)]
    for a, x in enumerate(bcd):
        for b, y in enumerate(bcd):
            core.pc, core.w = 0, x + y & 0xFF
            core.mem[0xFD8] = (x + y > 0xFF) | ((x & 15) + (y & 15) > 15) << 1
            core.step()
            carry, rest = divmod(a + b, 100)
            assert (core.mem[0xFD8] & 1, core.w) == (carry, bcd[rest]), (a, b)

def test_pic18_overflow_is_signed_overflow(tmp_path):
    def signed(v):
        return v - 256 if v > 127 else v
    core = load(tmp_path, "addwfc 0x10, w\nbra 0", "PIC18F452")
    for x in range(0, 256, 3):
        for y in range(0, 256, 5):
            for carry in (0, 1):
                core.pc, core.w, core.mem[0x10], core.mem[0xFD8] = 0, x, y, carry
                core.step()
                assert bool(core.mem[0xFD8] & 8) != (-128 <= signed(x) + signed(y) + carry <= 127), (x, y, carry)


@pytest.mark.parametrize("name, offset, after", [("POSTINC0", 0, 1), ("POSTDEC0", 0, -1), ("PREINC0", 1, 1)])
def test_a_read_modify_write_moves_the_fsr_once(tmp_path, name, offset, after):
    core = load(tmp_path, f"lfsr 0, 0x200\nbsf {name}, 2\ndone: bra done", "PIC18F452")
    core.mem[0x200 + offset] = 0x41
    core.run_until(10)
    assert core.mem[0x200 + offset] == 0x45 and core.registers()["FSR0"] == 0x200 + after


@pytest.mark.parametrize("program", [
    *[mid_program(100 + k) for k in range(3)], *[mid_program(200 + k, True) for k in range(3)]])
def test_any_cut_of_a_run_ends_in_the_same_state(tmp_path, program):
    chip = "PIC16F1847" if "movlb" in program else "PIC16F877A"
    one, other = load(tmp_path, program, chip), load(tmp_path, program, chip)
    one.run_until(1500)
    while other.cycles < 1500:
        other.run_until(min(1500, other.cycles + 7))
    assert (one.cycles, one.pc, one.w, one.mem) == (other.cycles, other.pc, other.w, other.mem)


def test_pic18_programs_run_as_well_in_one_piece_as_in_steps(tmp_path):
    for seed in range(3):
        program = pic18_program(300 + seed)
        one, other = load(tmp_path, program, "PIC18F452"), load(tmp_path, program, "PIC18F452")
        one.run_until(1500)
        while other.cycles < 1500:
            other.step()
        assert (one.cycles, one.pc, one.w, one.mem) == (other.cycles, other.pc, other.w, other.mem)


WAITS = {
    "PIC16F877A": """
        bsf STATUS, 5
        movlw 0x02
        movwf OPTION
        bsf 0x8C, 0
        bcf STATUS, 5
        bsf T1CON, 0
        movlw 0
        movwf 0x22
again:  decfsz 0x20, f
        goto again
        decfsz 0x21, f
        goto again
up:     incfsz 0x22, f
        goto up
flag:   btfss INTCON, 2
        goto flag
        bcf INTCON, 2
        incf 0x23, f
        goto again""",
    "PIC18F452": """
        movlw 0x08
        movwf T0CON
        movlw 0x88
        movwf T0CON
again:  decfsz 0x20, f
        bra again
        incfsz 0x22, f
        bra again
flag:   btfss INTCON, 2
        bra flag
        bcf INTCON, 2
        incf 0x23, f
        bra again""",
}


@pytest.mark.parametrize("chip", WAITS)
def test_waiting_loops_are_passed_at_once_with_the_same_result(tmp_path, chip):
    fast, slow = load(tmp_path, WAITS[chip], chip), load(tmp_path, WAITS[chip], chip)
    slow.translate = False
    for target in (1, 7, 60, 777, 778, 5000, 70_001, 400_000):
        fast.run_until(target)
        slow.run_until(target)
        assert (fast.cycles, fast.pc, fast.w, fast.mem) == (slow.cycles, slow.pc, slow.w, slow.mem), target
    assert fast.mem[0x23]


# --------------------------------------------------------------- every chip
@pytest.mark.parametrize("chip", CHIPS)
def test_every_chip_drives_its_ports(tmp_path, chip):
    info = CHIPS[chip]
    if info.family == "pic18":
        source = "setf 0xFC1\n" + "".join(f"clrf TRIS{p}\nsetf LAT{p}\n" for p in info.ports) + "done: bra done"
    else:
        banked = "movlb 1" if info.family == "enhanced" else "bsf STATUS, 5"
        back = "movlb 0" if info.family == "enhanced" else "bcf STATUS, 5"
        source = banked + "\n" + "".join(f"clrf TRIS{p}\n" for p in info.ports) + back + "\nmovlw 0xFF\n" \
            + "".join(f"movwf PORT{p}\n" for p in info.ports) + "done: goto done"
    core = load(tmp_path, source, chip)
    core.run_until(100)
    driven = {name for name, code in zip(core.names, core.pin_codes) if code == HIGH}
    released = {"R" + info.open_drain} if info.open_drain else set()
    mclr = {"R" + info.pins["MCLR"]} if "MCLR" in info.pins else set()
    assert driven >= set(core.names) - released - mclr


def test_a_program_for_a_larger_chip_is_refused(tmp_path):
    path = tmp_path / "big.hex"
    path.write_text(assemble("org 2000\nnop", "PIC16F877A"))
    with pytest.raises(PicError, match="another chip"):
        make_core("PIC16F84A", 4e6).load_file(path)


# -------------------------------------------------------------- peripherals
def test_timer0_interrupts_at_its_period_and_the_context_returns(tmp_path):
    # Prescaler 1:8: every 2048 cycles.
    core = load(tmp_path, """
        goto start
        org 4
        bcf INTCON, 2
        incf 0x20, f
        retfie
start:  bsf STATUS, 5
        movlw 0x02
        movwf OPTION
        bcf STATUS, 5
        movlw 0xA0
        movwf INTCON
done:   goto done""")
    core.run_until(20 * 2048 + 100)
    assert core.mem[0x20] == 20 and core.interrupt_count == 20


def test_pic18_priorities(tmp_path):
    # Timer1 (low priority) is interrupted by INT0 (always high) and both return.
    core = load(tmp_path, """
        goto start
        org 4
        goto high
        org 12
        bcf PIR1, 0
        bsf LATB, 1
slow:   incf 0x21, f
        btfss 0x21, 7
        bra slow
        bcf LATB, 1
        retfie
high:   bcf INTCON, 1
        movff LATB, 0x30
        incf 0x22, f
        retfie 1
start:  clrf TRISB
        bsf TRISB, 0
        movlw 0x0F
        movwf ADCON1
        bsf RCON, 7
        bcf IPR1, 0
        bsf PIE1, 0
        bsf INTCON, 4
        bsf INTCON2, 6
        movlw 0x01
        movwf T1CON
        movlw 0xC0
        iorwf INTCON, f
done:   bra done""", "PIC18F452")
    core.run_until(65536 + 60)
    assert core.lat["B"] & 2                                # inside the low priority handler
    core.set_input("B", 1)
    core.run_until(core.cycles + 40)
    assert core.mem[0x22] == 1 and core.mem[0x30] & 2       # the high one ran meanwhile
    core.run_until(core.cycles + 2000)
    assert not core.lat["B"] & 2 and core.interrupt_count == 2 and core.mem[0xFF2] & 0xC0 == 0xC0


def pin_edges(core, name):
    return [(int(cycle), code == HIGH) for cycle, pin, code in core.take_events() if core.names[pin] == name and code in (HIGH, LOW)]


@pytest.mark.parametrize("chip, pin", [("PIC16F877A", "RC2"), ("PIC18F452", "RC2"), ("PIC16F1847", "RB3")])
def test_pwm_has_the_duty_and_period_of_the_data_sheet(tmp_path, chip, pin):
    # PR2 = 99, prescaler 4: 400 cycles; duty 0x19:10 = 102 quarter cycles times 4 = 102 cycles.
    bank = {"PIC16F877A": ("bsf STATUS, 5", "bcf STATUS, 5"), "PIC16F1847": ("movlb 1", "movlb 0"), "PIC18F452": ("nop", "nop")}[chip]
    t2 = {"PIC16F1847": "movlb 0"}.get(chip, "nop")
    ccp = {"PIC16F1847": "movlb 5"}.get(chip, "nop")
    port = pin[1]
    core = load(tmp_path, f"""
        {bank[0]}
        movlw {0xF7 if port == 'B' else 0xFB}
        movwf TRIS{port}
        {"movlb 0" if chip == "PIC16F1847" else "nop"}
        movlw 99
        movwf PR2
        {bank[1]}
        {ccp}
        movlw 0x19
        movwf CCPR1L
        movlw 0x2C
        movwf CCP1CON
        {t2}
        movlw 0x05
        movwf T2CON
done:   {'bra' if chip.startswith('PIC18') else 'goto'} done""", chip)
    core.run_until(2000)
    edges = pin_edges(core, pin)
    rises = [c for c, high in edges if high]
    falls = [c for c, high in edges if not high and c > rises[0]]
    assert rises[2] - rises[1] == 400 and falls[1] - rises[1] == 102


def test_compare_toggles_and_capture_takes_the_time(tmp_path):
    core = load(tmp_path, """
        bsf STATUS, 5
        movlw 0xFB
        movwf TRISC
        bcf STATUS, 5
        movlw 0x03
        movwf CCPR1H
        movlw 0xE8
        movwf CCPR1L
        movlw 0x08
        movwf CCP1CON
        movlw 0x05
        movwf CCP2CON
        bsf T1CON, 0
done:   goto done""")
    core.run_until(3000)
    assert [c for c, high in pin_edges(core, "RC2") if high] == [pytest.approx(1011, abs=2)]
    assert reg(core, "PIR1") & 4
    core.set_input("C", 2)                                  # a rising edge at RC1, the input of CCP2
    assert reg(core, "PIR2") & 1
    assert reg(core, "CCPR2L") | reg(core, "CCPR2H") << 8 == pytest.approx(core.cycles - 11, abs=3)


@pytest.mark.parametrize("chip, source, channel", [
    ("PIC16F877A", "bsf STATUS, 5\nmovlw 0x80\nmovwf ADCON1\nbcf STATUS, 5\nmovlw 0x49\nmovwf ADCON0\nbsf ADCON0, 2\nwt: btfsc ADCON0, 2\ngoto wt\ndone: goto done", "RA1"),
    ("PIC18F452", "movlw 0x80\nmovwf ADCON1\nmovlw 0x49\nmovwf ADCON0\nbsf ADCON0, 2\nwt: btfsc ADCON0, 2\nbra wt\ndone: bra done", "RA1"),
    ("PIC12F675", "bsf STATUS, 5\nmovlw 0x32\nmovwf ANSEL\nbcf STATUS, 5\nmovlw 0x85\nmovwf ADCON0\nbsf ADCON0, 1\nwt: btfsc ADCON0, 1\ngoto wt\ndone: goto done", "RA1"),
    ("PIC16F1847", "movlb 1\nmovlw 0x80\nmovwf ADCON1\nmovlw 0x05\nmovwf ADCON0\nbsf ADCON0, 1\nwt: btfsc ADCON0, 1\ngoto wt\ndone: goto done", "RA1"),
])
def test_adc(tmp_path, chip, source, channel):
    core = load(tmp_path, source, chip)
    volts = [0.0] * len(core.names)
    volts[core.names.index(channel)] = 2.0
    core.set_analog(volts, 5.0)
    core.run_until(500)
    assert (reg(core, "ADRESH") << 8 | reg(core, "ADRESL")) == int(2.0 / 5.0 * 1024)
    assert core.mem[core.R["PIR1"]] & 0x40


def test_analog_pins_read_as_zero(tmp_path):
    core = load(tmp_path, "done: goto done", "PIC16F877A")
    core.set_input("A", 0x3F)
    assert core.read(core.R["PORTA"]) == 0x10               # after a reset only RA4 is digital


def test_eeprom_write_needs_its_sequence_and_takes_its_time(tmp_path):
    source = """
        bsf STATUS, 6
        movlw 7
        movwf 0x10D
        movlw 0x5A
        movwf 0x10C
        bsf STATUS, 5
        bcf 0x18C, 7
        bsf 0x18C, 2
        movlw 0x55
        movwf 0x18D
        movlw {key}
        movwf 0x18D
        bsf 0x18C, 1
wait:   btfsc 0x18C, 1
        goto wait
done:   goto done"""
    core = load(tmp_path, source.format(key="0xAA"))
    core.run_until(3000)
    assert core.eeprom[7] == 0xFF
    core.run_until(5000)
    assert core.eeprom[7] == 0x5A and reg(core, "PIR2") & 0x10
    assert load(tmp_path, source.format(key="0xAB")).run_until(5000) and core.eeprom[7] == 0x5A


def test_eeprom_contents_of_the_hex_file(tmp_path):
    path = tmp_path / "data.hex"
    path.write_text(assemble("nop", "PIC16F84A", 0x3FF3, eeprom=b"\x12\x34"))
    core = make_core("PIC16F84A", 4e6)
    core.load_file(path)
    assert core.eeprom[:3] == b"\x12\x34\xff"


def test_watchdog_resets_and_wakes(tmp_path):
    # Watchdog on, no prescaler: 18 ms = 18000 cycles. The program sleeps; the first time-out wakes it, the next resets.
    core = load(tmp_path, """
        btfss STATUS, 4
        goto woken
        movlw 0
        bsf STATUS, 5
        movwf OPTION
        bcf STATUS, 5
        sleep
woken:  incf 0x20, f
done:   goto done""", config=0x3FF6)
    core.run_until(17_000)
    assert core.sleeping and not core.mem[0x20]
    core.run_until(19_000)
    assert not core.sleeping and core.mem[0x20] == 1 and core.watchdog_resets == 0
    core.run_until(40_000)
    assert core.watchdog_resets >= 1


def test_a_pin_change_wakes_from_sleep_and_int0_interrupts(tmp_path):
    core = load(tmp_path, """
        goto start
        org 4
        bcf INTCON, 1
        incf 0x21, f
        retfie
start:  movlw 0x90
        movwf INTCON
        sleep
        incf 0x20, f
done:   goto done""", "PIC16F84A", config=0x3FF3)
    core.run_until(1000)
    assert core.sleeping
    core.set_input("B", 1)
    core.run_until(1100)
    assert (core.mem[0x20], core.mem[0x21], core.sleeping) == (1, 1, False)


def test_uart_sends_and_receives(tmp_path):
    # 4 MHz, BRGH, SPBRG 25: 9615 baud. Echo every byte plus one.
    core = load(tmp_path, """
        bsf STATUS, 5
        movlw 25
        movwf SPBRG
        movlw 0x24
        movwf TXSTA
        bcf STATUS, 5
        movlw 0x90
        movwf RCSTA
again:  btfss PIR1, 5
        goto again
        incf RCREG, w
        movwf TXREG
        goto again""")
    core.send_uart(b"HAL")
    core.run_until(12_000)
    assert bytes(core.uart_tx) == b"IBM" and core.uart_baud() == pytest.approx(9615, rel=1e-3)
    edges = [(int(c), code) for c, pin, code in core.take_events() if core.names[pin] == "RC6"]
    assert min(b[0] - a[0] for a, b in zip(edges, edges[1:]) if b[0] - a[0] > 1) == 104       # one bit


def test_a_port_read_waits_for_the_circuit(tmp_path):
    core = load(tmp_path, "bsf STATUS, 5\nbcf TRISB, 0\nbcf STATUS, 5\nbsf PORTB, 0\nbsf PORTB, 1\nmovf PORTB, w\ndone: goto done")
    core.lockstep = True
    core.run_until(100)
    assert core.pc == 5 and core.cycles == 5
    core.synchronised()
    core.run_until(100)
    assert core.w == 1
    with pytest.raises(SyncNeeded):
        core.state[1] = 1
        core.read(core.R["PORTB"])


def test_read_modify_write_takes_the_pin_levels_of_inputs(tmp_path):
    core = load(tmp_path, "bsf PORTB, 0\ndone: goto done", "PIC16F84A", config=0x3FF3)
    core.set_input("B", 0x80)
    core.run_until(10)
    assert core.lat["B"] == 0x81


@pytest.mark.parametrize("chip, config, osccon, hz", [
    ("PIC16F628A", 0x3F10, None, 4e6), ("PIC12F683", 0x3FF4, None, 4e6), ("PIC16F887", 0x3FF4, 0x70, 8e6),
    ("PIC16F88", 0x3F30, 0x70, 8e6), ("PIC16F1847", (0x3FE4, 0x1FFF), 0x68, 4e6), ("PIC16F877A", 0x3FF2, None, 0.0)])
def test_internal_oscillator(tmp_path, chip, config, osccon, hz):
    info = CHIPS[chip]
    source = "done: goto done"
    if osccon is not None:
        bank = "movlb 1" if info.family == "enhanced" else "bsf STATUS, 5"
        source = f"{bank}\nmovlw {osccon}\nmovwf OSCCON\n{source}"
    core = load(tmp_path, source, chip, config=config)
    core.run_until(100)
    assert core.firmware_hz() == hz


def test_a_comparator_with_its_reference(tmp_path):
    # PIC16F628A mode 2: both compare a multiplexed input with the reference, here VDD * 12 / 24.
    core = load(tmp_path, "bsf STATUS, 5\nmovlw 0xAC\nmovwf VRCON\nbcf STATUS, 5\nmovlw 2\nmovwf CMCON\ndone: goto done", "PIC16F628A",
                config=0x3F10)
    core.run_until(20)
    volts = [0.0] * len(core.names)
    volts[core.names.index("RA0")] = 1.0
    core.set_analog(volts, 5.0)
    assert reg(core, "CMCON") & 0x40                        # the reference is above the input
    volts[core.names.index("RA0")] = 4.0
    core.set_analog(volts, 5.0)
    assert not reg(core, "CMCON") & 0x40 and reg(core, "PIR1") & 0x40


def test_the_words_of_the_test_assembler():
    assert words("movlw 5\nhere: goto here", "PIC16F877A") == {0: 0x3005, 1: 0x2801}
    assert image({0: 0x1234}, "PIC16F877A", 0x3FF2)[0x400E] == 0xF2
