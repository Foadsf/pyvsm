/* DS18B20 on 1-Wire and HC-SR04, shown on a character display with four data lines. */
#include "bus.h"

/* PC0..PC3 D4..D7, PB0 RS, PB1 RW, PB2 E, PD2 1-Wire, PD5 TRIG, PD6 ECHO */
static void nibble(uint8_t v) { PORTC = (PORTC & 0xF0) | v; PORTB |= 4; _delay_us(1); PORTB &= ~4; _delay_us(1); }
static void lcd(uint8_t rs, uint8_t v) {
    DDRC &= 0xF0; PORTC &= 0xF0; PORTB = 2;             /* wait for the busy flag */
    for (uint8_t busy = 1; busy;) {
        PORTB |= 4; _delay_us(1); busy = PINC >> 3 & 1; PORTB &= ~4; _delay_us(1);
        PORTB |= 4; _delay_us(1); PORTB &= ~4; _delay_us(1);
    }
    PORTB = rs; DDRC |= 0x0F;
    nibble(v >> 4); nibble(v & 15);
}
static int lcd_put(char c, FILE *f) { lcd(1, c); return 0; }
static FILE screen = FDEV_SETUP_STREAM(lcd_put, NULL, _FDEV_SETUP_WRITE);

static uint8_t ow_reset(void) {
    DDRD |= 4; _delay_us(480); DDRD &= ~4; _delay_us(70);
    uint8_t present = !(PIND & 4);
    _delay_us(410);
    return present;
}
static uint8_t ow_bit(uint8_t b) {
    DDRD |= 4; _delay_us(3);
    if (b) DDRD &= ~4;
    _delay_us(9); b = PIND >> 2 & 1; _delay_us(50);
    DDRD &= ~4; _delay_us(5);
    return b;
}
static uint8_t ow_byte(uint8_t v) { for (uint8_t i = 0; i < 8; i++) v = v >> 1 | (ow_bit(v & 1) << 7); return v; }

int main(void) {
    DDRB = 7; DDRD |= 0x20;
    TCCR1B = 2;                                         /* 2 MHz */
    _delay_ms(16);
    DDRC |= 0x0F;
    nibble(3); _delay_ms(5); nibble(3); _delay_us(150); nibble(3); _delay_us(50); nibble(2); _delay_us(50);
    lcd(0, 0x28); lcd(0, 0x0C); lcd(0, 0x01); lcd(0, 0x06);
    lcd(0, 0x40);                                       /* character 0: a thermometer */
    for (uint8_t i = 0; i < 8; i++) lcd(1, (uint8_t[]){4, 10, 10, 10, 14, 31, 31, 14}[i]);
    if (ow_reset()) { ow_byte(0xCC); ow_byte(0x4E); ow_byte(75); ow_byte(70); ow_byte(0x3F); }          /* 10 bits: 188 ms */
    for (;;) {
        uint8_t found = ow_reset();
        ow_byte(0xCC); ow_byte(0x44);
        PORTD |= 0x20; _delay_us(10); PORTD &= ~0x20;
        TCNT1 = 0; while (!(PIND & 0x40) && TCNT1 < 10000) { }
        TCNT1 = 0; while (PIND & 0x40) { }
        uint16_t mm = TCNT1 / 2 * 343UL / 2000;
        lcd(0, 0x80); lcd(1, 0);
        if (found) {
            _delay_ms(190);
            ow_reset(); ow_byte(0xCC); ow_byte(0xBE);
            int16_t t = ow_byte(0xFF);
            t |= ow_byte(0xFF) << 8;
            uint16_t tenths = ((t < 0 ? -t : t) * 10UL + 8) / 16;
            fprintf_P(&screen, PSTR(" %c%u.%u\xDF""C   "), t < 0 ? '-' : ' ', tenths / 10, tenths % 10);
        } else fprintf_P(&screen, PSTR(" no sensor "));
        lcd(0, 0xC0);
        fprintf_P(&screen, PSTR("%c %4u.%u cm  "), 0x7E, mm / 10, mm % 10);
    }
}