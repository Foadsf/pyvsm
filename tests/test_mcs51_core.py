"""MCS-51 core against the architecture definition: arithmetic flags, control flow, interrupts, timers, UART."""
import time

import pytest

from pyvsm.mcu.mcs51_core import MCS51Core, MCS51Error, parse_intel_hex

CY, AC, OV = 0x80, 0x40, 0x04
A, B, PSW = 0xE0, 0xF0, 0xD0


def signed(v):
    return v - 256 if v > 127 else v


def run(code, steps=1, **sfrs):
    core = MCS51Core()
    core.load_binary(bytes(code))
    for name, value in sfrs.items():
        core.write_direct({"a": A, "b": B, "psw": PSW}[name], value)
    for _ in range(steps):
        core.step()
    return core


def test_every_defined_opcode_exists_and_only_a5_is_reserved():
    core = MCS51Core()
    assert [i for i, op in enumerate(core._ops) if op is None] == [0xA5]
    core.load_binary(bytes([0xA5]))
    with pytest.raises(MCS51Error, match="0xA5"):
        core.step()


@pytest.mark.parametrize("opcode,carry_in", [(0x24, 0), (0x34, 0), (0x34, 1), (0x94, 0), (0x94, 1)])
def test_add_and_subtract_flags_exhaustively(opcode, carry_in):
    core = MCS51Core()
    core.rom[0] = opcode
    for a in range(256):
        for operand in range(0, 256, 3):
            core.rom[1], core.pc = operand, 0
            core.write_direct(PSW, CY if carry_in else 0)
            core.write_direct(A, a)
            core.step()
            c = carry_in if opcode != 0x24 else 0
            if opcode == 0x94:
                exact, sign = a - operand - c, signed(a) - signed(operand) - c
                carry, half = exact < 0, (a & 15) - (operand & 15) - c < 0
            else:
                exact, sign = a + operand + c, signed(a) + signed(operand) + c
                carry, half = exact > 255, (a & 15) + (operand & 15) + c > 15
            result = exact & 0xFF
            psw = core.sfr[PSW - 0x80]
            assert core.sfr[A - 0x80] == result
            assert (bool(psw & CY), bool(psw & AC), bool(psw & OV)) == (carry, half, not -128 <= sign <= 127)
            assert psw & 1 == bin(result).count("1") % 2


def test_decimal_adjust_gives_bcd_sums():
    for x in range(100):
        for y in range(0, 100, 7):
            bcd = lambda v: v // 10 << 4 | v % 10
            core = run([0x24, bcd(y), 0xD4], 2, a=bcd(x))
            assert (core.sfr[A - 0x80], core.sfr[PSW - 0x80] >> 7) == (bcd((x + y) % 100), (x + y) // 100)


def test_multiply_divide_and_divide_by_zero():
    core = run([0xA4], a=200, b=57)
    assert (core.sfr[B - 0x80] << 8 | core.sfr[A - 0x80], core.sfr[PSW - 0x80] & OV) == (11400, OV)
    core = run([0x84], a=251, b=18, psw=CY)
    assert (core.sfr[A - 0x80], core.sfr[B - 0x80], core.sfr[PSW - 0x80] & (CY | OV)) == (13, 17, 0)
    assert run([0x84], a=1, b=0).sfr[PSW - 0x80] & OV


def test_movc_movx_xch_and_register_banks():
    # MOV DPTR,#0010 / MOV A,#2 / MOVC A,@A+DPTR / MOVX @DPTR,A / CLR A / MOVX A,@DPTR / MOV PSW,#08 / MOV R0,A
    code = bytearray(0x20)
    code[:14] = bytes([0x90, 0, 0x10, 0x74, 2, 0x93, 0xF0, 0xE4, 0xE0, 0x75, 0xD0, 0x08, 0xF8, 0xC8])
    code[0x12] = 0x5A
    core = run(code, 8)
    assert core.xram[0x10] == 0x5A and core.iram[8] == 0x5A and core.iram[0] == 0


def test_call_return_and_conditional_branches():
    # LCALL 0x20; SJMP $ ... 0x20: MOV A,#5; CJNE A,#6,+0; JC +2; MOV A,#0; NOP; RET
    code = bytearray(0x30)
    code[:5] = bytes([0x12, 0, 0x20, 0x80, 0xFE])
    code[0x20:0x2B] = bytes([0x74, 5, 0xB4, 6, 0, 0x40, 2, 0x74, 0, 0x00, 0x22])
    core = run(code, 6)
    assert core.pc == 3 and core.sfr[A - 0x80] == 5 and core.sfr[1] == 7


def test_read_modify_write_uses_latch_not_pins():
    core = MCS51Core()
    core.load_binary(bytes([0x43, 0x90, 0x01, 0xE5, 0x90]))   # ORL P1,#1 ; MOV A,P1
    core.write_direct(0x90, 0xF0)
    core.set_port_input("P1", 0x00)
    core.step()
    assert core.sfr[0x10] == 0xF1
    core.step()
    assert core.sfr[A - 0x80] == 0


def timer_blinker():
    """Timer 0 mode 1 reloads 0xFC18 (1000 cycles) in its interrupt and toggles P1.0; main idles in SJMP $."""
    code = bytearray(0x60)
    code[0:3] = bytes([0x02, 0, 0x30])
    code[0x0B:0x0B + 9] = bytes([0x75, 0x8C, 0xFC, 0x75, 0x8A, 0x18, 0xB2, 0x90, 0x32])
    code[0x30:0x30 + 16] = bytes([0x75, 0x89, 0x01, 0x75, 0x8C, 0xFC, 0x75, 0x8A, 0x18, 0x75, 0xA8, 0x82,
                                  0xD2, 0x8C, 0x80, 0xFE])
    return bytes(code)


def test_timer_interrupt_toggles_port_with_exact_period():
    core = MCS51Core(clock_hz=12e6)
    core.load_binary(timer_blinker())
    core.run_until(100_000)
    times = [t for t, port, _ in core.port_events if port == "P1"]
    gaps = {b - a for a, b in zip(times, times[1:])}
    assert len(times) >= 95
    # 1000 counts + interrupt entry and the reload instructions; constant up to the 2-cycle SJMP.
    assert max(gaps) - min(gaps) <= 2 and 1000 <= min(gaps) <= 1012


def test_priority_level_preempts_and_reti_restores():
    """INT0 (low) is interrupted by timer 1 (high); both return to the main program."""
    code = bytearray(0x80)
    code[0:3] = bytes([0x02, 0, 0x40])
    code[0x03:0x03 + 7] = bytes([0x05, 0x30, 0x00, 0x00, 0x05, 0x31, 0x32])  # INC 30h ; NOP;NOP ; INC 31h ; RETI
    code[0x1B:0x1B + 4] = bytes([0x85, 0x31, 0x32, 0x32])                    # MOV 32h,31h ; RETI
    code[0x40:0x40 + 17] = bytes([0x75, 0x89, 0x20, 0x75, 0x8D, 0x00, 0x75, 0x8B, 0xF0, 0x75, 0xB8, 0x08,
                                  0x75, 0x88, 0x41, 0x80, 0x20])
    code[0x71:0x71 + 5] = bytes([0x75, 0xA8, 0x89, 0x80, 0xFE])
    core = MCS51Core()
    core.load_binary(bytes(code))
    core.iram[0x31] = 7
    core.run_until(12)
    core.set_port_input("P3", 0xFB)
    core.run_until(200)
    assert core.iram[0x30] == 1 and core.iram[0x31] == 8 and core.iram[0x32] in (7, 8)
    assert core._in_service == [] and core.pc == 0x74 and core.sfr[1] == 7


def uart_echo():
    """9600 baud at 11.0592 MHz: echo each received byte plus one."""
    return bytes([0x75, 0x89, 0x20, 0x75, 0x8D, 0xFD, 0xD2, 0x8E, 0x75, 0x98, 0x50,
                  0x30, 0x98, 0xFD, 0xC2, 0x98, 0xE5, 0x99, 0x04, 0xF5, 0x99, 0x30, 0x99, 0xFD, 0xC2, 0x99, 0x80, 0xEF])


def test_uart_echo_and_txd_waveform_decode_to_the_same_bytes():
    core = MCS51Core(clock_hz=11.0592e6)
    core.load_binary(uart_echo())
    core.run_until(100)
    core.send_uart(b"HAL")
    core.run_until(20_000)
    assert bytes(core.uart_tx) == b"IBM"
    from pyvsm.ui.protocol_decoders import decode_uart
    ts, vs, level = [0.0], [5.0], 1
    for cycle, port, value in core.port_events:
        new = value >> 1 & 1
        if port == "P3" and new != level:
            t = cycle * 12 / 11.0592e6
            ts += [t, t + 1e-7]
            vs += [5.0 * level, 5.0 * new]
            level = new
    ts.append(20_000 * 12 / 11.0592e6)
    vs.append(5.0 * level)
    assert "".join(f["char"] for f in decode_uart(ts, vs, baud=9600)) == "IBM"


def test_lockstep_stops_before_reading_a_port_that_was_just_driven():
    core = MCS51Core()
    core.lockstep = True
    core.load_binary(bytes([0x75, 0x90, 0xFE, 0xE5, 0xA0, 0x80, 0xFE]))      # MOV P1,#FE ; MOV A,P2 ; SJMP $
    assert core.run_until(1000) == 2 and core.pc == 3
    assert core.port_events == [(0, "P1", 0xFE)]
    core.port_events.clear()
    core.set_port_input("P2", 0x3C)                                          # the circuit reacts to the new row
    assert core.run_until(1000) >= 1000 and core.sfr[A - 0x80] == 0x3C


def test_malformed_hex_is_rejected():
    with pytest.raises(MCS51Error, match="checksum"):
        parse_intel_hex(":0300000002003000\n:00000001FF")
    with pytest.raises(MCS51Error, match="end-of-file"):
        parse_intel_hex(":03000000020030CB")


def test_delay_loop_shortcut_is_cycle_exact():
    code = bytes([0x7A, 20, 0x79, 0, 0xD9, 0xFE, 0xDA, 0xFA, 0xB2, 0x90, 0x80, 0xF4])
    fast, slow = MCS51Core(), MCS51Core()
    for core in (fast, slow):
        core.load_binary(code)
    fast.run_until(60_000)
    while slow.cycles < 60_000:
        slow.step()
    assert fast.port_events[:5] == slow.port_events[:5] and len(fast.port_events) == len(slow.port_events) >= 5


def test_typical_firmware_runs_faster_than_a_12_mhz_part():
    core = MCS51Core()
    core.load_binary(timer_blinker())
    start = time.perf_counter()
    core.run_until(1_000_000)
    assert time.perf_counter() - start < 1.0


# ------------------------------------------------------------------ the 8052: 256 bytes of RAM and timer 2
T2CON, T2MOD, RCAP2L, RCAP2H, TL2, TH2, IE = 0xC8, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD, 0xA8


def core52(*sfrs, code=b"\x80\xFE", handler=b"\xC2\xCF\xB2\x97\x32", clock=12e6):
    """Main program at 0x40: load `sfrs`, then `code`. The timer 2 handler: CLR TF2 ; CPL P1.7 ; RETI."""
    rom = bytearray(0x100)
    rom[0:2] = bytes([0x80, 0x3E])
    rom[0x2B:0x2B + len(handler)] = handler
    main = b"".join(bytes([0x75, addr, value]) for addr, value in sfrs) + code
    rom[0x40:0x40 + len(main)] = main
    core = MCS51Core(clock, 256, True)
    core.load_binary(bytes(rom))
    return core


def reload_at(value):
    return (RCAP2L, value & 0xFF), (RCAP2H, value >> 8), (TL2, value & 0xFF), (TH2, value >> 8)


def counter2(core):
    return core.read_direct(TH2) << 8 | core.read_direct(TL2)


def test_timer_2_reloads_by_itself_so_its_period_is_exact():
    core = core52(*reload_at(65536 - 1000), (IE, 0xA0), (T2CON, 0x04))
    core.run_until(50_000)
    times = [t for t, port, _ in core.port_events if port == "P1"]
    # The hardware reload does not depend on the interrupt latency; only SJMP $ moves an edge by a cycle.
    assert len(times) == 49 and all(abs(t - times[0] - 1000 * i) <= 1 for i, t in enumerate(times))


def test_timer_2_in_long_runs_equals_single_steps():
    setup = (*reload_at(65536 - 777), (IE, 0xA0), (T2CON, 0x04))
    fast, slow = core52(*setup), core52(*setup)
    fast.run_until(30_000)
    while slow.cycles < fast.cycles:
        slow.step()
    assert fast.port_events == slow.port_events and counter2(fast) == counter2(slow) and len(fast.port_events) > 30


def test_timer_2_captures_on_the_falling_edge_of_t2ex():
    core = core52((T2CON, 0x0D))                           # TR2, EXEN2, CP/RL2
    core.run_until(500)
    core.set_port_input("P1", 0xFD)
    count = counter2(core)
    assert core.read_direct(RCAP2H) << 8 | core.read_direct(RCAP2L) == count > 400
    assert core.read_direct(T2CON) & 0xC0 == 0x40          # EXF2 without an overflow
    core.write_direct(T2CON, 0x0D)
    core.run_until(1000)
    core.set_port_input("P1", 0xFF)                        # a rising edge does nothing
    assert core.read_direct(RCAP2H) << 8 | core.read_direct(RCAP2L) == count
    assert not core.read_direct(T2CON) & 0x40


def test_t2ex_reloads_and_interrupts_in_auto_reload_mode():
    core = core52(*reload_at(0x1234), (IE, 0xA0), (T2CON, 0x0C), handler=b"\xC2\xCE\xB2\x97\x32")
    core.run_until(300)
    assert counter2(core) > 0x1234 + 200
    core.set_port_input("P1", 0xFD)
    assert counter2(core) == 0x1234
    core.run_until(400)
    assert [port for _, port, _ in core.port_events] == ["P1"]


def test_timer_2_counts_down_while_t2ex_is_low():
    core = core52(*reload_at(0xFF00), (T2MOD, 1), (T2CON, 0x04))
    core.set_port_input("P1", 0xFD)
    core.write_direct(TL2, 0x10)
    core.run_until(20)                                     # the setup has 6 instructions of 2 cycles
    core.write_direct(TH2, 0xFF)
    core.write_direct(TL2, 0x02)
    core.write_direct(T2CON, 0x04)
    seen = []
    for _ in range(4):
        core.step()                                        # SJMP $: 2 cycles
        seen.append((counter2(core), core.read_direct(T2CON) & 0xC0))
    # 0xFF02 -> 0xFF00, then the reload with 0xFFFF; EXF2 toggles as a 17th bit.
    assert seen == [(0xFF00, 0), (0xFFFE, 0xC0), (0xFFFC, 0xC0), (0xFFFA, 0xC0)]


def test_timer_2_counts_falling_edges_on_t2():
    core = core52((T2CON, 0x06))
    core.run_until(50)
    for level in (0xFE, 0xFF) * 5:
        core.set_port_input("P1", level)
        core.run_until(core.cycles + 4)
    assert counter2(core) == 5


def test_timer_2_is_the_baud_clock_of_the_uart():
    echo = uart_echo()[11:]                                # the loop after the timer 1 setup
    core = core52(*reload_at(65536 - 36), (0x98, 0x50), (T2CON, 0x34), code=echo, clock=11.0592e6)
    core.run_until(100)
    assert core._bit_cycles() == core._bit_cycles(0x20) == 96     # 11.0592 MHz / 12 / 9600
    core.send_uart(b"HAL")
    core.run_until(20_000)
    assert bytes(core.uart_tx) == b"IBM"
    assert not core.read_direct(T2CON) & 0x80              # no overflow flag from a baud rate generator


def test_upper_ram_is_reached_indirectly_and_the_sfrs_directly():
    # MOV R0,#0x90 ; MOV @R0,#0x5A ; MOV A,0x90
    core = core52(code=bytes([0x78, 0x90, 0x76, 0x5A, 0xE5, 0x90, 0x80, 0xFE]))
    core.run_until(20)
    assert core.iram[0x90] == 0x5A and core.read_direct(A) == 0xFF and not core.port_events


def test_an_8051_has_no_timer_2():
    core = MCS51Core()
    core.load_binary(core52(*reload_at(0xFFF0), (IE, 0xA0), (T2CON, 0x04)).rom[:0x100])
    core.run_until(5000)
    assert not core.port_events and counter2(core) == 0xFFF0


def test_reset_pin_restarts_the_program_and_keeps_the_ram():
    core = core52(code=bytes([0x05, 0x30, 0x75, 0x90, 0x0F, 0x80, 0xFE]))    # INC 30h ; MOV P1,#0Fh ; SJMP $
    core.run_until(100)
    assert core.iram[0x30] == 1 and core.read_direct(0x90) == 0x0F
    core.hold_reset(True)
    core.port_events.clear()
    core.run_until(1000)
    assert core.pc == 0 and core.port_outputs()["P1_7"] == 1 and core.cycles == 1000
    core.hold_reset(False)
    core.run_until(1100)
    assert core.iram[0x30] == 2 and core.port_events[-1][1:] == ("P1", 0x0F)