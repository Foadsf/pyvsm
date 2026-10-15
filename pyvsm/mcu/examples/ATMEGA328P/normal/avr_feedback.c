/* Real native AVR GPIO feedback exercise; no simulated CPU in Python. */
#include <avr/io.h>
int main(void) {
    DDRB = 1;
    for (;;) {
        if ((PINB & 2) ^ INVERT_INPUT) PORTB |= 1;
        else PORTB &= ~1;
    }
}
