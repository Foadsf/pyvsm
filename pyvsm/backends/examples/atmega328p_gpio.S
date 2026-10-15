/* Minimal register exercise, informed by simavr's shipped board_ledramp:
   set DDRB for output, write PORTB, and stop in a stable loop.
   Adaptation targets ATmega328P and an address breakpoint, without timers/UART.
   Source reference: libsimavr-examples/examples/board_ledramp/atmega48_ledramp.c.
   The simulator's GPL-3+ source remains in the staged examples corpus. */
#ifndef GPIO_LEVEL
#define GPIO_LEVEL 0x20
#endif
.global __start
.text
__start:
    rjmp start
start:
    ldi r16, 0x20
    out 0x04, r16
    ldi r16, GPIO_LEVEL
    out 0x05, r16
loop:
    rjmp loop
