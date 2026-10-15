; Minimal PIC18 register exercise, using gpsim's shipped instructions_16bit
; processor/include convention. Configure digital PORTB, output a known level,
; and stop at the loop (flash byte address 0x000a).
; Source reference: gpsim/examples/instructions_16bit/instructions_16bit.asm.
; The simulator's original source/license remain in the staged example corpus.
    list p=18f452
    include <p18f452.inc>
OUTPUT_LEVEL equ 0x20
    org 0
    movlw 0x0f
    movwf ADCON1
    clrf TRISB
    movlw OUTPUT_LEVEL
    movwf LATB
loop:
    bra loop
    end
