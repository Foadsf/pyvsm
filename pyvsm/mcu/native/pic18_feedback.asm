; GPIO exercise adapted to the shipped gpsim PIC18 instruction-test convention.
    list p=18f452
    include <p18f452.inc>
    CONFIG OSC=HS, WDT=OFF, LVP=OFF
    org 0
    movlw 0x0f
    movwf ADCON1
    movlw 0xfe
    movwf TRISB
loop:
    btfss PORTB, 1
    goto drive_low
    bsf LATB, 0
    goto loop
drive_low:
    bcf LATB, 0
    goto loop
    end
