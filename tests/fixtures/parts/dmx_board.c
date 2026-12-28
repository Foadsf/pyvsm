/* DMX512 transmitter: break, mark, start code, 24 slots; then the same with another start code. */
#include "bus.h"

static void packet(uint8_t code, uint8_t first) {
    PORTD &= ~2; UCSR0B = 0; _delay_us(100); PORTD |= 2; _delay_us(12);
    UCSR0B = 1 << TXEN0;
    for (uint8_t n = 0; n <= 24; n++) {
        while (!(UCSR0A & (1 << UDRE0))) { }
        UCSR0A |= 1 << TXC0;
        UDR0 = n ? first + 10 * n : code;
    }
    while (!(UCSR0A & (1 << TXC0))) { }
}

int main(void) {
    PORTD |= 2; DDRD |= 2;
    UBRR0 = 3; UCSR0C = (1 << USBS0) | 6;       /* 250 kbaud, two stop bits */
    packet(0, 1);
    packet(0x17, 100);
    for (;;) { }
}