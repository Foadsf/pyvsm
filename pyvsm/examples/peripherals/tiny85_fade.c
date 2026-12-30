// mcu: attiny85
/* An LED that fades up and down on PB0; the potentiometer on PB3 sets how fast. */
#define F_CPU 8000000UL
#include <avr/io.h>
#include <util/delay.h>

int main(void)
{
    uint8_t level = 0, up = 1;
    DDRB = _BV(PB0);
    TCCR0A = _BV(COM0A1) | _BV(WGM01) | _BV(WGM00);         /* fast PWM on OC0A */
    TCCR0B = _BV(CS01);
    ADMUX = 3;                                              /* ADC3 (PB3) against the supply */
    ADCSRA = _BV(ADEN) | _BV(ADPS2) | _BV(ADPS1);
    for (;;) {
        uint16_t knob, k;
        ADCSRA |= _BV(ADSC);
        while (ADCSRA & _BV(ADSC))
            ;
        knob = ADC;
        OCR0A = level;
        level += up ? 1 : -1;
        if (level == 0 || level == 255)
            up = !up;
        for (k = 0; k <= knob / 16; k++)
            _delay_us(40);
    }
}
