/* ATtiny85 as SPI target through its USI in three-wire mode, after the data sheet, chapter USI, polled.
 *
 * Every byte comes back plus one, as with ../target.c. PB3 is the chip select; the shift register follows the rising
 * edges of USCK, which suits both mode 0 and mode 3. */
#include <avr/io.h>
#include <stdint.h>

#define DO _BV(PB1)
#define CS _BV(PB3)

int main(void) {
    uint8_t count = 0, changed = 0, selected = 0, reply = 0x5A;
    DDRB = DO;
    USICR = _BV(USIWM0) | _BV(USICS1);
    for (;;) {
        if (PINB & CS) {
            selected = 0;
            if (count >= 18 && !changed) { changed = 1; reply = 0x5A; }
        } else if (!selected) {                         /* edges while not selected do not count */
            selected = 1;
            USIDR = reply;
            USISR = _BV(USIOIF);
        } else if (USISR & _BV(USIOIF)) {
            reply = (uint8_t)(USIBR + 1);
            USIDR = reply;
            USISR = _BV(USIOIF);
            count++;
        }
    }
}
