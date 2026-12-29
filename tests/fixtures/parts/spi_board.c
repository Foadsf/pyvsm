/* Ten devices on one SPI bus at 8 MHz. Chip selects: PD2..PD7 and PC0..PC3. */
#include "bus.h"

#define ADC10 0
#define ADC12 1
#define DAC 2
#define DDS 3
#define POT 4
#define THERMO 5
#define FLASH 6
#define CARD 7
#define CAN1 8
#define CAN2 9

static void select(uint8_t n, uint8_t on) {
    volatile uint8_t *port = n < 6 ? &PORTD : &PORTC;
    uint8_t mask = n < 6 ? 4 << n : 1 << (n - 6);
    if (on) *port &= ~mask; else *port |= mask;
}
static uint16_t mcp3x08(uint8_t n, uint8_t channel, uint8_t bits) {
    select(n, 1);
    spi(bits == 10 ? 0x01 : 0x06 | channel >> 2);
    uint8_t high = spi(bits == 10 ? 0x80 | channel << 4 : channel << 6), low = spi(0);
    select(n, 0);
    return (uint16_t)(high & (bits == 10 ? 3 : 15)) << 8 | low;
}
static void word(uint8_t n, uint16_t w) { select(n, 1); spi(w >> 8); spi(w); select(n, 0); }

/* ---- flash ---- */
static void flash_address(uint8_t command, uint32_t a) { select(FLASH, 1); spi(command); spi(a >> 16); spi(a >> 8); spi(a); }
static void flash_command(uint8_t command) { select(FLASH, 1); spi(command); select(FLASH, 0); }
static uint16_t flash_wait(void) {
    uint16_t n = 0;
    select(FLASH, 1); spi(0x05);
    while (spi(0) & 1) { _delay_us(10); n++; }
    select(FLASH, 0);
    return n;
}

/* ---- SD card, after the simplified specification ---- */
static uint8_t sd_command(uint8_t c, uint32_t a, uint8_t crc) {
    uint8_t r, n = 0;
    spi(0xFF);
    spi(0x40 | c); spi(a >> 24); spi(a >> 16); spi(a >> 8); spi(a); spi(crc);
    while ((r = spi(0xFF)) & 0x80 && ++n < 100) { }
    return r;
}
static uint8_t sd_begin(uint8_t *ocr) {
    uint8_t i;
    for (i = 0; i < 10; i++) spi(0xFF);
    select(CARD, 1);
    if (sd_command(0, 0, 0x95) != 1) return 1;
    if (sd_command(8, 0x1AA, 0x87) != 1) return 2;
    for (i = 0; i < 4; i++) ocr[i] = spi(0xFF);
    if (ocr[2] != 1 || ocr[3] != 0xAA) return 3;
    for (i = 0; i < 200; i++) { sd_command(55, 0, 1); if (sd_command(41, 0x40000000, 1) == 0) break; }
    if (i == 200 || sd_command(58, 0, 1)) return 4;
    for (i = 0; i < 4; i++) ocr[i] = spi(0xFF);
    return 0;
}
static uint8_t sector[512];
static uint8_t sd_read(uint32_t block) {
    if (sd_command(17, block, 1)) return 1;
    uint16_t n = 0;
    while (spi(0xFF) != 0xFE) if (++n > 1000) return 2;
    for (n = 0; n < 512; n++) sector[n] = spi(0xFF);
    spi(0xFF); spi(0xFF);
    return 0;
}
static uint8_t sd_write(uint32_t block) {
    if (sd_command(24, block, 1)) return 1;
    spi(0xFF); spi(0xFE);
    for (uint16_t n = 0; n < 512; n++) spi(sector[n]);
    spi(0xFF); spi(0xFF);
    if ((spi(0xFF) & 0x1F) != 5) return 2;
    while (spi(0xFF) != 0xFF) { }
    return 0;
}

/* ---- MCP2515 ---- */
static void can_write(uint8_t n, uint8_t reg, uint8_t v) { select(n, 1); spi(2); spi(reg); spi(v); select(n, 0); }
static uint8_t can_read(uint8_t n, uint8_t reg) { select(n, 1); spi(3); spi(reg); uint8_t v = spi(0); select(n, 0); return v; }
static uint8_t can_begin(uint8_t n) {
    select(n, 1); spi(0xC0); select(n, 0);
    _delay_us(20);
    if ((can_read(n, 0x0E) & 0xE0) != 0x80) return 0;
    can_write(n, 0x2A, 0x00); can_write(n, 0x29, 0xF0); can_write(n, 0x28, 0x86);        /* 500 kbit/s at 16 MHz */
    can_write(n, 0x20, 0xFF); can_write(n, 0x21, 0xE0);                                  /* RXB0: only 0x123 and 0x124 */
    can_write(n, 0x00, 0x24); can_write(n, 0x01, 0x60); can_write(n, 0x04, 0x24); can_write(n, 0x05, 0x80);
    can_write(n, 0x24, 0xFF); can_write(n, 0x25, 0xE0);                                  /* RXB1: nothing else */
    for (uint8_t f = 0x08; f < 0x1C; f = f == 0x08 ? 0x10 : f + 4) { can_write(n, f, 0xFF); can_write(n, f + 1, 0xE0); }
    can_write(n, 0x2B, 0x03);
    can_write(n, 0x0F, 0x00);
    return (can_read(n, 0x0E) & 0xE0) == 0;
}
static void can_send(uint8_t n, uint16_t id, const uint8_t *data, uint8_t count) {
    select(n, 1); spi(0x40); spi(id >> 3); spi(id << 5); spi(0); spi(0); spi(count);
    while (count--) spi(*data++);
    select(n, 0);
    select(n, 1); spi(0x81); select(n, 0);                                               /* request to send */
}

int main(void) {
    uint8_t b[8], i;
    uint16_t n;
    PORTD |= 0xFC; DDRD |= 0xFC; PORTC |= 0x0F; DDRC |= 0x0F;
    PORTB |= 0x01;                                                                       /* CAN interrupt, pull-up */
    uart_begin(16, 0);
    spi_begin(0, 1);

    word(DAC, 0x3000 | 1000); word(DAC, 0x9000 | 1500);                                  /* A gain 1, B gain 2 */
    word(POT, 0x1100 | 192);
    _delay_ms(2);
    SAY("adc10 %u %u %u", mcp3x08(ADC10, 0, 10), mcp3x08(ADC10, 1, 10), mcp3x08(ADC10, 7, 10));
    SAY("adc12 %u %u %u", mcp3x08(ADC12, 0, 12), mcp3x08(ADC12, 5, 12), mcp3x08(ADC12, 7, 12));

    select(THERMO, 1); for (i = 0; i < 4; i++) b[i] = spi(0); select(THERMO, 0);
    SAY("max31855 %d %d %u", (int)be16(b) >> 2, (int)be16(b + 2) >> 4, b[1] & 1);

    select(FLASH, 1); spi(0x9F); for (i = 0; i < 3; i++) b[i] = spi(0); select(FLASH, 0);
    SAY("flash id %02X%02X%02X", b[0], b[1], b[2]);
    flash_command(0x06); flash_address(0x20, 0x12000); select(FLASH, 0); n = flash_wait();
    flash_command(0x06); flash_address(0x02, 0x120FE); for (i = 0; i < 4; i++) spi(0xA0 + i); select(FLASH, 0);
    SAY("flash erase %u program %u", n, flash_wait());
    flash_address(0x03, 0x120FE); b[0] = spi(0); b[1] = spi(0); b[2] = spi(0); select(FLASH, 0);
    flash_address(0x03, 0x12000); b[3] = spi(0); b[4] = spi(0); b[5] = spi(0); select(FLASH, 0);
    SAY("flash %02X %02X %02X  %02X %02X %02X", b[0], b[1], b[2], b[3], b[4], b[5]);

    i = sd_begin(b); SAY("sd %u ocr %02X", i, b[0]);
    i = sd_read(0); SAY("sd read %u %02X%02X %.8s", i, sector[510], sector[511], sector + 54);
    for (n = 0; n < 512; n++) sector[n] = n * 7;
    i = sd_write(4000);
    for (n = 0; n < 512; n++) sector[n] = 0;
    uint8_t j = sd_read(4000);
    uint16_t wrong = 0;
    for (n = 0; n < 512; n++) wrong += sector[n] != (uint8_t)(n * 7);
    SAY("sd write %u read %u wrong %u", i, j, wrong);
    select(CARD, 0);

    i = can_begin(CAN1); j = can_begin(CAN2);
    SAY("can %u %u int %u", i, j, PINB & 1);
    static const uint8_t hello[] = {'h', 'e', 'l', 'l', 'o', 33, 0x55, 0xAA};
    can_send(CAN1, 0x100, hello, 8);                                                     /* filtered out */
    while (!(can_read(CAN1, 0x2C) & 4)) { }
    can_write(CAN1, 0x2C, 0);
    SAY("can filtered, int %u", PINB & 1);
    TCCR1B = 2;                                                                          /* 2 MHz */
    TCNT1 = 0;
    can_send(CAN1, 0x123, hello, 8);
    while (PINB & 1) { }
    n = TCNT1;
    select(CAN2, 1); spi(0x90); uint8_t h = spi(0), l = spi(0); spi(0); spi(0); i = spi(0) & 15;
    for (j = 0; j < i; j++) b[j & 7] = spi(0);
    select(CAN2, 0);
    SAY("can id %03X count %u %.5s %02X after %u us, int %u", h << 3 | l >> 5, i, b, b[7], n / 2, PINB & 1);

    spi_begin(2, 1);
    word(DDS, 0x2100); word(DDS, 0x69F1); word(DDS, 0x4000); word(DDS, 0xC000); word(DDS, 0x2000);       /* sine, 1 kHz */
    SAY("done");
    for (;;) { }
}