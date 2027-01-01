/* PB0 is wired to PB1. Counts the reads of PB1 that do not see what PB0 has just been set to. */
#include <avr/io.h>
#include <util/delay.h>
#define DLY 3
static void put(char c){while(!(UCSR0A&_BV(UDRE0))){} UDR0=c;}
int main(void){
  UBRR0=12; UCSR0B=_BV(TXEN0); DDRB=1;
  unsigned bad=0;
  for(int i=0;i<200;i++){
    PORTB=1; _delay_us(DLY); if(!(PINB&2)) bad++;
    PORTB=0; _delay_us(DLY); if(PINB&2) bad++;
  }
  put('b');put('a');put('d');put(' ');for(int k=12;k>=0;k-=4) put("0123456789ABCDEF"[bad>>k&15]); put('\n');
  for(;;){}
}
