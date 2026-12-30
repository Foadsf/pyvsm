// mcu: atmega8
/* The voltage at PC0 to a terminal at 9600 baud, and as the brightness of an LED on PB1. */
#define F_CPU 16000000UL
#include <avr/io.h>
#include <util/delay.h>

static void put(char c)
{
    while (!(UCSRA & _BV(UDRE)))
        ;
    UDR = c;
}

static void text(const char *s)
{
    while (*s)
        put(*s++);
}

int main(void)
{
    UBRRL = 103;
    UCSRC = _BV(URSEL) | _BV(UCSZ1) | _BV(UCSZ0);           /* 8N1; URSEL: not UBRRH */
    UCSRB = _BV(TXEN);
    DDRB = _BV(PB1);
    TCCR1A = _BV(COM1A1) | _BV(WGM10);                      /* 8 bit fast PWM on OC1A */
    TCCR1B = _BV(WGM12) | _BV(CS11);
    ADMUX = _BV(REFS0);                                     /* ADC0 against AVCC */
    ADCSRA = _BV(ADEN) | _BV(ADPS2) | _BV(ADPS1) | _BV(ADPS0);
    for (;;) {
        uint16_t code, hundredths;
        ADCSRA |= _BV(ADSC);
        while (ADCSRA & _BV(ADSC))
            ;
        code = ADC;
        OCR1A = code >> 2;
        hundredths = (uint32_t)code * 500 / 1024;
        text("U = ");
        put('0' + hundredths / 100);
        put('.');
        put('0' + hundredths / 10 % 10);
        put('0' + hundredths % 10);
        text(" V\r\n");
        _delay_ms(100);
    }
}
