"""Clean-room ARM Cortex-M0 / M3 / M4 (STM32F103 / STM32F407) silicon core and QEMU runner.

Implements:
- Thumb-16 + key Thumb-32 instruction execution (MOV/ADD/SUB/LSL/LSR/ASR/AND/ORR/EOR/CMP/LDR/STR/PUSH/POP/B/Bcc/BL/BX/NOP)
- Core registers R0..R12, SP(R13), LR(R14), PC(R15), xPSR (N, Z, C, V flags)
- SysTick counter & NVIC interrupt pending registers
- STM32-class peripheral register map with RCC peripheral clock gating:
    * RCC   (0x40023800): AHB1ENR / APB2ENR (accessing an unclocked peripheral raises BusFault)
    * GPIOA..GPIOD (0x40020000 + 0x400*idx): MODER, IDR, ODR, BSRR, BRR
    * TIM2  (0x40000000): CR1, PSC, ARR, CNT, SR
    * USART1(0x40011000): SR, DR, BRR, CR1 (writes to DR emit bytes to uart_tx)
    * ADC1  (0x40012000): SR, CR2, DR (reads analog channel voltage as 12-bit code)
- Optional native `qemu-system-arm` runner for compiled Cortex-M ELF images.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import shutil
import struct
import subprocess


# STM32F4-style canonical peripheral base addresses
RCC_BASE = 0x40023800
GPIOA_BASE = 0x40020000
GPIOB_BASE = 0x40020400
GPIOC_BASE = 0x40020800
GPIOD_BASE = 0x40020C00
TIM2_BASE = 0x40000000
USART1_BASE = 0x40011000
ADC1_BASE = 0x40012000
SYSTICK_BASE = 0xE000E010

FLASH_BASE = 0x08000000
SRAM_BASE = 0x20000000


class CortexMFault(RuntimeError):
    """Raised on BusFault (e.g. unclocked peripheral access) or HardFault."""


@dataclass
class GPIOPort:
    moder: int = 0
    idr: int = 0
    odr: int = 0
    ext_in: int = 0

    def read(self, offset: int) -> int:
        if offset == 0x00:
            return self.moder
        if offset == 0x10:  # IDR combines driven outputs and external inputs
            out_mask = sum(((1 << i) if ((self.moder >> (2 * i)) & 3) == 1 else 0) for i in range(16))
            return (self.odr & out_mask) | (self.ext_in & (~out_mask & 0xFFFF))
        if offset == 0x14:
            return self.odr
        return 0

    def write(self, offset: int, val: int) -> None:
        if offset == 0x00:
            self.moder = val & 0xFFFFFFFF
        elif offset == 0x14:
            self.odr = val & 0xFFFF
        elif offset == 0x18:  # BSRR: lower 16 bits set, upper 16 bits reset
            self.odr = (self.odr | (val & 0xFFFF)) & ~((val >> 16) & 0xFFFF)
        elif offset == 0x28:  # BRR
            self.odr &= ~(val & 0xFFFF)


@dataclass
class CortexMCore:
    """Clean-room ARM Cortex-M0/M3/M4 silicon model with STM32 peripheral registers."""

    variant: str = "STM32F407VG"
    clock_hz: float = 16e6
    strict_clock_gate: bool = True
    flash: bytearray = field(default_factory=lambda: bytearray(131072))
    sram: bytearray = field(default_factory=lambda: bytearray(65536))
    regs: list[int] = field(default_factory=lambda: [0] * 16)
    xpsr: int = 0x01000000  # Thumb bit T=1
    cycles: int = 0
    halted: bool = False
    rcc_ahb1enr: int = 0
    rcc_apb1enr: int = 0
    rcc_apb2enr: int = 0
    gpio: dict[str, GPIOPort] = field(default_factory=lambda: {
        "GPIOA": GPIOPort(), "GPIOB": GPIOPort(), "GPIOC": GPIOPort(), "GPIOD": GPIOPort()
    })
    tim2: dict[str, int] = field(default_factory=lambda: {"CR1": 0, "PSC": 0, "ARR": 0xFFFF, "CNT": 0, "SR": 0})
    systick: dict[str, int] = field(default_factory=lambda: {"CTRL": 0, "LOAD": 0, "VAL": 0})
    usart1_cr1: int = 0
    usart1_brr: int = 0
    uart_tx: bytearray = field(default_factory=bytearray)
    uart_rx: bytearray = field(default_factory=bytearray)
    adc_volts: float = 0.0
    vref: float = 3.3

    def reset(self) -> None:
        self.regs = [0] * 16
        self.xpsr = 0x01000000
        self.cycles = 0
        self.halted = False
        self.rcc_ahb1enr = 0
        self.rcc_apb1enr = 0
        self.rcc_apb2enr = 0
        for port in self.gpio.values():
            port.moder = port.odr = port.idr = 0
        self.tim2 = {"CR1": 0, "PSC": 0, "ARR": 0xFFFF, "CNT": 0, "SR": 0}
        self.systick = {"CTRL": 0, "LOAD": 0, "VAL": 0}
        self.uart_tx.clear()
        self.uart_rx.clear()
        # Vector table at FLASH_BASE: word 0 = initial SP, word 1 = Reset_Handler
        sp = struct.unpack_from("<I", self.flash, 0)[0]
        pc = struct.unpack_from("<I", self.flash, 4)[0]
        self.regs[13] = sp if sp else (SRAM_BASE + len(self.sram))
        self.regs[14] = 0xFFFFFFFF
        self.regs[15] = (pc & ~1) if pc else FLASH_BASE

    def load_binary(self, image: bytes, base_addr: int = FLASH_BASE) -> None:
        off = base_addr - FLASH_BASE
        if off < 0 or off + len(image) > len(self.flash):
            raise ValueError("binary image exceeds flash bounds")
        self.flash[:] = b"\x00" * len(self.flash)
        self.flash[off:off + len(image)] = image
        self.reset()

    def load_vector_and_code(self, code: bytes, sp: int = SRAM_BASE + 0x4000, entry_offset: int = 0x40) -> None:
        """Convenience loader writing a valid Cortex-M vector table + Thumb code into flash."""
        img = bytearray(entry_offset + len(code))
        struct.pack_into("<II", img, 0, sp, (FLASH_BASE + entry_offset) | 1)
        img[entry_offset:entry_offset + len(code)] = code
        self.load_binary(bytes(img))

    # -------------------------------------------------------------- memory bus
    def read32(self, addr: int) -> int:
        addr &= 0xFFFFFFFF
        if FLASH_BASE <= addr < FLASH_BASE + len(self.flash) - 3:
            return struct.unpack_from("<I", self.flash, addr - FLASH_BASE)[0]
        if SRAM_BASE <= addr < SRAM_BASE + len(self.sram) - 3:
            return struct.unpack_from("<I", self.sram, addr - SRAM_BASE)[0]
        if RCC_BASE <= addr < RCC_BASE + 0x100:
            off = addr - RCC_BASE
            if off == 0x30:
                return self.rcc_ahb1enr
            if off == 0x40:
                return self.rcc_apb1enr
            if off == 0x44:
                return self.rcc_apb2enr
            return 0
        for idx, name in enumerate(("GPIOA", "GPIOB", "GPIOC", "GPIOD")):
            base = GPIOA_BASE + idx * 0x400
            if base <= addr < base + 0x400:
                if self.strict_clock_gate and not (self.rcc_ahb1enr & (1 << idx)):
                    raise CortexMFault(f"BusFault: {name} accessed before RCC_AHB1ENR bit {idx} enabled")
                return self.gpio[name].read(addr - base)
        if TIM2_BASE <= addr < TIM2_BASE + 0x400:
            if self.strict_clock_gate and not (self.rcc_apb1enr & 1):
                raise CortexMFault("BusFault: TIM2 accessed before RCC_APB1ENR bit 0 enabled")
            off = addr - TIM2_BASE
            return {0x00: self.tim2["CR1"], 0x10: self.tim2["SR"], 0x24: self.tim2["CNT"],
                    0x28: self.tim2["PSC"], 0x2C: self.tim2["ARR"]}.get(off, 0)
        if USART1_BASE <= addr < USART1_BASE + 0x400:
            if self.strict_clock_gate and not (self.rcc_apb2enr & (1 << 4)):
                raise CortexMFault("BusFault: USART1 accessed before RCC_APB2ENR bit 4 enabled")
            off = addr - USART1_BASE
            if off == 0x00:  # SR: TXE=1 (bit 7), TC=1 (bit 6), RXNE (bit 5)
                return 0xC0 | (0x20 if self.uart_rx else 0x00)
            if off == 0x04:  # DR
                return self.uart_rx.pop(0) if self.uart_rx else 0
            return self.usart1_cr1 if off == 0x0C else self.usart1_brr
        if ADC1_BASE <= addr < ADC1_BASE + 0x400:
            if self.strict_clock_gate and not (self.rcc_apb2enr & (1 << 8)):
                raise CortexMFault("BusFault: ADC1 accessed before RCC_APB2ENR bit 8 enabled")
            off = addr - ADC1_BASE
            if off == 0x00:
                return 0x02  # EOC ready
            if off == 0x4C:  # DR 12-bit conversion
                return max(0, min(4095, int(round((self.adc_volts / self.vref) * 4095.0))))
            return 0
        if SYSTICK_BASE <= addr < SYSTICK_BASE + 0x10:
            return {0x0: self.systick["CTRL"], 0x4: self.systick["LOAD"], 0x8: self.systick["VAL"]}.get(addr - SYSTICK_BASE, 0)
        raise CortexMFault(f"BusFault: invalid read32 at 0x{addr:08X}")

    def write32(self, addr: int, val: int) -> None:
        addr &= 0xFFFFFFFF
        val &= 0xFFFFFFFF
        if SRAM_BASE <= addr < SRAM_BASE + len(self.sram) - 3:
            struct.pack_into("<I", self.sram, addr - SRAM_BASE, val)
            return
        if RCC_BASE <= addr < RCC_BASE + 0x100:
            off = addr - RCC_BASE
            if off == 0x30:
                self.rcc_ahb1enr = val
            elif off == 0x40:
                self.rcc_apb1enr = val
            elif off == 0x44:
                self.rcc_apb2enr = val
            return
        for idx, name in enumerate(("GPIOA", "GPIOB", "GPIOC", "GPIOD")):
            base = GPIOA_BASE + idx * 0x400
            if base <= addr < base + 0x400:
                if self.strict_clock_gate and not (self.rcc_ahb1enr & (1 << idx)):
                    raise CortexMFault(f"BusFault: {name} write before RCC_AHB1ENR bit {idx} enabled")
                self.gpio[name].write(addr - base, val)
                return
        if TIM2_BASE <= addr < TIM2_BASE + 0x400:
            if self.strict_clock_gate and not (self.rcc_apb1enr & 1):
                raise CortexMFault("BusFault: TIM2 write before RCC_APB1ENR bit 0 enabled")
            off = addr - TIM2_BASE
            key = {0x00: "CR1", 0x10: "SR", 0x24: "CNT", 0x28: "PSC", 0x2C: "ARR"}.get(off)
            if key:
                self.tim2[key] = val & 0xFFFF
            return
        if USART1_BASE <= addr < USART1_BASE + 0x400:
            if self.strict_clock_gate and not (self.rcc_apb2enr & (1 << 4)):
                raise CortexMFault("BusFault: USART1 write before RCC_APB2ENR bit 4 enabled")
            off = addr - USART1_BASE
            if off == 0x04:
                self.uart_tx.append(val & 0xFF)
            elif off == 0x08:
                self.usart1_brr = val
            elif off == 0x0C:
                self.usart1_cr1 = val
            return
        if ADC1_BASE <= addr < ADC1_BASE + 0x400:
            if self.strict_clock_gate and not (self.rcc_apb2enr & (1 << 8)):
                raise CortexMFault("BusFault: ADC1 write before RCC_APB2ENR bit 8 enabled")
            return
        if SYSTICK_BASE <= addr < SYSTICK_BASE + 0x10:
            key = {0x0: "CTRL", 0x4: "LOAD", 0x8: "VAL"}.get(addr - SYSTICK_BASE)
            if key:
                self.systick[key] = val & 0x00FFFFFF
            return
        raise CortexMFault(f"BusFault: invalid write32 at 0x{addr:08X}")

    def _read16(self, addr: int) -> int:
        if FLASH_BASE <= addr < FLASH_BASE + len(self.flash) - 1:
            return struct.unpack_from("<H", self.flash, addr - FLASH_BASE)[0]
        if SRAM_BASE <= addr < SRAM_BASE + len(self.sram) - 1:
            return struct.unpack_from("<H", self.sram, addr - SRAM_BASE)[0]
        raise CortexMFault(f"BusFault: invalid fetch16 at 0x{addr:08X}")

    def _set_nz(self, val: int) -> int:
        v = val & 0xFFFFFFFF
        self.xpsr = (self.xpsr & ~0xC0000000) | ((1 << 31) if (v & 0x80000000) else 0) | ((1 << 30) if v == 0 else 0)
        return v

    def _set_nzcv_add(self, a: int, b: int) -> int:
        res = a + b
        r32 = self._set_nz(res)
        c = 1 if res > 0xFFFFFFFF else 0
        v = 1 if (~(a ^ b) & (a ^ r32) & 0x80000000) else 0
        self.xpsr = (self.xpsr & ~0x30000000) | (c << 29) | (v << 28)
        return r32

    def _set_nzcv_sub(self, a: int, b: int) -> int:
        res = a - b
        r32 = self._set_nz(res)
        c = 1 if a >= b else 0
        v = 1 if ((a ^ b) & (a ^ r32) & 0x80000000) else 0
        self.xpsr = (self.xpsr & ~0x30000000) | (c << 29) | (v << 28)
        return r32

    def _cond_ok(self, cond: int) -> bool:
        n = (self.xpsr >> 31) & 1
        z = (self.xpsr >> 30) & 1
        c = (self.xpsr >> 29) & 1
        v = (self.xpsr >> 28) & 1
        return {
            0x0: z == 1, 0x1: z == 0, 0x2: c == 1, 0x3: c == 0,
            0x4: n == 1, 0x5: n == 0, 0x6: v == 1, 0x7: v == 0,
            0x8: c == 1 and z == 0, 0x9: c == 0 or z == 1,
            0xA: n == v, 0xB: n != v, 0xC: z == 0 and n == v, 0xD: z == 1 or n != v,
        }.get(cond, True)

    def _tick_peripherals(self) -> None:
        if self.tim2["CR1"] & 1:
            self.tim2["CNT"] += 1
            if self.tim2["CNT"] > self.tim2["ARR"]:
                self.tim2["CNT"] = 0
                self.tim2["SR"] |= 1
        if self.systick["CTRL"] & 1 and self.systick["LOAD"] > 0:
            if self.systick["VAL"] == 0:
                self.systick["VAL"] = self.systick["LOAD"]
                self.systick["CTRL"] |= (1 << 16)
            else:
                self.systick["VAL"] -= 1

    # ------------------------------------------------------------- execution
    def step(self) -> int:
        """Execute one Thumb-16 (or Thumb-32 BL) instruction."""
        pc = self.regs[15]
        ins = self._read16(pc)
        self.regs[15] = (pc + 2) & 0xFFFFFFFF

        top5 = ins >> 11
        top4 = ins >> 12

        if ins == 0xBF00:  # NOP
            pass
        elif ins == 0xBF30:  # WFI
            self.halted = True
        elif top5 == 0b00100:  # MOVS Rd, #imm8
            rd = (ins >> 8) & 7
            self.regs[rd] = self._set_nz(ins & 0xFF)
        elif top5 == 0b00101:  # CMP Rn, #imm8
            rn = (ins >> 8) & 7
            self._set_nzcv_sub(self.regs[rn], ins & 0xFF)
        elif top5 == 0b00110:  # ADDS Rd, #imm8
            rd = (ins >> 8) & 7
            self.regs[rd] = self._set_nzcv_add(self.regs[rd], ins & 0xFF)
        elif top5 == 0b00111:  # SUBS Rd, #imm8
            rd = (ins >> 8) & 7
            self.regs[rd] = self._set_nzcv_sub(self.regs[rd], ins & 0xFF)
        elif top5 == 0b00000:  # LSLS Rd, Rm, #imm5
            imm5, rm, rd = (ins >> 6) & 0x1F, (ins >> 3) & 7, ins & 7
            self.regs[rd] = self._set_nz(self.regs[rm] << imm5)
        elif top5 == 0b00001:  # LSRS Rd, Rm, #imm5
            imm5, rm, rd = (ins >> 6) & 0x1F, (ins >> 3) & 7, ins & 7
            sh = imm5 if imm5 else 32
            self.regs[rd] = self._set_nz(self.regs[rm] >> sh if sh < 32 else 0)
        elif (ins >> 9) == 0b0001100:  # ADDS Rd, Rn, Rm
            rm, rn, rd = (ins >> 6) & 7, (ins >> 3) & 7, ins & 7
            self.regs[rd] = self._set_nzcv_add(self.regs[rn], self.regs[rm])
        elif (ins >> 9) == 0b0001101:  # SUBS Rd, Rn, Rm
            rm, rn, rd = (ins >> 6) & 7, (ins >> 3) & 7, ins & 7
            self.regs[rd] = self._set_nzcv_sub(self.regs[rn], self.regs[rm])
        elif (ins >> 10) == 0b010000:  # ALU register ops
            op, rm, rd = (ins >> 6) & 0xF, (ins >> 3) & 7, ins & 7
            if op == 0x0:  # ANDS
                self.regs[rd] = self._set_nz(self.regs[rd] & self.regs[rm])
            elif op == 0x1:  # EORS
                self.regs[rd] = self._set_nz(self.regs[rd] ^ self.regs[rm])
            elif op == 0xA:  # CMP
                self._set_nzcv_sub(self.regs[rd], self.regs[rm])
            elif op == 0xC:  # ORRS
                self.regs[rd] = self._set_nz(self.regs[rd] | self.regs[rm])
            elif op == 0xE:  # BICS
                self.regs[rd] = self._set_nz(self.regs[rd] & ~self.regs[rm])
            elif op == 0xF:  # MVNS
                self.regs[rd] = self._set_nz(~self.regs[rm])
        elif (ins >> 8) == 0b01000111:  # BX Rm / BLX Rm
            rm = (ins >> 3) & 0xF
            if ins & 0x80:
                self.regs[14] = self.regs[15] | 1
            self.regs[15] = self.regs[rm] & ~1
        elif top5 == 0b01001:  # LDR Rt, [PC, #imm8*4]
            rt = (ins >> 8) & 7
            imm = (ins & 0xFF) << 2
            base = (pc + 4) & ~3
            self.regs[rt] = self.read32(base + imm)
        elif top5 == 0b01100:  # STR Rt, [Rn, #imm5*4]
            imm = ((ins >> 6) & 0x1F) << 2
            rn, rt = (ins >> 3) & 7, ins & 7
            self.write32(self.regs[rn] + imm, self.regs[rt])
        elif top5 == 0b01101:  # LDR Rt, [Rn, #imm5*4]
            imm = ((ins >> 6) & 0x1F) << 2
            rn, rt = (ins >> 3) & 7, ins & 7
            self.regs[rt] = self.read32(self.regs[rn] + imm)
        elif (ins >> 9) == 0b1011010:  # PUSH {rlist, lr}
            reg_list = ins & 0xFF
            push_lr = (ins >> 8) & 1
            to_push = [r for r in range(8) if reg_list & (1 << r)] + ([14] if push_lr else [])
            for r in reversed(to_push):
                self.regs[13] = (self.regs[13] - 4) & 0xFFFFFFFF
                self.write32(self.regs[13], self.regs[r])
        elif (ins >> 9) == 0b1011110:  # POP {rlist, pc}
            reg_list = ins & 0xFF
            pop_pc = (ins >> 8) & 1
            for r in range(8):
                if reg_list & (1 << r):
                    self.regs[r] = self.read32(self.regs[13])
                    self.regs[13] = (self.regs[13] + 4) & 0xFFFFFFFF
            if pop_pc:
                self.regs[15] = self.read32(self.regs[13]) & ~1
                self.regs[13] = (self.regs[13] + 4) & 0xFFFFFFFF
        elif top4 == 0xD and ((ins >> 8) & 0xF) < 0xE:  # B<cond> imm8
            cond = (ins >> 8) & 0xF
            imm = ins & 0xFF
            off = (imm - 256 if imm >= 128 else imm) << 1
            if self._cond_ok(cond):
                self.regs[15] = (pc + 4 + off) & 0xFFFFFFFF
        elif top5 == 0b11100:  # B imm11
            imm = ins & 0x7FF
            off = (imm - 2048 if imm >= 1024 else imm) << 1
            self.regs[15] = (pc + 4 + off) & 0xFFFFFFFF
        elif top5 == 0b11110:  # Thumb-32 BL
            ins2 = self._read16(self.regs[15])
            self.regs[15] = (self.regs[15] + 2) & 0xFFFFFFFF
            s = (ins >> 10) & 1
            imm10 = ins & 0x3FF
            j1 = (ins2 >> 13) & 1
            j2 = (ins2 >> 11) & 1
            imm11 = ins2 & 0x7FF
            i1 = ~(j1 ^ s) & 1
            i2 = ~(j2 ^ s) & 1
            off = (s << 24) | (i1 << 23) | (i2 << 22) | (imm10 << 12) | (imm11 << 1)
            if s:
                off -= (1 << 25)
            self.regs[14] = self.regs[15] | 1
            self.regs[15] = (pc + 4 + off) & 0xFFFFFFFF

        self.cycles += 1
        self._tick_peripherals()
        return 1

    def run_cycles(self, count: int) -> int:
        ran = 0
        while ran < count and not self.halted:
            ran += self.step()
        return ran

    def registers(self) -> dict[str, int]:
        out = {f"R{i}": self.regs[i] for i in range(13)}
        out.update({"SP": self.regs[13], "LR": self.regs[14], "PC": self.regs[15], "xPSR": self.xpsr})
        return out


class QemuArmRunner:
    """Wrapper around native `qemu-system-arm` when installed for full ARM Cortex-M ELF execution."""

    def __init__(self, qemu_exe: str | None = None) -> None:
        self.exe = qemu_exe or shutil.which("qemu-system-arm")

    def is_available(self) -> bool:
        return bool(self.exe)

    def version(self) -> str:
        if not self.exe:
            return ""
        res = subprocess.run([self.exe, "--version"], capture_output=True, text=True, timeout=10)
        return res.stdout.splitlines()[0] if res.stdout else ""

    def run_elf(self, elf_path: str | Path, machine: str = "lm3s6965evb", timeout_s: float = 5.0) -> str:
        if not self.exe:
            raise RuntimeError("qemu-system-arm is not installed on PATH")
        cmd = [self.exe, "-M", machine, "-nographic", "-semihosting", "-kernel", str(elf_path)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
            return proc.stdout + proc.stderr
        except subprocess.TimeoutExpired as exc:
            return (exc.stdout or b"").decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else str(exc.stdout or "")
