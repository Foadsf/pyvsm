"""Peripherals and registers of the built-in PIC cores against Microchip's data sheets.

87XA: DS39582, 62x: DS40044, 84A: DS35007, 629: DS41190, 88: DS30487, 1847: DS41453, 452: DS39564, 4520: DS39631.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from pic_asm import assemble

from pyvsm.live.cores import PicLive
from pyvsm.silicon.pic_chips import CHIPS
from pyvsm.silicon.pic_core import make_core
from pyvsm.silicon.pic_periph import HIGH, LOW, PULL_UP

NO_WDT = {"mid": 0x3FF2, "enhanced": (0x3FE4, 0x1FFF), "pic18": {1: 0x22, 3: 0x00, 6: 0x81}}


def load(tmp_path, source="done: goto done", chip="PIC16F877A", config=None):
    family = CHIPS[chip].family
    if family == "pic18" and source == "done: goto done":
        source = "done: bra done"
    path = tmp_path / "program.hex"
    path.write_text(assemble(source, chip, NO_WDT[family] if config is None else config))
    core = make_core(chip, 4e6)
    core.load_file(path)
    return core


def get(core, name):
    return core.read(core.R[name])


def put(core, name, value):
    core.write(core.R[name], value)


def mclr(core):
    core.mclr_pin = True
    core.hold_reset(True)
    core.hold_reset(False)


def code(core, pin):
    return core.pin_codes[core.names.index(pin)]


def volts(core, pin, level=5.0):
    values = [0.0] * len(core.names)
    values[core.names.index(pin)] = level
    core.set_analog(values, 5.0)


# ------------------------------------------------------------------- Timer0
@pytest.mark.parametrize("chip", ["PIC18F452", "PIC18F4520"])
def test_a_write_of_tmr0l_loads_the_buffered_high_byte(tmp_path, chip):
    # 4520 section 11.2: TMR0H is a buffer that is written into Timer0 with TMR0L.
    core = load(tmp_path, "done: bra done", chip)
    put(core, "T0CON", 0x88)                                    # on, 16 bits, no prescaler
    put(core, "TMR0H", 0x80)
    put(core, "TMR0L", 0x00)
    core.run_until(core.cycles + 10)
    low = get(core, "TMR0L")
    assert (get(core, "TMR0H"), low < 20) == (0x80, True)


# ------------------------------------------------------------- stack and TOS
@pytest.mark.parametrize("chip", ["PIC18F452", "PIC18F2520", "PIC18F4520"])
def test_a_return_above_the_program_memory_runs_on_at_0(tmp_path, chip):
    # 4520 section 5.1: unimplemented program memory reads as 0 (NOP).
    core = load(tmp_path, "push\nmovlw 0xFF\nmovwf TOSH\nreturn", chip)
    core.run_until(100)
    assert core.pc < len(core.flash) and "beyond" in core.notes


def test_enhanced_stack_registers(tmp_path):
    # 1847 section 3.4: STKPTR is 0x1F when empty; TOSH:TOSL are the top of the stack.
    core = load(tmp_path, "call sub\ndone: goto done\nsub: goto sub", "PIC16F1847")
    assert get(core, "STKPTR") == 0x1F
    core.run_until(20)
    assert (get(core, "STKPTR"), get(core, "TOSH"), get(core, "TOSL")) == (0, 0, 1)
    put(core, "TOSL", 0x34)
    put(core, "TOSH", 0x12)
    assert core.stack == [0x1234]
    put(core, "STKPTR", 0x1F)
    assert core.stack == []


def test_enhanced_stack_underflow_sets_stkunf(tmp_path):
    # 1847 register 7-2, PCON<STKUNF>.
    core = load(tmp_path, "return", "PIC16F1847", (0x3FE4, 0x1DFF))        # STVREN off
    core.run_until(1)
    assert get(core, "PCON") & 0x40


def test_mclr_keeps_the_stack_error_flags(tmp_path):
    # 4520 table 4-3: STKFUL and STKUNF are unchanged by MCLR and the watchdog.
    core = load(tmp_path, "pop\ndone: bra done", "PIC18F452", {1: 0x22, 3: 0x00, 6: 0x80})
    core.run_until(3)
    mclr(core)
    assert get(core, "STKPTR") == 0x40


# ------------------------------------------------------------- PORTB, ADC
def test_pbaden_off_leaves_rb0_to_rb4_digital_after_every_reset(tmp_path):
    # 4520 register 23-4 (CONFIG3H) and table 4-4, note 6.
    core = load(tmp_path, "done: bra done", "PIC18F4520", {1: 0x22, 3: 0x00, 5: 0x81, 6: 0x81})
    core.set_input("B", 0x1F)
    assert (get(core, "ADCON1"), get(core, "PORTB")) == (0x07, 0x1F)
    mclr(core)
    assert get(core, "ADCON1") == 0x07


@pytest.mark.parametrize("channel, pin", [(5, "RB6"), (6, "RB7")])
def test_an5_is_rb6_and_an6_is_rb7_on_the_16f1847(tmp_path, channel, pin):
    # 1847 pin diagrams and table 1.
    core = load(tmp_path, chip="PIC16F1847")
    volts(core, pin)
    put(core, "ADCON1", 0xF0)
    put(core, "ADCON0", channel << 2 | 1)
    put(core, "ADCON0", channel << 2 | 3)
    core.run_until(core.cycles + 200)
    assert get(core, "ADRESH") << 8 | get(core, "ADRESL") == 1023


def test_a_conversion_of_the_18f4520_takes_11_tad(tmp_path):
    # 4520 section 19: 11 TAD for 10 bits.
    core = load(tmp_path, chip="PIC18F4520")
    put(core, "ADCON2", 0x82)                                   # Fosc/32: TAD = 8 cycles
    put(core, "ADCON0", 1)
    put(core, "ADCON0", 3)
    assert core.agenda[("adc",)] - core.cycles == 88


# ------------------------------------------------------------------ watchdog
@pytest.mark.parametrize("chip", ["PIC16F88", "PIC16F887"])
def test_wdtcon_prescales_the_watchdog(tmp_path, chip):
    # 88 register 15-3 (WDTPS); the data sheet of the 16F887 was not read.
    on = 0x3FF2 | (8 if CHIPS[chip].config == "f683" else 4)
    core = load(tmp_path, chip=chip, config=on)
    put(core, "OPTION", 0xF0)                                   # no second prescaler
    put(core, "WDTCON", 0x14)                                   # 1:32768, about 1 s
    core.run_until(900_000)
    assert core.watchdog_resets == 0
    core.run_until(1_200_000)
    assert core.watchdog_resets == 1


def test_wdte_10_stops_the_watchdog_in_sleep(tmp_path):
    # 1847 table 10-1.
    core = load(tmp_path, "sleep\nmovlw 1\nmovwf 0x70\ndone: goto done", "PIC16F1847", (0x3FE4 | 2 << 3, 0x1FFF))
    core.run_until(5_000_000)
    assert (core.sleeping, core.mem[0x70], core.watchdog_resets) == (True, 0, 0)


# --------------------------------------------------------------------- pins
@pytest.mark.parametrize("chip, pin", [
    ("PIC16F628A", "RA5"), ("PIC16F1847", "RA5"), ("PIC18F4520", "RE3"),        # 62x 5.1, 1847 12.2, 4520 10.5
    ("PIC16F88", "RA5"), ("PIC16F887", "RE3"), ("PIC12F1840", "RA3"),           # the sheets of these were not read
    ("PIC12F629", "RA3"), ("PIC16F690", "RA3")])
def test_the_mclr_pin_never_drives(tmp_path, chip, pin):
    core = load(tmp_path, chip=chip)
    core.mclr_pin = False                                       # a general purpose input
    letter, bit = pin[1], int(pin[2])
    if "TRIS" + letter in core.R:
        put(core, "TRIS" + letter, 0)
    put(core, "PORT" + letter, 1 << bit)
    assert code(core, pin) not in (HIGH, LOW)


def test_only_ra5_of_port_a_of_the_16f1847_has_a_pull_up(tmp_path):
    # 1847 table 3-8, 20Ch: WPUA5 alone.
    core = load(tmp_path, chip="PIC16F1847")
    put(core, "ANSELA", 0)
    put(core, "OPTION", 0x7F)                                   # WPUEN = 0
    put(core, "WPUA", 0xFF)
    assert {name for name in core.names if name[1] == "A" and code(core, name) == PULL_UP} == {"RA5"}


@pytest.mark.parametrize("chip, mode, plus", [("PIC16F877A", 3, "RA3"), ("PIC16F628A", 6, "RA2")])
def test_the_comparator_output_on_ra4_is_open_drain(tmp_path, chip, mode, plus):
    # 87XA table 1-3 and the pinout table of 62x: RA4 is open drain.
    core = load(tmp_path, chip=chip)
    put(core, "CMCON", mode)
    put(core, "TRISA", 0x0F)
    volts(core, plus, 4.0)
    assert code(core, "RA4") not in (HIGH, LOW)
    volts(core, plus, 0.0)
    put(core, "CMCON", mode | 0x30)                             # inverted: the output is high again
    assert code(core, "RA4") not in (HIGH, LOW)


# -------------------------------------------------------------------- resets
@pytest.mark.parametrize("chip", ["PIC16F877A", "PIC16F628A", "PIC18F452", "PIC18F4520"])
def test_mclr_keeps_the_timers(tmp_path, chip):
    # 87XA table 14-6, 62x table 14-7, 4520 table 4-4: TMR0, TMR1 and T1CON are unchanged.
    core = load(tmp_path, chip=chip)
    low = "TMR0L" if "TMR0L" in core.R else "TMR0"
    put(core, low, 0x55)
    put(core, "TMR1H", 0x12)
    put(core, "TMR1L", 0x34)
    put(core, "T1CON", 0x31)                                    # running, 1:8
    before = get(core, "TMR1L") | get(core, "TMR1H") << 8
    mclr(core)
    assert (get(core, low), get(core, "T1CON"), get(core, "TMR1L") | get(core, "TMR1H") << 8) == (0x55, 0x31, before)
    core.run_until(core.cycles + 80)
    assert get(core, "TMR1L") > before & 0xFF                   # still counting


@pytest.mark.parametrize("chip", ["PIC16F877A", "PIC16F1847"])
def test_mclr_keeps_to_and_pd(tmp_path, chip):
    # 87XA table 14-5, 1847 table 7-4: 000u uuuu.
    core = load(tmp_path, chip=chip)
    core.mem[3] &= ~0x10 & 0xFF                                 # as after a watchdog reset
    mclr(core)
    assert get(core, "STATUS") & 0x18 == 0x08


@pytest.mark.parametrize("chip", ["PIC18F452", "PIC18F4520"])
def test_mclr_during_sleep_leaves_pd_0(tmp_path, chip):
    # 4520 table 4-3.
    core = load(tmp_path, "sleep\ndone: bra done", chip)
    core.run_until(20)
    mclr(core)
    assert get(core, "RCON") & 0x0C == 0x08


def test_mclr_breaks_off_an_eeprom_write_with_wrerr(tmp_path):
    # 87XA table 14-6: EECON1 is u--- u000; WRERR tells of the broken write (section 3.0).
    core = load(tmp_path)
    put(core, "EECON1", 0x04)
    put(core, "EECON2", 0x55)
    put(core, "EECON2", 0xAA)
    put(core, "EECON1", 0x06)
    mclr(core)
    assert get(core, "EECON1") == 0x08


@pytest.mark.parametrize("chip, names", [
    ("PIC18F4520", ("EEADR", "EEDATA")), ("PIC18F452", ("EEADR", "EEDATA")),        # tables 4-4 and 3-3
    ("PIC16F1847", ("EEADR",)), ("PIC12F675", ("EEADR", "EEDATA"))])                # tables 3-8 and 9-7
def test_registers_that_mclr_clears_on_these_chips(tmp_path, chip, names):
    core = load(tmp_path, chip=chip)
    for name in names:
        put(core, name, 0x2A)
    mclr(core)
    assert [get(core, name) for name in names] == [0] * len(names)


@pytest.mark.parametrize("chip, name, value", [
    ("PIC16F1847", "BAUDCON", 0x40), ("PIC16F1847", "BORCON", 0x80), ("PIC16F1847", "CM1CON0", 0x04),
    ("PIC16F1847", "CM2CON0", 0x04), ("PIC16F1847", "OSCSTAT", 0x80), ("PIC16F1847", "PCON", 0x0C),
    ("PIC16F1847", "SSPMSK", 0xFF), ("PIC16F1847", "WPUA", 0x20),                   # 1847 table 3-8
    ("PIC16F628A", "PCON", 0x08),                                                   # 62x table 14-7
    ("PIC12F629", "OSCCAL", 0x80),                                                  # 629 table 9-7
    ("PIC18F452", "LVDCON", 0x05), ("PIC18F452", "IPR2", 0x1F),                     # 452 table 3-3
    ("PIC18F4520", "LVDCON", 0x05), ("PIC18F4520", "IPR2", 0xDF), ("PIC18F4520", "BAUDCON", 0x40)])  # 4520 table 4-4
def test_power_on_values(tmp_path, chip, name, value):
    assert get(load(tmp_path, chip=chip), name) == value


@pytest.mark.parametrize("chip, name, value", [
    ("PIC16F877A", "ADCON1", 0xCF), ("PIC16F877A", "CCP1CON", 0x3F), ("PIC16F877A", "VRCON", 0xEF),     # 87XA table 2-1
    ("PIC16F877A", "PIE2", 0x59), ("PIC16F628A", "CCP1CON", 0x3F), ("PIC16F628A", "T2CON", 0x7F),       # 62x table 4-3
    ("PIC16F84A", "TRISA", 0x1F),                                                                       # 84A table 2-1
    ("PIC12F629", "VRCON", 0xAF), ("PIC12F675", "T1CON", 0x7F),                                         # 629 table 2-1
    ("PIC18F452", "ADCON1", 0xCF), ("PIC18F452", "INTCON2", 0xF5), ("PIC18F452", "T2CON", 0x7F),        # 452 table 4-2
    ("PIC18F4520", "OSCTUNE", 0xDF), ("PIC18F4520", "T2CON", 0x7F),                                     # 4520 table 5-2
    ("PIC16F1847", "T2CON", 0x7F), ("PIC16F1847", "ANSELA", 0x1F), ("PIC16F1847", "WDTCON", 0x3F)])     # 1847 table 3-8
def test_unimplemented_bits_stay_0(tmp_path, chip, name, value):
    core = load(tmp_path, chip=chip)
    put(core, name, 0xFF)
    assert core.mem[core.R[name]] == value


# ---------------------------------------------------------------- interrupts
def test_iocif_is_read_only_and_follows_the_ioc_flags(tmp_path):
    # 1847 section 13.0.
    core = load(tmp_path, chip="PIC16F1847")
    put(core, "IOCBP", 1)
    put(core, "ANSELB", 0)
    core.set_input("B", 1)
    put(core, "INTCON", 0)
    assert core.mem[0x0B] & 1
    put(core, "IOCBF", 0)
    assert not core.mem[0x0B] & 1


def test_a_handler_may_leave_without_retfie(tmp_path):
    # 4520 section 9.0: GIEH and GIEL decide what interrupts.
    source = """bra main
org 4
incf 0x10, f
bcf INTCON, 1
pop
bsf INTCON, 7
bra loop
org 16
main: bsf RCON, 7
bsf INTCON, 4
bsf INTCON, 7
loop: bra loop"""
    core = load(tmp_path, source, "PIC18F452")
    core.run_until(40)
    for _ in range(3):
        core.mem[core.R["INTCON"]] |= 2
        core.state[0] = 1
        core.run_until(core.cycles + 100)
    assert core.mem[0x10] == 3


# ------------------------------------------------------------------- USART
def receiving(tmp_path, rcsta=0x90, chip="PIC16F877A"):
    core = load(tmp_path, chip=chip)
    put(core, "SPBRG", 25)
    put(core, "TXSTA", 0x04)
    put(core, "RCSTA", rcsta)
    return core


def test_a_third_unread_byte_sets_oerr_until_cren_is_cleared(tmp_path):
    # 87XA section 10.2.2.
    core = receiving(tmp_path)
    core.send_uart(b"ABCD")
    core.run_until(20_000)
    assert get(core, "RCSTA") & 0x02 and list(core._fifo) == [65, 66]
    assert (get(core, "RCREG"), get(core, "RCREG")) == (65, 66)
    core.send_uart(b"E")
    core.run_until(40_000)
    assert not core._fifo                                       # nothing is taken while OERR is set
    put(core, "RCSTA", 0x80)
    put(core, "RCSTA", 0x90)
    core.send_uart(b"F")
    core.run_until(60_000)
    assert (get(core, "RCSTA") & 0x02, get(core, "RCREG")) == (0, 70)


def test_a_byte_from_the_wire_overruns_too(tmp_path):
    core = receiving(tmp_path)
    core.send_uart(b"AB")
    core.run_until(20_000)
    PicLive.arrived(SimpleNamespace(cpu=core), "RX", 67)
    core.run_until(core.cycles + 5)
    assert get(core, "RCSTA") & 0x02


def test_with_adden_only_addresses_are_received(tmp_path):
    # 87XA section 10.2.3.
    core = receiving(tmp_path, 0xD8)
    core.send_uart([0x41, 0x142])
    core.run_until(20_000)
    assert list(core._fifo) == [0x142]


def test_txif_and_rcif_are_read_only(tmp_path):
    # 87XA section 10.2: cannot be cleared in software.
    core = receiving(tmp_path)
    put(core, "TXSTA", 0x24)
    core.send_uart(b"A")
    core.run_until(20_000)
    put(core, "PIR1", 0)
    assert get(core, "PIR1") & 0x30 == 0x30


@pytest.mark.parametrize("chip", ["PIC18F4520", "PIC16F1847"])
def test_rcidl_is_0_only_while_a_frame_comes_in(tmp_path, chip):
    # 4520 register 18-3, 1847 register 26-3 (BAUDCON).
    core = receiving(tmp_path, chip=chip)
    assert get(core, "BAUDCON") & 0x40
    core.send_uart(b"A")
    assert not get(core, "BAUDCON") & 0x40
    core.run_until(20_000)
    assert get(core, "BAUDCON") & 0x40


def test_oscf_0_of_the_16f628a_is_48_khz(tmp_path):
    # 62x section 14.2.6.
    core = load(tmp_path, chip="PIC16F628A")
    core.internal_osc, core.cycles = True, 100
    put(core, "PCON", 0)
    assert core.firmware_hz() == 48e3


# ---------------------------------------------------------- other peripherals
def test_ccptmrs_gives_ccp2_the_timer4(tmp_path):
    # 1847 register 24-2.
    core = load(tmp_path, chip="PIC16F1847")
    for name, value in (("TRISB", 0), ("PR4", 99), ("T4CON", 4), ("CCPTMRS", 0x04), ("CCPR2L", 25), ("CCP2CON", 0x0C)):
        put(core, name, value)
    core.take_events()
    core.run_until(core.cycles + 2000)
    assert len([event for event in core.take_events() if core.names[event[1]] == "RB6"]) >= 30


def test_program_memory_read_by_fsr_does_not_show_at_unimplemented_addresses(tmp_path):
    # 1847 section 3.2: unimplemented locations read as 0.
    source = "movlw 0x80\nmovwf FSR0H\nclrf FSR0L\nmovf INDF0, w\nmovwf 0x71\nmovlb 0\nmovf 0x1F, w\nmovwf 0x70\ndone: goto done"
    core = load(tmp_path, source, "PIC16F1847")
    core.run_until(30)
    assert (core.mem[0x71], core.mem[0x70]) == (0x80, 0)


@pytest.mark.parametrize("chip", ["PIC16F88", "PIC16F819", "PIC16F690"])
def test_an_ssp_is_no_i2c_controller(tmp_path, chip):
    # 88 register 10-5: SSPM = 1000 is reserved. The sheets of the 16F819 and 16F690 were not read.
    core = load(tmp_path, chip=chip)
    put(core, "SSPCON", 0x28)
    assert core._ssp_mode() == "" and "no I2C controller" in core.notes["ssp"]
