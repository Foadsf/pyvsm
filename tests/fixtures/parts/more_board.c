/* Displays, memories, expanders and sensors on SPI and I2C at 3.3 V. Every sequence follows the data sheet of the part. */
#include "bus.h"

/* PD2 MCP23S17, PD3 25LC256, PD4 23LC1024, PD5 PCD8544, PD6 ST7735, PD7 ILI9341 (chip selects); PC0 D/C and PC1 reset of
   the displays; PC2 INT of the MPU-6050 (latched, active low), PC3 INT of the MCP23008. */
#define CS(bit, high) do { if (high) PORTD |= 1 << (bit); else PORTD &= ~(1 << (bit)); } while (0)
#define DC(high) do { if (high) PORTC |= 1; else PORTC &= ~1; } while (0)

static uint8_t expander(uint8_t address, uint8_t reg, uint8_t value, uint8_t read) {
    CS(2, 0); spi(0x40 | address << 1 | read); spi(reg); value = spi(value); CS(2, 1);
    return value;
}
static uint8_t eeprom_status(void) { CS(3, 0); spi(5); uint8_t s = spi(0); CS(3, 1); return s; }
static void eeprom_command(uint8_t c) { CS(3, 0); spi(c); CS(3, 1); }
static void eeprom_read(uint16_t at, uint8_t *to, uint8_t n) {
    CS(3, 0); spi(3); spi(at >> 8); spi(at); while (n--) *to++ = spi(0); CS(3, 1);
}
static void ram_at(uint8_t c, uint32_t at) { CS(4, 0); spi(c); spi(at >> 16); spi(at >> 8); spi(at); }

static uint8_t tft;                                        /* bit of the chip select */
static void command(uint8_t c) { DC(0); CS(tft, 0); spi(c); CS(tft, 1); DC(1); }
static void data(uint8_t d) { CS(tft, 0); spi(d); CS(tft, 1); }
static void window(uint16_t x, uint16_t y, uint16_t w, uint16_t h) {
    command(0x2A); data(x >> 8); data(x); data((x + w - 1) >> 8); data(x + w - 1);
    command(0x2B); data(y >> 8); data(y); data((y + h - 1) >> 8); data(y + h - 1);
    command(0x2C);
}
static void fill(uint16_t x, uint16_t y, uint16_t w, uint16_t h, uint16_t colour) {
    window(x, y, w, h);
    CS(tft, 0);
    for (uint32_t n = (uint32_t)w * h; n; n--) { spi(colour >> 8); spi(colour); }
    CS(tft, 1);
}
static void orient(uint8_t madctl) { command(0x36); data(madctl); }
static uint8_t ask(uint8_t c) { DC(0); CS(tft, 0); spi(c); DC(1); c = spi(0); CS(tft, 1); return c; }

int main(void) {
    uint8_t b[16], i;
    DDRD |= 0xFC; PORTD |= 0xFC;
    DDRC |= 3; PORTC |= 0x0C;
    uart_begin(0, 0);                                      /* 2 Mbaud */
    spi_begin(0, 1);
    twi_begin(12);
    PORTC &= ~2; _delay_us(100); PORTC |= 2;

    /* MCP23S17: with HAEN off every chip listens to address 0, afterwards only to its own (3), so the second write is lost */
    expander(0, 0x0A, 0x08, 0);
    expander(0, 0x00, 0x55, 0);
    SAY("s17 %02X %02X", expander(3, 0x00, 0, 1), expander(0, 0x00, 0, 1));
    expander(3, 0x00, 0x00, 0); expander(3, 0x12, 0xA5, 0);
    expander(3, 0x0D, 0xFF, 0);
    SAY("s17port %02X", expander(3, 0x13, 0, 1));
    CS(2, 0); spi(0x46); spi(0x14); spi(0x3C); CS(2, 1);

    /* 25LC256 */
    eeprom_command(6);
    b[0] = eeprom_status();
    CS(3, 0); spi(2); spi(0x12); spi(0x3E); for (i = 0; i < 4; i++) spi(0xC0 + i); CS(3, 1);
    b[1] = eeprom_status();
    uint16_t polls = 0;
    while (eeprom_status() & 1) polls++;
    eeprom_read(0x1200, b + 4, 2); eeprom_read(0x123E, b + 6, 4);
    SAY("25lc %02X %02X polls %u %02X %02X %02X %02X %02X %02X", b[0], b[1], polls, b[4], b[5], b[6], b[7], b[8], b[9]);
    eeprom_command(6); CS(3, 0); spi(1); spi(0x04); CS(3, 1); while (eeprom_status() & 1) { }    /* protect the upper quarter */
    eeprom_command(6); CS(3, 0); spi(2); spi(0x7F); spi(0); spi(0x11); CS(3, 1); while (eeprom_status() & 1) { }
    eeprom_read(0x7F00, b, 1);
    SAY("25lcprotect %02X %02X", eeprom_status(), b[0]);

    /* 23LC1024: sequential over a page border, then page mode wraps */
    ram_at(2, 0x1001E); for (i = 0; i < 4; i++) spi(0x70 + i); CS(4, 1);
    ram_at(3, 0x1001E); for (i = 0; i < 4; i++) b[i] = spi(0); CS(4, 1);
    CS(4, 0); spi(1); spi(0x80); CS(4, 1);
    ram_at(3, 0x1001E); for (i = 4; i < 8; i++) b[i] = spi(0); CS(4, 1);
    CS(4, 0); spi(5); b[8] = spi(0); CS(4, 1);
    SAY("23lc %02X %02X %02X %02X %02X %02X %02X %02X mode %02X", b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7], b[8]);

    /* PCD8544 */
    tft = 5;
    command(0x21); command(0xBF); command(0x14); command(0x20); command(0x0C);
    command(0x40); command(0x80);
    for (uint16_t n = 0; n < 504; n++) data(0);
    command(0x42); command(0x80 | 10);
    data(0x7E); data(0x81); data(0x7E);

    /* ST7735: order of the usual start-up; then a picture in two orientations */
    tft = 6;
    command(0x01); _delay_ms(120);
    command(0x11); _delay_ms(120);
    command(0x3A); data(0x05);
    orient(0xC0);
    fill(0, 0, 128, 160, 0x0010);
    fill(10, 20, 5, 7, 0xF800);
    orient(0xA0);
    fill(0, 0, 10, 4, 0x07E0);
    command(0x13); command(0x29);

    /* ILI9341, 18 bits per pixel once */
    tft = 7;
    command(0x01); _delay_ms(6);
    command(0x11); _delay_ms(6);
    orient(0x48);
    command(0x3A); data(0x66);
    window(100, 200, 1, 1); data(0xFC); data(0x80); data(0x04);
    command(0x3A); data(0x55);
    fill(0, 0, 20, 10, 0xF800);
    orient(0x28);
    fill(0, 0, 30, 5, 0x001F);
    command(0x29);
    SAY("ili %02X %02X %02X", ask(0x0A), ask(0x0B), ask(0x0C));

    /* MCP23008: output, pull-up, interrupt on change */
    SEND(0x21, 0x00, 0xF0); SEND(0x21, 0x06, 0x80); SEND(0x21, 0x09, 0x05);
    SEND(0x21, 0x02, 0x10);
    b[0] = PINC >> 3 & 1;
    SEND(0x21, 0x09, 0x04);                                /* GP0 is joined with GP4 */
    b[1] = PINC >> 3 & 1;
    twi_regs(0x21, 0x07, b + 2, 3);                        /* INTF, INTCAP, GPIO */
    SAY("m08 %u %u %02X %02X %02X %u", b[0], b[1], b[2], b[3], b[4], PINC >> 3 & 1);

    /* PCF8575: P00..P07 then P10..P17 */
    SEND(0x22, 0xFE, 0x7F);
    twi_read(0x22, b, 4);
    SAY("p75 %02X %02X %02X %02X", b[0], b[1], b[2], b[3]);

    /* PCF8591: the first byte is the conversion before */
    SEND(0x4A, 0x44, 0x80);
    _delay_ms(2);
    twi_read(0x4A, b, 6);
    SAY("p91 %u %u %u %u %u", b[1], b[2], b[3], b[4], b[5]);
    SEND(0x4A, 0x12);                                      /* differential: AIN2 against AIN3 */
    twi_read(0x4A, b, 2);
    SAY("p91diff %d", (int8_t)b[1]);

    /* TMP102 */
    SAY("tmp %04X %04X", twi_word(0x49, 0), twi_word(0x49, 1));
    SEND(0x49, 1, 0x60, 0xB0);
    SAY("tmpext %04X", twi_word(0x49, 0));

    /* BH1750: nothing before the measuring time is over */
    SEND(0x23, 0x01); SEND(0x23, 0x20);
    twi_read(0x23, b, 2); _delay_ms(125); twi_read(0x23, b + 2, 2);
    SAY("lux %u %u", be16(b), be16(b + 2));

    /* MPU-6050 */
    twi_regs(0x68, 0x75, b, 1); twi_regs(0x68, 0x3B, b + 1, 2);
    SAY("mpu %02X asleep %04X", b[0], be16(b + 1));
    SEND(0x68, 0x6B, 0x01); SEND(0x68, 0x1B, 0x08); SEND(0x68, 0x1C, 0x10);        /* 500 deg/s, 8 g */
    twi_regs(0x68, 0x3B, b, 14);
    SAY("mpu %d %d %d t %d g %d %d %d", be16(b), be16(b + 2), be16(b + 4), be16(b + 6), be16(b + 8), be16(b + 10), be16(b + 12));
    SEND(0x68, 0x1A, 0x03); SEND(0x68, 0x19, 0x01);        /* 1 kHz / 2 */
    SEND(0x68, 0x23, 0x08); SEND(0x68, 0x6A, 0x44);        /* acceleration into the FIFO */
    SEND(0x68, 0x37, 0xA0); SEND(0x68, 0x38, 0x01);        /* active low, latched */
    twi_regs(0x68, 0x3A, b, 1);
    while (PINC & 4) { }
    _delay_ms(10);
    b[1] = PINC >> 2 & 1;
    SAY("fifo %u int %u", twi_word(0x68, 0x72), b[1]);
    SEND(0x68, 0x38, 0x00); twi_regs(0x68, 0x3A, b, 1);
    SAY("released %u", PINC >> 2 & 1);
    SAY("done");
    for (;;) { }
}
