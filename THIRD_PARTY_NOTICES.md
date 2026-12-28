# Third-party notices

PyVSM is licensed under GPL-3.0-or-later (see `LICENSE`). The items below contain or derive from third-party work.

## simavr example code

`pyvsm/mcu/native/avr_bridge.c` adapts the core/IRQ idiom of simavr's `examples/board_ledramp/ledramp.c`, Copyright 2008, 2009 Michel Pollet, distributed under the GNU General Public License version 3 or later. The adapted file keeps that licence and attribution.

## AVR-LibC startup code in the AVR example firmware

The prebuilt ATmega328P example images (`pyvsm/mcu/examples/ATMEGA328P/*/avr_feedback.elf` and `.hex`, `pyvsm/examples/peripherals/*.hex`) and the ATmega328P images of the tests (`tests/fixtures/parts/*.hex`) were linked by avr-gcc with the AVR-LibC C runtime startup code and libgcc. libgcc is covered by the GCC Runtime Library Exception. AVR-LibC is distributed under the following terms (portions copyright the AVR-LibC contributors; the full list of holders is in AVR-LibC's `LICENSE` file, https://github.com/avrdudes/avr-libc):

> Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:
>
> * Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.
> * Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.
> * Neither the name of the copyright holders nor the names of contributors may be used to endorse or promote products derived from this software without specific prior written permission.
>
> THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

## Reference results from Ghidra's processor models

`tests/fixtures/binspec/*.json.gz` hold random MSP430 and 8051 instructions with the register and memory contents that Ghidra's processor models give for them, computed with binspec (https://github.com/Foadsf/binspec). They contain results, no code of Ghidra. Ghidra is distributed under the Apache License 2.0 (https://github.com/NationalSecurityAgency/ghidra).

## PIC example firmware

The PIC `.hex` images are assembled with gpasm from this repository's own `.asm` sources. They use register names from Microchip's device include files at build time but contain no Microchip code. The assembler's `.lst` and `.cod` outputs, which reproduce those include files, are not distributed.

## Run-time models and simulators (not included)

ngspice, the Qucs-S device libraries (including the TI TLC555 and the NE555 and UA741 macromodels), gpsim, simavr and the PIC14 co-simulation runtime are loaded from the user's own installation at run time. None of their files are included in this repository; their own licences apply.

## Tutorial sources (not included)

Six demonstration circuits are adapted from three tutorial PDFs (exp-6, PROTEUS-d, vsmtut). The PDFs, their text and their page images are not included. The circuits are re-drawn from the published schematics, and all firmware is original.
