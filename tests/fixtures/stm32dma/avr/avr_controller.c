/* ATmega328P as TWI and SPI master, polled; it does what ../controller.c does. */
#include <avr/io.h>
#include <util/delay_basic.h>

static void put(char c) { while (!(UCSR0A & _BV(UDRE0))) { } UDR0 = c; }
static void text(const char *s) { while (*s) put(*s++); }
static void hex(uint8_t v) { put("0123456789ABCDEF"[v >> 4]); put("0123456789ABCDEF"[v & 15]); }
static void show(const char *name, const uint8_t *d, uint8_t n) { text(name); while (n--) { put(' '); hex(*d++); } put('\n'); }

static uint8_t twi(uint8_t control) {                   /* does one action and returns the status */
    TWCR = _BV(TWINT) | _BV(TWEN) | control;
    while (!(TWCR & _BV(TWINT))) { }
    return TWSR & 0xF8;
}
static uint8_t start(uint8_t address) {
    twi(_BV(TWSTA));
    TWDR = address;
    return twi(0);
}
static void stop(void) { TWCR = _BV(TWINT) | _BV(TWEN) | _BV(TWSTO); while (TWCR & _BV(TWSTO)) { } }

static void read(uint8_t reg, uint8_t *data, uint8_t n) {
    start(0x24 << 1);
    TWDR = reg;
    twi(0);
    start(0x24 << 1 | 1);                               /* repeated start */
    while (n--) {
        twi(n ? _BV(TWEA) : 0);
        *data++ = TWDR;
    }
    stop();
}
static uint8_t spi(uint8_t v) {
    SPDR = v;
    while (!(SPSR & _BV(SPIF))) { }
    return SPDR;
}

int main(void) {
    UBRR0 = 12;
    UCSR0B = _BV(TXEN0);
    TWBR = 32;                                          /* 100 kHz */
    PORTB = _BV(PB2);
    DDRB = _BV(PB2) | _BV(PB3) | _BV(PB5);
    _delay_loop_2(2000);                                /* the other one sets itself up */

    static const uint8_t bytes[] = {0x02, 0x11, 0x22, 0x33};
    uint8_t ok = start(0x24 << 1) == 0x18;
    for (uint8_t i = 0; i < sizeof bytes; i++) { TWDR = bytes[i]; ok &= twi(0) == 0x28; }
    stop();
    text("write "); put('0' + ok); put('\n');
    uint8_t got[5];
    read(0x01, got, 5);
    show("read", got, 5);
    uint8_t status = start(0x55 << 1);                  /* nobody has this address */
    text("absent "); put(status == 0x20 ? '0' : '1'); put('\n');
    stop();
    read(0x02, got, 3);
    show("again", got, 3);

    static const uint8_t rates[] = {_BV(SPR0), 0, 0};   /* F_CPU / 16, / 4 and / 2 */
    for (uint8_t mode = 0; mode < 2; mode++)
        for (uint8_t r = 0; r < 3; r++) {
            SPCR = _BV(SPE) | _BV(MSTR) | rates[r] | (mode ? _BV(CPOL) | _BV(CPHA) : 0);
            SPSR = r == 2 ? _BV(SPI2X) : 0;
            _delay_loop_2(100);
            PORTB &= ~_BV(PB2);
            _delay_loop_2(100);
            uint8_t reply[6];
            for (uint8_t i = 0; i < 6; i++) {
                reply[i] = spi(0x40 + 16 * r + i);
                _delay_loop_2(50);                      /* time for the other one to answer */
            }
            PORTB |= _BV(PB2);
            show("spi", reply, 6);
            _delay_loop_2(500);
        }
    text("done\n");
    for (;;) { }
}
