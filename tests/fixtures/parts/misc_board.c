/* Parts with protocols of their own, at 5 V: 1-Wire, DHT, HC-SR04, HX711, TM1637, HD44780, MAX7219, DS1307, a GPS receiver. */
#include "bus.h"
#include <string.h>

/* PD0 GPS, PD2 1-Wire, PD3 DHT, PD4 TRIG, PD5 ECHO, PD6 SCK and PD7 DT of the HX711, PC0 CLK and PC1 DIO of the
   TM1637, PB1 CS of the MAX7219; the LCD is below. */
#define LOW(port, bit) (DDR##port |= 1 << (bit))
#define FREE(port, bit) (DDR##port &= ~(1 << (bit)))
#define READ(port, bit) (PIN##port >> (bit) & 1)

/* ---- 1-Wire ---- */
static uint8_t ow_reset(void) {
    LOW(D, 2); _delay_us(480); FREE(D, 2); _delay_us(70);
    uint8_t present = !READ(D, 2);
    _delay_us(410);
    return present;
}
static uint8_t ow_bit(uint8_t b) {
    LOW(D, 2);
    if (b) { _delay_us(3); FREE(D, 2); _delay_us(9); b = READ(D, 2); _delay_us(53); }
    else { _delay_us(65); FREE(D, 2); _delay_us(5); }
    return b;
}
static uint8_t ow_byte(uint8_t v) { for (uint8_t i = 0; i < 8; i++) v = v >> 1 | (ow_bit(v & 1) << 7); return v; }
static uint8_t ow_crc(const uint8_t *p, uint8_t n) {
    uint8_t crc = 0;
    while (n--) { crc ^= *p++; for (uint8_t i = 0; i < 8; i++) crc = crc & 1 ? crc >> 1 ^ 0x8C : crc >> 1; }
    return crc;
}
static uint8_t rom[8], last_conflict;
static uint8_t ow_search(void) {                /* one round of the search tree, as in Maxim's application note 187 */
    uint8_t conflict = 0, n, bit, a, b;
    if (!ow_reset()) return 0;
    ow_byte(0xF0);
    for (n = 1; n <= 64; n++) {
        a = ow_bit(1); b = ow_bit(1);
        if (a && b) return 0;
        uint8_t *byte = rom + ((n - 1) >> 3), mask = 1 << ((n - 1) & 7);
        if (a != b) bit = a;
        else {
            bit = n < last_conflict ? (*byte & mask) != 0 : n == last_conflict;
            if (!bit) conflict = n;
        }
        if (bit) *byte |= mask; else *byte &= ~mask;
        ow_bit(bit);
    }
    last_conflict = conflict;
    return ow_crc(rom, 8) == 0;
}

/* ---- DHT22 ---- */
static uint8_t dht(uint8_t *d) {
    LOW(D, 3); _delay_ms(2); FREE(D, 3);
    uint8_t n = 0;
    memset(d, 0, 5);
    while (READ(D, 3)) if (++n == 0) return 1;
    while (!READ(D, 3)) { }
    while (READ(D, 3)) { }
    for (uint8_t i = 0; i < 40; i++) {
        while (!READ(D, 3)) { }
        _delay_us(45);
        if (READ(D, 3)) { d[i >> 3] |= 0x80 >> (i & 7); while (READ(D, 3)) { } }
    }
    return (uint8_t)(d[0] + d[1] + d[2] + d[3]) != d[4];
}

/* ---- HX711 ---- */
static int32_t hx711(uint8_t pulses) {
    uint32_t v = 0;
    while (READ(D, 7)) { }
    for (uint8_t i = 0; i < pulses; i++) {
        PORTD |= 0x40; _delay_us(1);
        PORTD &= ~0x40;
        if (i < 24) v = v << 1 | READ(D, 7);
        _delay_us(1);
    }
    return (int32_t)(v << 8) >> 8;
}

/* ---- TM1637 ---- */
static void tm_bit(uint8_t b) { LOW(C, 0); _delay_us(3); if (b) FREE(C, 1); else LOW(C, 1); _delay_us(3); FREE(C, 0); _delay_us(3); }
static uint8_t tm_byte(uint8_t v) {
    for (uint8_t i = 0; i < 8; i++, v >>= 1) tm_bit(v & 1);
    LOW(C, 0); FREE(C, 1); _delay_us(5); FREE(C, 0); _delay_us(3);
    uint8_t ack = !READ(C, 1);
    LOW(C, 0); _delay_us(3);
    return ack;
}
static void tm_start(void) { FREE(C, 0); FREE(C, 1); _delay_us(3); LOW(C, 1); _delay_us(3); }
static void tm_stop(void) { LOW(C, 0); LOW(C, 1); _delay_us(3); FREE(C, 0); _delay_us(3); FREE(C, 1); _delay_us(3); }

/* ---- HD44780, 4 data lines on PB4, PB6, PB7 and PC3; RS PC2, RW PB2, E PB0 ---- */
static void lcd_out(uint8_t nibble) {
    PORTB = (PORTB & ~0xD0) | (nibble & 1) << 4 | (nibble >> 1 & 1) << 6 | (nibble >> 2 & 1) << 7;
    PORTC = (PORTC & ~8) | (nibble & 8);
    PORTB |= 1; _delay_us(1); PORTB &= ~1; _delay_us(1);
}
static uint8_t lcd_busy(void) {
    DDRB &= ~0xD0; DDRC &= ~8; PORTB &= ~0xD0; PORTC &= ~(4 | 8); PORTB |= 4;
    PORTB |= 1; _delay_us(1); uint8_t busy = READ(C, 3); PORTB &= ~1; _delay_us(1);
    PORTB |= 1; _delay_us(1); PORTB &= ~1;
    PORTB &= ~4; DDRB |= 0xD0; DDRC |= 8;
    return busy;
}
static uint16_t polls;
static void lcd(uint8_t rs, uint8_t v) {
    while (lcd_busy()) polls++;
    if (rs) PORTC |= 4; else PORTC &= ~4;
    lcd_out(v >> 4); lcd_out(v & 15);
}
static void lcd_text(const char *t) { while (*t) lcd(1, *t++); }

static void max7219(uint8_t reg, uint8_t v) { PORTB &= ~2; spi(reg); spi(v); PORTB |= 2; }

int main(void) {
    uint8_t d[9], i;
    uart_begin(16, 1);
    PORTB = 2; DDRB = 0xD7; DDRC = 0x0C; DDRD |= 0x50;

    while (ow_search()) {
        ow_reset(); ow_byte(0x55); for (i = 0; i < 8; i++) ow_byte(rom[i]);
        ow_byte(0x4E); ow_byte(75); ow_byte(70); ow_byte(0x3F);          /* 10 bits */
        ow_reset(); ow_byte(0x55); for (i = 0; i < 8; i++) ow_byte(rom[i]);
        ow_byte(0x44);
        uint16_t ms = 0;
        while (!ow_bit(1)) { _delay_ms(1); ms++; }
        ow_reset(); ow_byte(0x55); for (i = 0; i < 8; i++) ow_byte(rom[i]);
        ow_byte(0xBE); for (i = 0; i < 9; i++) d[i] = ow_byte(0xFF);
        SAY("ds18b20 %02X..%02X t %d crc %u after %u ms", rom[1], rom[7], (int)(d[1] << 8 | d[0]), ow_crc(d, 9), ms);
        if (!last_conflict) break;
    }
    i = dht(d); SAY("dht %u h %u t %d", i, d[0] << 8 | d[1], (d[2] & 0x7F) << 8 | d[3]);

    TCCR1B = 2;                                                          /* 2 MHz */
    PORTD |= 0x10; _delay_us(10); PORTD &= ~0x10;
    while (!READ(D, 5)) { }
    TCNT1 = 0;
    while (READ(D, 5)) { }
    SAY("echo %u us", TCNT1 / 2);

    int32_t a = hx711(26), b = hx711(25), c = hx711(25);                 /* A at 128, then B at 32, then A again */
    SAY("hx711 %ld %ld %ld", a, b, c);

    tm_start(); i = tm_byte(0x40); tm_stop();
    tm_start(); i += tm_byte(0xC0); i += tm_byte(0x06); i += tm_byte(0x5B); i += tm_byte(0xCF); i += tm_byte(0x66); tm_stop();
    tm_start(); i += tm_byte(0x8B); tm_stop();
    SAY("tm1637 acknowledged %u", i);

    _delay_ms(1);
    lcd_out(3); _delay_ms(5); lcd_out(3); _delay_us(150); lcd_out(3); _delay_us(50); lcd_out(2); _delay_us(50);
    lcd(0, 0x28); lcd(0, 0x0C); lcd(0, 0x01); lcd(0, 0x06);
    lcd(0, 0x40); for (i = 0; i < 8; i++) lcd(1, 0x1F >> (i & 3));       /* character 0 */
    lcd(0, 0x80); lcd_text("PyVSM HD44780"); lcd(1, 0); lcd(0, 0xC3); lcd_text("4-bit, busy flag");
    SAY("lcd polls %u", polls);

    uint8_t portb = PORTB, ddrb = DDRB;
    spi_begin(0, 0);
    max7219(0x0F, 0); max7219(0x0B, 7); max7219(0x09, 0x0F); max7219(0x0A, 7);
    for (i = 1; i <= 8; i++) max7219(i, i < 5 ? i : 0x80 | i);
    max7219(0x0C, 1);
    SPCR = 0; PORTB = portb; DDRB = ddrb;

    twi_begin(72);
    SEND(0x68, 0x00, 0x58, 0x59, 0x71, 0x07, 0x31, 0x12, 0x27);          /* 11:59:58 PM, 12-hour mode */
    SEND(0x68, 0x07, 0x10);                                              /* square wave of 1 Hz */
    SEND(0x68, 0x08, 0xCA, 0xFE);
    twi_regs(0x68, 0x07, d, 3); SAY("ds1307 ram %02X %02X %02X", d[0], d[1], d[2]);

    char line[84];
    for (;;) {                                                           /* one report per second */
        i = 0;
        do { while (!(UCSR0A & (1 << RXC0))) { } line[i] = UDR0; } while (line[i] != '\n' && ++i < 83);
        line[i - 1] = 0;
        SAY("gps %s", line);
        twi_regs(0x68, 0, d, 7);
        SAY("ds1307 %02x-%02x-%02x %02x:%02x:%02x", d[6], d[5], d[4], d[2], d[1], d[0]);
    }
}