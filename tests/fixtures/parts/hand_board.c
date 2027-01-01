/* KS0108 display, DS1302, WS2812B, encoder, joystick and motion sensor at 5 V. Every sequence follows the data sheet of the part. */
#include "bus.h"
#include <string.h>

/* D0..D7 of the LCD on PD2..PD7, PB0, PB1; RS PC0, RW PC1, E PC2, CS1 PC3, CS2 PC4, RST PC5. Shared with the LCD data:
   DS1302 CE PB2, SCLK PB3, IO PB4; LEDs PB5. The second part of the program (after "lcd") uses PD2 CLK, PD3 DT, PD4 SW of the
   encoder, PD5 motion, and PC0/PC1 for the joystick. */
static void lcd_bus(uint8_t v) { PORTD = (PORTD & 3) | v << 2; PORTB = (PORTB & ~3) | v >> 6; }
static void lcd_put(uint8_t rs, uint8_t chip, uint8_t v) {
    PORTC = 0x20 | rs | chip << 3;
    lcd_bus(v);
    _delay_us(1); PORTC |= 4; _delay_us(1); PORTC &= ~4; _delay_us(5);
}
static uint8_t lcd_get(uint8_t rs, uint8_t chip) {
    DDRD &= 3; DDRB &= ~3; lcd_bus(0);
    PORTC = 0x22 | rs | chip << 3;
    _delay_us(1); PORTC |= 4; _delay_us(1);
    uint8_t v = PIND >> 2 | (PINB & 3) << 6;
    PORTC &= ~4; _delay_us(1);
    PORTC = 0x20;
    DDRD |= 0xFC; DDRB |= 3;
    return v;
}

static void rtc_out(uint8_t v) {
    DDRB |= 0x10;
    for (uint8_t i = 0; i < 8; i++, v >>= 1) {
        if (v & 1) PORTB |= 0x10; else PORTB &= ~0x10;
        _delay_us(1); PORTB |= 8; _delay_us(1);
        if (i < 7) PORTB &= ~8;
    }
}
static uint8_t rtc_in(void) {
    uint8_t v = 0;
    DDRB &= ~0x10; PORTB &= ~0x10;
    for (uint8_t i = 0; i < 8; i++) {
        PORTB |= 8; _delay_us(1); PORTB &= ~8; _delay_us(1);
        v |= (PINB >> 4 & 1) << i;
    }
    return v;
}
static void rtc_write(uint8_t c, uint8_t v) {
    PORTB &= ~8; PORTB |= 4; _delay_us(4);
    rtc_out(c); PORTB &= ~8; rtc_out(v); PORTB &= ~8; PORTB &= ~4; _delay_us(4);
}
static uint8_t rtc_read(uint8_t c, uint8_t *more, uint8_t n) {
    PORTB &= ~8; PORTB |= 4; _delay_us(4);
    rtc_out(c | 1);                                        /* the clock stays high: its next fall brings the first bit */
    uint8_t first = rtc_in();
    while (n--) *more++ = rtc_in();
    PORTB &= ~4; _delay_us(4);
    return first;
}

/* 16 cycles of 62.5 ns are 1 us; a bit takes 1.25 us: 0.375 us high for a zero, 0.8125 us for a one. */
static void leds(const uint8_t *p, uint8_t n) {
    uint8_t high = PORTB | 0x20, low = PORTB & ~0x20;
    while (n--) {
        uint8_t v = *p++;
        for (uint8_t i = 8; i; i--, v <<= 1) {
            if (v & 0x80) asm volatile("out %0,%1\n rjmp .+0\n rjmp .+0\n rjmp .+0\n rjmp .+0\n rjmp .+0\n rjmp .+0\n out %0,%2\n rjmp .+0\n"
                                       :: "I"(_SFR_IO_ADDR(PORTB)), "r"(high), "r"(low));
            else asm volatile("out %0,%1\n rjmp .+0\n rjmp .+0\n nop\n out %0,%2\n rjmp .+0\n rjmp .+0\n rjmp .+0\n rjmp .+0\n"
                              :: "I"(_SFR_IO_ADDR(PORTB)), "r"(high), "r"(low));
        }
    }
}

static uint8_t adc(uint8_t channel) {
    ADMUX = 1 << REFS0 | 1 << ADLAR | channel;
    ADCSRA = 1 << ADEN | 1 << ADSC | 6;
    while (ADCSRA & 1 << ADSC) { }
    return ADCH;
}

int main(void) {
    uint8_t b[8];
    DDRC = 0x3F; DDRD |= 0xFC; DDRB |= 0x3F;
    uart_begin(0, 0);
    PORTC = 0; _delay_us(10); PORTC = 0x20;
    b[0] = lcd_get(0, 1);                                  /* status: display off */
    lcd_put(0, 3, 0x3F); lcd_put(0, 3, 0xC0);
    b[1] = lcd_get(0, 1);
    lcd_put(0, 1, 0xB8 | 2); lcd_put(0, 1, 0x40 | 62);
    lcd_put(1, 1, 0x0F); lcd_put(1, 1, 0xF0); lcd_put(1, 1, 0x81);     /* columns 62, 63, 0 */
    lcd_put(0, 2, 0xB8 | 7); lcd_put(0, 2, 0x40);
    lcd_put(1, 2, 0xFF);
    lcd_put(0, 1, 0x40 | 62);
    lcd_get(1, 1); b[2] = lcd_get(1, 1); b[3] = lcd_get(1, 1);
    SAY("lcd %02X %02X %02X %02X", b[0], b[1], b[2], b[3]);

    PORTB &= ~0x0C;
    rtc_write(0x8E, 0x00);                                 /* write protection off */
    b[0] = rtc_read(0xBE, b + 1, 6);                       /* clock burst */
    SAY("ds1302 20%02X-%02X-%02X %02X:%02X:%02X day %u", b[6], b[4], b[3], b[2], b[1], b[0], b[5]);
    rtc_write(0x84, 0x80 | 0x20 | 0x11);                   /* 11 pm in the 12-hour mode */
    rtc_write(0xC0 | 30 << 1, 0x5A);
    rtc_write(0x8E, 0x80); rtc_write(0xC0 | 30 << 1, 0x77);
    SAY("ds1302 hour %02X ram %02X", rtc_read(0x84, b, 0), rtc_read(0xC0 | 30 << 1, b, 0));

    static const uint8_t colours[12] = {0x10, 0xFF, 0x00,  0x00, 0x20, 0x80,  0xFF, 0xFF, 0xFF,  0x01, 0x02, 0x03};    /* G R B */
    PORTB &= ~0x20; _delay_us(60);
    leds(colours, 12);
    _delay_us(60);
    SAY("leds");

    DDRD &= 3; PORTD &= 3; DDRB &= ~3; DDRC &= ~3; PORTC &= ~3;
    _delay_ms(2);
    SAY("stick %u %u", adc(0), adc(1));
    int8_t position = 0;
    uint8_t clk = 1, presses = 0, sw = 1, motion = 0;
    for (;;) {
        uint8_t d = PIND, c = d >> 2 & 1, s = d >> 4 & 1, m = d >> 5 & 1;
        if (!c && clk) { position += d >> 3 & 1 ? 1 : -1; SAY("position %d", position); }
        if (!s && sw) SAY("press %u", ++presses);
        if (m != motion) SAY("motion %u", m);
        clk = c; sw = s; motion = m;
        _delay_us(200);
    }
}
