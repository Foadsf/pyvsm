/* What the larger megaAVR chips have beyond the ATmega328P, for tests/test_avr_chips.py. GPL-3.0-or-later.
 *
 * All timers with their interrupts, every USART, external and pin change interrupts by software,
 * and on the ATmega2560 code and constants above 128 KiB. The results go to USART0 as text.
 * Built by scripts/compare_simavr.py --build-chips. With REFERENCE it leaves out what simavr 1.6 does not have:
 * INT2 of the ATmega1284P, pin change interrupts of port K, the time to write the EEPROM.
 */
#include <avr/eeprom.h>
#include <avr/interrupt.h>
#include <avr/io.h>
#include <avr/pgmspace.h>
#include <stdint.h>

static volatile uint16_t ticks[6], compares[6][3], pin_events[12];
static volatile uint8_t serial_sent[4];

#define COUNT(vector, counter) ISR(vector) { counter++; }
COUNT(TIMER0_OVF_vect, ticks[0])
COUNT(TIMER1_OVF_vect, ticks[1])
COUNT(TIMER2_OVF_vect, ticks[2])
COUNT(TIMER0_COMPA_vect, compares[0][0])
COUNT(TIMER0_COMPB_vect, compares[0][1])
COUNT(TIMER1_COMPA_vect, compares[1][0])
COUNT(TIMER1_COMPB_vect, compares[1][1])
COUNT(TIMER2_COMPA_vect, compares[2][0])
COUNT(INT2_vect, pin_events[2])
COUNT(PCINT0_vect, pin_events[8])
COUNT(PCINT1_vect, pin_events[9])
COUNT(PCINT2_vect, pin_events[10])
#ifdef TCCR3A
COUNT(TIMER3_OVF_vect, ticks[3])
COUNT(TIMER3_COMPA_vect, compares[3][0])
#endif
#ifdef TCCR4A
COUNT(TIMER4_COMPA_vect, compares[4][0])
COUNT(TIMER4_COMPC_vect, compares[4][2])
COUNT(TIMER5_OVF_vect, ticks[5])
COUNT(TIMER5_COMPB_vect, compares[5][1])
COUNT(INT5_vect, pin_events[5])
COUNT(INT7_vect, pin_events[7])
#endif

static void put(char c) {
    while (!(UCSR0A & _BV(UDRE0))) { }
    UDR0 = c;
}

static void number(char name, uint32_t value) {
    put(name);
    for (int8_t shift = 28; shift >= 0; shift -= 4) {
        uint8_t digit = value >> shift & 15;
        if (value >> shift || !shift) put(digit < 10 ? '0' + digit : 'a' + digit - 10);
    }
    put(' ');
}

#define SERIAL(n) \
    ISR(USART##n##_UDRE_vect) { UDR##n = 'A' + serial_sent[n]; if (++serial_sent[n] == 5) UCSR##n##B &= ~_BV(UDRIE##n); }
SERIAL(1)
#ifdef UDR3
SERIAL(2)
SERIAL(3)
#endif

#if FLASHEND > 0x1FFFF
/* Above 128 KiB: reached with EIJMP or EICALL, read with ELPM. */
static const uint8_t far_table[] __attribute__((used, section(".far_data"))) = "far table";
__attribute__((noinline, used, section(".far_code"))) static uint16_t far_function(uint16_t x) { return x * 3 + 1; }
static uint16_t (*volatile far_pointer)(uint16_t) = far_function;
#endif

int main(void) {
    UBRR0 = 1; UCSR0A = _BV(U2X0); UCSR0B = _BV(TXEN0);
    UBRR1 = 3; UCSR1B = _BV(TXEN1);
#ifdef UDR3
    UBRR2 = 5; UCSR2B = _BV(TXEN2);
    UBRR3 = 7; UCSR3B = _BV(TXEN3);
#endif
    OCR0A = 99; OCR0B = 40; TCCR0A = _BV(WGM01); TCCR0B = _BV(CS01); TIMSK0 = _BV(OCIE0A) | _BV(OCIE0B);
    OCR1A = 1500; OCR1B = 700; TCCR1B = _BV(WGM12) | _BV(CS10); TIMSK1 = _BV(OCIE1A) | _BV(OCIE1B);
    TCCR2B = _BV(CS21); OCR2A = 10; TIMSK2 = _BV(TOIE2) | _BV(OCIE2A);
#ifdef TCCR3A
    OCR3A = 2100; TCCR3B = _BV(WGM32) | _BV(CS30); TIMSK3 = _BV(OCIE3A);
#endif
#ifdef TCCR4A
    OCR4A = 999; OCR4C = 500; TCCR4B = _BV(WGM42) | _BV(CS41); TIMSK4 = _BV(OCIE4A) | _BV(OCIE4C);
    OCR5B = 3000; TCCR5B = _BV(CS50); TIMSK5 = _BV(OCIE5B) | _BV(TOIE5);
    DDRE = _BV(5) | _BV(7); EICRB = _BV(ISC51) | _BV(ISC50) | _BV(ISC71); EIMSK = _BV(INT5) | _BV(INT7);
    DDRK = 0x0F; PCMSK2 = 0x05; DDRL = 0xF0; DDRH = 0x04;
#else
    DDRC = 0x0F; PCMSK2 = 0x05;
#endif
#ifdef PORTK
    DDRD = _BV(2);                              /* INT2 */
#define INT2_FLIP() (PIND = _BV(2))
#define CHANGE_FLIP() (PINK = 0x07)
#else
    DDRB = _BV(2);
#define INT2_FLIP() (PINB = _BV(2))
#define CHANGE_FLIP() (PINC = 0x07)
#endif
    DDRB |= _BV(0);                             /* directions first: no pin changes after the interrupts are enabled */
#if !defined REFERENCE || defined PORTK
    EICRA = _BV(ISC20); EIMSK |= _BV(INT2);
#endif
#ifdef PORTK
    PCMSK0 = _BV(0); PCICR = _BV(PCIE0);
#ifndef REFERENCE
    PCICR |= _BV(PCIE2);
#endif
#else
    PCMSK1 = _BV(0); PCICR = _BV(PCIE1) | _BV(PCIE2);
#endif
    EIFR = 0xFF; PCIFR = 0x0F;
    sei();
    for (uint8_t round = 0; round < 12; round++) {
        INT2_FLIP();
        PINB = _BV(0);
        CHANGE_FLIP();
#ifdef PORTL
        PINE = _BV(5) | _BV(7);
        PORTL ^= 0xF0;
        PORTH ^= 0x04;
#endif
        for (volatile uint8_t wait = 0; wait < 100; wait++) { }
    }
#ifndef REFERENCE
    eeprom_write_byte((uint8_t *)(E2END - 1), 0x5A);
    number('e', eeprom_read_byte((uint8_t *)(E2END - 1)));
#endif
#if FLASHEND > 0x1FFFF
    uint32_t sum = 0;
    for (uint8_t i = 0; i < sizeof far_table; i++) sum = sum * 31 + pgm_read_byte_far(pgm_get_far_address(far_table) + i);
    number('f', sum);
    number('g', far_pointer(1234));
#endif
    cli();
    TCCR0B = TCCR1B = TCCR2B = 0;
    TIMSK0 = TIMSK1 = TIMSK2 = EIMSK = PCICR = 0;
#ifdef TCCR3A
    TIMSK3 = 0;
#endif
#ifdef TCCR4A
    TIMSK4 = TIMSK5 = 0;
#endif
    sei();                                      /* one USART after the other */
    UCSR1B |= _BV(UDRIE1); while (serial_sent[1] < 5) { }
#ifdef UDR3
    UCSR2B |= _BV(UDRIE2); while (serial_sent[2] < 5) { }
    UCSR3B |= _BV(UDRIE3); while (serial_sent[3] < 5) { }
#endif
    for (uint8_t t = 0; t < 6; t++) {
        number('t', ticks[t]);
        for (uint8_t c = 0; c < 3; c++) number('c', compares[t][c]);
    }
    for (uint8_t i = 0; i < 12; i++) number('p', pin_events[i]);
    for (uint8_t i = 1; i < 4; i++) number('s', serial_sent[i]);
    number('r', RAMEND);
    put('\n');
    for (;;) { }
}
