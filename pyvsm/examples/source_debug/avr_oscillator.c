/* Relaxation oscillator for the ATmega328P, an example for source-level debugging in PyVSM.
 * PB1 charges and discharges a capacitor through a resistor, ADC0 (PC0) measures its voltage,
 * and PB5 shows the direction on an LED, as on an Arduino Uno. GPL-3.0-or-later. */
#include <avr/interrupt.h>
#include <avr/io.h>
#include <stdint.h>

enum direction { DISCHARGING, CHARGING };
struct limits { uint16_t low, high; };

static const struct limits limits = {205, 410};     /* 1 V and 2 V of 5 V in ADC steps */
static enum direction direction;
static volatile uint16_t ticks;
uint16_t periods;
static int16_t history[4];
static const char *state = "start";

ISR(TIMER0_COMPA_vect) {
    ++ticks;
}

static int read_adc(void) {
    ADCSRA |= _BV(ADSC);
    while (ADCSRA & _BV(ADSC)) {}
    return ADC;
}

static void drive(enum direction next) {
    direction = next;
    state = next == CHARGING ? "charging" : "discharging";
    PORTB = next == CHARGING ? _BV(1) | _BV(5) : 0;
}

static void remember(int steps) {
    for (int i = 3; i > 0; --i)
        history[i] = history[i - 1];
    history[0] = (int16_t)steps;
}

static void control(int steps) {
    if (direction == CHARGING && steps > (int)limits.high) {
        drive(DISCHARGING);
        ++periods;
    } else if (direction == DISCHARGING && steps < (int)limits.low) {
        drive(CHARGING);
    }
}

int main(void) {
    DDRB = _BV(1) | _BV(5);
    ADMUX = _BV(REFS0);
    ADCSRA = _BV(ADEN) | _BV(ADPS2) | _BV(ADPS1);   /* 250 kHz */
    OCR0A = 49;                                     /* 0.2 ms at 16 MHz */
    TCCR0A = _BV(WGM01);
    TCCR0B = _BV(CS01) | _BV(CS00);
    TIMSK0 = _BV(OCIE0A);
    drive(CHARGING);
    sei();
    for (;;) {
        uint16_t now = ticks;
        while (ticks == now) {}
        int steps = read_adc();
        remember(steps);
        control(steps);
    }
}
