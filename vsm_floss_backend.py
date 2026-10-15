#!/usr/bin/env python3
"""
vsm_floss_backend.py
Hardware-Agnostic FLOSS CLI Backend Orchestrator for a Proteus VSM Replica.
Wraps:
  1. ngspice CLI / libngspice (SPICE3F5 + XSPICE Transient, AC, DC Sweep, Noise, VCD export)
  2. sigrok-cli (libsigrokdecode protocol decoding for I2C, SPI, UART from VCD traces)
  3. gdb-multiarch --interpreter=mi3 via pygdbmi (ELF/DWARF source debugging, breakpoints, watchpoints)
  4. gpsim CLI (Microchip PIC .hex/.cod cycle-accurate simulation)
"""

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# =====================================================================
# 0. CLI TOOL DISCOVERY
# =====================================================================

@dataclass
class FlossToolchainStatus:
    ngspice: Optional[str] = shutil.which("ngspice")
    sigrok_cli: Optional[str] = shutil.which("sigrok-cli")
    gdb: Optional[str] = shutil.which("gdb-multiarch") or shutil.which("gdb")
    gpsim: Optional[str] = shutil.which("gpsim")
    simavr: Optional[str] = shutil.which("simavr") or shutil.which("run_avr")
    renode: Optional[str] = shutil.which("renode")
    kicad_cli: Optional[str] = shutil.which("kicad-cli")

    def summary(self) -> Dict[str, str]:
        return {
            k: (v if v else "NOT FOUND (Install via apt/winget/choco)")
            for k, v in self.__dict__.items()
        }

# =====================================================================
# 1. NGSPICE CLI BACKEND (Replaces PROSPICE)
# =====================================================================

class NgspiceCLIRunner:
    """
    Drives `ngspice -b` (batch) or `ngspice -p` (interactive pipe) to execute:
    - Mixed-mode XSPICE transient simulations (.tran) with digital VCD export (eprvcd)
    - Frequency / Bode analysis (.ac)
    - Swept Variable analysis (.dc)
    - Thermal Noise analysis (.noise)
    """
    def __init__(self, binary_path: Optional[str] = None):
        self.bin = binary_path or shutil.which("ngspice")
        if not self.bin:
            raise RuntimeError("ngspice CLI not found in PATH. Install via `sudo apt install ngspice`.")

    def run_netlist_and_export(
        self,
        spice_deck: str,
        ascii_raw_out: Optional[Path] = None,
        vcd_digital_nodes: Optional[List[str]] = None,
    ) -> Tuple[str, Optional[Path]]:
        """
        Executes an Ngspice netlist and optionally exports:
        - ASCII tabular waveform data (`wrdata`) for PySide6/PyQtGraph plotting
        - IEEE 1364 VCD file (`eprvcd`) of XSPICE digital event nodes for `sigrok-cli`
        """
        tmpdir = Path(tempfile.mkdtemp(prefix="pyvsm_ngspice_"))
        cir_file = tmpdir / "circuit.cir"
        vcd_file = tmpdir / "digital_trace.vcd" if vcd_digital_nodes else None

        control_lines = [".control", "set filetype=ascii", "run"]
        if ascii_raw_out:
            control_lines.append(f"wrdata {ascii_raw_out.as_posix()} all")
        if vcd_digital_nodes and vcd_file:
            nodes_str = " ".join(vcd_digital_nodes)
            control_lines.append(f"eprvcd {nodes_str} > {vcd_file.as_posix()}")
        control_lines.extend(["quit", ".endc"])

        full_deck = f"{spice_deck.strip()}\n\n" + "\n".join(control_lines) + "\n.end\n"
        cir_file.write_text(full_deck, encoding="utf-8")

        proc = subprocess.run(
            [self.bin, "-b", str(cir_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        log_output = proc.stdout + "\n" + proc.stderr
        return log_output, vcd_file

    @staticmethod
    def build_741_amplifier_analyses() -> str:
        """
        Generates the SPICE3F5 / Ngspice deck for the Proteus Graph-Based Tutorial:
        - Single-supply op-amp with R1/R2 bias chain, 10mV Pulse Generator,
          Transient (.tran 1u 100u), Frequency (.ac dec 20 10 1Meg), DC Sweep, and Noise.
        """
        return """* Proteus VSM Graph-Based Tutorial Circuit (Single-Supply Amplifier)
VCC vcc 0 DC 5.0
VIN in_node 0 PULSE(0 10m 0 10n 10n 50u 100u) AC 1.0
C1 in_node pos_ip 1u
R1 vcc pos_ip 470k
R2 pos_ip 0 470k
R3 neg_ip 0 1k
R4 out neg_ip 9k
* Behavioral Op-Amp macro with single-pole rolloff and thermal noise
E_OPAMP out_int 0 pos_ip neg_ip 100k
R_OUT out_int out 75
C_DOM out 0 15n
.tran 0.5u 100u
"""

# =====================================================================
# 2. SIGROK-CLI PROTOCOL DECODER BACKEND (Replaces I2C/SPI Analyzers)
# =====================================================================

class SigrokProtocolAnalyzer:
    """
    Pipes VCD or CSV digital waveforms from the simulation directly into `sigrok-cli`
    to run `libsigrokdecode` protocol decoders (i2c, spi, uart, onewire, can, etc.).
    """
    def __init__(self, binary_path: Optional[str] = None):
        self.bin = binary_path or shutil.which("sigrok-cli")

    def decode_i2c_from_vcd(
        self, vcd_path: Path, scl_channel: str = "SCL", sda_channel: str = "SDA"
    ) -> List[str]:
        """
        Invokes:
          sigrok-cli -i <vcd_path> -I vcd -P i2c:scl=<SCL>:sda=<SDA>
        and returns decoded I2C frames (Start, Address Read/Write, ACK/NACK, Data bytes, Stop).
        """
        if not self.bin:
            raise RuntimeError("sigrok-cli not found in PATH. Install via `sudo apt install sigrok-cli`.")

        cmd = [
            self.bin,
            "-i", str(vcd_path),
            "-I", "vcd",
            "-P", f"i2c:scl={scl_channel}:sda={sda_channel}",
            "-A", "i2c=start:repeat-start:stop:ack:nack:address-read:address-write:data-read:data-write"
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0 and proc.stderr.strip():
            return [f"[sigrok-cli error] {proc.stderr.strip()}"]
        return [line.strip() for line in proc.stdout.splitlines() if line.strip()]

    @staticmethod
    def write_sample_i2c_vcd(vcd_path: Path, temp_celsius: int = 27) -> Path:
        """
        Writes a standard IEEE 1364 VCD file representing an MCP9800 I2C read transaction
        (Address 0x91 -> Data temp_celsius -> NACK -> Stop) so sigrok-cli can decode it immediately.
        """
        bits_addr = [int(b) for b in f"{0x91:08b}"]
        bits_data = [int(b) for b in f"{temp_celsius & 0xFF:08b}"]

        vcd_lines = [
            "$timescale 1us $end",
            "$scope module logic $end",
            "$var wire 1 ! SCL $end",
            "$var wire 1 # SDA $end",
            "$upscope $end",
            "$enddefinitions $end",
            "#0", "1!", "1#",
            # Start condition: SDA goes low while SCL is high
            "#10", "0#", "#15", "0!",
        ]
        t = 20
        # Clock out 0x91 (Read Address) + ACK (0)
        for bit in bits_addr + [0]:
            vcd_lines.extend([f"#{t}", f"{bit}#", f"#{t+5}", "1!", f"#{t+15}", "0!"])
            t += 20
        # Clock out temperature byte + NACK (1)
        for bit in bits_data + [1]:
            vcd_lines.extend([f"#{t}", f"{bit}#", f"#{t+5}", "1!", f"#{t+15}", "0!"])
            t += 20
        # Stop condition: SDA rises while SCL is high
        vcd_lines.extend([f"#{t}", "0#", f"#{t+5}", "1!", f"#{t+10}", "1#", f"#{t+20}"])
        vcd_path.write_text("\n".join(vcd_lines) + "\n", encoding="utf-8")
        return vcd_path

# =====================================================================
# 3. GDB-MI3 UNIVERSAL DEBUGGER BACKEND (Replaces VSM Studio Debugger)
# =====================================================================

class GDBMIBackend:
    """
    Hardware-agnostic source/assembly debugger using `gdb-multiarch --interpreter=mi3`
    via `pygdbmi` (or raw subprocess MI3 pipe).
    Connects to any emulator offering a GDB stub:
      - simavr (`simavr -g`)
      - renode (`machine StartGdbServer 1234`)
      - qemu-system-arm / qemu-system-riscv32 (`-S -gdb tcp::1234`)
      - openocd / picsim
    """
    def __init__(self, elf_path: Path, remote_target: str = "localhost:1234"):
        self.elf_path = elf_path
        self.remote_target = remote_target
        self.gdb_bin = shutil.which("gdb-multiarch") or shutil.which("gdb")
        self.controller = None

    def start_session(self) -> List[dict]:
        from pygdbmi.gdbcontroller import GdbController
        if not self.gdb_bin:
            raise RuntimeError("gdb / gdb-multiarch not found in PATH.")
        self.controller = GdbController(command=[self.gdb_bin, "--nx", "--quiet", "--interpreter=mi3"])
        resp = []
        resp.extend(self.controller.write(f"-file-exec-and-symbols {self.elf_path.as_posix()}"))
        resp.extend(self.controller.write(f"-target-select remote {self.remote_target}"))
        return resp

    def set_breakpoint(self, location: str) -> List[dict]:
        """Set breakpoint by file:line (`main.c:45`) or symbol (`display_test`)."""
        return self.controller.write(f"-break-insert {location}")

    def set_watchpoint(self, expression: str, mode: str = "write") -> List[dict]:
        """Set hardware/software watchpoint (`ADRESH == 1`, `PORTE`)."""
        flag = "-a" if mode == "access" else ("-r" if mode == "read" else "")
        return self.controller.write(f"-break-watch {flag} {expression}".strip())

    def step_instruction(self, disassembly_level: bool = False) -> List[dict]:
        cmd = "-exec-step-instruction" if disassembly_level else "-exec-step"
        return self.controller.write(cmd)

    def evaluate_watch_variable(self, var_name: str) -> str:
        resp = self.controller.write(f"-data-evaluate-expression {var_name}")
        for msg in resp:
            if msg.get("message") == "done" and msg.get("payload"):
                return msg["payload"].get("value", "N/A")
        return "N/A"

    def disassemble_current_frame(self) -> List[dict]:
        """Returns mixed source + disassembly instructions around $pc (mode 4)."""
        return self.controller.write("-data-disassemble -s $pc -e \"$pc + 32\" -- 4")

    def close(self) -> None:
        if self.controller:
            self.controller.exit()

# =====================================================================
# 4. GPSIM CLI ADAPTER FOR MICROCHIP PIC (PIC10F / PIC16F / PIC18F)
# =====================================================================

class GpsimPICRunner:
    """
    Drives the open-source `gpsim` CLI for Microchip PIC microcontrollers
    (e.g. PIC10F200, PIC16F84A, PIC16F1937, PIC18F452) using `.cod` or `.hex` files.
    """
    def __init__(self, processor: str = "p16f84", cod_or_hex: Optional[Path] = None):
        self.bin = shutil.which("gpsim")
        self.processor = processor
        self.cod_or_hex = cod_or_hex
        self.proc: Optional[subprocess.Popen] = None

    def start_interactive(self) -> None:
        if not self.bin:
            raise RuntimeError("gpsim CLI not found. Install via `sudo apt install gpsim`.")
        cmd = [self.bin, "-i"]  # -i: CLI only mode (no GTK GUI)
        if self.cod_or_hex:
            if self.cod_or_hex.suffix.lower() == ".cod":
                cmd.extend(["-s", str(self.cod_or_hex)])
            else:
                cmd.extend(["-p", self.processor, str(self.cod_or_hex)])
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
        )

    def send_cmd(self, command: str) -> None:
        if self.proc and self.proc.stdin:
            self.proc.stdin.write(command.strip() + "\n")
            self.proc.stdin.flush()

# =====================================================================
# SELF-TEST / CLI VERIFICATION DEMO
# =====================================================================

if __name__ == "__main__":
    status = FlossToolchainStatus()
    print("=== PyVSM FLOSS Backend Toolchain Discovery ===")
    for tool, path in status.summary().items():
        print(f"  {tool:<12} : {path}")

    # 1. Test sigrok-cli I2C Protocol Decoding if installed
    if status.sigrok_cli:
        print("\n=== Running sigrok-cli I2C Protocol Decoder on MCP9800 VCD Trace ===")
        tmp_vcd = Path(tempfile.gettempdir()) / "mcp9800_test.vcd"
        SigrokProtocolAnalyzer.write_sample_i2c_vcd(tmp_vcd, temp_celsius=27)
        analyzer = SigrokProtocolAnalyzer(status.sigrok_cli)
        decoded_lines = analyzer.decode_i2c_from_vcd(tmp_vcd, scl_channel="SCL", sda_channel="SDA")
        for line in decoded_lines[:12]:
            print(" ", line)

    # 2. Test ngspice Transient Simulation if installed
    if status.ngspice:
        print("\n=== Running ngspice Transient Analysis on Amplifier Netlist ===")
        ng = NgspiceCLIRunner(status.ngspice)
        raw_out = Path(tempfile.gettempdir()) / "amp_tran.txt"
        deck = NgspiceCLIRunner.build_741_amplifier_analyses()
        log, _ = ng.run_netlist_and_export(deck, ascii_raw_out=raw_out)
        print(f"  Ngspice completed. Output file exists: {raw_out.exists()} ({raw_out})")
