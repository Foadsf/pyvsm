/* The peripherals of the ATtiny, the ATmega8/16/32 and the ATmega32U4, with the register names of avr-libc.
 *
 * GPL-3.0-or-later. Built by `python scripts/compare_simavr.py --build-small` with avr-gcc; tests/test_avr_small.py
 * checks what it does. The results are bytes at the start of the SRAM; the rest is seen on the pins.
 */
#include <avr/eeprom.h>
#include <avr/interrupt.h>
#include <avr/io.h>
#include <avr/sleep.h>
#include <avr/wdt.h>
#include <util/delay_basic.h>

#define RESULT ((volatile uint8_t *)RAMSTART)
enum { COMPARE_A, COMPARE_1, ADC_LOW, ADC_HIGH, STORED, EXTERNAL, CHANGE, WATCHDOG, WOKEN, SECOND, ADC2_LOW, ADC2_HIGH, DONE = 15 };

/* ------------------------------------------------------------ what differs */
#if defined(__AVR_ATtiny25__) || defined(__AVR_ATtiny45__) || defined(__AVR_ATtiny85__)
#define FAMILY_X5
#define OC0A_OUT DDRB, PB0
#define OC0B_OUT DDRB, PB1
#define OC1_OUT DDRB, PB4
#define INT_WIRE DDRB, PORTB, PB2
#define CHANGE_WIRE DDRB, PORTB, PB3
#define TIMSK0_ TIMSK
#define TIFR0_ TIFR
#define T0_VECTOR TIM0_COMPA_vect
#define T1_VECTOR TIM1_COMPB_vect
#elif defined(__AVR_ATtiny24__) || defined(__AVR_ATtiny44__) || defined(__AVR_ATtiny84__)
#define FAMILY_X4
#define OC0A_OUT DDRB, PB2
#define OC0B_OUT DDRA, PA7
#define OC1_OUT DDRA, PA6
#define INT_WIRE DDRB, PORTB, PB2
#define CHANGE_WIRE DDRA, PORTA, PA1
#define TIMSK0_ TIMSK0
#define T0_VECTOR TIM0_COMPA_vect
#define T1_VECTOR TIM1_COMPA_vect
#elif defined(__AVR_ATtiny13A__) || defined(__AVR_ATtiny13__)
#define FAMILY_13
#define OC0A_OUT DDRB, PB0
#define OC0B_OUT DDRB, PB1
#define INT_WIRE DDRB, PORTB, PB1
#define CHANGE_WIRE DDRB, PORTB, PB4
#define TIMSK0_ TIMSK0
#define T0_VECTOR TIM0_COMPA_vect
#elif defined(__AVR_ATtiny2313__) || defined(__AVR_ATtiny4313__)
#define FAMILY_2313
#define OC0A_OUT DDRB, PB2
#define OC0B_OUT DDRD, PD5
#define OC1_OUT DDRB, PB3
#define INT_WIRE DDRD, PORTD, PD2
#define CHANGE_WIRE DDRB, PORTB, PB0
#define TIMSK0_ TIMSK
#define T0_VECTOR TIMER0_COMPA_vect
#define T1_VECTOR TIMER1_COMPA_vect
#define SERIAL_PLAIN
#elif defined(__AVR_ATmega8__) || defined(__AVR_ATmega16__) || defined(__AVR_ATmega32__)
#define FAMILY_CLASSIC
#define INT_WIRE DDRD, PORTD, PD2
#define OC1_OUT2 DDRD, PD5
#define T1_VECTOR TIMER1_COMPA_vect
#define SERIAL_CLASSIC
#if defined(__AVR_ATmega8__)
#define OC1_OUT DDRB, PB1
#define OC2_OUT DDRB, PB3
#define CHANGE_WIRE DDRD, PORTD, PD3
#define T0_VECTOR TIMER2_COMP_vect
#else
#define OC0A_OUT DDRB, PB3
#define OC1_OUT DDRD, PD5
#define OC2_OUT DDRD, PD7
#define CHANGE_WIRE DDRB, PORTB, PB2
#define T0_VECTOR TIMER0_COMP_vect
#endif
#elif defined(__AVR_ATmega32U4__)
#define FAMILY_U4
#define OC0A_OUT DDRB, PB7
#define OC0B_OUT DDRD, PD0
#define OC1_OUT DDRB, PB5
#define OC3_OUT DDRC, PC6
#define INT_WIRE DDRE, PORTE, PE6
#define CHANGE_WIRE DDRB, PORTB, PB4
#define TIMSK0_ TIMSK0
#define T0_VECTOR TIMER0_COMPA_vect
#define T1_VECTOR TIMER1_COMPA_vect
#define SERIAL_USART1
#else
#error "no such chip here"
#endif

#if !defined(WDIE) && defined(WDTIE)
#define WDIE WDTIE                                  /* the ATtiny13 calls it so */
#endif

/* For the comparison with simavr (-DREFERENCE): no interrupt of Timer1, whose matches coincide with those of
 * the other timer, where the two may take them in another order; simavr has no usable Timer1 of the ATtiny85.
 * The watchdog wakes the CPU once only: simavr stops it after its first interrupt. */
#ifdef REFERENCE
#define ONE(bit) 0
#else
#define ONE(bit) _BV(bit)
#endif

#define OUTPUT_(ddr, bit) (ddr |= _BV(bit))
#define OUTPUT(pin) OUTPUT_(pin)
#define INPUT_(ddr, bit) (ddr &= (uint8_t)~_BV(bit))
#define INPUT(pin) INPUT_(pin)
#define HIGH_(ddr, port, bit) (port |= _BV(bit))
#define LOW_(ddr, port, bit) (port &= (uint8_t)~_BV(bit))
#define DRIVE_(ddr, port, bit) (ddr |= _BV(bit))
#define HIGH(pin) HIGH_(pin)
#define LOW(pin) LOW_(pin)
#define DRIVE(pin) DRIVE_(pin)

ISR(T0_VECTOR) { RESULT[COMPARE_A]++; }
#ifdef T1_VECTOR
ISR(T1_VECTOR) { RESULT[COMPARE_1]++; }
#endif
ISR(INT0_vect) { RESULT[EXTERNAL]++; }
#if defined(FAMILY_CLASSIC)
#if defined(__AVR_ATmega8__)
ISR(INT1_vect) { RESULT[CHANGE]++; }
#else
ISR(INT2_vect) { RESULT[CHANGE]++; }
#endif
EMPTY_INTERRUPT(TIMER1_OVF_vect);
#else
#if defined(__AVR_ATtiny4313__)
ISR(PCINT_B_vect) { RESULT[CHANGE]++; }
#elif defined(__AVR_ATtiny2313__)
ISR(PCINT_vect) { RESULT[CHANGE]++; }
#else
ISR(PCINT0_vect) { RESULT[CHANGE]++; }
#endif
#ifdef WDT_vect
ISR(WDT_vect) { RESULT[WATCHDOG]++; }
#elif defined(WDT_OVERFLOW_vect)
ISR(WDT_OVERFLOW_vect) { RESULT[WATCHDOG]++; }
#elif defined(WATCHDOG_vect)
ISR(WATCHDOG_vect) { RESULT[WATCHDOG]++; }
#endif
#if defined(TIM0_OVF_vect)
EMPTY_INTERRUPT(TIM0_OVF_vect);
#else
EMPTY_INTERRUPT(TIMER0_OVF_vect);
#endif
#endif

static void pause(uint16_t quarters) { _delay_loop_2(quarters); }      /* 4 cycles each */

/* ------------------------------------------------------------- the timers */
static void timers(void)
{
#if defined(FAMILY_CLASSIC)
    OUTPUT(OC1_OUT);
    OCR1A = 999;                                    /* toggles every 1000 * 8 cycles */
    TCCR1A = _BV(COM1A0);
    OCR1B = 500;
#ifdef OC0A_OUT
    OUTPUT(OC0A_OUT);
    OCR0 = 199;                                     /* toggles every 200 * 8 cycles */
    TIMSK = _BV(OCIE0) | ONE(OCIE1A);
    TCCR0 = _BV(WGM01) | _BV(COM00) | _BV(CS01);
#else
    OUTPUT(OC2_OUT);
    OCR2 = 199;
    TIMSK = _BV(OCIE2) | ONE(OCIE1A);
    TCCR2 = _BV(WGM21) | _BV(COM20) | _BV(CS21);
#endif
    TCCR1B = _BV(WGM12) | _BV(CS11);
#else
    OUTPUT(OC0A_OUT);
    OCR0A = 199;
    TCCR0A = _BV(COM0A0) | _BV(WGM01);
    TIMSK0_ |= _BV(OCIE0A);
    TCCR0B = _BV(CS01);
#if defined(FAMILY_X5) && !defined(REFERENCE)
    OUTPUT(OC1_OUT);                                /* Timer1: channel B toggles PB4, TOP is OCR1C, CK/64 */
    OCR1C = 124;
    OCR1B = 62;
    GTCCR = _BV(COM1B0);
    TIMSK |= _BV(OCIE1B);
    TCCR1 = _BV(CTC1) | _BV(CS12) | _BV(CS11) | _BV(CS10);
#elif !defined(FAMILY_13) && !defined(FAMILY_X5)
    OUTPUT(OC1_OUT);
    OCR1A = 999;
    TCCR1A = _BV(COM1A0);
#if defined(FAMILY_X4) || defined(FAMILY_U4)
    TIMSK1 = ONE(OCIE1A);
#else
    TIMSK |= ONE(OCIE1A);
#endif
    TCCR1B = _BV(WGM12) | _BV(CS11);
#endif
#endif
    sei();
    pause(40000);                                   /* 160 000 cycles */
    cli();
#if defined(FAMILY_CLASSIC)
    TCCR1B = 0;
    TCCR1A = 0;
    TIMSK = 0;
#ifdef OC0A_OUT
    TCCR0 = 0;
    INPUT(OC0A_OUT);
#else
    TCCR2 = 0;
    INPUT(OC2_OUT);
#endif
    INPUT(OC1_OUT);
#else
    TCCR0B = 0;
    TCCR0A = 0;
    TIMSK0_ = 0;
    INPUT(OC0A_OUT);
#if defined(FAMILY_X5)
    TCCR1 = 0;
    GTCCR = 0;
    TIMSK = 0;
    INPUT(OC1_OUT);
#elif !defined(FAMILY_13)
    TCCR1B = 0;
    TCCR1A = 0;
#if defined(FAMILY_X4) || defined(FAMILY_U4)
    TIMSK1 = 0;
#else
    TIMSK = 0;
#endif
    INPUT(OC1_OUT);
#endif
#endif
}

/* A quarter of the time high, at the period of 256 cycles. */
static void pwm(void)
{
#if defined(FAMILY_CLASSIC)
    OUTPUT(OC2_OUT);
    OCR2 = 63;
    TCCR2 = _BV(WGM21) | _BV(WGM20) | _BV(COM21) | _BV(CS20);
    pause(5000);
    TCCR2 = 0;
    INPUT(OC2_OUT);
#else
    OUTPUT(OC0B_OUT);
    OCR0B = 63;
    TCCR0A = _BV(COM0B1) | _BV(WGM01) | _BV(WGM00);
    TCCR0B = _BV(CS00);
    pause(5000);
    TCCR0B = 0;
    TCCR0A = 0;
    INPUT(OC0B_OUT);
#endif
#if defined(FAMILY_U4)
    OUTPUT(OC3_OUT);                                /* Timer3, 8 bit fast PWM, the same duty */
    OCR3A = 63;
    TCCR3A = _BV(COM3A1) | _BV(WGM30);
    TCCR3B = _BV(WGM32) | _BV(CS30);
    pause(5000);
    TCCR3B = 0;
    TCCR3A = 0;
    INPUT(OC3_OUT);
#endif
}

/* ---------------------------------------------------------------- the ADC */
#ifdef ADCSRA
static uint16_t convert(uint8_t admux)
{
    ADMUX = admux;
    ADCSRA = _BV(ADEN) | _BV(ADSC) | _BV(ADPS2) | _BV(ADPS1);
    while (ADCSRA & _BV(ADSC))
        ;
    return ADC;
}
#endif

static void analog(void)
{
    uint16_t value = 0, second = 0;
#if defined(FAMILY_X5)
    value = convert(_BV(REFS1) | 3);                /* ADC3 = PB3 against 1.1 V */
    second = convert(_BV(REFS2) | _BV(REFS1) | 3);  /* against 2.56 V */
#elif defined(FAMILY_X4)
    value = convert(_BV(REFS1) | 0);                /* ADC0 = PA0 against 1.1 V */
    second = convert(0x21);                         /* the 1.1 V bandgap against VCC */
#elif defined(FAMILY_13)
    value = convert(_BV(REFS0) | 3);                /* ADC3 = PB3 against 1.1 V */
    second = convert(3);                            /* against VCC */
#elif defined(FAMILY_CLASSIC)
    value = convert(_BV(REFS1) | _BV(REFS0) | 0);   /* ADC0 against 2.56 V */
    second = convert(_BV(REFS0) | 0);               /* against AVCC */
#elif defined(FAMILY_U4)
    value = convert(_BV(REFS1) | _BV(REFS0) | 0);   /* ADC0 = PF0 against 2.56 V */
    ADCSRB = _BV(MUX5);
    second = convert(_BV(REFS0) | 0);               /* ADC8 = PD4 against AVCC */
    ADCSRB = 0;
#endif
    RESULT[ADC_LOW] = value;
    RESULT[ADC_HIGH] = value >> 8;
    RESULT[ADC2_LOW] = second;
    RESULT[ADC2_HIGH] = second >> 8;
}

/* ------------------------------------------- external and change interrupts */
static void edges(void)
{
    uint8_t i;
    LOW(INT_WIRE);
    DRIVE(INT_WIRE);
#if defined(FAMILY_CLASSIC)
    MCUCR = _BV(ISC01) | _BV(ISC00);                /* rising */
    GIFR = _BV(INTF0);
    GICR = _BV(INT0);
#elif defined(FAMILY_U4)
    EICRB = _BV(ISC61) | _BV(ISC60);                /* INT6 on PE6, counted through its own vector below */
    EIFR = _BV(INTF6);
    EIMSK = _BV(INT6);
#elif defined(FAMILY_2313)
    MCUCR = _BV(ISC01) | _BV(ISC00);
    EIFR = _BV(INTF0);
    GIMSK = _BV(INT0);
#else
    MCUCR = _BV(ISC01) | _BV(ISC00);
    GIFR = _BV(INTF0);
    GIMSK = _BV(INT0);
#endif
    sei();
    for (i = 0; i < 5; i++) {
        HIGH(INT_WIRE);
        LOW(INT_WIRE);
    }
    cli();
#if defined(FAMILY_CLASSIC)
    GICR = 0;
#elif defined(FAMILY_U4)
    EIMSK = 0;
#else
    GIMSK = 0;
#endif
    LOW(CHANGE_WIRE);
    DRIVE(CHANGE_WIRE);
#if defined(__AVR_ATmega8__)
    MCUCR = _BV(ISC11);                             /* INT1, falling */
    GIFR = _BV(INTF1);
    GICR = _BV(INT1);
#elif defined(FAMILY_CLASSIC)
    MCUCSR = _BV(ISC2);                             /* INT2, rising */
    GIFR = _BV(INTF2);
    GICR = _BV(INT2);
#elif defined(FAMILY_X5) || defined(FAMILY_13)
#ifdef FAMILY_X5
    PCMSK = _BV(PCINT3);
#else
    PCMSK = _BV(PCINT4);
#endif
    GIFR = _BV(PCIF);
    GIMSK = _BV(PCIE);
#elif defined(FAMILY_X4)
    PCMSK0 = _BV(PCINT1);
    GIFR = _BV(PCIF0);
    GIMSK = _BV(PCIE0);
#elif defined(FAMILY_2313)
    PCMSK = _BV(PCINT0);
#ifdef PCIE
    GIMSK = _BV(PCIE);
#else
    GIMSK = _BV(PCIE0);                             /* port B on the ATtiny4313 */
#endif
#elif defined(FAMILY_U4)
    PCMSK0 = _BV(PCINT4);
    PCIFR = _BV(PCIF0);
    PCICR = _BV(PCIE0);
#endif
    sei();
    for (i = 0; i < 3; i++) {
        HIGH(CHANGE_WIRE);
        LOW(CHANGE_WIRE);
    }
    cli();
#if defined(FAMILY_CLASSIC)
    GICR = 0;
#elif defined(FAMILY_U4)
    PCICR = 0;
#else
    GIMSK = 0;
#endif
}

#if defined(FAMILY_U4)
ISR(INT6_vect) { RESULT[EXTERNAL]++; }
#endif

/* ---------------------------------------------------- sleep and watchdog */
static void sleeping(void)
{
#if defined(FAMILY_CLASSIC)
    TIMSK = _BV(TOIE1);                             /* idle until Timer1 overflows */
    TCNT1 = 0xFF00;
    TCCR1B = _BV(CS10);
    set_sleep_mode(SLEEP_MODE_IDLE);
    sei();
    sleep_mode();
    cli();
    TCCR1B = 0;
    TIMSK = 0;
    RESULT[WOKEN] = 1;
#else
    TIMSK0_ = _BV(TOIE0);                           /* idle until Timer0 overflows */
    TCCR0B = _BV(CS00);
    set_sleep_mode(SLEEP_MODE_IDLE);
    sei();
    sleep_mode();
    cli();
    TCCR0B = 0;
    TIMSK0_ = 0;
    RESULT[WOKEN] = 1;
    wdt_reset();                                    /* power-down until the watchdog, twice */
#ifdef WDTCSR
    WDTCSR |= _BV(WDCE) | _BV(WDE);
    WDTCSR = _BV(WDIE);
#else
    WDTCR |= _BV(WDCE) | _BV(WDE);
    WDTCR = _BV(WDIE);
#endif
    set_sleep_mode(SLEEP_MODE_PWR_DOWN);
    sei();
    sleep_mode();
#ifndef REFERENCE
    sleep_mode();                                   /* simavr stops the watchdog after its first interrupt */
#endif
    cli();
#ifdef WDTCSR
    WDTCSR |= _BV(WDCE) | _BV(WDE);
    WDTCSR = 0;
#else
    WDTCR |= _BV(WDCE) | _BV(WDE);
    WDTCR = 0;
#endif
#endif
}

/* ----------------------------------------------------------------- serial */
static void say(uint8_t c)
{
#if defined(SERIAL_CLASSIC) || defined(SERIAL_PLAIN)
    while (!(UCSRA & _BV(UDRE)))
        ;
    UDR = c;
#elif defined(SERIAL_USART1)
    while (!(UCSR1A & _BV(UDRE1)))
        ;
    UDR1 = c;
#endif
}

static void report(void)
{
    const char *text = "ok";
#if defined(SERIAL_CLASSIC)
    UBRRH = 0;
    UBRRL = 8;
    UCSRC = _BV(URSEL) | _BV(UCSZ1) | _BV(UCSZ0) | _BV(USBS);  /* two stop bits */
    UCSRB = _BV(TXEN);
#elif defined(SERIAL_PLAIN)
    UBRRH = 0;
    UBRRL = 8;
    UCSRC = _BV(UCSZ1) | _BV(UCSZ0) | _BV(USBS);
    UCSRB = _BV(TXEN);
#elif defined(SERIAL_USART1)
    UBRR1 = 8;
    UCSR1C = _BV(UCSZ11) | _BV(UCSZ10) | _BV(USBS1);
    UCSR1B = _BV(TXEN1);
#endif
    while (*text)
        say(*text++);
}

int main(void)
{
    uint8_t i;
#if defined(MCUSR)
    MCUSR = 0;
#endif
    wdt_disable();
    for (i = 0; i < 16; i++)
        RESULT[i] = 0;
    timers();
    pwm();
    analog();
    eeprom_write_byte((uint8_t *)3, 0x5A);
    RESULT[STORED] = eeprom_read_byte((uint8_t *)3);
    edges();
    sleeping();
    report();
    RESULT[DONE] = 0xA5;
    for (;;)
        ;
}
