/* A program for the source-level debugger on a chip with its SRAM at 0x60 and vectors of one word.
 *
 * GPL-3.0-or-later. tiny_debug.elf: avr-gcc -mmcu=attiny85 -O0 -g -gno-record-gcc-switches -ffile-prefix-map=<folder>=.
 * tiny_debug.c -o tiny_debug.elf, with the paths of avr-libc mapped as in pyvsm/examples/source_debug/build.py.
 */
#include <avr/interrupt.h>
#include <avr/io.h>

volatile unsigned char ticks;

ISR(TIM0_COMPA_vect)
{
    ++ticks;
}

static unsigned char twice(unsigned char value)
{
    unsigned char sum = value;
    sum += value;
    return sum;
}

int main(void)
{
    unsigned char result = 0;
    OCR0A = 99;
    TCCR0A = _BV(WGM01);
    TIMSK = _BV(OCIE0A);
    TCCR0B = _BV(CS01);
    sei();
    for (;;) {
        result = twice(ticks);
        PORTB = result;
    }
}
