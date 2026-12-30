// mcu: atmega32u4
/* As on an Arduino Leonardo: an LED on PC6 fades with Timer3, and USART1 counts the fades at 9600 baud.
 * The USB interface of the chip is not simulated, so the text goes to the pins TXD1 and RXD1. */
#define F_CPU 16000000UL
#include <avr/io.h>
#include <util/delay.h>

static void put(char c)
{
    while (!(UCSR1A & _BV(UDRE1)))
        ;
    UDR1 = c;
}

int main(void)
{
    uint8_t count = 0;
    UBRR1 = 103;
    UCSR1C = _BV(UCSZ11) | _BV(UCSZ10);
    UCSR1B = _BV(TXEN1);
    DDRC = _BV(PC6);
    TCCR3A = _BV(COM3A1) | _BV(WGM30);                      /* 8 bit fast PWM on OC3A */
    TCCR3B = _BV(WGM32) | _BV(CS31) | _BV(CS30);
    for (;;) {
        const char *s = "fade ";
        int16_t level;
        while (*s)
            put(*s++);
        put('0' + count / 10);
        put('0' + count % 10);
        put('\r');
        put('\n');
        count = (count + 1) % 100;
        for (level = 0; level < 510; level += 2) {
            OCR3A = level < 256 ? level : 510 - level;
            _delay_ms(1);
        }
    }
}
